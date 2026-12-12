#!/usr/bin/env python3
"""Live Goose check for automatic sync/async response selection.

Ordinary message/send requests should return a Message for quick work and
a pollable Task for work still running at the threshold. An explicit
returnImmediately request should bypass the wait.

Usage:
    python tests/goose/test_auto_wait_threshold.py
    python tests/goose/test_auto_wait_threshold.py --threshold-seconds 15

The threshold defaults to A2A_ASYNC_AUTO_WAIT_SECONDS from .env.
The configured gateway must use the same positive threshold.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import threading
import time
import uuid
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from a2a_test_utils import (  # noqa: E402
    extract_task_output,
    goose_acp_ok,
    health_ok,
    is_reasoning_artifact,
    is_terminal_state,
    iter_sse_events,
    jsonrpc_error,
    load_env,
    message_send_params,
    parse_task_envelope,
    poll_task,
    resolve_config,
    resolve_token,
    send_a2a,
    unwrap_response,
)


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest() if text else ""


def rpc(cfg: dict[str, Any], method: str, params: dict[str, Any], timeout: float):
    response = send_a2a(
        cfg["gateway_url"], cfg["token"], cfg["endpoint_id"], cfg["part_id"],
        method, params, timeout=timeout,
    )
    body = unwrap_response(response)
    error = jsonrpc_error(body)
    if error:
        raise RuntimeError(f"{method} returned JSON-RPC error {error.get('code')}")
    return body


def check_health(cfg: dict[str, Any]) -> None:
    if not health_ok("Gateway", cfg["gateway_url"]):
        raise RuntimeError("Gateway health check failed")
    if not goose_acp_ok(cfg["goose_url"], cfg["goose_key"]):
        raise RuntimeError("Goose ACP health check failed")


class TaskStream:
    """Record timing, state and digests without logging streamed content."""

    def __init__(self, cfg, **selector):
        self.response = requests.get(
            f"{cfg['gateway_url']}/{cfg['endpoint_id']}/a2a_sse",
            headers={"Authorization": f"Bearer {cfg['token']}", "Part-Id": cfg["part_id"]},
            params=selector, stream=True, timeout=(10, 25),
        )
        self.response.raise_for_status()
        self.ids = set()
        self.states = []
        self.permissions = 0
        self.answer = hashlib.sha256()
        self.reasoning = hashlib.sha256()
        self.answer_times = []
        self.reasoning_times = []
        self.failed = False
        self.closed = threading.Event()
        self.stop = threading.Event()
        threading.Thread(target=self._listen, daemon=True).start()

    def _listen(self):
        try:
            with self.response:
                for frame in iter_sse_events(self.response.iter_content(chunk_size=None)):
                    if self.stop.is_set():
                        break
                    event = frame.payload()
                    if frame.type in ("connected", "heartbeat"):
                        continue
                    self.ids.add(event.get("task_id"))
                    if frame.type == "task_artifact":
                        artifact = event["artifact"]
                        text = artifact["text"].encode()
                        if is_reasoning_artifact(artifact):
                            self.reasoning.update(text)
                            self.reasoning_times.append(time.perf_counter())
                        else:
                            self.answer.update(text)
                            self.answer_times.append(time.perf_counter())
                    elif frame.type == "task_status":
                        self.states.append(event["state"])
                    elif frame.type == "task_permission":
                        self.permissions += 1
                    else:
                        self.failed = True
        except Exception:
            self.failed = True
        finally:
            self.closed.set()

    def verify(self, task_id, answer, reasoning=""):
        if not self.closed.wait(5) or self.failed or self.ids != {task_id}:
            raise AssertionError("Task SSE was incomplete or contained unrelated events")
        if not self.states or self.states[-1] != "completed":
            raise AssertionError("Missing terminal task SSE status")
        if not self.answer_times or self.answer.hexdigest() != digest(answer):
            raise AssertionError("Streamed answer did not match the stored result")
        if self.reasoning.hexdigest() != hashlib.sha256(reasoning.encode()).hexdigest():
            raise AssertionError("Streamed reasoning did not match the requested visibility")
        return {
            "answer_chunks": len(self.answer_times),
            "reasoning_chunks": len(self.reasoning_times),
            "status_events": self.states,
            "permission_events": self.permissions,
            "matches_snapshot": True,
        }


def send_chat(
    cfg: dict[str, Any], prompt: str, message_id: str, timeout: float,
    *, show_reasoning: bool = False,
):
    params = message_send_params(
        prompt, cfg["agent_uuid"], message_id, stream=True,
        show_reasoning=show_reasoning,
    )
    params["message"]["messageId"] = message_id
    params["metadata"].pop("task_data", None)
    if "configuration" in params:
        raise AssertionError("Auto-mode request must omit returnImmediately")
    started = time.perf_counter()
    body = rpc(cfg, "message/send", params, timeout)
    return body, time.perf_counter() - started


def check_immediate_request(cfg: dict[str, Any], threshold: float, report: dict) -> None:
    marker = "IMMEDIATE_" + uuid.uuid4().hex[:12].upper()
    message_id = "immediate-" + uuid.uuid4().hex[:12]
    params = message_send_params(
        f"Reply exactly {marker}. Do not use tools.", cfg["agent_uuid"],
        message_id, stream=False, return_mode="immediate", show_reasoning=False,
    )
    params["message"]["messageId"] = message_id
    started = time.perf_counter()
    body = rpc(cfg, "message/send", params, threshold + 5)
    elapsed = time.perf_counter() - started
    envelope = parse_task_envelope(body, require_non_terminal=True)
    if elapsed >= threshold or envelope.state != "submitted":
        raise AssertionError("Explicit immediate submission did not bypass the wait")
    observed = poll_task(
        cfg["gateway_url"], cfg["token"], cfg["endpoint_id"], cfg["part_id"],
        envelope.task_id, timeout=60,
    )
    if observed.state != "completed" or marker not in observed.output:
        raise AssertionError("Explicit immediate task did not complete with its marker")
    report["immediate"] = {
        "result": "pass",
        "elapsed_seconds": round(elapsed, 3),
        "task_id": envelope.task_id,
        "initial_state": envelope.state,
        "terminal_state": observed.state,
        "output_sha256": digest(observed.output),
    }
    print(f"PASS explicit async returned a Task in {elapsed:.3f}s and completed")


def check_quick_request(cfg: dict[str, Any], threshold: float, report: dict) -> None:
    marker = "AUTO_SYNC_" + uuid.uuid4().hex[:12].upper()
    message_id = "auto-sync-" + uuid.uuid4().hex[:12]
    stream = TaskStream(cfg, agent_id=cfg["agent_uuid"], message_id=message_id)
    body, elapsed = send_chat(
        cfg,
        f"Reply with exactly {marker}. Do not use tools or add other text.",
        message_id,
        threshold + 30,
    )
    envelope = parse_task_envelope(body)
    if envelope.kind != "message":
        raise AssertionError(
            f"Quick Goose request returned {envelope.kind}, expected a Message"
        )
    if elapsed >= threshold:
        raise AssertionError(
            f"Quick request took {elapsed:.2f}s, beyond the {threshold:.2f}s threshold"
        )
    if marker not in envelope.text:
        raise AssertionError("Quick Goose response did not contain its unique marker")
    saved = rpc(cfg, "tasks/get", {"id": envelope.task_id}, 20)
    completed = parse_task_envelope(saved)
    if completed.state != "completed" or marker not in completed.text:
        raise AssertionError("Quick Message did not match the stored result")
    report["quick"] = {
        "result": "pass",
        "sse": stream.verify(envelope.task_id, envelope.text),
        "elapsed_seconds": round(elapsed, 3),
        "response_kind": envelope.kind,
        "task_id": envelope.task_id,
        "output_chars": len(envelope.text),
        "output_sha256": digest(envelope.text),
    }
    print(f"PASS quick chat returned a Message in {elapsed:.2f}s")


def check_reasoning_request(cfg: dict[str, Any], threshold: float, report: dict) -> None:
    marker = "REASONED_" + uuid.uuid4().hex[:12].upper()
    message_id = "reasoning-" + uuid.uuid4().hex[:12]
    params = message_send_params(
        f"Answer 6 multiplied by 7, include the marker {marker}, and add one "
        "brief sentence giving the key reason for the answer. Do not use tools.",
        cfg["agent_uuid"], message_id, stream=True, show_reasoning=True,
    )
    params["message"]["messageId"] = message_id
    stream = TaskStream(cfg, agent_id=cfg["agent_uuid"], message_id=message_id)
    started = time.perf_counter()
    body = rpc(cfg, "message/send", params, threshold + 30)
    elapsed = time.perf_counter() - started
    envelope = parse_task_envelope(body)
    if envelope.kind != "message" or elapsed >= threshold:
        raise AssertionError(
            "Reasoning check did not complete as an automatic sync Message"
        )
    if marker not in envelope.text:
        raise AssertionError("Reasoning check answer marker was missing")
    reasoning = str(envelope.result.get("metadata", {}).get("reasoning", ""))
    if not reasoning.strip():
        raise AssertionError(
            "Goose returned no reasoning metadata with show_reasoning=true"
        )
    saved = parse_task_envelope(
        rpc(cfg, "tasks/get", {"id": envelope.task_id}, 20)
    )
    saved_reasoning = str(saved.result.get("status", {}).get(
        "message", {}
    ).get("metadata", {}).get("reasoning", ""))
    if saved.state != "completed" or saved_reasoning != reasoning:
        raise AssertionError("Stored task did not preserve reasoning metadata")
    report["reasoning"] = {
        "result": "pass",
        "sse": stream.verify(envelope.task_id, envelope.text, reasoning),
        "elapsed_seconds": round(elapsed, 3),
        "stream_requested": True,
        "show_reasoning_requested": True,
        "reasoning_chars": len(reasoning),
        "reasoning_sha256": digest(reasoning),
        "answer_sha256": digest(envelope.text),
        "stored_reasoning_matches": True,
        "task_id": envelope.task_id,
    }
    print(
        f"PASS reasoning metadata returned and persisted "
        f"({len(reasoning)} chars; content omitted)"
    )


def approve_exact_sleep(
    cfg: dict[str, Any], task: dict, message_id: str, expected_command: str,
) -> None:
    pending = task.get("metadata", {}).get("pendingApproval")
    if not isinstance(pending, dict):
        raise AssertionError("Task requested input without pendingApproval details")
    raw = pending.get("rawInput") or {}
    command = raw.get("command")
    if command != expected_command:
        raise AssertionError("Goose requested approval for an unexpected command")
    if not set(raw).issubset({"command", "timeout", "timeout_secs", "description"}):
        raise AssertionError("Goose approval request contained unexpected input fields")
    response = {
        "message": {
            "messageId": message_id + "-approval",
            "role": "ROLE_USER",
            "parts": [{"text": "Approve this exact test command once"}],
        },
        "metadata": {
            "operation": "approval_response",
            "approval_task_id": task["id"],
            "approved": True,
        },
    }
    rpc(cfg, "message/send", response, 30)
    print("Approved the exact test sleep command")


def check_long_request(
    cfg: dict[str, Any], threshold: float, extra_seconds: int, timeout: float,
    report: dict, observers: ExitStack, other_token: str | None,
) -> None:
    message_id = "auto-long-" + uuid.uuid4().hex[:12]
    delay = math.ceil(threshold) + extra_seconds
    expected_command = f"sleep {delay}"
    prompt = (
        "This is a bounded integration test. First say STARTING. Then call the "
        f"shell tool exactly once with exactly `{expected_command}` in the "
        f"foreground. Wait for it to finish, then reply exactly "
        f"AUTO_ASYNC_{message_id[-8:].upper()}. Do not run any other command, "
        "tool, file, or network operation."
    )
    stream = TaskStream(cfg, agent_id=cfg["agent_uuid"], message_id=message_id)
    observers.callback(stream.stop.set)
    started = time.perf_counter()
    body, elapsed = send_chat(cfg, prompt, message_id, timeout, show_reasoning=True)
    handoff = time.perf_counter()
    envelope = parse_task_envelope(body, require_task_id=False)
    if envelope.kind != "task" or not envelope.task_id:
        raise AssertionError(
            f"Long request returned {envelope.kind} after {elapsed:.2f}s; "
            "expected a task handle after the automatic wait threshold"
        )
    if elapsed < threshold - 0.1:
        raise AssertionError(
            f"Long request returned after {elapsed:.2f}s, before the "
            f"{threshold:.2f}s wait threshold"
        )
    if elapsed > threshold + 5:
        raise AssertionError(
            f"Long request waited {elapsed:.2f}s, too long past its threshold"
        )
    if is_terminal_state(envelope.state):
        raise AssertionError("Long request returned an already-terminal task")
    task_id = envelope.task_id
    record = {
        "result": "running",
        "elapsed_seconds": round(elapsed, 3),
        "response_kind": envelope.kind,
        "task_id": task_id,
        "initial_state": envelope.state,
        "command_seconds": delay,
    }
    report["long"] = record
    print(
        f"PASS long chat returned task {task_id} after {elapsed:.2f}s "
        f"(state={envelope.state})",
        flush=True,
    )

    deadline = time.perf_counter() + timeout
    approved = False
    approval_started = None
    final = None
    try:
        tail = TaskStream(cfg, task_id=task_id)
        observers.callback(tail.stop.set)
        outsider = None
        if other_token and other_token != cfg["token"]:
            outsider = TaskStream(dict(cfg, token=other_token), task_id=task_id)
            observers.callback(outsider.stop.set)
        while time.perf_counter() < deadline:
            current = rpc(cfg, "tasks/get", {"id": task_id}, 20).get("result", {})
            state = str(
                (current.get("status") or {}).get("state", "")
            ).removeprefix("TASK_STATE_")
            if state == "INPUT_REQUIRED" and not approved:
                approve_exact_sleep(cfg, current, message_id, expected_command)
                approved = True
                approval_started = time.perf_counter()
                continue
            if approval_started is not None and state not in (
                "COMPLETED", "FAILED", "REJECTED", "CANCELED",
            ):
                if state != "WORKING" or "pendingApproval" in current.get("metadata", {}):
                    if time.perf_counter() - approval_started > 5:
                        raise AssertionError(
                            "Approval did not resume the task as WORKING"
                        )
                    time.sleep(0.2)
                    continue
                record["approval_resumed_seconds"] = round(
                    time.perf_counter() - approval_started, 3
                )
                approval_started = None
            if state in ("WORKING", "INPUT_REQUIRED") and time.perf_counter() - started >= threshold:
                record["observed_running_after_threshold"] = True
            if is_terminal_state(state):
                final = current
                break
            time.sleep(min(2.0, max(0.1, deadline - time.perf_counter())))
    except Exception:
        try:
            rpc(cfg, "tasks/cancel", {"id": task_id}, 20)
        except Exception:
            pass
        raise

    if final is None:
        try:
            rpc(cfg, "tasks/cancel", {"id": task_id}, 20)
        except Exception:
            pass
        raise TimeoutError("Long Goose task did not reach a terminal state")
    state = str((final.get("status") or {}).get("state", "")).removeprefix(
        "TASK_STATE_"
    )
    output = extract_task_output(final)
    marker = "AUTO_ASYNC_" + message_id[-8:].upper()
    if state != "COMPLETED":
        raise AssertionError(f"Long Goose task ended in {state}")
    if not record.get("observed_running_after_threshold"):
        raise AssertionError("No running task was observed after handoff")
    if approved and "approval_resumed_seconds" not in record:
        raise AssertionError("Did not observe WORKING after approval")
    if time.perf_counter() - started < delay:
        raise AssertionError("Task finished before its requested sleep duration")
    if marker not in output:
        raise AssertionError("Long Goose task did not return its unique marker")
    if "pendingApproval" in final.get("metadata", {}):
        raise AssertionError("Completed task retained pendingApproval")
    repeated = rpc(cfg, "tasks/get", {"id": task_id}, 20).get("result", {})
    if repeated != final:
        raise AssertionError("Final task snapshot changed on a subsequent read")
    reasoning = final["status"]["message"].get("metadata", {}).get("reasoning", "")
    record["sse"] = stream.verify(task_id, output, reasoning)
    if not stream.reasoning_times or not any(mark > handoff for mark in stream.answer_times):
        raise AssertionError("Missing reasoning or live answer after handoff")
    if approved and (stream.permissions != 1 or "input_required" not in stream.states):
        raise AssertionError("Missing live permission event or input-required state")
    if not tail.closed.wait(5) or tail.failed or tail.ids != {task_id} or not tail.answer_times:
        raise AssertionError("Task ID subscription missed the live answer")
    if outsider and (outsider.ids or outsider.closed.is_set() or outsider.failed):
        raise AssertionError("Other-actor stream received events or disconnected")
    record["sse"].update(
        answer_chunks_after_handoff=sum(mark > handoff for mark in stream.answer_times),
        reasoning_chunks_after_handoff=sum(mark > handoff for mark in stream.reasoning_times),
        task_id_subscription=True,
        other_actor_isolated=True if outsider else None,
    )
    record.update(
        result="pass",
        terminal_state=state,
        output_chars=len(output),
        output_sha256=digest(output),
        stable_snapshot=True,
        approval_required=approved,
        total_seconds=round(time.perf_counter() - started, 3),
    )
    print(f"PASS long chat completed in {record['total_seconds']:.2f}s")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gateway-url")
    parser.add_argument("--threshold-seconds", type=float)
    parser.add_argument("--long-extra-seconds", type=int, default=12)
    parser.add_argument("--timeout-seconds", type=float, default=300.0)
    parser.add_argument("--report")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    env = load_env()
    threshold = args.threshold_seconds
    if threshold is None:
        threshold = float(env.get("A2A_ASYNC_AUTO_WAIT_SECONDS", "0"))
    if not math.isfinite(threshold) or threshold <= 0 or args.long_extra_seconds <= 0:
        parser.error("set a positive A2A_ASYNC_AUTO_WAIT_SECONDS and long-extra seconds")
    if not math.isfinite(args.timeout_seconds) or args.timeout_seconds <= threshold + args.long_extra_seconds:
        parser.error("timeout must exceed the threshold plus the extra sleep time")
    actor = "goose-sse-" + uuid.uuid4().hex[:12]
    cfg = resolve_config(
        env, bridge="goose", gateway_url=args.gateway_url,
        token=resolve_token(env, actor_id=actor),
    )
    report_path = Path(args.report) if args.report else (
        root / "docs/test_results/long_running_tasks"
        / f"goose-auto-threshold-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}.json"
    )
    report = {
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "gateway": cfg["gateway_url"],
        "agent": cfg["agent_uuid"],
        "threshold_seconds": threshold,
        "long_extra_seconds": args.long_extra_seconds,
        "scenarios": {},
        "status": "running",
    }
    try:
        check_health(cfg)
        print(f"Testing Goose auto mode with {threshold:.1f}s threshold")
        check_quick_request(cfg, threshold, report["scenarios"])
        check_reasoning_request(cfg, threshold, report["scenarios"])
        check_immediate_request(cfg, threshold, report["scenarios"])
        with ExitStack() as observers:
            check_long_request(
                cfg, threshold, args.long_extra_seconds, args.timeout_seconds,
                report["scenarios"], observers, resolve_token(env, actor_id=actor + "-other"),
            )
        report["status"] = "pass"
        return 0
    except Exception as error:
        report["status"] = "fail"
        report["failure_type"] = type(error).__name__
        if isinstance(error, AssertionError):
            print(str(error), file=sys.stderr)
        print(f"FAIL Goose auto-mode check: {type(error).__name__}", file=sys.stderr)
        return 1
    finally:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report["finished_utc"] = datetime.now(timezone.utc).isoformat()
        report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"Report: {report_path}")


if __name__ == "__main__":
    raise SystemExit(main())
