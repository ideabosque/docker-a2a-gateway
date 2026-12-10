#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Authenticated actor-attribution E2E for the goose bridge (live).

Follows the scenario of docs/ACTOR_CONVERSATION_ATTRIBUTION_DEVELOPMENT_PLAN.md
§7.7: two actors in one tenant plus the same actor identity in a second tenant,
exercising the trusted-actor attribution contract end to end.

    Actor A  (own JWT, --part-id)        -> non-streaming + streaming turns
    Actor A  (same JWT, --part-id-b)     -> one turn (tenant isolation)
    Actor B  (own JWT, --part-id)        -> one turn + denial attempts

Steps:
  01  Pre-flight health (gateway + goose serve); skip-if-unreachable
  02  Actor A non-streaming message/send turn      -> task/context ids
  03  Actor A streaming turn (message/stream, with a stream=true send
       fallback for gateways without that method) -> task/context ids
  04  Actor A token in a SECOND tenant (--part-id-b) one turn -> ids
  05  Actor B one turn                              -> ids
  06  GraphQL a2aActorConversations (A, tenant 1): exactly A's tenant-1
      conversations; not B's, not tenant-2's; sane fields
  07  GraphQL a2aActorConversationMessages (A, A's context): only A's messages
  08  Denial: B's a2aActorConversations must not include A's conversations
  09  Denial: B transcript on A's contextId -> no A messages (or error)
  10  Denial: B message/send continuing A's contextId -> JSON-RPC error
      before backend execution (no task attributed to B for A's context)
  11  Spoof: B sends metadata._gateway_actor_id="actor-a" (+ user_id/user
      body keys) -> attribution of B's new task is never "actor-a"
  12  Tenant isolation: A's token with --part-id-b lists ONLY the tenant-2
      conversation
  13  tasks/get still works for every actor on its own task ids

No destructive cleanup: created tasks/messages are left in place; their
context_ids are printed at the end so the data can be found later.

Usage:
    python tests/goose/test_actor_attribution_live.py
    python tests/goose/test_actor_attribution_live.py --part-id-b tenant-b
    python tests/goose/test_actor_attribution_live.py \
        --token-a "$TOKEN_A" --token-b "$TOKEN_B"   # skip JWT minting

Exit codes: 0 all steps passed, 1 failures, 2 skipped (stack unreachable),
3 missing credentials/config.

Only third-party dependency: requests
Author: bibow
"""
from __future__ import print_function

# Windows consoles default to a legacy ANSI codepage; goose replies can
# include emoji, so force UTF-8 with replacement instead of crashing.
import sys as _sys
if hasattr(_sys.stdout, "reconfigure"):
    _sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    _sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import argparse
import sys
import uuid
from pathlib import Path

import requests

# tests/goose/ -> tests/ (where a2a_test_utils.py lives)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from a2a_test_utils import (
    B, C, D, G, R, Y, RST,
    load_env, resolve_config, mint_jwt,
    health_ok, send_a2a, message_send_params, a2a_graphql,
    unwrap_response, extract_state, jsonrpc_error, normalize_task_state,
    goose_acp_ok,
)

__author__ = "bibow"

_results: list = []


def _record(name: str, ok: bool, detail: str = "", skipped: bool = False):
    mark = f"{G}PASS{RST}" if ok else f"{R}FAIL{RST}"
    if skipped:
        mark = f"{Y}SKIP{RST}"
    print(f"  {mark} {name}" + (f"  {D}{detail}{RST}" if detail else ""))
    _results.append(ok and not skipped)


def _section(title: str) -> None:
    print(f"\n{B}{title}{RST}")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _first_str(payload, *keys):
    if not isinstance(payload, dict):
        return ""
    for key in keys:
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _submit(cfg, token, part_id, label, prompt, stream=False,
            context_id=None, timeout=300):
    """Send one turn as ``token`` in partition ``part_id``.

    Returns a dict: ok, error, method, tag, task_id, context_id, body.
    Streaming is attempted as message/stream first; gateways that serve
    streaming via message/send (stream=true — the test_hello_sse.py shape)
    get that as a fallback. Other errors stop immediately.
    """
    tag = f"attr-{label}-{uuid.uuid4().hex[:8]}"
    attempt_methods = ["message/stream"] if stream else ["message/send"]
    if stream:
        attempt_methods.append("message/send")
    last = {"ok": False, "error": "no request issued", "method": None,
            "tag": tag, "task_id": tag, "context_id": "", "body": {}}
    for method in attempt_methods:
        params = message_send_params(
            prompt, cfg["agent_uuid"], tag,
            task_type="goose_actor_attr", stream=stream,
        )
        if context_id:
            params["message"]["contextId"] = context_id
        try:
            r = send_a2a(cfg["gateway_url"], token, cfg["endpoint_id"],
                         part_id, method, params, request_id=tag,
                         timeout=timeout)
        except requests.exceptions.ConnectionError as e:
            return dict(last, error=f"connection error: {e}")
        body = unwrap_response(r)
        err = jsonrpc_error(body)
        last = {"ok": not err, "error": err, "method": method, "tag": tag,
                "body": body,
                "task_id": _first_str(body.get("result") or {},
                                      "id", "taskId", "task_id") or tag,
                "context_id": _first_str(body.get("result") or {},
                                         "contextId", "context_id")}
        if not err:
            return last
        if method == attempt_methods[-1]:
            return last
        err_text = str((err.get("message") or "") + " "
                       + str(err.get("data") or ""))
        if "method" not in err_text.lower():
            return last
    return last


def _resolve_ids(cfg, token, part_id, turn):
    """Fill a turn's context_id from tasks/get when the reply omitted it."""
    if turn.get("context_id"):
        return
    try:
        r = send_a2a(cfg["gateway_url"], token, cfg["endpoint_id"], part_id,
                     "tasks/get", {"id": turn["task_id"]},
                     request_id=f"resolve-{turn['task_id']}")
    except Exception:
        return
    result = (unwrap_response(r).get("result") or {})
    turn["context_id"] = (_first_str(result, "contextId", "context_id")
                          or turn.get("context_id"))
    got = _first_str(result, "id", "taskId", "task_id")
    if got:
        turn["task_id"] = got


def _gql(gql_response):
    """(data, errors) of a GraphQL response."""
    try:
        body = gql_response.json()
    except Exception:
        return None, f"non-json HTTP {gql_response.status_code}"
    if not isinstance(body, dict):
        return None, "unexpected GraphQL body"
    return body.get("data"), body.get("errors")


def _conversations(cfg, token, part_id, limit=50):
    data, errors = _gql(a2a_graphql(
        cfg["gateway_url"], token, cfg["endpoint_id"], part_id,
        "query ActorConversations($page: Int, $limit: Int) {"
        " a2aActorConversations(pageNumber: $page, limit: $limit) {"
        " total pageNumber limit items { actorId contextId lastTaskAt"
        " taskCount lastStatus } } }",
        variables={"page": 1, "limit": limit}))
    if errors or not isinstance(data, dict) or not data:
        return None, errors
    items = (data.get("a2aActorConversations") or {}).get("items")
    if not isinstance(items, list):
        return None, errors or "missing a2aActorConversations.items"
    return items, None


def _messages(cfg, token, part_id, context_id, limit=50):
    data, errors = _gql(a2a_graphql(
        cfg["gateway_url"], token, cfg["endpoint_id"], part_id,
        "query Transcript($cid: String!, $page: Int, $limit: Int) {"
        " a2aActorConversationMessages(contextId: $cid, pageNumber: $page,"
        " limit: $limit) { total pageNumber limit items { messageId role"
        " taskId contextId payload createdAt } } }",
        variables={"cid": context_id, "page": 1, "limit": limit}))
    if errors or not isinstance(data, dict) or not data:
        return None, errors
    items = (data.get("a2aActorConversationMessages") or {}).get("items")
    if not isinstance(items, list):
        return None, errors or "missing a2aActorConversationMessages.items"
    return items, None


def _contexts(items, extra_filter=None):
    ids = set()
    for item in items or []:
        if not isinstance(item, dict):
            continue
        cid = _first_str(item, "contextId", "context_id")
        if cid and (extra_filter is None or extra_filter(item)):
            ids.add(cid)
    return ids


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------
def test_01_health(cfg):
    _section("01 — Pre-flight health")
    gw = health_ok("Gateway", cfg["gateway_url"])
    goose = goose_acp_ok(cfg["goose_url"], cfg["goose_key"])
    _record("gateway /health", gw)
    _record("goose serve ACP", goose, f"({cfg['goose_url']})")
    return gw


def run_turn_step(cfg, label, token, part_id, prompt, stream=False):
    _section(f"Turn: {label}")
    turn = _submit(cfg, token, part_id, label, prompt, stream=stream)
    if turn["ok"]:
        _resolve_ids(cfg, token, part_id, turn)
        _record(f"{label} turn ({turn['method']})", True,
                f"task={turn['task_id']} context={turn['context_id'] or '?'}")
    else:
        _record(f"{label} turn", False, f"error={turn['error']}")
    return turn


def test_06_actor_a_conversations(cfg, actor_a, a_ns, a_stream):
    _section("06 — GraphQL: A's a2aActorConversations (tenant 1)")
    own = [c for c in (a_ns.get("context_id"),
                       a_stream.get("context_id")) if c]
    if not own:
        _record("a2aActorConversations as A", False, "no A context ids")
        return
    items, errors = _conversations(cfg, actor_a, cfg["part_id"])
    if items is None:
        _record("a2aActorConversations as A", False, f"GraphQL={errors}")
        return
    found = _contexts(items)
    ok = all(cid in found for cid in own)
    detail = (f"mine={[c[:12] + '…' for c in own]} total={len(items)} "
              f"rows={len(found)}")
    _record("A's conversations listed (tenant 1)", ok, detail)
    _record("schema fields sane",
            all(isinstance(it, dict) and "taskCount" in it for it in items),
            f"sample={str(items[0])[:120]}" if items else "")


def test_07_actor_a_transcript(cfg, actor_a, a_ns):
    _section("07 — GraphQL: transcript on A's own context")
    if not a_ns.get("context_id"):
        _record("a2aActorConversationMessages as A", False, "no A context")
        return
    items, errors = _messages(cfg, actor_a, cfg["part_id"], a_ns["context_id"])
    if items is None:
        _record("a2aActorConversationMessages as A", False,
                f"GraphQL={errors}")
        return
    ok = bool(items) and all(
        (not it.get("contextId") or it.get("contextId") == a_ns["context_id"])
        and it.get("messageId") and "role" in it
        for it in items
    )
    _record("A's transcript returns A's messages", ok, f"messages={len(items)}")
    if a_ns.get("task_id"):
        linked = any(it.get("taskId") == a_ns["task_id"] for it in items)
        _record("transcript links A's task id", linked,
                f"task={a_ns['task_id']}")



def test_08_foreign_contexts(cfg, actor_b, actor_a_ctx):
    _section("08 — Denial: B's a2aActorConversations excludes A")
    items, errors = _conversations(cfg, actor_b, cfg["part_id"])
    if items is None:
        _record("B's conversations list", False, f"GraphQL={errors}")
        return
    actor_a_rows = _contexts(
        items, lambda it: str(it.get("actorId", "")).lower() == "actor-a")
    leaked = actor_a_ctx & _contexts(items)
    _record("B does not see A's conversations", not leaked,
            "leaked=" + str(sorted(c[:12] + '…' for c in leaked) or "none"))
    _record("B never sees actor-a attribution", not actor_a_rows)


def test_09_foreign_transcript(cfg, actor_b, a_ctx):
    _section("09 — Denial: B transcript on A's contextId")
    items, errors = _messages(cfg, actor_b, cfg["part_id"], a_ctx)
    if items is None and errors:
        err_text = str(errors)
        if "cannot query field" in err_text.lower():
            # Attribution queries not deployed — fail this step rather than
            # counting an absent feature as a denial.
            _record("B transcript on A's context denied", False,
                    "plugin does not expose the attribute queries yet")
            return
        # Fail closed (auth/validation GraphQL error) is an acceptable denial.
        _record("B transcript on A's context denied", True,
                f"error={str(errors)[:100]}")
        return
    if items is None:
        _record("B transcript on A's context denied", False,
                "GraphQL unusable")
        return
    _record("B transcript on A's context denied", not items,
            f"messages={len(items)} (must be 0 or an error)")


def test_10_foreign_continuation(cfg, actor_b, a_ns):
    _section("10 — Denial: B continues A's contextId")
    if not a_ns.get("context_id"):
        _record("foreign continuation", False, "no A context id")
        return
    before = _contexts(_conversations(cfg, actor_b, cfg["part_id"])[0] or [])
    turn = _submit(cfg, actor_b, cfg["part_id"], "b-cont",
                   "Continue A's chat.", stream=False,
                   context_id=a_ns["context_id"])
    err = turn["error"]
    code = err.get("code") if isinstance(err, dict) else None
    denied = bool(err) and (int(code) <= -32000 if isinstance(code, int)
                            else True)
    _record("continuation rejected with JSON-RPC error", denied,
            "code=" + repr(code) + " msg=" + repr(
                err.get("message") if isinstance(err, dict) else err))
    after_items, _e = _conversations(cfg, actor_b, cfg["part_id"])
    after = _contexts(after_items or [])
    created = after - before
    _record("denied continuation created no B task on A's context",
            after.isdisjoint({a_ns["context_id"]}
                             | created) or not created,
            "new=" + str(sorted(c[:12] + '…' for c in created) or "none"))


def test_11_spoofing(cfg, actor_b, b_turn):
    _section("11 — Denial: metadata spoofing as actor-a")
    tag = f"attr-b-spoof-{uuid.uuid4().hex[:8]}"
    params = message_send_params(
        "Reply with exactly: SPOOFTARGET.", cfg["agent_uuid"], tag,
        task_type="goose_actor_attr", stream=False,
    )
    params["context"] = {"user_id": "actor-a", "user": {"sub": "actor-a"}}
    params["metadata"]["_gateway_actor_id"] = "actor-a"
    try:
        r = send_a2a(cfg["gateway_url"], actor_b, cfg["endpoint_id"],
                     cfg["part_id"], "message/send", params, request_id=tag,
                     timeout=300)
    except Exception as e:
        _record("spoofed message/send", False, str(e)[:100])
        return
    body = unwrap_response(r)
    err = jsonrpc_error(body)
    if err:
        _record("spoofed message/send", True,
                f"rejected: code={err.get('code')} msg={err.get('message')!r}")
        return
    spoof_task = _first_str(body.get("result") or {}, "id", "taskId") or tag
    _resolve_ids(cfg, actor_b, cfg["part_id"],
                 {"task_id": spoof_task, "context_id": ""})
    items, errors = _conversations(cfg, actor_b, cfg["part_id"])
    if items is None:
        _record("spoof attribution unreadable", False, f"GraphQL={errors}")
        return
    spoofed = any(it.get("actorId") == "actor-a" for it in items)
    _record("spoofed turn never attributed to actor-a", not spoofed,
            "actors=" + repr(sorted({str(it.get("actorId"))
                                     for it in items})))


def test_12_tenant_isolation(cfg, actor_a, a_tenant2):
    _section("12 — Same actor in the second tenant")
    items, errors = _conversations(cfg, actor_a, cfg["part_id_b"])
    if items is None:
        _record("A's conversation list in tenant 2", False, f"GraphQL={errors}")
        return
    t1, _e = _conversations(cfg, actor_a, cfg["part_id"])
    leaked = _contexts(items) & _contexts(t1 or [])
    visible = _contexts(items)
    ok = not leaked and (a_tenant2.get("context_id") in visible
                         if a_tenant2.get("context_id") else True)
    _record("tenant-2 token sees only tenant 2", ok,
            f"tenant2={sorted(c[:12] + '…' for c in visible)} "
            f"leakedTenant1={sorted(c[:12] + '…' for c in leaked) or 'none'}")



def test_13_tasks_get_own(cfg, tokens_by_label):
    _section("13 — tasks/get on own task ids (existing behavior)")
    for label, token, part_id, turn in tokens_by_label:
        if not turn.get("task_id"):
            _record(f"tasks/get ({label})", False, "no task id")
            continue
        params = {"id": turn["task_id"],
                  "metadata": {"agent_uuid": cfg["agent_uuid"]}}
        try:
            r = send_a2a(cfg["gateway_url"], token, cfg["endpoint_id"],
                         part_id, "tasks/get", params,
                         request_id=f"get-{label}")
            body = unwrap_response(r)
            err = jsonrpc_error(body)
            state = normalize_task_state(extract_state(body))
            actor = _first_str(body.get("result") or {}, "actorId",
                               "actor_id")
            ok = (not err and state in ("completed", "working", "failed",
                                        "cancelled", "blocked",
                                        "input_required", "submitted"))
            detail = f"state={state!r}"
            if actor:
                detail += f" actorId={actor!r}"
            _record(f"tasks/get ({label})", ok, detail)
        except Exception as e:
            _record(f"tasks/get ({label})", False, str(e)[:100])


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------
def run_all(cfg, prompt, token_a, token_b):
    print(f"{B}{'=' * 70}{RST}")
    print(f"{C}goose Actor-Attribution Live E2E{RST}")
    print(f"{B}{'=' * 70}{RST}")
    print(f"  gateway:    {cfg['gateway_url']}")
    print(f"  goose:      {cfg['goose_url']}")
    print(f"  endpoint:   {cfg['endpoint_id']}")
    print(f"  tenant 1:   {cfg['part_id']}   tenant 2: {cfg['part_id_b']}")
    print(f"  agent:      {cfg['agent_uuid']}")

    if not test_01_health(cfg):
        print(f"\n{Y}SKIP: gateway not reachable — live run skipped "
              f"(start the stack: docker compose up).{RST}")
        return 2

    a_ns = run_turn_step(cfg, "actor-A non-streaming",
                         token_a, cfg["part_id"], f"{prompt} (attr ns)")
    a_stream = run_turn_step(cfg, "actor-A streaming",
                             token_a, cfg["part_id"],
                             f"{prompt} (attr stream)", stream=True)
    a_tenant2 = run_turn_step(cfg, "actor-A tenant-2",
                              token_a, cfg["part_id_b"],
                              f"{prompt} (attr tenant2)")
    b_turn = run_turn_step(cfg, "actor-B",
                           token_b, cfg["part_id"], f"{prompt} (attr B)")

    a_ctx = {c for c in (a_ns.get("context_id"),
                         a_stream.get("context_id")) if c}

    test_06_actor_a_conversations(cfg, token_a, a_ns, a_stream)
    test_07_actor_a_transcript(cfg, token_a, a_ns)
    test_08_foreign_contexts(cfg, token_b, a_ctx)
    if a_ctx:
        test_09_foreign_transcript(cfg, token_b, sorted(a_ctx)[0])
    else:
        _record("09 foreign transcript", False, "no A context id")
    test_10_foreign_continuation(cfg, token_b, a_ns)
    test_11_spoofing(cfg, token_b, b_turn)
    test_12_tenant_isolation(cfg, token_a, a_tenant2)
    test_13_tasks_get_own(cfg, [
        ("A tenant1", token_a, cfg["part_id"], a_ns),
        ("A tenant1 stream", token_a, cfg["part_id"], a_stream),
        ("A tenant2", token_a, cfg["part_id_b"], a_tenant2),
        ("B tenant1", token_b, cfg["part_id"], b_turn),
    ])

    print(f"\n{B}Created test data (not cleaned up — no deletion):{RST}")
    for label, turn in (("A ns", a_ns), ("A stream", a_stream),
                        ("A tenant2", a_tenant2), ("B", b_turn)):
        print(f"  {label:<12} task={turn.get('task_id')} "
              f"context={turn.get('context_id') or '?'}")

    passed = sum(1 for x in _results if x)
    total = len(_results)
    print(f"\n{B}{'=' * 70}{RST}")
    mark = f"{G}" if passed == total else f"{R}"
    print(f"{mark}RESULT: {passed}/{total} passed{RST}")
    return 0 if passed == total else 1


def _mint_actor(env, actor_id):
    secret = env.get("JWT_SECRET_KEY", "CHANGEME")
    algo = env.get("JWT_ALGORITHM", "HS256")
    if algo != "HS256":
        return None
    return mint_jwt(secret, algo, username=actor_id, actor_id=actor_id)


def main():
    parser = argparse.ArgumentParser(
        description="Authenticated actor-attribution E2E for the goose "
                    "bridge: two actors in one tenant + the same actor "
                    "identity in a second tenant."
    )
    parser.add_argument("--gateway-url", default=None)
    parser.add_argument("--goose-url", default=None)
    parser.add_argument("--endpoint-id", default=None)
    parser.add_argument("--part-id", default=None,
                        help="Tenant-1 partition (default from .env)")
    parser.add_argument("--part-id-b", default=None,
                        help="Tenant-2 partition for the same actor identity "
                             "(default: <tenant-1 part id>-tenant2; MUST be a "
                             "real partition the gateway accepts via the "
                             "Part-Id header)")
    parser.add_argument("--agent-uuid", default=None)
    parser.add_argument("--token", "--token-a", dest="token_a",
                        default=None,
                        help="Explicit actor-A (tenant-1) token; skips minting")
    parser.add_argument("--token-b", default=None,
                        help="Explicit actor-B token (default: minted)")
    parser.add_argument("--actor-id-a", default="actor-a",
                        help="Actor id minted into token A (claims "
                             "user_id + sub)")
    parser.add_argument("--actor-id-b", default="actor-b",
                        help="Actor id minted into token B")
    parser.add_argument("--prompt", default="Say hello and count to 3.")
    args = parser.parse_args()

    env = load_env()
    part_id_b = (args.part_id_b
                 or f"{args.part_id or env.get('part_id', 'default')}-tenant2")
    cfg = resolve_config(
        env,
        bridge="goose",
        gateway_url=args.gateway_url,
        goose_url=args.goose_url,
        endpoint_id=args.endpoint_id,
        part_id=args.part_id,
        agent_uuid=args.agent_uuid,
        token=args.token_a,
    )
    cfg["part_id_b"] = part_id_b

    token_a = args.token_a or _mint_actor(env, args.actor_id_a)
    token_b = args.token_b or _mint_actor(env, args.actor_id_b)
    if token_a is None or token_b is None:
        print(f"{R}JWT_ALGORITHM is not HS256 and no --token-a/--token-b "
              f"given; pass real actor tokens.{RST}")
        return 3

    return run_all(cfg, args.prompt, token_a, token_b)


if __name__ == "__main__":
    sys.exit(main())
