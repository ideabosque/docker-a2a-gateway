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

Both sidecars can share `BEDROCK_KEY_FILE` and `BEDROCK_REGION`. If the shared
file is empty, Claude Code falls back to `CLAUDE_CODE_BEDROCK_KEY_FILE` and then
the SDK's `AWS_BEARER_TOKEN_BEDROCK` environment variable. The shared region
takes precedence over `CLAUDE_CODE_AWS_REGION`.

Run `docker compose --profile claude-code up -d --build` with the PostgreSQL
profile or an independently configured PostgreSQL database. Use the matching
plugin revision in the gateway image or source mount. Run
`python tests/claude_code/test_gateway_live.py` against the authenticated
gateway for inference, resume, SSE and async persistence. Pass `--help` for
connection options. These tests incur provider charges.
