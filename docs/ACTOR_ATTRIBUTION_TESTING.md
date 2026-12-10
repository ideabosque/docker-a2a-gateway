# Actor-attribution live test (goose bridge)

Owner: repository maintainer. Environment: local Docker development stack
(gateway + goose sibling up). Companion to
`tests/goose/test_actor_attribution_live.py`, exercising the A2A plugin's
actor-conversation-attribution contract (see
`silvaengine/a2a_protocol_plugin/docs/ACTOR_CONVERSATION_ATTRIBUTION_DEVELOPMENT_PLAN.md`
§7.7).

## Purpose and scope

Prove, end to end through the gateway routes, that:

- Task/message attribution comes from the gateway's trusted context (JWT
  `user_id` claim, falling back to `user.sub`), never from client metadata.
- Each actor discovers and reads only its own attributed conversations and
  transcripts within its partition (tenant).
- The same actor identity sees a different, isolated conversation set in a
  second tenant.
- An actor cannot continue another actor's private context: the gateway
  rejects it with a JSON-RPC `-32xxx` error before backend execution.
- Existing behavior (`tasks/get`, non-streaming and streaming turns) is
  unchanged for all actors.

## Required identities

| Identity | How it is produced | Used for |
| --- | --- | --- |
| Actor A JWT (tenant 1) | Minted by the script (`--actor-id-a`, default `actor-a`); claims `user_id` + `sub` = actor id, `username`, `role: admin` | A's turns, own discovery, transcript |
| Actor B JWT (tenant 1) | Minted by the script (`--actor-id-b`, default `actor-b`) | B's turns and denial attempts |
| Tenant-1 Part-Id | `--part-id` or `.env part_id` (default `default`) | A and B turns |
| Tenant-2 Part-Id | `--part-id-b` (default `<tenant-1>-tenant2`) — must be a partition the gateway accepts via the `Part-Id` header | Same actor A, second tenant |

Existing scripts keep the legacy anonymous JWT shape (no `user_id`/`sub`);
the new claims are an additive, opt-in extension of `mint_jwt(...)` in
`tests/a2a_test_utils.py`. Override minting with `--token-a` / `--token-b`
if your setup uses non-HS256 tokens or real identities.

## Prerequisites

- `docker compose up` with the goose profile (`make goose-up`) and healthy
  `/health` endpoints for the gateway and goose serve.
- The deployed A2A plugin must carry the attribution feature
  (`a2aActorConversations`, `a2aActorConversationMessages`, nullable
  `actorId`/`actor_id` on tasks and messages, continuation denial). Queries
  go through `POST /{endpoint_id}/a2a_core_graphql` — that route serves
  `dispatch_a2a_graphql`.
- Python + `requests` only.

## Run

```bash
make goose-actor-test
# or, with flags:
python tests/goose/test_actor_attribution_live.py \
    --part-id default --part-id-b default-tenant2 \
    --prompt "Say hello and count to 3."
```

The script exits `0` when all steps pass, `1` on failure, `2` when the stack
is not reachable (skipped), `3` when credentials cannot be produced.

## Expected results (step order)

1. Health: gateway `/health` and goose ACP initialize.
2. Actor A non-streaming turn — task + context ids recorded.
3. Actor A streaming turn (`message/stream`; falls back to `message/send`
   with `stream=true`) — ids recorded.
4. Actor A turn in tenant 2 — ids recorded.
5. Actor B turn — ids recorded.
6. A's `a2aActorConversations` lists A's tenant-1 conversations with sane
   `taskCount`/`lastStatus`, never B's or tenant-2's rows.
7. A's transcript on its own context returns only A's messages (message ids,
   roles, task linkage intact).
8. B's conversation list contains none of A's contexts and no `actor-a`
   attribution.
9. B's transcript query on A's context returns zero A messages or a GraphQL
   error (fail closed).
10. B's `message/send` reusing A's contextId is rejected with a JSON-RPC
    error (any `-32xxx` permission code) and creates no task.
11. B sending `metadata._gateway_actor_id = "actor-a"` (plus `user_id`/`user`
    body keys) is either rejected or attributed to B — never to `actor-a`.
12. A's token under tenant 2 lists only the tenant-2 conversation.
13. `tasks/get` works for every actor on its own task ids.

## Cleanup

No destructive cleanup — the script does not delete tasks. It prints the
created `task_id` / `context_id` pairs at the end so the test data can be
inspected (e.g. through `a2aTaskList` / `a2aMessageList`) or archived with the
stack. Test data lives in the local development database only.

## Notes

- Steps 6-12 depend on the attribution plugin; until it is deployed they
  FAIL with a GraphQL "unknown field"-shape error even though the transport
  steps (1-5, 13) pass. That split is the expected signal the plugin is
  missing, not a script bug.
- Live turns invoke the configured model provider and count against its
  usage, as with the other goose live suites.
