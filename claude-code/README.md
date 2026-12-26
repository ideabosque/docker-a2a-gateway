# Claude Code sidecar

The optional `claude-code` profile runs the pinned Claude Agent SDK in a
non-root container. The first milestone accepts text only; tools, external MCP
servers and plugins are disabled. The sidecar stores private session data in
`claude-code-data`. It does not expose a host port.

Set these variables in the gateway's local `.env`:

```dotenv
A2A_CLAUDE_CODE_ENABLED=true
CLAUDE_CODE_API_URL=http://claude-code:3320
CLAUDE_CODE_SECRET_KEY=<random-bridge-secret>
CLAUDE_CODE_MODEL=us.anthropic.claude-sonnet-5-5
BEDROCK_REGION=us-east-1
BEDROCK_KEY_FILE=<absolute-path-to-bearer-token-file>
```

The secret file must contain only the Bedrock bearer token, not a CSV header.
Keep it outside the repository. The token needs access to the selected Claude
model or inference profile. The default US profile can route across US regions;
select an approved profile if residency requirements differ. The gateway does
not receive the provider token.

The bundled Codex and Claude Code services share `BEDROCK_KEY_FILE` and
`BEDROCK_REGION` but require different bridge secrets. The base Compose file
mounts the token at `/run/secrets/bedrock_key` in each enabled sidecar.
Use a fresh state volume when changing the Claude Code model or region.

Run `docker compose --profile postgres --profile claude-code up -d --build`
or omit `--profile postgres` for an external database. Use the matching
plugin revision in the gateway image or source mount. Send a first request
with `python tests/claude_code/test_hello.py --token "$TOKEN"`. For resume,
SSE and async persistence, [enable async execution for the test agent](../README.md#test-private-agents)
and run `python tests/claude_code/test_gateway_live.py --token "$TOKEN"`.
Pass `--help` for connection options. These tests incur provider charges.
