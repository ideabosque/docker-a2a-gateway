# Codex provider configuration

The private sidecar selects the provider at startup. A2A requests cannot override
it. Set `A2A_CODEX_ENABLED=true`, configure `CODEX_SECRET_KEY`, and enable the
Compose `codex` profile. Set `CODEX_SIDE_MODEL` to a model available to the account.

The [bundled Compose setup](../README.md#quick-setup-for-claude-code-and-codex)
defaults to `bedrock` (Mantle). The other modes below describe **sidecar**
settings. Add a Compose override to pass their environment variables and
mount the required credentials, or use an external sidecar. Adding variables
to the gateway `.env` alone does not forward them to the Codex container.

## OpenAI

Set `CODEX_SIDE_PROVIDER=openai`. Mount a private OpenAI key file from outside
the repository into the Codex container only. Set `CODEX_SIDE_API_KEY_FILE`
to the path **inside the container**. API billing is separate from ChatGPT subscriptions.

## Amazon Bedrock

Set `CODEX_SIDE_PROVIDER=amazon-bedrock`, `CODEX_SIDE_AWS_REGION` and a
Bedrock model ID in `CODEX_SIDE_MODEL`. The native Codex provider uses AWS
authentication. Prefer an AWS workload role with permission to invoke the
selected model. The deployment must make the role's credential endpoint or
web identity token available inside the sidecar. Configure the corresponding
environment and mounts in a deployment-specific override. `BEDROCK_REGION`
takes precedence over `CODEX_SIDE_AWS_REGION`. Do not commit credentials.

## Custom Responses endpoint

Set `CODEX_SIDE_PROVIDER=custom`, `CODEX_SIDE_BASE_URL` to an HTTPS base URL
such as `https://example.org/v1`, `CODEX_SIDE_API_KEY_FILE` to a private bearer
token file, and `CODEX_SIDE_MODEL` to the provider's model ID. The endpoint
must support streaming Responses and Codex tool-call semantics; Chat Completions
alone is not sufficient. Azure deployments require separate compatibility testing.
For Bedrock's OpenAI-compatible endpoint, custom mode can use the regional
`https://bedrock-mantle.<region>.api.aws/openai/v1` URL and a Bedrock bearer token.
Native Bedrock mode is preferred for AWS credential-chain authentication.

For GPT-6.3 Astra in `us-east-1`, use the Mantle endpoint with a Bedrock API key:

```dotenv
BEDROCK_REGION=us-east-1
BEDROCK_KEY_FILE=<absolute-path-to-private-key-file>
CODEX_SIDE_PROVIDER=bedrock
CODEX_SIDE_MODEL=openai.gpt-6.3-astra
```

The `bedrock` alias uses the regional Mantle Responses endpoint, not the native
`amazon-bedrock` credential-chain provider. Leave `CODEX_SIDE_BASE_URL` empty.
The shared key file is mounted as a Docker secret; the legacy
`CODEX_SIDE_API_KEY_FILE` remains a fallback for `bedrock`.

Keep the key outside the repository. The isolated Linux sidecar probe verified
streaming inference and thread resume with this configuration. Codex 0.178.0
warns that it uses fallback model metadata for this model; validate context
limits and compaction before long-running use. The image requires system CA
certificates for Codex HTTPS connections.

Provider, model, region, profile and URL are bound to the state volume. Use a
new dedicated volume when changing these settings; never reuse another
tenant's state. Token rotation does not change the binding. Live model access,
streaming and resume must be verified for each provider before rollout.

Run offline sidecar tests with `node --test codex/*.test.ts` from
the gateway repository root using Node 24.

## Gateway tests

After enabling Codex, seeding the agent, and starting the gateway with a test
partition and trusted actor identity, run from the gateway root:

```powershell
python tests/codex/test_hello.py
python tests/codex/test_hello_sse.py
python tests/codex/test_gateway_live.py
python tests/codex/test_chatbot.py
```

The gateway suite checks conversation continuation, owner-scoped streaming and
async task completion. Async requires `A2A_ASYNC_TASKS_ENABLED=true` and the
Codex agent ID in `A2A_ASYNC_AGENT_ALLOWLIST`. The chatbot accepts `/exit`.
Pass `--token` for an actor JWT if the test environment does not provide a
dedicated test JWT secret. Live tests incur provider usage. The sidecar has no
published host port; inspect its health with `docker compose --profile codex ps`.
Use the shared lifecycle runner with `--bridge codex` for task cancellation
and recovery tests. Do not run live tests against production credentials.

# Public reasoning summaries

Set `CODEX_SIDE_REASONING_SUMMARY=auto` to request a public summary from
compatible providers. The default is `none`. Only explicit summary events
are forwarded; raw reasoning events are discarded. Provider support varies.
Tool approvals and file edits remain disabled.
