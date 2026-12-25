"""Opt-in live Codex tests through the authenticated A2A gateway."""
from __future__ import annotations

import argparse
import sys
import threading
import uuid
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from a2a_test_utils import (  # noqa: E402
    extract_task_output, iter_sse_events, load_env, message_send_params,
    parse_task_envelope, poll_task, resolve_config, send_a2a, unwrap_response,
)


def identifier() -> str:
    return str(uuid.uuid4())


def submit(cfg, prompt, context_id, *, immediate=False, message_id=None, streaming=True):
    message_id = message_id or identifier()
    params = message_send_params(
        prompt, cfg["agent_uuid"], "agent-" + message_id, stream=streaming,
        return_mode="immediate" if immediate else "blocking",
    )
    params["message"]["messageId"] = message_id
    params["message"]["contextId"] = context_id
    response = send_a2a(
        cfg["gateway_url"], cfg["token"], cfg["endpoint_id"], cfg["part_id"],
        "message/send", params, timeout=300,
    )
    response.raise_for_status()
    envelope = parse_task_envelope(unwrap_response(response), require_task_id=immediate)
    return envelope


class TaskStream:
    def __init__(self, cfg, message_id):
        self.cfg = cfg
        self.message_id = message_id
        self.ready = threading.Event()
        self.finished = threading.Event()
        self.error = None
        self.events = []
        self.response = None

    def start(self):
        def listen():
            cfg = self.cfg
            try:
                with requests.get(
                    f"{cfg['gateway_url']}/{cfg['endpoint_id']}/a2a_sse",
                    params={"message_id": self.message_id, "agent_id": cfg["agent_uuid"]},
                    headers={"Authorization": f"Bearer {cfg['token']}", "Part-Id": cfg["part_id"],
                             "Accept": "text/event-stream"},
                    stream=True, timeout=(15, 320),
                ) as response:
                    self.response = response
                    response.raise_for_status()
                    self.ready.set()
                    for event in iter_sse_events(response.iter_content(chunk_size=1)):
                        payload = event.payload()
                        self.events.append(payload)
                        if payload.get("type") == "stream_gap":
                            raise RuntimeError("Task stream gap")
                        if payload.get("type") == "task_status" and payload.get("state") in (
                            "completed", "failed", "canceled", "cancelled"
                        ):
                            break
            except Exception as exc:
                self.error = type(exc).__name__
            finally:
                self.ready.set()
                self.finished.set()

        threading.Thread(target=listen, daemon=True).start()
        if not self.ready.wait(20) or self.error:
            raise RuntimeError("Cannot open owner-scoped task stream")

    def answer(self):
        if not self.finished.wait(310) or self.error:
            raise RuntimeError("Task stream failed or timed out")
        return "".join(
            event.get("artifact", {}).get("text", "")
            for event in self.events if event.get("type") == "task_artifact"
        )

    def close(self):
        if self.response is not None and not self.finished.is_set():
            self.response.close()


def run_turn(cfg, prompt, context_id, streaming):
    message_id = identifier()
    listener = TaskStream(cfg, message_id) if streaming else None
    try:
        if listener:
            listener.start()
        result = submit(cfg, prompt, context_id, message_id=message_id, streaming=streaming)
        if not result.text:
            raise RuntimeError("Empty or failed Codex response")
        if result.context_id != context_id:
            raise RuntimeError("Conversation ID mismatch")
        if listener and listener.answer() != result.text:
            raise RuntimeError("Stream and response differ")
        return result.text
    finally:
        if listener:
            listener.close()


def main(mode, bridge="codex"):
    parser = argparse.ArgumentParser(description=f"{bridge} gateway {mode} test")
    parser.add_argument("--gateway-url")
    parser.add_argument("--endpoint-id")
    parser.add_argument("--part-id")
    parser.add_argument("--agent-uuid")
    parser.add_argument("--token")
    parser.add_argument("--prompt", default="Say hello in one short sentence.")
    args = parser.parse_args()
    try:
        cfg = resolve_config(load_env(), bridge=bridge, gateway_url=args.gateway_url,
                             endpoint_id=args.endpoint_id, part_id=args.part_id,
                             agent_uuid=args.agent_uuid, token=args.token)
        response = requests.get(f"{cfg['gateway_url']}/health", timeout=15)
        response.raise_for_status()
        context_id = identifier()
        if mode == "chatbot":
            while True:
                prompt = input("You> ").strip()
                if prompt in ("/exit", "/quit"):
                    break
                if prompt:
                    print("Codex>", run_turn(cfg, prompt, context_id, True))
        elif mode == "gateway":
            marker = "codex-" + identifier()
            run_turn(cfg, f"Remember this marker for the next turn: {marker}. Reply OK.",
                     context_id, False)
            reply = run_turn(cfg, "What marker did I ask you to remember?", context_id, True)
            if marker not in reply:
                raise RuntimeError("Conversation resume failed")
            result = submit(cfg, args.prompt, identifier(), immediate=True)
            task = poll_task(cfg["gateway_url"], cfg["token"], cfg["endpoint_id"],
                             cfg["part_id"], result.task_id, timeout=300,
                             agent_uuid=cfg["agent_uuid"])
            if not task.ok or task.state != "completed" or not task.output:
                raise RuntimeError("Async task did not complete successfully")
        else:
            print(run_turn(cfg, args.prompt, context_id, mode == "stream"))
        print("PASS:", mode)
        return 0
    except (Exception, KeyboardInterrupt) as exc:
        print(f"FAIL: {mode} ({type(exc).__name__})", file=sys.stderr)
        return 1
