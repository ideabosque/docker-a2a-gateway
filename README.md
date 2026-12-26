# Docker A2A Gateway

A container image and `docker compose` stack that runs the
[**SilvaEngine Gateway**](https://github.com/ideabosque/silvaengine_gateway) with
**only** the [**a2a_protocol_plugin**](https://github.com/ideabosque/a2a_protocol_plugin)
module registered — exposing the native **Agent-to-Agent (A2A)** protocol surface
(JSON-RPC 2.0, GraphQL, SSE, Agent Card) and bridging A2A tasks to **any
combination** of seven optional agent backends:

- **[Hermes Agent](https://hermes-agent.nousresearch.com)** (Nous Research) — an
  OpenAI-compatible API server (HTTP + SSE), bundled via the `hermes` compose
  profile.
- **[OpenClaw](https://github.com/openclaw)** — a Node.js + Python
  OpenAI-compatible gateway (HTTP + SSE), bundled via the `openclaw` compose
  profile.
- **[goose](https://github.com/aaif-goose/goose)** — an open-source AI agent
  run as `goose serve`, which speaks ACP (the Agent Client Protocol) over HTTP
  + SSE at `/acp`, bundled via the `goose` compose profile.
- **[pi](https://github.com/earendil-works/pi)** (pi.dev) — a minimal,
  self-extensible terminal coding agent; pi has no network server, so it is
  bundled behind a small Node **sidecar** (`./pi`) that drives
  `pi --mode rpc` child processes over stdin/stdout JSONL and serves HTTP +
  SSE, via the `pi` compose profile.
- **[omp](https://github.com/can1357/oh-my-pi)** (oh-my-pi) — a fork of pi
  with hash-anchored edits, LSP/DAP and native tool approvals; like pi it has
  no network server, so it is bundled behind the **same** Node **sidecar**
  (`./pi`) in its `omp` dialect, driving `omp --mode rpc` child processes over
  stdin/stdout JSONL and serving HTTP + SSE, via the `omp` compose profile.
- **[Claude Code](https://code.claude.com/)** — an opt-in coding agent backed
  by the Claude Agent SDK. The `claude-code` profile runs a private HTTP/SSE
  sidecar for text-only coding tasks and resumable conversations.
- **[Codex](https://developers.openai.com/codex/)** — an opt-in coding agent
  backed by Codex App Server. The `codex` profile bridges its thread and turn
  protocol to A2A over a private HTTP/SSE sidecar.

Claude Code and Codex currently support text responses, streaming and
conversation resume. Human-approved repository edits are not enabled.
See [Claude Code setup](claude-code/README.md) and [Codex setup](codex/README.md)
for provider options and tested limitations.

State persists to a bundled **PostgreSQL** backend (DynamoDB is not supported by
this image). This repository **consolidates** what were previously separate
images (`docker-a2a-hermes-agent-gateway`, `docker-a2a-openclaw-gateway`) and
adds goose, pi and omp. The gateway image is the same whichever backends you use;
Hermes, OpenClaw, goose, pi and omp are independent, profile-gated sibling services.
Enable any combination, and point `HERMES_API_URL` / `OPENCLAW_API_URL` /
`GOOSE_API_URL` / `PI_API_URL` / `OMP_API_URL` at external instances instead. Modeled on:
[`../docker-mcp-kg-gateway`](../docker-mcp-kg-gateway)'s pattern of one
always-on gateway plus interchangeable optional siblings.

`silvaengine_gateway`, `a2a_protocol_plugin`, and `silvaengine_daemon` (the
protocol-neutral daemon plumbing `a2a_protocol_plugin` depends on) are all
**pip-installed from git INTO the image over SSH** (no host source mount) —
needed because these are **private** ideabosque repos. The build clones
them over SSH (see
[Private repos over SSH](#-private-repos-over-ssh) below, required before the
first build) — mirrors [`../docker-mcp-kg-gateway`](../docker-mcp-kg-gateway)'s
approach. Configuration is otherwise entirely env-driven via `.env` — no
runtime secrets are baked in.

Modeled on `docker-silvaengine-gateway` (build / supervisor / SSH-key
install), `docker-hermes-agent` (the optional Hermes sibling service), and
`docker-openclaw` (the optional OpenClaw sibling service). The goose sibling
(`./goose`) installs a pinned goose release binary; the pi and omp siblings
share one Node sidecar image (`./pi`), whose `omp` variant installs a pinned
standalone omp release binary.

---

## 📑 Contents

- [What you get](#-what-you-get)
- [Architecture](#-architecture)
- [Request lifecycle](#-request-lifecycle)
- [Repository layout](#-repository-layout)
- [Quick start](#-quick-start)
- [Private repos over SSH](#-private-repos-over-ssh)
- [Using docker compose](#-using-docker-compose)
- [Ports](#-ports)
- [Volumes & persisted state](#-volumes--persisted-state)
- [Configuration reference](#️-configuration-reference)
- [Adding more engine modules later](#-adding-more-engine-modules-later)
- [Running several bridges side by side](#-running-several-bridges-side-by-side)
- [Using the A2A surface](#-using-the-a2a-surface)
- [Persistence & multi-tenancy](#-persistence--multi-tenancy)
- [Image internals](#-image-internals)
- [Make targets](#️-make-targets)
- [Test scripts](#-test-scripts)
- [Operations](#-operations)
- [Security notes](#-security-notes)
- [Known limitations](#-known-limitations)
- [Troubleshooting](#-troubleshooting)
- [License](#-license)

---

## ✨ What you get

| Protocol | Route (per registered module) | Auth | Notes |
|---|---|---|---|
| GraphQL | `POST /{ep}/a2a_core_graphql` | ✅ | A2A core queries/mutations (agents, tasks, messages, settings) |
| JSON-RPC 2.0 | `POST /{ep}/a2a` | ✅ | A2A protocol: `message/send`, `tasks/get`, `tasks/cancel`, `tasks/list`, … |
| SSE (stream) | `GET /{ep}/a2a_sse` | ✅ | Long-lived per-partition A2A task event stream |
| SSE (push) | `POST /{ep}/a2a_sse` | ✅ | JSON-RPC message + push to connected SSE clients |
| Agent Card | `GET /{ep}/.well-known/agent-card.json` | ❌ public | A2A discovery document (`Part-Id` header still required) |
| Health | `GET /health` | ❌ public | Used by the container healthcheck |
| Auth | `POST /auth/token`, `GET /me` | ❌ / ✅ | Local JWT or AWS Cognito |

`{ep}` is the `endpoint_id` (path segment, `a2a` by default); the tenant
partition id is supplied via the `Part-Id` request header. Together they form
`partition_key = "{endpoint_id}#{Part-Id}"` (e.g. `a2a#default`).

Routes are declared by drop-in addon files under [`addons/`](addons) (this
image ships one: `a2a_protocol_plugin`), merged at container startup into the
loader [`routes.yaml`](routes.yaml) bakes into the image and compose
bind-mounts from the host — see
[Adding more engine modules later](#-adding-more-engine-modules-later).

---

## 🏗️ Architecture

```
                ┌───────────────────────────────────────────────────────────────────────────┐
   A2A client   │  a2a-gateway (silvaengine_gateway + silvaengine_daemon                    │
   ───────────▶ │               + a2a_protocol_plugin)                                      │
  (JSON-RPC/SSE)│  /{ep}/a2a (JSON-RPC)   /{ep}/a2a_sse (SSE)                               │
                │  /{ep}/a2a_core_graphql /{ep}/.well-known/agent-card.json                 │
                └──┬──────────────┬────────────────┬─────────────┬────────────┬────────────┬─┘
                   │              │                │             │            │            │
      HermesAgentHandler  OpenClawAgentHandler  GooseAgentHandler  PiAgentHandler  OmpAgentHandler  SQLAlchemy
      HERMES_API_URL      OPENCLAW_API_URL      GOOSE_API_URL     PI_API_URL     OMP_API_URL      PG_HOST
                   ▼              ▼                ▼             ▼            ▼            ▼
         ┌──────────────────┐ ┌───────────────────┐ ┌───────────────┐ ┌──────────────┐ ┌────────────────┐
         │ hermes [opt]     │ │ openclaw [opt]    │ │ goose [opt]   │ │ pi [opt]     │ │ omp [opt]      │
         │ OpenAI-compat    │ │ OpenAI-compat     │ │ goose serve   │ │ sidecar ─▶   │ │ sidecar ─▶     │
         │ API + dashboard  │ │ /v1/chat/...      │ │ ACP at /acp   │ │ pi --mode rpc│ │ omp --mode rpc │
         └──────────────────┘ └───────────────────┘ └───────────────┘ └──────────────┘ └────────────────┘
```

The gateway is the only always-on service. **Hermes**, **OpenClaw**,
**goose**, **pi**, **omp**, and **PostgreSQL** are all profile-gated siblings — bundle
whichever you need, or turn a profile off and point its `*_API_URL` / `PG_*`
at an external instance. Which bridge a given A2A request reaches is decided
per agent (see
[Running several bridges side by side](#-running-several-bridges-side-by-side)).

**Claude Code and Codex** are separate opt-in profiles. Enable their agent
records explicitly with `A2A_CLAUDE_CODE_ENABLED=true` and
`A2A_CODEX_ENABLED=true`, respectively. Use `a2a-claude-code-agent` or
`a2a-codex-agent` as `metadata.agent_uuid` in an A2A request.
Their [Claude Code](https://github.com/ideabosque/a2a_protocol_plugin/blob/main/docs/CLAUDE_CODE_INTEGRATION_PLAN.md)
and [Codex](https://github.com/ideabosque/a2a_protocol_plugin/blob/main/docs/CODEX_INTEGRATION_PLAN.md)
development plans live in the protocol plugin repository.

### Quick setup for Claude Code and Codex

For the shared Bedrock configuration, add the following to your local `.env`
after configuring the gateway and PostgreSQL. Replace the placeholders with
separate random bridge secrets and an absolute path to a private bearer-token
file outside the repository. Select models and a region your account can use.

```dotenv
A2A_CLAUDE_CODE_ENABLED=true
CLAUDE_CODE_API_URL=http://claude-code:3320
CLAUDE_CODE_SECRET_KEY=<random-claude-bridge-secret>
CLAUDE_CODE_MODEL=us.anthropic.claude-sonnet-5-5
A2A_CODEX_ENABLED=true
CODEX_API_URL=http://codex:3330
CODEX_SECRET_KEY=<random-codex-bridge-secret>
CODEX_SIDE_PROVIDER=bedrock
CODEX_SIDE_MODEL=openai.gpt-6.3-astra
BEDROCK_REGION=us-east-1
BEDROCK_KEY_FILE=<absolute-path-to-bedrock-bearer-token-file>
```

```bash
docker compose --profile postgres --profile claude-code --profile codex up -d --build
docker compose --profile claude-code --profile codex ps
```

For an external PostgreSQL database, omit the `postgres` profile. Use a gateway
image or source mount with the matching plugin handlers. The provider token is
mounted into the sidecars, not the gateway. To enable only one agent, set its
enable flag and start its profile. Verify the authenticated gateway with
`python tests/claude_code/test_gateway_live.py` or
`python tests/codex/test_gateway_live.py`; live tests incur provider charges.

---

## 🔄 Request lifecycle

A single `message/send` with `stream=true` traverses (Hermes shown; OpenClaw and
goose are the same shape, swapping the handler and target):

```
1. Client         POST /{ep}/a2a  {jsonrpc, method:"message/send", params}
                  Headers: Authorization: Bearer <jwt>, Part-Id: <tenant>
2. Gateway        auth (local JWT / Cognito) → route match from routes.yaml
                  → partition_key = "{ep}#{Part-Id}"
3. a2a_daemon     dispatch_a2a → A2ADaemonExecutor
                  → resolve_agent(): agent metadata (DB) > setting dict > Config (env)
4. Handler        HermesAgentHandler, OpenClawAgentHandler, GooseAgentHandler,
                   PiAgentHandler or OmpAgentHandler (per-agent metadata, or
                   A2A_AI_AGENT_TYPE fallback)
5. Bridge         Hermes:   POST {HERMES_API_URL}/v1/runs, GET .../events (SSE)
                  OpenClaw: POST {OPENCLAW_API_URL}/v1/chat/completions (stream)
                  goose:    POST/GET {GOOSE_API_URL}/acp — initialize,
                            session/new|load, session/prompt (SSE updates),
                            DELETE /acp when the turn ends
                  pi:       POST {PI_API_URL}/sessions,
                            POST .../prompt (SSE pi events + run_end),
                            POST .../abort on cancel, POST .../ui-response
                            for dialog answers
                  omp:      the same sidecar HTTP + SSE surface —
                            POST {OMP_API_URL}/sessions, POST .../prompt
                            (SSE omp events + run_end), POST .../abort on
                            cancel, POST .../ui-response for the native
                            approval select
6. Broadcast      token chunks → subscribers on GET /{ep}/a2a_sse
7. Persist        task + messages written to PostgreSQL (a2a_* tables, RLS-scoped)
8. Response       accumulated reply also returned in the HTTP JSON-RPC result
```

Step 8 matters: even when streaming, the HTTP response carries the full reply,
so a client that misses SSE frames can still fall back to it (this is exactly
what step 06 of `tests/hermes/test_sse_live.py`, `tests/openclaw/test_sse_live.py`,
`tests/goose/test_sse_live.py` and `tests/pi/test_sse_live.py` verifies).

---

## 📂 Repository layout

```text
.
├── Dockerfile                  # Python 3.12-slim + uv + supervisor build (SSH deploy key)
├── docker-compose.yml          # a2a-gateway + optional hermes / openclaw / goose / pi / omp / postgres siblings
├── requirements.txt            # third-party deps + shared SilvaEngine libs (git over SSH)
├── requirements-modules.txt    # silvaengine_gateway + a2a_protocol_plugin + silvaengine_daemon (--no-deps, git over SSH)
├── routes.yaml                 # route manifest — just a loader, see addons/
├── addons/                     # drop-in module manifests (see addons/README.md)
│   ├── README.md                # how the drop-in mechanism works
│   ├── a2a_protocol_plugin.yaml    # this image's one core module, registered as an addon
│   └── example.module.yaml.disabled # copy-paste template for a new addon
├── scripts/
│   ├── merge_addon_routes.py    # merges addons/*.yaml into data/_addons_generated.yaml
│   ├── seed_agents.py           # upserts all five backend agent records
│   └── generate_env.py          # creates .env from .env.example with random per-deployment secrets
├── docker-entrypoint.sh        # runs the addon merge, then execs supervisord
├── supervisord.conf            # single gateway process under supervisor
├── .env.example                # environment template — copy to .env
├── .ssh/                       # deploy key mount point (gitignored — see below)
├── .dockerignore                # keeps build context lean (requirements/routes NOT ignored)
├── Makefile                    # convenience targets
├── pyproject.toml              # project metadata + ruff/black config (line-length 88)
├── tests/                      # standalone examination harnesses (only dep: requests)
│   ├── a2a_test_utils.py        # shared helpers (.env load, JWT mint, JSON-RPC, all bridges)
│   ├── hermes/                  # Hermes-bridge scripts
│   │   ├── test_hello.py          # smoke: non-streaming message/send
│   │   ├── test_hello_sse.py      # smoke: streaming over SSE
│   │   ├── test_gateway_live.py   # E2E suite: 9 checks (health → failure path)
│   │   ├── test_sse_live.py       # E2E suite: 6 checks (SSE streaming pipeline)
│   │   └── test_chatbot.py        # interactive REPL with live SSE streaming
│   ├── openclaw/                # OpenClaw-bridge scripts (same five-script shape)
│   ├── goose/                   # goose-bridge scripts (same five-script shape)
│   ├── pi/                      # pi smoke, gateway, SSE, approval, and protocol scripts
│   └── omp/                     # omp smoke, gateway, SSE, and chatbot scripts
├── openclaw/                   # OpenClaw sibling build context
│   ├── Dockerfile               # almalinux + Node.js + Python + openclaw CLI
│   ├── docker-entrypoint.sh     # copies the mounted deploy key into ~/.ssh, fixes perms, execs CMD
│   ├── openclaw.ini             # supervisor program def for the openclaw process
│   └── requirements.txt         # openclaw's own Python deps
├── goose/                      # goose sibling build context
│   ├── Dockerfile               # debian-slim + pinned goose release binary + supervisor
│   ├── docker-entrypoint.sh     # server secret + first-start provider config, writes goose-serve.sh
│   ├── healthcheck.sh           # compose healthcheck (ACP initialize probe)
│   └── goose.ini                # supervisor program def for `goose serve`
├── pi/                          # pi + omp siblings: Node sidecar (HTTP + SSE) driving
│                                #   `pi --mode rpc` / `omp --mode rpc` (neither agent
│                                #   has a network server)
│   ├── src/                 #   rpc driver, dialect layer, session pool, HTTP server
│   ├── extensions/          #   tool-approval.js — dialogs for gated tools (pi only)
│   ├── test/                #   framing + pool + extension + dialect tests (fake pi / fake omp)
│   ├── Dockerfile           #   node:24 + pinned pi CLI (npm) or pinned omp release binary
│   ├── docker-entrypoint.sh #   first-start compat-endpoint config
│   └── healthcheck.sh       #   GET /health with the shared secret
├── data/                       # persisted gateway state ➜ /app/data (also holds the generated addon manifest)
├── logs/                       # supervisor & gateway logs ➜ /var/log/supervisor
├── postgres_data/               # bundled PostgreSQL data dir (profile: postgres)
├── postgres_logs/               # bundled PostgreSQL logs (profile: postgres)
└── www/                        # bundled sibling bind-mounts
    ├── hermes/                  # Hermes state (profile: hermes)
    ├── openclaw/                # OpenClaw config/agents/sessions (profile: openclaw)
    ├── goose-workspace/         # goose agent working dir ➜ /workspace (profile: goose)
    ├── pi-workspace/            # pi agent working dir ➜ /workspace (profile: pi)
    ├── omp-workspace/           # omp agent working dir ➜ /workspace (profile: omp)
    └── projects/                # shared workspace folder (hermes + openclaw)
```

`data/`, `logs/`, `postgres_data/`, `postgres_logs/`, `www/`, `.ssh/` (except
`.gitkeep`/`config.example`) and `.env` are gitignored — they hold runtime
state and secrets.

---

## 🚀 Quick start

For the default bundled stack (gateway + PostgreSQL + all five agent backends):

```bash
cp .env.example .env

# Fill in the required values (see "Step 1 — Configure" for the full list):
#   JWT_SECRET_KEY, ADMIN_PASSWORD, API_SERVER_KEY, HERMES_API_KEY (= API_SERVER_KEY),
#   HERMES_MODEL_PROVIDER + the matching provider key

mkdir -p www/hermes www/projects

# Set up ./.ssh first — see "Private repos over SSH" below.
docker compose build
docker compose up -d           # COMPOSE_PROFILES=postgres,hermes,openclaw,goose,pi is the template default (add `omp` for the omp sibling)

docker compose ps              # wait for (healthy)
curl -f http://localhost:8765/health

pip install requests
python tests/hermes/test_hello.py    # end-to-end smoke test
```

To run **OpenClaw** instead (or as well), see
[Using docker compose](#-using-docker-compose) — just change `COMPOSE_PROFILES`.

---

## 🔑 Private repos over SSH

The Dockerfile clones `silvaengine_gateway`, `a2a_protocol_plugin`,
`silvaengine_daemon`, and the shared `silvaengine_*` libraries over
`git+ssh://git@github.com/...`. Before the first `docker compose build`:

1. Drop a deploy key with read access to those repos into `./.ssh/` (e.g.
   `./.ssh/id_rsa` + `./.ssh/id_rsa.pub`). If it's your only key there,
   nothing else is needed — ssh finds it automatically.
2. If you need a specific (non-default-named) key, or your own `~/.ssh`
   already has a conflicting `github.com` entry, copy
   `.ssh/config.example` to `.ssh/config` and point `IdentityFile` at your
   key's filename.
3. `docker compose build` (or `docker build .`) — the Dockerfile copies
   `./.ssh` into the image, `chmod`s it, and runs `ssh-keyscan github.com`
   to trust the host before cloning.

`.ssh/` is gitignored except `.gitkeep` and `config.example` — never commit
a real private key. The key material ends up baked into the built image (not
just the build cache), matching `../docker-mcp-kg-gateway`'s tradeoff: treat
the image itself as something with SSH access to those repos (don't push it
to a public registry).

> The bundled `openclaw` sibling shares this **same** key: `docker-compose.yml`
> bind-mounts `./.ssh` (`SSH_HOST_DIR`) into the `openclaw` container
> read-only at runtime and its entrypoint copies it into a proper `~/.ssh`
> with correct permissions before OpenClaw starts. Nothing SSH-related is
> baked into the `openclaw` image — that Dockerfile never clones over
> `git+ssh` at build time, so there was no reason to bake a key into it.

---

## 🚢 Using docker compose

The stack has **one always-on service** and **six optional profile-gated
siblings**:

| Service | Container name (default) | Always on? | Profile | Purpose |
|---|---|---|---|---|
| `a2a-gateway` | `a2a-gateway` | ✅ yes | — | SilvaEngine Gateway (A2A-only routes) + agent bridges |
| `postgres` | `a2a-postgres` | optional | `postgres` | Bundled PostgreSQL persistence backend |
| `hermes` | `container-hermes` | optional | `hermes` | Bundled Nous Research Hermes Agent (OpenAI-compatible API + dashboard) |
| `openclaw` | `container-openclaw` | optional | `openclaw` | Bundled OpenClaw Gateway (OpenAI-compatible API) |
| `goose` | `container-goose` | optional | `goose` | Bundled goose ACP server |
| `pi` | `container-pi` | optional | `pi` | Bundled HTTP/SSE sidecar driving pi RPC processes |
| `omp` | `container-omp` | optional | `omp` | Bundled HTTP/SSE sidecar (the same sidecar as pi, `omp` dialect) driving omp RPC processes |

PostgreSQL is the **sole** persistence backend (`db_backend=postgresql` is
forced in the image — no DynamoDB). The bundled `postgres` service is optional
only in the sense that you may instead point `PG_*` at an external Postgres.

`hermes`, `openclaw`, `goose`, `pi`, and `omp` are independent — enable any combination; an
unbundled bridge just needs its `*_API_URL` pointed at an external instance.

The gateway `depends_on` all six siblings with `required: false`, so it
waits for whichever profiles are active and starts anyway when they are off.

### ⚠️ Editing `.env` (read this first)

Docker compose's `env_file` parser **does not strip inline comments**. A line
like
```
HERMES_API_KEY=hermes-local-key   # token for Hermes
```
sets `HERMES_API_KEY` to the literal string
`hermes-local-key   # token for Hermes` (comment included), which silently
breaks authentication. Rules:

- Put **nothing after the value** on any `KEY=value` line.
- Put notes on their own `#` comment lines **above** the variable.
- Leading/trailing whitespace around the value is preserved — keep it tight
  (`KEY=value`, not `KEY=  value  `).

### Step 1 — Configure

```bash
cp .env.example .env
```

Then edit `.env`. The minimum you must set, regardless of bridge choice:

| Variable | What to set |
|---|---|
| `JWT_SECRET_KEY` | A random string (e.g. `openssl rand -hex 32`) |
| `ADMIN_PASSWORD` | A password for the local admin user |
| `COMPOSE_PROFILES` | Which bundled siblings to start (see below) |

If bundling **Hermes** (`hermes` in `COMPOSE_PROFILES`), also set:

| Variable | What to set |
|---|---|
| `API_SERVER_KEY` | A random string for the bundled Hermes (e.g. `openssl rand -hex 32`) |
| `HERMES_API_KEY` | **Must equal** `API_SERVER_KEY` (Hermes API server token) |
| `HERMES_MODEL_PROVIDER` + a provider key | e.g. `anthropic` + `ANTHROPIC_API_KEY`, `openai` + `OPENAI_COMPAT_*` for any OpenAI-compatible endpoint, or `ollama` + `OLLAMA_API_KEY` for Ollama Cloud |
| `HERMES_MODEL` | The model id Hermes should use (see the note on this var's dual role in `.env.example`) |

If bundling **OpenClaw** (`openclaw` in `COMPOSE_PROFILES`), also set:

| Variable | What to set |
|---|---|
| `OPENCLAW_MODEL_PROVIDER` | Provider for first-start auto-config: `openai_compat` (generic OpenAI-compatible), `anthropic`, `openai`, `openrouter`, `gemini`, `mistral`, `moonshot`, `ollama`, `custom`, or empty for manual setup |
| Provider API key | The matching key for your `OPENCLAW_MODEL_PROVIDER` (e.g. `ANTHROPIC_API_KEY`, or `OPENAI_COMPAT_API_KEY` for `openai_compat`) |
| `OPENCLAW_MODEL` | Optional — pins the default model id (e.g. `anthropic/claude-opus-4-8`) |
| `OPENCLAW_GATEWAY_TOKEN` | Optional — pre-set the gateway auth token so no post-start copy is needed; set `OPENCLAW_API_KEY` to the same value |
| `OPENCLAW_API_KEY` | Bearer token — must match `gateway.auth.token` in OpenClaw's own config (see [Step 6](#step-6--openclaw-setup) below) |
| `OLLAMA_API_KEY` | Ollama Cloud key (used when `OPENCLAW_MODEL_PROVIDER=ollama`) |

**Shared OpenAI-compatible endpoint** — to point both agents at the same
OpenAI-compatible inference provider (vLLM, Groq, Together AI, Ollama Cloud, LM
Studio, etc.), set `OPENAI_COMPAT_BASE_URL` / `OPENAI_COMPAT_API_KEY` /
`OPENAI_COMPAT_MODEL` once in `.env`, then use `HERMES_MODEL_PROVIDER=openai`
(Hermes) and `OPENCLAW_MODEL_PROVIDER=openai_compat` (OpenClaw). See `.env.example` for details.

`COMPOSE_PROFILES` is the single switch for all six siblings
(comma-separated):

| Value | Services started |
|---|---|
| `COMPOSE_PROFILES=` (empty) | gateway only (all externals) |
| `COMPOSE_PROFILES=postgres` | gateway + bundled Postgres |
| `COMPOSE_PROFILES=hermes` | gateway + bundled Hermes |
| `COMPOSE_PROFILES=openclaw` | gateway + bundled OpenClaw |
| `COMPOSE_PROFILES=goose` | gateway + bundled goose (`goose serve`) |
| `COMPOSE_PROFILES=pi` | gateway + bundled pi sidecar (drives `pi --mode rpc`) |
| `COMPOSE_PROFILES=omp` | gateway + bundled omp sidecar (drives `omp --mode rpc`) |
| `COMPOSE_PROFILES=hermes,openclaw` | gateway + Hermes + OpenClaw |
| `COMPOSE_PROFILES=postgres,hermes` | gateway + Postgres + Hermes |
| `COMPOSE_PROFILES=postgres,hermes,openclaw,goose,pi` | everything bundled (the `.env.example` default — add `omp` for the omp sibling) |

When a sibling is bundled, keep its host reference pointed at the service
name: `PG_HOST=postgres`, `HERMES_API_URL=http://hermes:<API_SERVER_PORT>`,
`OPENCLAW_API_URL=http://openclaw:18789`, `GOOSE_API_URL=http://goose:3284`,
`PI_API_URL=http://pi:3300`, `OMP_API_URL=http://omp:3310`. When a sibling is
external, point those at your own instance (e.g.
`PG_HOST=host.docker.internal`, `HERMES_API_URL=http://host.docker.internal:8642`).

**goose secret.** `goose serve` always requires a shared secret, and
`GOOSE_SERVER__SECRET_KEY` (goose side) must equal `GOOSE_SECRET_KEY` (gateway
side). `scripts/generate_env.py` fills both with the same random value. If you
write `.env` by hand and leave the goose side empty, the goose container
generates one on first start and prints it (`docker compose logs goose`); copy
it into both variables and run
`docker compose up -d --force-recreate a2a-gateway`.

**pi secret.** Same contract, same generator: `PI_SIDECAR_SECRET_KEY` (pi
sidecar) must equal `PI_SECRET_KEY` (gateway side); `scripts/generate_env.py`
fills both. If the pi side is empty, the sidecar generates one on first start
and saves it to `/data/server-secret.txt` in the `pi-data` volume
(`docker exec container-pi cat /data/server-secret.txt`); copy it into both
variables and recreate the gateway.

**omp secret.** Same contract, same generator: `OMP_SIDECAR_SECRET_KEY` (omp
sidecar) must equal `OMP_SECRET_KEY` (gateway side); `scripts/generate_env.py`
fills both. If the omp side is empty, the sidecar generates one on first start
and saves it to `/data/server-secret.txt` in the `omp-data` volume
(`docker exec container-omp cat /data/server-secret.txt`); copy it into both
variables and recreate the gateway.

### Step 2 — Create the bind-mount directories for whichever siblings you bundle

```bash
mkdir -p www/hermes www/projects www/goose-workspace www/pi-workspace www/omp-workspace
```

(Optional — Docker creates missing bind-mount folders on first `up`.)

`www/hermes` (`HERMES_DATA_FOLDER`) → `/opt/data` is all Hermes state;
the `openclaw-data` named volume (`OPENCLAW_FOLDER`) → `/root/.openclaw` is
all OpenClaw config/agents/sessions (a named volume because OpenClaw's config
writes fail on Docker Desktop bind mounts — on Linux you may set it to a host
folder such as `./www/openclaw`); `www/projects` (`PROJECTS_FOLDER`) is a shared
workspace mounted by Hermes, OpenClaw, Goose, Pi and omp. Goose, Pi and omp
access it at `/workspace/projects`, alongside their default `/workspace` folders
(`GOOSE_WORKSPACE_FOLDER`, `PI_WORKSPACE_FOLDER` and `OMP_WORKSPACE_FOLDER`).
Goose config and sessions live in the `goose-data` / `goose-share` named
volumes; the omp sidecar keeps its secret, session files and resume index in
`omp-data`, and omp's user config (`models.yml`) in `omp-agent`.

### Step 3 — Build

`silvaengine_gateway`, `a2a_protocol_plugin`, `silvaengine_daemon`, and the
shared SilvaEngine libraries are cloned from **private** GitHub repos under
`ideabosque` over `git+ssh` — set up `./.ssh` first (see
[Private repos over SSH](#-private-repos-over-ssh) above).

```bash
docker compose build

# Pick up new commits in the git modules (after an upstream change) without a
# full rebuild: change MODULE_STAMP, e.g. to the a2a_protocol_plugin commit.
MODULE_STAMP=<plugin-commit-sha> docker compose build a2a-gateway

# Or rebuild everything from scratch:
docker compose build --no-cache
```

`MODULE_STAMP` is a build arg that only invalidates the layer installing the
git modules, so the rest of the image stays cached.

The `openclaw` service builds its own image from `./openclaw` (almalinux +
Node.js + Python + the `openclaw` CLI via `pnpm`) — that build is heavier and
only runs when the `openclaw` profile is active. The `goose` service builds
from `./goose` (debian-slim + the goose release binary pinned by
`GOOSE_VERSION`) when the `goose` profile is active.
The `pi` and `omp` services share one sidecar image built from `./pi`
(`node:24`); the build arg `AGENT_DIALECT` picks the agent — `pi` installs the
pinned pi CLI from npm (`PI_VERSION`), `omp` installs the pinned standalone
omp release binary (`OMP_VERSION`, SHA-256 verified against the release's
`SHA256SUMS.txt`). The build runs when the `pi` / `omp` profile is active.

### Step 4 — Start the stack

You can let `.env`'s `COMPOSE_PROFILES` drive which services come up, or pass
`--profile` flags explicitly on the command line.

```bash
# Start per .env (recommended — .env already sets COMPOSE_PROFILES):
docker compose up -d

# Or start specific profiles explicitly (adds to whatever .env selected):
docker compose --profile postgres --profile hermes --profile openclaw --profile goose --profile omp up -d

# Gateway only, ignoring .env profiles:
COMPOSE_PROFILES= docker compose up -d a2a-gateway
```

Wait for the gateway to become healthy:

```bash
docker compose ps
# a2a-gateway          Up X seconds (healthy)
# a2a-postgres         Up X seconds (healthy)   (if postgres profile)
# container-hermes     Up X seconds (healthy)   (if hermes profile)
# container-openclaw   Up X seconds             (if openclaw profile — no healthcheck defined)
# container-goose      Up X seconds (healthy)   (if goose profile)
# container-pi         Up X seconds (healthy)   (if pi profile)
# container-omp        Up X seconds (healthy)   (if omp profile)
```

Healthcheck timings: the gateway allows a 40 s `start_period` then probes
`/health` every 30 s (3 retries); Hermes allows 60 s and probes its own
`/health`; Postgres uses `pg_isready` every 10 s (5 retries); goose allows
30 s, then runs `goose/healthcheck.sh` every 30 s (3 retries) — an ACP
`initialize` on `/acp` that closes its connection afterwards. OpenClaw
has no compose healthcheck — poll its `/v1/models` endpoint or `make openclaw-up`
followed by `docker compose logs -f openclaw` instead.

The pi and omp sidecars have a compose healthcheck too (`pi/healthcheck.sh`):
the secret from `PI_SIDECAR_SECRET_KEY` / `OMP_SIDECAR_SECRET_KEY` (or
`<dataDir>/server-secret.txt`) and the port from `PI_PORT` / `OMP_PORT`.

### Step 5 — Verify

```bash
make health                  # curl http://localhost:8765/health  -> 200 OK
make logs                    # tail combined logs
make gateway-logs            # tail the gateway process log (supervisor)
make status                  # supervisor process status
```

### Step 6 — OpenClaw setup

#### Option A — `.env`-driven first-start auto-config (recommended)

Set these in `.env` **before** `make openclaw-up` so the entrypoint configures
OpenClaw's model provider and default model automatically on first start:

```bash
# .env
COMPOSE_PROFILES=openclaw
OPENCLAW_MODEL_PROVIDER=anthropic          # or openai, gemini, mistral, moonshot, ollama, custom
ANTHROPIC_API_KEY=sk-ant-...                # the key for your chosen provider
OPENCLAW_MODEL=anthropic/claude-opus-4-8   # optional — pins the default model
# Pre-set the gateway token so no post-start copy is needed:
OPENCLAW_GATEWAY_TOKEN=$(openssl rand -hex 32)
OPENCLAW_API_KEY=<same value as OPENCLAW_GATEWAY_TOKEN>
```

The entrypoint runs `openclaw onboard --non-interactive` on first start (when
`openclaw.json` does not yet exist) and prints the generated gateway auth token
to stdout. If you set `OPENCLAW_GATEWAY_TOKEN`, that value is used and no
post-start copy is needed. On subsequent starts the existing `openclaw.json` is
left untouched.

Supported `OPENCLAW_MODEL_PROVIDER` values and their key vars:

| Provider | Key var(s) | Notes |
|---|---|---|
| `openai_compat` | `OPENAI_COMPAT_*` | Generic OpenAI-compatible endpoint (shared with Hermes) |
| `anthropic` | `ANTHROPIC_API_KEY` | |
| `openai` | `OPENAI_API_KEY` | Codex plugin is preinstalled automatically |
| `openrouter` | `OPENROUTER_API_KEY` | Configured as a custom OpenAI-compatible provider |
| `gemini` | `GEMINI_API_KEY` | |
| `mistral` | `MISTRAL_API_KEY` | |
| `moonshot` | `MOONSHOT_API_KEY` | |
| `ollama` | `OLLAMA_HOST` / `OLLAMA_API_KEY` | `OPENCLAW_MODEL` sets the model id |
| `custom` | `OPENCLAW_CUSTOM_*` | See `.env.example` for all `OPENCLAW_CUSTOM_*` vars |

Leave `OPENCLAW_MODEL_PROVIDER` empty to skip auto-config and configure OpenClaw
manually (Option B below).

#### Option B — manual post-start setup

If you prefer to configure OpenClaw interactively, leave
`OPENCLAW_MODEL_PROVIDER` empty in `.env` and use the OpenClaw CLI after first
start:

```bash
docker exec -it container-openclaw openclaw onboard
# or for targeted changes:
docker exec -it container-openclaw openclaw configure --section model
```

OpenClaw generates its own gateway auth token on first start. Read it and copy
it into `OPENCLAW_API_KEY`:

```bash
docker exec container-openclaw cat /root/.openclaw/openclaw.json | \
  python -c "import sys,json;print(json.load(sys.stdin)['gateway']['auth']['token'])"
# then: set OPENCLAW_API_KEY=<that token> in .env, and
docker compose up -d --force-recreate a2a-gateway
```

### Step 7 — Use the A2A surface

See [Using the A2A surface](#-using-the-a2a-surface) below for the full
protocol reference, or run `python tests/hermes/test_hello.py` /
`python tests/openclaw/test_hello.py` (or `python tests/goose/test_hello.py`)
for an instant end-to-end check.

---

## 🔌 Ports

| Service | Host var (default) | Container var (default) | What it serves |
|---|---|---|---|
| `a2a-gateway` | `CONTAINER_PORT` (`8765`) | `GATEWAY_PORT` (`8765`) | A2A JSON-RPC / GraphQL / SSE / auth / health |
| `hermes` | `HERMES_GATEWAY_PORT` (`8642`) | `API_SERVER_PORT` (`8642`) | OpenAI-compatible API server + `/health` |
| `hermes` | `HERMES_DASHBOARD_PORT` (`9119`) | `HERMES_DASHBOARD_PORT` (`9119`) | Web dashboard (only when `HERMES_DASHBOARD=1`) |
| `openclaw` | `OPENCLAW_PORT` (`18789`) | `18789` | OpenAI-compatible API (`/v1/chat/completions`, `/v1/models`) |
| `goose` | `GOOSE_PORT` (`3284`) | `3284` | `goose serve` ACP endpoint (`/acp`, requires `X-Secret-Key`) |
| `pi` | `PI_PORT` (`3300`) | `3300` | pi sidecar (HTTP + SSE wrapping `pi --mode rpc`, requires `X-Secret-Key`) |
| `omp` | `OMP_PORT` (`3310`) | `3310` | omp sidecar (HTTP + SSE wrapping `omp --mode rpc`, requires `X-Secret-Key`) |
| `postgres` | `POSTGRES_PORT` (`5432`) | `5432` | PostgreSQL |

The gateway binds `GATEWAY_HOST` (`0.0.0.0`) inside the container. Host and
container ports are independent — change `CONTAINER_PORT` alone to resolve a
host-side conflict without touching the app config.

> The Dockerfile's `EXPOSE 8000` is documentation-only and does not match the
> `8765` default; compose publishes ports explicitly, so it has no runtime
> effect.

---

## 💾 Volumes & persisted state

| Host path (var) | Container path | Service | Contents |
|---|---|---|---|
| `./logs` | `/var/log/supervisor` | gateway | `supervisord.log`, `silvaengine-gateway.log` (50 MB × 10 rotation) |
| `./data` | `/app/data` | gateway | Gateway state; optional `users.json` for `LOCAL_USER_FILE` |
| `./routes.yaml` (`GATEWAY_ROUTES_HOST_FILE`) | `/app/routes.yaml` (ro) | gateway | Route manifest loader — should not normally need editing, see [Adding more engine modules later](#-adding-more-engine-modules-later) |
| `./addons` (`ADDONS_HOST_DIR`) | `/app/addons` (ro) | gateway | Drop-in module manifests — edit/add/remove + restart, no rebuild |
| `./postgres_data` (`POSTGRES_DATA_PATH`) | `/var/lib/postgresql/data` | postgres | PGDATA (`/pgdata` subdir) |
| `./postgres_logs` (`POSTGRES_LOG_PATH`) | `/var/log/postgresql` | postgres | `postgresql-YYYY-MM-DD.log` |
| `./www/hermes` (`HERMES_DATA_FOLDER`) | `/opt/data` | hermes | All Hermes state |
| `openclaw-data` volume (`OPENCLAW_FOLDER`) | `/root/.openclaw` | openclaw | All OpenClaw config/agents/sessions (named volume; bind mounts break OpenClaw on Docker Desktop) |
| `./www` | `/var/www` | openclaw | Full www mirror (logs, projects, openclaw) |
| `./.ssh` (`SSH_HOST_DIR`) | `/root/.ssh-src` (ro) | openclaw | Same deploy key as the main gateway build — entrypoint copies it into a proper `~/.ssh` at container start |
| `./www/projects` (`PROJECTS_FOLDER`) | `/opt/projects` (hermes) / `/var/www/projects` (openclaw) / `/workspace/projects` (goose, pi, omp) | hermes, openclaw, goose, pi, omp | Shared workspace |
| `/var/run/docker.sock` (`DOCKER_SOCK`) | `/var/run/docker.sock` | hermes | Host Docker access — see [Security notes](#-security-notes) |
| `./www/goose-workspace` (`GOOSE_WORKSPACE_FOLDER`) | `/workspace` | goose | The goose agent's working directory (`GOOSE_CWD`) |
| `goose-data` volume (`GOOSE_DATA_FOLDER`) | `/root/.config/goose` | goose | goose `config.yaml` + `server-secret.txt` |
| `goose-share` volume (`GOOSE_SHARE_FOLDER`) | `/root/.local/share/goose` | goose | goose sessions database + logs |
| `./www/pi-workspace` (`PI_WORKSPACE_FOLDER`) | `/workspace` | pi | The pi agent's working directory (`PI_CWD`) |
| `pi-data` volume (`PI_DATA_FOLDER`) | `/data` | pi | Sidecar secret, session files, resume index |
| `pi-agent` volume (`PI_AGENT_DIR_FOLDER`) | `/root/.pi/agent` | pi | pi user config (`settings.json`, `models.json`) |
| `./www/omp-workspace` (`OMP_WORKSPACE_FOLDER`) | `/workspace` | omp | The omp agent's working directory (`OMP_CWD`) |
| `omp-data` volume (`OMP_DATA_FOLDER`) | `/data` | omp | Sidecar secret, omp session files, resume index |
| `omp-agent` volume (`OMP_AGENT_DIR_FOLDER`) | `/root/.omp/agent` | omp | omp user config (`models.yml`) |

The host-path rows are bind mounts, so `docker compose down -v` does not erase
them — delete the host directories to reset state. The named volumes
(`openclaw-data`, `goose-data`, `goose-share`, `pi-data`, `pi-agent`,
`omp-data`, `omp-agent`) **are** removed by
`docker compose down -v`; for goose that also deletes the generated server
secret and every goose session (A2A conversations then start fresh), and for
pi / omp the sidecar secret and every session file.

---

## ⚙️ Configuration reference

All configuration is environment-driven via `.env` (copied from
`.env.example`). Compose feeds the whole file to the gateway, which forwards
module settings to `a2a_protocol_plugin`'s `Config.initialize()`.

### Gateway — server

| Variable | Default | Purpose |
|---|---|---|
| `CONTAINER_PORT` | `8765` | Published host port |
| `GATEWAY_PORT` | `8765` | In-container uvicorn bind port |
| `GATEWAY_HOST` | `0.0.0.0` | In-container bind address |
| `GATEWAY_WORKERS` | `1` | Worker processes (>1 needs shared backends — see [Scaling](#scaling-gateway_workers--1)) |
| `GATEWAY_DISPATCH_WORKERS` | `32` | Sync dispatch thread-pool size |
| `GATEWAY_CORS_ORIGINS` | `*` | `*` = any origin **without** credentials; a comma-separated list also allows credentials |
| `GATEWAY_ROUTES_CONFIG_PATH` | `/app/routes.yaml` | Route manifest path inside the container (set in the Dockerfile) |
| `GATEWAY_ROUTES_HOST_FILE` | `./routes.yaml` | Host file compose mounts over that path |
| `ADDONS_HOST_DIR` | `./addons` | Host folder compose mounts at `/app/addons` — drop-in module manifests, see [Adding more engine modules later](#-adding-more-engine-modules-later) |

### Gateway — auth

| Variable | Default | Purpose |
|---|---|---|
| `GATEWAY_AUTH_PROVIDER` | `local` | `local` or `cognito` |
| `JWT_SECRET_KEY` | — | Local JWT signing secret (**change it**) |
| `JWT_ALGORITHM` | `HS256` | Signing algorithm |
| `ACCESS_TOKEN_EXP` | `15` | Token lifetime, minutes |
| `ADMIN_USERNAME` / `ADMIN_PASSWORD` | `admin` / `change-me` | Bootstrap local admin |
| `ADMIN_STATIC_TOKEN` | unset | Optional pre-minted permanent admin token (test scripts prefer it) |
| `LOCAL_USER_FILE` | unset | Path to a `users.json` in `/app/data` for additional local users |
| `COGNITO_USER_POOL_ID` | — | Cognito pool (only when `GATEWAY_AUTH_PROVIDER=cognito`) |
| `COGNITO_APP_CLIENT_ID` / `COGNITO_APP_SECRET` | — | Cognito app client |
| `COGNITO_JWKS_URL` | — | JWKS endpoint for token verification |

### Gateway — shared stores

Required only when `GATEWAY_WORKERS > 1`.

| Variable | Default | Purpose |
|---|---|---|
| `GATEWAY_TASK_BACKEND` | `memory` | `memory` or `dynamodb` |
| `GATEWAY_TASK_TTL` | `3600` | Task record TTL, seconds |
| `GATEWAY_RATE_LIMIT_BACKEND` | `memory` | `memory` or `dynamodb` |
| `GATEWAY_RATE_LIMIT` | `500` | Requests per window |
| `GATEWAY_RATE_WINDOW` | `60` | Window length, seconds |

### PostgreSQL (persistence)

| Variable | Default | Purpose |
|---|---|---|
| `db_backend` | `postgresql` (forced in image) | PostgreSQL is the sole backend — no DynamoDB |
| `PG_HOST` | `postgres` | Host (`postgres` when bundled) |
| `PG_PORT` | `5432` | Port |
| `PG_USER` / `PG_PASSWORD` / `PG_DB` | `silvaengine` ×3 | Credentials + database |
| `DATABASE_URL` | unset | Overrides `PG_*` (used by alembic migrations) when set |
| `initialize_tables` | `1` | Auto-create tables + RLS policies on startup |

### Bundled PostgreSQL sibling (profile `postgres`)

No separate credentials here — the bundled service bootstraps itself
directly from `PG_USER` / `PG_PASSWORD` / `PG_DB` above (see
`docker-compose.yml`), so there's nothing to keep in sync.

| Variable | Default | Purpose |
|---|---|---|
| `POSTGRES_VERSION` | `17-alpine` | Image tag |
| `POSTGRES_CONTAINER_NAME` | `a2a-postgres` | Container name |
| `POSTGRES_PORT` | `5432` | Published host port |
| `POSTGRES_DATA_PATH` / `POSTGRES_LOG_PATH` | `./postgres_data` / `./postgres_logs` | Host bind mounts |
| `LOG_STATEMENT` | `none` | `none` \| `ddl` \| `mod` \| `all` |
| `LOG_MIN_DURATION` | `1000` | Log queries slower than N ms (`-1` disables) |

### A2A bridge — fallback handler selection and agent seeding

| Variable | Default | Purpose |
|---|---|---|
| `A2A_AI_AGENT_TYPE` | `hermes` | Handler shorthand: `hermes`, `core_engine`, `openclaw`, `goose`, `pi`, `omp`, or `llm` (maps to module/class via `AGENT_TYPE_MAP`) |
| `A2A_DEFAULT_AGENT_UUID` | `a2a-hermes-agent` | Agent used when a request targets none (env-var fallback for Config) |
| `A2A_HERMES_AGENT_UUID` | `a2a-hermes-agent` | Hermes agent UUID (seeded into `a2a_agents` by `scripts/seed_agents.py`) |
| `A2A_HERMES_AGENT_NAME` | `Hermes Agent` | Hermes agent display name |
| `A2A_HERMES_AGENT_TYPE` | `hermes` | Hermes agent type shorthand (maps to handler via `AGENT_TYPE_MAP`) |
| `A2A_OPENCLAW_AGENT_UUID` | `a2a-openclaw-agent` | OpenClaw agent UUID (seeded into `a2a_agents`) |
| `A2A_OPENCLAW_AGENT_NAME` | `OpenClaw Agent` | OpenClaw agent display name |
| `A2A_OPENCLAW_AGENT_TYPE` | `openclaw` | OpenClaw agent type shorthand |
| `A2A_GOOSE_AGENT_UUID` | `a2a-goose-agent` | goose agent UUID (seeded into `a2a_agents`) |
| `A2A_GOOSE_AGENT_NAME` | `Goose Agent` | goose agent display name |
| `A2A_GOOSE_AGENT_TYPE` | `goose` | goose agent type shorthand |
| `A2A_STREAM_TIMEOUT` | `120.0` | A2A-side stream timeout, seconds |
| `A2A_STREAMING_ENABLED` | `true` | Enable streaming via SSE |
| `A2A_SHOW_REASONING` | `true` | Stream model reasoning as tagged SSE chunks (`artifact.metadata.data_format = "reasoning"`), separate from the answer. Override per agent (agent metadata `show_reasoning`) or per request (`params.metadata.show_reasoning`); see [Reasoning](#reasoning) |

Config resolution priority (per-agent): **agent metadata (DB, seeded on
startup) > setting dict > Config class (env vars above)**. All five agent
records are auto-seeded — see
[Running several bridges side by side](#-running-several-bridges-side-by-side).

### Hermes bridge (a2a_protocol_plugin)

| Variable | Default | Purpose |
|---|---|---|
| `HERMES_API_URL` | `http://hermes:8642` | Hermes Agent API Server base URL |
| `HERMES_API_KEY` | — | Bearer token — must equal Hermes `API_SERVER_KEY` |
| `HERMES_MODEL` | `hermes-agent` | Model id passed to Hermes (dual role — see `.env.example`) |
| `HERMES_STREAM_TIMEOUT` | `300` | Hermes SSE stream timeout, seconds |

### Core Engine gateway bridge (a2a_protocol_plugin)

| Variable | Default | Purpose |
|---|---|---|
| `CORE_ENGINE_GRAPHQL_URL` | `http://localhost:8765` | Gateway GraphQL base URL for `ai_agent_core_engine` |
| `CORE_ENGINE_WS_URL` | `ws://localhost:8765` | Gateway WebSocket base URL for streaming |
| `CORE_ENGINE_TOKEN` | — | JWT token for gateway auth |
| `CORE_ENGINE_AGENT_UUID` | *(auto-mapped from `DEFAULT_AGENT_UUID`)* | `ai_agent_core_engine` agent UUID |
| `CORE_ENGINE_UPDATED_BY` | `a2a-daemon` | Audit user for core engine requests |
| `CORE_ENGINE_STREAM_TIMEOUT` | `120` | WebSocket stream timeout, seconds |

> This image does not bundle `ai_agent_core_engine`. Point the `CORE_ENGINE_*`
> vars at a running gateway + core engine instance to use this bridge.

### Bundled Hermes sibling (profile `hermes`)

| Variable | Default | Purpose |
|---|---|---|
| `HERMES_IMAGE` / `HERMES_TAG` | `nousresearch/hermes-agent` / `latest` | Image |
| `HERMES_CONTAINER_NAME` | `container-hermes` | Container name |
| `HERMES_COMMAND` | `gateway run` | Container command |
| `API_SERVER_ENABLED` | `true` | Enable the OpenAI-compatible API server |
| `API_SERVER_HOST` / `API_SERVER_PORT` | `0.0.0.0` / `8642` | API server bind |
| `API_SERVER_KEY` | — | API server bearer token (**= `HERMES_API_KEY`**) |
| `API_SERVER_CORS_ORIGINS` | `*` | CORS allow-list |
| `HERMES_MODEL_PROVIDER` | `anthropic` | Selects which provider key is used; set to `openai` for any OpenAI-compatible endpoint via `OPENAI_COMPAT_*` |
| `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` / `OPENROUTER_API_KEY` / `NOUS_API_KEY` | — | Provider keys |
| `OPENAI_BASE_URL` | — | Custom OpenAI-compatible base URL (when `HERMES_MODEL_PROVIDER=openai`); auto-mapped from `OPENAI_COMPAT_BASE_URL` if set |
| `HERMES_DASHBOARD` | `1` | Enable the web dashboard |
| `HERMES_DASHBOARD_HOST` / `HERMES_DASHBOARD_PORT` | `0.0.0.0` / `9119` | Dashboard bind |
| `HERMES_DASHBOARD_BASIC_AUTH_USERNAME` / `_PASSWORD` / `_SECRET` | — | Dashboard basic auth (**set these if the port is reachable**) |
| `HERMES_DATA_FOLDER` | `./www/hermes` | Host bind mount |
| `DOCKER_SOCK` | `/var/run/docker.sock` | Docker socket passed into the container |
| `HERMES_UID` / `HERMES_GID` | `1000` / `1000` | In-container user |
| `HERMES_SHM_SIZE` | `1g` | Shared memory size |
| `HERMES_MEMORY_LIMIT` / `HERMES_CPU_LIMIT` | `4G` / `2.0` | Resource limits |
| `TELEGRAM_BOT_TOKEN` / `DISCORD_BOT_TOKEN` / `SLACK_BOT_TOKEN` | — | Messaging gateway tokens (default profile only) |

### OpenClaw bridge (a2a_protocol_plugin)

| Variable | Default | Purpose |
|---|---|---|
| `OPENCLAW_API_URL` | `http://openclaw:18789` | OpenClaw Gateway base URL |
| `OPENCLAW_API_KEY` | — | Bearer token — must match `gateway.auth.token` in OpenClaw's own config |
| `OPENCLAW_AGENT_ID` | unset | Default OpenClaw agent id (empty = default agent) |
| `OPENCLAW_AGENT_SELECTOR` | `model` | `model` (model field) or `header` (`x-openclaw-agent-id`) |
| `OPENCLAW_STREAM_TIMEOUT` | `300` | OpenClaw SSE stream timeout, seconds |

### Bundled OpenClaw sibling (profile `openclaw`)

| Variable | Default | Purpose |
|---|---|---|
| `PIP_INDEX_URL` / `PYTHON` / `NODE_VERSION` | see `.env.example` | Build args for `./openclaw/Dockerfile` |
| `OPENCLAW_PORT` | `18789` | Published host port |
| `OPENCLAW_CONTAINER_NAME` | `container-openclaw` | Container name |
| `OPENCLAW_FOLDER` | `openclaw-data` | Named volume (or host path on Linux) for config/agents/sessions |
| `SSH_HOST_DIR` | `./.ssh` | Deploy key mounted into the container at runtime (same key the main gateway build uses) — see [Private repos over SSH](#-private-repos-over-ssh) |
| `OLLAMA_HOST` / `OLLAMA_API_KEY` | `https://ollama.com` / — | Ollama Cloud, used by OpenClaw for model serving |
| `OPENCLAW_MODEL_PROVIDER` | — | First-start auto-config provider: `openai_compat` (generic), `anthropic`, `openai`, `openrouter`, `gemini`, `mistral`, `moonshot`, `ollama`, `custom`, or empty for manual setup |
| `OPENCLAW_MODEL` | — | Default model id (e.g. `anthropic/claude-opus-4-8`); pins via `openclaw models set` after onboarding |
| `OPENCLAW_GATEWAY_TOKEN` | — | Pre-set the gateway auth token; set `OPENCLAW_API_KEY` to the same value to skip the post-start copy |
| `OPENCLAW_CUSTOM_BASE_URL` / `_API_KEY` / `_MODEL_ID` / `_PROVIDER_ID` / `_COMPATIBILITY` | — | Custom provider config (used when `OPENCLAW_MODEL_PROVIDER=custom`) |
| `GEMINI_API_KEY` / `MISTRAL_API_KEY` / `MOONSHOT_API_KEY` | — | Additional provider keys (shared with Hermes and goose where applicable) |

### Goose bridge (a2a_protocol_plugin)

The gateway side of the goose integration (`GooseAgentHandler`). It talks to
`goose serve` over ACP (Agent Client Protocol) at `/acp`. Design notes:
`a2a_protocol_plugin/docs/GOOSE_INTEGRATION_PLAN.md`.

| Variable | Default | Purpose |
|---|---|---|
| `GOOSE_API_URL` | `http://goose:3284` | Where the gateway reaches `goose serve`. Keep the bundled value when the `goose` profile is on; point it at your own server when it is off |
| `GOOSE_SECRET_KEY` | — | Sent as `X-Secret-Key` on every ACP request; **must equal** the goose server's `GOOSE_SERVER__SECRET_KEY` |
| `GOOSE_CWD` | `/workspace` | Working directory for new goose sessions (inside the goose container) |
| `GOOSE_MCP_SERVERS` | `[]` | Extra MCP servers passed to each new goose session (JSON array) |
| `GOOSE_PERMISSION_MODE` | `auto_allow` | How the bridge handles goose tool calls: `auto_allow` (run them — for sandboxed bundles), `deny` (goose asks for each one and the bridge rejects it), or `ask` (long-lived gateway only — the task goes to `INPUT_REQUIRED` until an `approval_response` arrives) |
| `GOOSE_STREAM_TIMEOUT` / `GOOSE_APPROVAL_TIMEOUT` | `300` / `120` | Turn timeout; how long `ask` waits before rejecting |

### Bundled Goose sibling (profile `goose`)

| Variable | Default | Purpose |
|---|---|---|
| `GOOSE_VERSION` | `1.53.0` | goose release installed by `./goose/Dockerfile`. Bump deliberately and re-run the live tests — goose's ACP-over-HTTP transport is still a draft |
| `GOOSE_PORT` | `3284` | Published host port for `goose serve` |
| `GOOSE_CONTAINER_NAME` | `container-goose` | Container name |
| `GOOSE_SERVER__SECRET_KEY` | generated on first start | goose server secret — **required** (goose 1.53 ignores `--dangerously-unauthenticated`). Set `GOOSE_SECRET_KEY` to the same value. If empty, the first start generates one, prints it, and saves it to `/root/.config/goose/server-secret.txt` in the `goose-data` volume |
| `GOOSE_MODEL_PROVIDER` | — | First-start provider setup: `openai_compat` (uses the shared `OPENAI_COMPAT_*`), `anthropic`, `openrouter`, `ollama`, `gemini`. Empty = configure manually with `docker exec -it container-goose goose configure` |
| `GOOSE_MODEL` | — | Default model id (goose also reads it at every start) |
| `GOOSE_MODE` | `auto` | goose's own tool-approval mode: `auto`, `approve`, `smart_approve`, `chat` |
| `GOOSE_DATA_FOLDER` / `GOOSE_SHARE_FOLDER` | `goose-data` / `goose-share` | Volumes for config + secret / sessions database |
| `GOOSE_WORKSPACE_FOLDER` | `./www/goose-workspace` | Host folder mounted at `/workspace` (the agent's working directory) |
| `EXTRA_GOOSE_SERVE_ARGS` | — | Extra `goose serve` flags, e.g. `--with-builtin memory` (`developer` is always loaded) |

### pi bridge (a2a_protocol_plugin)

The pi bridge forwards A2A tasks to the bundled pi sidecar, a Node service
that drives `pi --mode rpc` child processes over stdin/stdout JSONL (pi has
**no network server** — the sidecar is the HTTP+SSE boundary). Wire details
live in `handlers/pi_client.py`; design notes live in the plugin's
`docs/PI_INTEGRATION_PLAN.md` and `./pi/README.md`.

| Variable | Default | Purpose |
|---|---|---|
| `PI_API_URL` | `http://pi:3300` | Where the gateway reaches the pi sidecar. Keep the bundled value when the `pi` profile is on; point it at your own sidecar when it is off |
| `PI_SECRET_KEY` | — | Sent as `X-Secret-Key` on every request; **must equal** the sidecar's `PI_SIDECAR_SECRET_KEY` |
| `PI_CWD` | `/workspace` | Working directory for new pi sessions (inside the pi container) |
| `PI_SIDE_MODEL` | — | Default model as `provider/modelId` (e.g. `anthropic/claude-sonnet-4-5`); per-agent metadata `pi_model` overrides. Credentials are pi's own provider env vars (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, ... — pi docs `providers.md`); a custom OpenAI-compatible endpoint is configured via `PI_COMPAT_*` below. (`PI_SIDE_*`, not pi's own `PI_MODEL`/`PI_PROVIDER` — those names are exported by pi into its tool shells, and hosts that run pi locally carry them; see the spike note under the bundled section) |
| `PI_SIDE_THINKING` | — | Default thinking level (`off` … `max`); per-agent metadata `pi_thinking` overrides. Reasoning streams as tagged chunks (see [Reasoning](#reasoning)); `A2A_SHOW_REASONING` still applies |
| `PI_PERMISSION_MODE` | `auto_allow` | How the bridge answers pi **extension UI dialogs** (`auto_allow`: confirm + first select option, `deny`: cancel everything, `ask`: `INPUT_REQUIRED` until the user's `approval_response` — long-lived gateway). pi's built-in tools never ask by themselves — pair this with the bundled **tool-approval extension** (`PI_SIDE_APPROVE_TOOLS` below) to turn gated tool calls into dialogs |
| `PI_BUSY_BEHAVIOR` | `followUp` | What a second message does while pi is still streaming: `followUp` (queue until the agent stops), `steer` (deliver before the next LLM call), or `reject` |
| `PI_STREAM_TIMEOUT` / `PI_APPROVAL_TIMEOUT` | `300` / `120` | Turn timeout; how long `ask` waits before cancelling a dialog |

### Bundled pi sibling (profile `pi`)

| Variable | Default | Purpose |
|---|---|---|
| `PI_VERSION` | `1.4.0` | Pinned pi CLI release (npm `@earendil-works/pi-coding-agent`) installed by `./pi/Dockerfile`. Bump deliberately and re-run `tests/pi/*` — the RPC protocol is version-sensitive |
| `PI_PORT` | `3300` | Published host port for the sidecar |
| `PI_CONTAINER_NAME` | `container-pi` | Container name |
| `PI_SIDECAR_SECRET_KEY` | generated on first start | Sidecar shared secret — **required**. Set `PI_SECRET_KEY` to the same value. If empty, first start generates one, prints it, and saves it to `/data/server-secret.txt` in the `pi-data` volume |
| `PI_COMPAT_BASE_URL` / `PI_COMPAT_API_KEY` / `PI_COMPAT_MODEL` | — / — / `local-model` | First-start compatible-endpoint config (pi docs `models.md`): writes `/root/.pi/agent/models.json` targeting `PI_COMPAT_BASE_URL` (defaults to the shared `OPENAI_COMPAT_BASE_URL`) with `$PI_COMPAT_API_KEY` environment interpolation — use `PI_SIDE_MODEL=compat/<PI_COMPAT_MODEL>` |
| `PI_SIDE_PROVIDER` / `PI_SIDE_MODEL_ID` | — | Explicit provider/model override (falls back to `PI_SIDE_MODEL`'s `provider/` prefix) |
| `PI_SIDE_TOOLS` | — | Comma list for `pi --tools` (default: pi's own selection — `read`, `bash`, `edit`, `write`) |
| `PI_SIDE_EXTRA_ARGS` | — | Extra pi CLI flags per session, e.g. `--no-extensions --offline` |
| `PI_SIDE_APPROVE_TOOLS` | empty (passive) | The bundled **tool-approval extension** intercepts listed tools before pi runs them and opens a dialog answered by the bridge's `pi_permission_mode` — with `pi_permission_mode=ask` the task goes `INPUT_REQUIRED` until the user answers over SSE (`message/send` with `metadata.operation="approval_response"`, see `tests/pi/test_approval_live.py`). Tool names (`bash,edit,write`) or `*` for everything. A gated call with no UI fails closed |
| `PI_SIDE_APPROVE_TIMEOUT_MS` | unset | Optional fail-closed dialog timeout: pi auto-resolves an unanswered dialog with "no" after this long |
| `PI_SIDE_APPROVE` | `0` | `0` runs `--no-approve` (headless: ignore trust-gated project-local files); `1` keeps pi's project-trust gating |
| `PI_SIDE_OFFLINE` / `PI_SIDE_NO_EXTENSIONS` | `0` | Run `pi --offline` / `--no-extensions` for every session |

**pi sidecar P1 spike note (2026-10-25).** pi *exports* `PI_PROVIDER` and
`PI_MODEL` into the shells of its tool runs (pi docs
`environment-variables.md`), and dev hosts that run pi locally often already
carry them in the environment — compose host-env precedence would silently
feed them into the sidecar (verified: a resumed boot failed with
`Unknown provider "ollama-cloud"`). The sidecar therefore:
reads its spawn defaults from `PI_SIDE_*`, **strips**
`PI_MODEL`/`PI_PROVIDER`/`PI_THINKING`/`PI_TOOLS` from the pi child
environment, and persists each session's model in the resume index so
re-opened sessions boot with their own model. Provider credentials
(`ANTHROPIC_API_KEY`, ...) and `PI_COMPAT_*` (models.json interpolation)
still pass through.
| `PI_DATA_FOLDER` / `PI_AGENT_DIR_FOLDER` | `pi-data` / `pi-agent` | Volumes for sidecar state (secret, session files, resume index) / pi user config (`settings.json`, `models.json`) |
| `PI_WORKSPACE_FOLDER` | `./www/pi-workspace` | Host folder mounted at `/workspace`; shared projects are mounted separately at `/workspace/projects` using `PROJECTS_FOLDER` |

### omp bridge (a2a_protocol_plugin)

The omp bridge forwards A2A tasks to the bundled omp sidecar — the **same**
Node sidecar as pi, in its `omp` dialect — which drives `omp --mode rpc`
child processes over stdin/stdout JSONL (omp has **no network server** — the
sidecar is the HTTP+SSE boundary). The transport is shared with pi
(`handlers/pi_client.py`); design notes live in the plugin's
`docs/OMP_INTEGRATION_PLAN.md` and `./pi/README.md`.

| Variable | Default | Purpose |
|---|---|---|
| `OMP_API_URL` | `http://omp:3310` | Where the gateway reaches the omp sidecar. Keep the bundled value when the `omp` profile is on; point it at your own sidecar when it is off |
| `OMP_SECRET_KEY` | — | Sent as `X-Secret-Key` on every request; **must equal** the sidecar's `OMP_SIDECAR_SECRET_KEY` |
| `OMP_CWD` | `/workspace` | Working directory for new omp sessions (inside the omp container) |
| `OMP_SIDE_MODEL` | — | Default model as `provider/modelId` or an omp role (e.g. `slow`); per-agent metadata `omp_model` overrides. Credentials are omp's own provider env vars (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, ... — omp docs `models.md`); a custom OpenAI-compatible endpoint is configured via `OMP_COMPAT_*` below. (`OMP_SIDE_*`, not omp's own `OMP_*` names — the sidecar strips those from the spawned child) |
| `OMP_SIDE_THINKING` | — | Default thinking level (`inherit`, `off` … `max`); per-agent metadata `omp_thinking` overrides. Reasoning streams as tagged chunks (see [Reasoning](#reasoning)); `A2A_SHOW_REASONING` still applies |
| `OMP_PERMISSION_MODE` | `auto_allow` | How the bridge answers omp's **native approval dialogs** (`auto_allow`: pick the allow option, `deny`: pick the deny option, `ask`: `INPUT_REQUIRED` until the user's `approval_response` — long-lived gateway). The allow / deny option is matched by the labels in `omp_approval_allow_labels` / `omp_approval_deny_labels` or by the conventional words; a dialog whose options cannot be classified is cancelled (fail closed) |
| `OMP_BUSY_BEHAVIOR` | `followUp` | What a second message does while omp is still streaming: `followUp` (queue until the agent stops), `steer` (deliver before the next LLM call), or `reject` |
| `OMP_STREAM_TIMEOUT` / `OMP_APPROVAL_TIMEOUT` | `300` / `120` | Turn timeout; how long `ask` waits before cancelling a dialog |

### Bundled omp sibling (profile `omp`)

| Variable | Default | Purpose |
|---|---|---|
| `OMP_VERSION` | `18.18.2` | Pinned standalone omp release installed by `./pi/Dockerfile` (build arg `AGENT_DIALECT=omp`); the binary's SHA-256 is verified against the release's `SHA256SUMS.txt` at build time. Bump deliberately and re-run `tests/omp/*` — the RPC protocol is version-sensitive |
| `OMP_PORT` | `3310` | Published host port for the sidecar |
| `OMP_CONTAINER_NAME` | `container-omp` | Container name |
| `OMP_SIDECAR_SECRET_KEY` | generated on first start | Sidecar shared secret — **required**. Set `OMP_SECRET_KEY` to the same value. If empty, first start generates one, prints it, and saves it to `/data/server-secret.txt` in the `omp-data` volume |
| `OMP_COMPAT_BASE_URL` / `OMP_COMPAT_API_KEY` / `OMP_COMPAT_MODEL` | — / — / — | First-start compatible-endpoint config (omp docs `models.md`): writes `/root/.omp/agent/models.yml` with the provider `compat` (`api: openai-completions`) targeting `OMP_COMPAT_BASE_URL` (defaults to the shared `OPENAI_COMPAT_BASE_URL`) — use `OMP_SIDE_MODEL=compat/<OMP_COMPAT_MODEL>` |
| `OMP_SIDE_TOOLS` | — | Comma list of tools for the spawned omp process (e.g. `read,bash,edit,write`) |
| `OMP_SIDE_EXTRA_ARGS` | — | Extra omp CLI flags per session, e.g. `--no-title` |
| `OMP_SIDE_APPROVAL_MODE` | `always-ask` | omp's own tool-approval mode: `always-ask` (default), `always-ask-cached`, `write`, or `yolo`. With `yolo` no approval dialog is raised at all, so `omp_permission_mode` has no effect |
| `OMP_SIDE_NO_LSP` | `1` | `1` (default) skips the language-server startup in the container (`--no-lsp`) |
| `OMP_SIDE_MAX_COST` | — | Optional spend cap per spawned session, in USD (`--max-cost`) |
| `OMP_DATA_FOLDER` / `OMP_AGENT_DIR_FOLDER` | `omp-data` / `omp-agent` | Volumes for sidecar state (secret, session files, resume index) / omp user config (`models.yml`) |
| `OMP_WORKSPACE_FOLDER` | `./www/omp-workspace` | Host folder mounted at `/workspace`; shared projects are mounted separately at `/workspace/projects` using `PROJECTS_FOLDER` |

### Shared

| Variable | Default | Purpose |
|---|---|---|
| `PROJECTS_FOLDER` | `./www/projects` | Workspace bind-mounted into Hermes, OpenClaw, Goose, Pi and omp when bundled |
| `OLLAMA_API_KEY` / `OLLAMA_BASE_URL` / `OLLAMA_HOST` | — | Ollama Cloud, shared between Hermes (`OLLAMA_BASE_URL`), OpenClaw and goose (`OLLAMA_HOST`) |
| `OPENAI_COMPAT_BASE_URL` / `OPENAI_COMPAT_API_KEY` / `OPENAI_COMPAT_MODEL` | — | Generic OpenAI-compatible endpoint, shared between Hermes (`HERMES_MODEL_PROVIDER=openai`), OpenClaw (`OPENCLAW_MODEL_PROVIDER=openai_compat`), goose (`GOOSE_MODEL_PROVIDER=openai_compat`) and omp (`OMP_COMPAT_BASE_URL`, `OMP_COMPAT_API_KEY`, `OMP_COMPAT_MODEL`) |

### Scaling (`GATEWAY_WORKERS > 1`)

In-memory task state, rate-limit counters, and the SSE client registry are
**per-process**. With more than one worker, switch to shared backends
(`GATEWAY_TASK_BACKEND=dynamodb`, `GATEWAY_RATE_LIMIT_BACKEND=dynamodb`, plus
`region_name` / `aws_*` credentials) and use sticky sessions for SSE.

---

## 🧩 Adding more engine modules later

Two independent steps — routing registration, and making the module's code
importable — and only the second ever needs a rebuild.

**1. Register its routes** — drop a `*.yaml` file into `./addons/` (see
`addons/README.md`) with a module map (name, package, `routes:`, etc. — same
shape as `addons/a2a_protocol_plugin.yaml`, this image's own core module,
registered the identical drop-in way). At container startup this gets merged
into `routes.yaml`'s permanent `!include data/_addons_generated.yaml` line,
so `routes.yaml` itself never needs editing. A module that fails to import is
logged and skipped, not fatal — other modules keep working regardless.
Restart the container (`make restart`) — no rebuild.

**2. Make the module importable** — add its git+ssh line to
`requirements-modules.txt` (installed `--no-deps`) and its third-party deps
to `requirements.txt`, then `docker compose build`.

See `silvaengine_gateway`'s own packaged `routes.yaml` / `module_routes/*.yaml`
for reference fragments per engine (KGE, RFQ, MCP, AI agent core, ...).

---

## 🔀 Running several bridges side by side

All five agent bridges (Hermes, OpenClaw, goose, pi, omp) are auto-seeded into the
`a2a_agents` database table on container startup by `scripts/seed_agents.py`
(a supervisor program that runs once after the gateway is healthy). The
seeder reads the agent UUID, name, and type from `.env`:

| Var | Default | Purpose |
|---|---|---|
| `A2A_HERMES_AGENT_UUID` | `a2a-hermes-agent` | Hermes agent record UUID |
| `A2A_HERMES_AGENT_NAME` | `Hermes Agent` | Hermes agent display name |
| `A2A_HERMES_AGENT_TYPE` | `hermes` | Agent type shorthand (maps to handler via `AGENT_TYPE_MAP`) |
| `A2A_OPENCLAW_AGENT_UUID` | `a2a-openclaw-agent` | OpenClaw agent record UUID |
| `A2A_OPENCLAW_AGENT_NAME` | `OpenClaw Agent` | OpenClaw agent display name |
| `A2A_OPENCLAW_AGENT_TYPE` | `openclaw` | Agent type shorthand |
| `A2A_GOOSE_AGENT_UUID` | `a2a-goose-agent` | goose agent record UUID |
| `A2A_GOOSE_AGENT_NAME` | `Goose Agent` | goose agent display name |
| `A2A_GOOSE_AGENT_TYPE` | `goose` | Agent type shorthand |
| `A2A_PI_AGENT_UUID` | `a2a-pi-agent` | pi agent record UUID |
| `A2A_PI_AGENT_NAME` | `pi Agent` | pi agent display name |
| `A2A_PI_AGENT_TYPE` | `pi` | Agent type shorthand |
| `A2A_OMP_AGENT_UUID` | `a2a-omp-agent` | omp agent record UUID |
| `A2A_OMP_AGENT_NAME` | `omp Agent` | omp agent display name |
| `A2A_OMP_AGENT_TYPE` | `omp` | Agent type shorthand |

The seeder uses the `insertUpdateA2aAgent` GraphQL mutation (upsert), so it's
safe to run on every container start — existing records are updated, not
duplicated. The seeder stores `agent_type` in metadata, so handler
resolution works via `AGENT_TYPE_MAP` without explicit module/class fields.
`A2A_AI_AGENT_TYPE` / `A2A_DEFAULT_AGENT_UUID` remain as the env-var
fallback for `a2a_protocol_plugin`'s Config (used when no DB record matches).

### Project-specific agent registrations

Project agent systems own their registration seed/configuration. This gateway
seeds shared bridge records only and exposes `insertUpdateA2aAgent` for project
setup. Runtime handlers continue to accept per-agent metadata such as
`goose_cwd` and `goose_permission_mode`.

IO Operations Growth setup lives in
`io_operations_growth_agent_system/scripts/seed_a2a_agent.py` (preview by default,
`--apply` to upsert), with its `IOG_A2A_*` settings and operator procedure in
that repository's `.env.example` and `docs/A2A_REGISTRATION.md`. Its stable ID
remains `a2a-goose-iog-agent`; removal from this gateway's seed does not delete
an existing database registration. Run the project-owned setup when provisioning
a new environment. Move any local `A2A_GOOSE_IOG_*` overrides to the Agent System
configuration. Generic bridge registration and handler resolution stay here.

With several bridges bundled, requests route by `agent_uuid`:

- `agent_uuid: a2a-hermes-agent` → `HermesAgentHandler`
- `agent_uuid: a2a-openclaw-agent` → `OpenClawAgentHandler`
- `agent_uuid: a2a-goose-agent` → `GooseAgentHandler`
- `agent_uuid: a2a-pi-agent` → `PiAgentHandler`
- `agent_uuid: a2a-omp-agent` → `OmpAgentHandler`

No manual GraphQL mutation is needed — all records exist after `docker compose up -d`.
A record is seeded even when its sibling profile is off; requests to it then
fail until its `*_API_URL` points at a reachable server.

**Continuing a conversation (all bridges).** Send the reply's `contextId`
back as `message.contextId` on the next turn — the standard A2A way. A
client-chosen `metadata.thread_uuid` sent on every turn also works (the
`test_chatbot.py` scripts do this), and then the reply's `contextId` is that
`thread_uuid`. Hermes and OpenClaw reload the stored history for that
conversation; goose and the core engine keep history themselves, and the
gateway maps the conversation to their own session/thread per tenant
(`Part-Id`), so the same id under another tenant starts a new conversation
instead of resuming someone else's. The pi and omp sidecars keep the history
in their own session file — the gateway maps the conversation key to a sidecar
session id per tenant, exactly like the pi bridge does.

---

## 📡 Using the A2A surface

### 1. Get a token

```bash
TOKEN=$(curl -s -X POST http://localhost:8765/auth/token \
  -d "username=admin&password=$ADMIN_PASSWORD" \
  | python -c "import sys,json;print(json.load(sys.stdin)['access_token'])")

curl -H "Authorization: Bearer $TOKEN" http://localhost:8765/me
```

Tokens expire after `ACCESS_TOKEN_EXP` minutes. For long-lived automation, set
`ADMIN_STATIC_TOKEN` in `.env` and use it directly. The claim set the test
helpers mint is `{username, role, perm, iat}` signed HS256 with `JWT_SECRET_KEY`
— see `mint_jwt()` in [tests/a2a_test_utils.py](tests/a2a_test_utils.py).

### 2. Every request needs `Part-Id`

```
Authorization: Bearer <jwt>       (except the agent card and /health)
Part-Id: default                  (always — including the agent card)
Content-Type: application/json
```

### 3. JSON-RPC methods

`POST /{ep}/a2a` with a standard JSON-RPC 2.0 envelope
(`{"jsonrpc":"2.0","id":…,"method":…,"params":…}`):

| Method | `params` | Returns |
|---|---|---|
| `message/send` | `{message, metadata}` | Task result incl. reply parts + status |
| `tasks/get` | `{id, metadata:{agent_uuid}}` | Task record + status |
| `tasks/list` | `{metadata:{agent_uuid}}` | `{tasks: [...]}` |
| `tasks/cancel` | `{id, metadata:{agent_uuid}}` | Task in `CANCELED` state (or an error if it already finished) |

The `message/send` params shape used by the harnesses:

```json
{
  "message": {
    "role": "ROLE_USER",
    "parts": [{ "text": "Say hello from A2A" }]
  },
  "metadata": {
    "operation": "task_execution",
    "agent_uuid": "a2a-hermes-agent",
    "stream": true,
    "task_data": { "task_id": "my-task-001", "task_type": "hermes_test" },
    "system_prompt": "You are a concise assistant.",
    "conversation_history": []
  }
}
```

| `metadata` key | Required | Meaning |
|---|---|---|
| `operation` | ✅ | `task_execution` for agent runs |
| `agent_uuid` | ✅ | Target agent; defaults to `A2A_DEFAULT_AGENT_UUID` |
| `stream` | — | `true` broadcasts token chunks to `/{ep}/a2a_sse` |
| `task_data.task_id` | — | Caller-supplied id; used by `tasks/get` / `tasks/cancel` |
| `task_data.task_type` | — | Free-form label for grouping |
| `system_prompt` | — | Per-request system prompt |
| `conversation_history` | — | Prior turns for multi-turn context |

Full worked example (Hermes agent; swap `agent_uuid` for `a2a-openclaw-agent`
to hit OpenClaw once registered):

```bash
curl -X POST http://localhost:8765/a2a/a2a \
  -H "Authorization: Bearer $TOKEN" \
  -H "Part-Id: default" \
  -H "Content-Type: application/json" \
  -d '{
    "jsonrpc": "2.0",
    "id": "1",
    "method": "message/send",
    "params": {
      "message": {"role": "ROLE_USER", "parts": [{"text": "Hello from A2A"}]},
      "metadata": {"operation": "task_execution", "agent_uuid": "a2a-hermes-agent", "stream": false}
    }
  }'
```

### 4. Agent Card discovery (public)

```bash
curl -H "Part-Id: default" \
  http://localhost:8765/a2a/.well-known/agent-card.json
```

No `Authorization` needed — but `Part-Id` still is, since the card is resolved
per partition.

### 5. A2A core GraphQL

```bash
curl -X POST http://localhost:8765/a2a/a2a_core_graphql \
  -H "Authorization: Bearer $TOKEN" \
  -H "Part-Id: default" \
  -H "Content-Type: application/json" \
  -d '{"query": "{ ping }"}'
```

This is where agents, tasks, messages and settings are managed as records
(as opposed to the JSON-RPC protocol surface, which executes them) — including
registering a second agent to reach the other bridge (see
[Running several bridges side by side](#-running-several-bridges-side-by-side)).

### 6. SSE streaming

```bash
# Subscribe first (long-lived), then send with "stream": true from another shell
curl -N -H "Authorization: Bearer $TOKEN" \
  -H "Part-Id: default" \
  http://localhost:8765/a2a/a2a_sse
```

The stream is **per partition**, not per task — every task in
`{ep}#{Part-Id}` broadcasts to all subscribers of that partition. Order of
operations matters: connect the listener *before* sending, or early token
chunks are missed. `POST /{ep}/a2a_sse` sends a JSON-RPC message and pushes the
result to connected clients in one call.

Responses may arrive wrapped in an API-Gateway-style envelope
(`{"body": "<json string>"}`); `unwrap_response()` in
[tests/a2a_test_utils.py](tests/a2a_test_utils.py) handles both forms.

### Reasoning

When the model reasons, the gateway streams that reasoning as its own SSE
chunks, tagged `artifact.metadata.data_format = "reasoning"` (core-engine
frames carry an `rs#` marker instead). It is never part of the answer text;
the final reply carries it separately as `metadata.reasoning`.

| Bridge | Source of reasoning |
|---|---|
| goose | `agent_thought_chunk` updates |
| pi | `message_update` → `assistantMessageEvent.thinking_delta` (full `thinking_end` / `message_end` copies are never re-emitted) |
| omp | `message_update` → `assistantMessageEvent.thinking_delta` (same shape as pi; the full `thinking_end` / `message_end` copies are never re-emitted) |
| Hermes | `reasoning.delta` events (a `reasoning.available` that only repeats the answer is dropped) |
| OpenClaw | `delta.reasoning_content` / `delta.reasoning` — OpenClaw sends none today |
| core engine | `rs#`-tagged frames from the LLM handler (enable with the agent's model `thinking` / `reasoning` setting) |

It is **on by default**. Turn it off globally with `A2A_SHOW_REASONING=false`,
per agent with `show_reasoning: false` in the agent metadata, or per request
with `params.metadata.show_reasoning: false`; the request wins over the agent,
the agent over the global setting. When off, reasoning is neither streamed nor
returned. Whether a backend produces reasoning at all is its own setting
(e.g. Hermes `show_reasoning` / `reasoning_effort`).

The test scripts print reasoning in tagged sections
(`>>> REASONING START` … `<<< REASONING END`, then `>>> RESPONSE START` …
`<<< RESPONSE END`), like `silvaengine_gateway`'s `chat_websocket.py`;
pass `--hide-reasoning` to send `show_reasoning: false`.

---

## 🗄️ Persistence & multi-tenancy

`a2a_protocol_plugin` uses **literal, unprefixed** table names:

| Table | Holds |
|---|---|
| `a2a_agents` | Agent records + per-agent handler/model metadata |
| `a2a_tasks` | Task lifecycle + status |
| `a2a_messages` | Message turns per task |
| `a2a_settings` | Per-partition setting dicts |

Because the names are unprefixed, **do not share `PG_DB` with another module
that uses the same names.**

Tenant isolation uses PostgreSQL **row-level security**: the session variable
`app.tenant_id` is set to the request's `partition_key`
(`"{endpoint_id}#{Part-Id}"`), and RLS policies scope every query to it. Tables
and policies are created automatically on gateway startup when
`initialize_tables=1`.

To inspect state directly:

```bash
docker exec -it a2a-postgres psql -U silvaengine -d silvaengine -c "\dt"
docker exec -it a2a-postgres psql -U silvaengine -d silvaengine \
  -c "SELECT partition_key, count(*) FROM a2a_tasks GROUP BY 1;"
```

---

## 🧱 Image internals

| Aspect | Detail |
|---|---|
| Base | `python:3.12-slim` (gateway); `almalinux/10-base` (openclaw sibling) |
| Package manager | [`uv`](https://astral.sh/uv), venv at `/opt/venv` (first on `PATH`) |
| System packages | `supervisor`, `curl`, `git`, `openssh-client` |
| Process manager | supervisor (`nodaemon`), single program `silvaengine-gateway` |
| Container entrypoint | `docker-entrypoint.sh` — merges `./addons/` into `data/_addons_generated.yaml`, then execs supervisord (see [Adding more engine modules later](#-adding-more-engine-modules-later)) |
| Gateway process | `/opt/venv/bin/python -m silvaengine_gateway`, `cwd=/app` |
| Runtime user | `gateway` (uid 1000); supervisor starts as root and drops privileges |
| Baked env | `db_backend=postgresql`, `GATEWAY_ROUTES_CONFIG_PATH=/app/routes.yaml` |
| Logs | `/var/log/supervisor/silvaengine-gateway.log`, 50 MB × 10 backups, stderr merged |
| Restart policy | supervisor `autorestart=true`, `startsecs=10`, `stopwaitsecs=30` |

The module is invoked with `-m` rather than the packaged `silvaengine-gateway`
console script: that entry point points at `__main__:main`, which does not
exist — the module's `if __name__ == "__main__"` block is what calls
`run_gateway()`.

### Why two requirements files

`requirements.txt` installs the third-party stack (FastAPI, uvicorn, httpx,
graphene, a2a-sdk, SQLAlchemy + psycopg2, pynamodb, …) **and** the shared
SilvaEngine libraries from git over SSH. Ordering there is load-bearing:
`silvaengine_constants` must come first because `silvaengine_utility` imports it
at module load without declaring it as a dependency.

`requirements-modules.txt` then installs `silvaengine_gateway`,
`a2a_protocol_plugin`, and `silvaengine_daemon` with `--no-deps`, also over
git+ssh: `silvaengine_gateway`'s metadata declares sibling engines by bare
name (`knowledge_graph_engine`, `rfq_engine`, `mcp-daemon-engine`,
`ai_coordination_engine`) that are not on PyPI and are intentionally absent
from this A2A-only image, and `silvaengine_daemon`'s own declared deps
(`silvaengine-utility`, `silvaengine-dynamodb-base`) are the same kind of
bare private-repo name — already satisfied above.

---

## 🛠️ Make targets

| Target | Action |
|---|---|
| `make build` | Build the image |
| `make up` | Start the stack (detached) |
| `make dev` | Build + run in foreground with logs |
| `make down` | Stop & remove containers |
| `make logs` | Tail combined logs |
| `make gateway-logs` | Tail the gateway process log (supervisor) |
| `make status` | Supervisor process status |
| `make restart` | Restart the gateway process (no rebuild) |
| `make shell` | Shell into the gateway container |
| `make health` | Curl `/health` |
| `make clean` | Down + drop volumes & dangling images |
| `make rebuild` | clean → build → up |
| `make hermes-up` / `make hermes-down` | Start/stop the bundled Hermes sibling |
| `make openclaw-up` / `make openclaw-down` | Start/stop the bundled OpenClaw sibling |
| `make goose-up` / `make goose-down` | Start/stop the bundled goose sibling |
| `make goose-actor-test` | Authenticated actor-attribution E2E (`tests/goose/test_actor_attribution_live.py`) — two actors in one tenant + the same actor identity in a second tenant |
| `make goose-chat` | Interactive chatbot through the goose bridge (`tests/goose/test_chatbot.py`) |
| `make pi-up` / `make pi-down` | Start/stop the bundled pi sidecar sibling |
| `make pi-test` | Run the pi live E2E suite (`tests/pi/test_gateway_live.py`) |
| `make pi-chat` | Interactive chatbot through the pi bridge (`tests/pi/test_chatbot.py`) |
| `make omp-up` / `make omp-down` | Start/stop the bundled omp sidecar sibling |
| `make omp-test` | Run the omp live E2E suite (`tests/omp/test_gateway_live.py`) |
| `make omp-chat` | Interactive chatbot through the omp bridge (`tests/omp/test_chatbot.py`) |
| `make postgres-up` / `make postgres-down` | Start/stop the bundled PostgreSQL sibling |

**Make does not read `.env`.** Two variables are declared with `?=` defaults and
can be overridden from the environment:

```bash
A2A_GATEWAY_CONTAINER_NAME=my-gateway make shell    # default: a2a-gateway
CONTAINER_PORT=9000 make health                     # default: 8765
```

If you changed either value in `.env`, export it (or pass it inline as above)
before running the container-exec targets. Everything that shells out to
`docker compose` picks up `.env` normally — only the `docker exec` and `curl`
targets need this.

---

## 🧪 Test scripts

Standalone Python examination harnesses (only dependency: `requests`), organized
by bridge under [`tests/`](tests):

```text
tests/
├── a2a_test_utils.py     # shared helpers — not run directly
├── hermes/                # test_hello.py, test_hello_sse.py, test_gateway_live.py,
│                          # test_sse_live.py, test_chatbot.py
├── openclaw/              # same five scripts, OpenClaw bridge
├── goose/                 # same five scripts, goose bridge
├── pi/                    # same five scripts + the P1 protocol spike, pi bridge
└── omp/                   # same five scripts + the omp protocol spike, omp bridge
```

Each script resolves `.env` from the repo root regardless of your current
directory (path resolution is anchored to `__file__`, not the shell's cwd),
and adds `tests/` to `sys.path` at import time to reach the shared
`a2a_test_utils.py` — no `PYTHONPATH` setup needed. Run them from anywhere,
though the repo root is the natural place, after `docker compose up`.

```bash
pip install requests
```

| Script | Bridge | Kind | What it does |
|---|---|---|---|
| [tests/hermes/test_hello.py](tests/hermes/test_hello.py) | Hermes | smoke | Non-streaming `message/send`, prints the reply |
| [tests/hermes/test_hello_sse.py](tests/hermes/test_hello_sse.py) | Hermes | smoke | One prompt streamed back over SSE |
| [tests/hermes/test_gateway_live.py](tests/hermes/test_gateway_live.py) | Hermes | E2E suite | 9 checks: Hermes health, gateway health, agent card, GraphQL ping, `message/send`, `tasks/get`, `tasks/list`, `tasks/cancel`, failure path |
| [tests/hermes/test_sse_live.py](tests/hermes/test_sse_live.py) | Hermes | E2E suite | 6 checks: health ×2, SSE connect, live token chunks, `COMPLETED` status, HTTP fallback |
| [tests/hermes/test_chatbot.py](tests/hermes/test_chatbot.py) | Hermes | interactive | REPL against the A2A surface with live SSE streaming |
| [tests/openclaw/test_hello.py](tests/openclaw/test_hello.py) | OpenClaw | smoke | Non-streaming `message/send`, prints the reply |
| [tests/openclaw/test_hello_sse.py](tests/openclaw/test_hello_sse.py) | OpenClaw | smoke | One prompt streamed back over SSE |
| [tests/openclaw/test_gateway_live.py](tests/openclaw/test_gateway_live.py) | OpenClaw | E2E suite | Same shape as the Hermes suite, plus direct `/v1/models` and `/v1/chat/completions` probes |
| [tests/openclaw/test_sse_live.py](tests/openclaw/test_sse_live.py) | OpenClaw | E2E suite | SSE streaming pipeline, OpenClaw |
| [tests/openclaw/test_chatbot.py](tests/openclaw/test_chatbot.py) | OpenClaw | interactive | REPL against the A2A surface with live SSE streaming |
| [tests/goose/test_hello.py](tests/goose/test_hello.py) | goose | smoke | Non-streaming `message/send`, prints the reply |
| [tests/goose/test_hello_sse.py](tests/goose/test_hello_sse.py) | goose | smoke | One prompt streamed back over SSE |
| [tests/goose/test_gateway_live.py](tests/goose/test_gateway_live.py) | goose | E2E suite | Same nine steps as the Hermes suite; step 01 probes goose with an ACP `initialize` on `/acp` |
| [tests/goose/test_actor_attribution_live.py](tests/goose/test_actor_attribution_live.py) | goose | E2E suite | Authenticated actor-attribution: two actors in one tenant + the same actor identity in a second tenant; own-conversation discovery, transcript scoping, spoofing/foreign-actor denials, tenant isolation ([docs/ACTOR_ATTRIBUTION_TESTING.md](docs/ACTOR_ATTRIBUTION_TESTING.md)) |
| [tests/goose/test_chatbot.py](tests/goose/test_chatbot.py) | goose | interactive | REPL against the A2A surface with live SSE streaming |
| [tests/pi/test_hello.py](tests/pi/test_hello.py) | pi | smoke | Non-streaming hello through the pi bridge |
| [tests/pi/test_hello_sse.py](tests/pi/test_hello_sse.py) | pi | smoke | One-shot streamed hello |
| [tests/pi/test_gateway_live.py](tests/pi/test_gateway_live.py) | pi | E2E suite | Same nine steps as the Hermes suite; step 01 probes the sidecar `GET /health` |
| [tests/pi/test_sse_live.py](tests/pi/test_sse_live.py) | pi | E2E suite | 7 checks: the Hermes SSE checks plus a direct sidecar SSE prompt and a reasoning check |
| [tests/pi/test_chatbot.py](tests/pi/test_chatbot.py) | pi | interactive | REPL against the A2A surface with live SSE streaming |
| [tests/pi/test_spike_protocol.py](tests/pi/test_spike_protocol.py) | pi | P1 spike | Drives the sidecar directly (health, sessions, prompts, thinking, tool call, 409/followUp, abort, resume) and captures a transcript (`--out`); the acceptance evidence for the pinned pi version |
| [tests/omp/test_hello.py](tests/omp/test_hello.py) | omp | smoke | Non-streaming hello through the omp bridge |
| [tests/omp/test_hello_sse.py](tests/omp/test_hello_sse.py) | omp | smoke | One-shot streamed hello |
| [tests/omp/test_gateway_live.py](tests/omp/test_gateway_live.py) | omp | E2E suite | Same nine steps as the Hermes suite; step 01 probes the sidecar `GET /health` |
| [tests/omp/test_sse_live.py](tests/omp/test_sse_live.py) | omp | E2E suite | 7 checks: the Hermes SSE checks plus a direct sidecar SSE prompt and a reasoning check |
| [tests/omp/test_chatbot.py](tests/omp/test_chatbot.py) | omp | interactive | REPL against the A2A surface with live SSE streaming |
| [tests/omp/test_spike_protocol.py](tests/omp/test_spike_protocol.py) | omp | O1 spike | Drives the sidecar directly (health, sessions, prompts, thinking, tool call, 409/followUp, abort, resume) and captures a transcript (`--out`); the acceptance evidence for the pinned omp version |
| [tests/a2a_test_utils.py](tests/a2a_test_utils.py) | all | library | Shared helpers — not run directly |


```bash
python tests/hermes/test_hello.py
python tests/openclaw/test_hello.py
python tests/goose/test_hello.py
python tests/pi/test_hello.py
python tests/omp/test_hello.py
# ...and so on for whichever bridge(s) you have bundled
```

All non-interactive scripts print PASS/FAIL per step and **exit non-zero on
failure**, so they work as CI gates.

For immediate-return A2A tasks, result recovery, SSE reconnect, deadlines, and
cross-bridge Docker acceptance, see the [long-running task test plan](docs/LONG_RUNNING_TASKS_TEST_PLAN.md).

### Flags

| Flag | Scripts | Purpose |
|---|---|---|
| `--gateway-url` | all | Override `http://127.0.0.1:$CONTAINER_PORT` |
| `--hermes-url` | hermes scripts | Override the host-reachable Hermes URL used for health checks |
| `--openclaw-url` | openclaw scripts | Override the host-reachable OpenClaw URL used for health checks |
| `--goose-url` | goose scripts | Override the host-reachable goose URL used for the ACP probes |
| `--pi-url` | pi scripts | Override the host-reachable pi sidecar URL used for the `/health` probe |
| `--omp-url` | omp scripts | Override the host-reachable omp sidecar URL used for the `/health` probe |
| `--token` | all | Use a pre-minted JWT instead of resolving one |
| `--endpoint-id` | all | Default `a2a` |
| `--part-id` | all | Default `default` |
| `--agent-uuid` | all | Default `$A2A_DEFAULT_AGENT_UUID` — pass explicitly when testing the non-default bridge (see [side by side](#-running-several-bridges-side-by-side)) |
| `--prompt` | all but chatbot | Override the test prompt |
| `--no-health` | hello, hello_sse, sse_live, chatbot | Skip the pre-flight health probes |
| `--timeout` | hello (300), hello_sse (200), sse_live (200) | Seconds to wait for a reply |
| `--system` | chatbot | System prompt for the session |
| `--no-sse` | chatbot | HTTP-only mode, no streaming |
| `--skip-cancel` | gateway_live | Skip step 08 (`tasks/cancel`) |
| `--hide-reasoning` | hello_sse, sse_live, chatbot | Send `metadata.show_reasoning=false`; without it, reasoning prints in tagged `REASONING` sections (see [Reasoning](#reasoning)) |

### How they resolve config

- **Gateway URL** — `http://127.0.0.1:$CONTAINER_PORT`.
- **Token** — `--token` → `ADMIN_STATIC_TOKEN` → an HS256 JWT minted from
  `JWT_SECRET_KEY` with stdlib HMAC. A non-HS256 `JWT_ALGORITHM` is not
  supported by the minter; pass `--token` or set `ADMIN_STATIC_TOKEN`.
- **Hermes / OpenClaw / goose / omp URL** — `HERMES_API_URL` /
  `OPENCLAW_API_URL` / `GOOSE_API_URL` / `OMP_API_URL` are the *in-container*
  addresses (e.g. `http://hermes:8642`), which the host cannot resolve. The
  helpers detect a bare service-name host and swap in
  `127.0.0.1:$HERMES_GATEWAY_PORT` / `127.0.0.1:$OPENCLAW_PORT` /
  `127.0.0.1:$GOOSE_PORT` / `127.0.0.1:$OMP_PORT` for health checks. The goose
  probes send `GOOSE_SECRET_KEY`, the omp probes `OMP_SECRET_KEY`. Actual A2A
  traffic still goes through the gateway.
- **`.env` parsing** — the loader strips ` #` inline comments (unlike compose),
  so a mis-formatted line may work in the tests and still break the container.

---

## 🔧 Operations

### Common commands

```bash
# Stop and remove all containers (bind-mounted data survives):
docker compose down

# Recreate the gateway after editing .env (picks up new env values):
docker compose up -d --force-recreate a2a-gateway

# Apply a routes.yaml edit (no rebuild — the file is bind-mounted):
make restart

# Start / stop a single sibling without touching the gateway:
make hermes-up      /  make hermes-down
make openclaw-up    /  make openclaw-down
make goose-up       /  make goose-down
make pi-up          /  make pi-down
make omp-up         /  make omp-down
make postgres-up    /  make postgres-down

# Tail logs for one service:
docker compose logs -f a2a-gateway
docker compose logs -f hermes
docker compose logs -f openclaw
docker compose logs -f goose
docker compose logs -f pi
docker compose logs -f omp
docker compose logs -f postgres

# Full clean rebuild (drops volumes + dangling images):
make rebuild
```

### After an upstream change (re-pull the git modules)

Because `silvaengine_gateway` / `a2a_protocol_plugin` / `silvaengine_daemon`
are pip-installed from git at build time, Docker reuses the cached install
layer unless something tells it to re-clone. Change the `MODULE_STAMP` build
arg (any new value; the plugin commit sha is a good choice) to rebuild only
that layer:

```bash
MODULE_STAMP=<plugin-commit-sha> docker compose build a2a-gateway
docker compose up -d --force-recreate a2a-gateway
```

`docker compose build --no-cache` also works but rebuilds every layer.

There is no version pinning — `@main` is a moving target, so two builds on
different days can produce different images. Pin a tag or commit in
`requirements-modules.txt` if you need reproducibility.

### Resetting state

```bash
docker compose down
rm -rf postgres_data/* postgres_logs/* data/* logs/*
docker compose up -d          # initialize_tables=1 recreates tables + RLS
```

---

## 🔒 Security notes

- **Change the defaults.** `JWT_SECRET_KEY=change-me-in-production`,
  `ADMIN_PASSWORD=change-me`, and `PG_PASSWORD=silvaengine` (also the
  bundled Postgres bootstrap password) in `.env.example` are placeholders,
  not secrets.
- **`.env` is gitignored**; `.env.example` is committed. Never put real values
  in the template.
- **`.ssh/` is gitignored** except `.gitkeep` and `config.example` — never
  commit a real deploy key. The key material ends up baked into the built
  image (not just the build cache) — treat the image itself as something
  with SSH access to the ideabosque repos it clones (don't push it to a
  public registry). See [Private repos over SSH](#-private-repos-over-ssh).
- **The gateway runs as non-root** (`gateway`, uid 1000).
- **CORS**: `GATEWAY_CORS_ORIGINS=*` allows any origin *without* credentials.
  Wildcard and credentials are mutually exclusive per spec — set an explicit
  list if you need cookies/credentials.
- **The bundled Hermes mounts the host Docker socket** (`/var/run/docker.sock`).
  That is effectively root on the host for anything inside that container. Only
  run the `hermes` profile on a host you control, and remove the mount if the
  agent does not need to launch containers.
- **The Hermes dashboard defaults to enabled** (`HERMES_DASHBOARD=1`) on port
  `9119` with **empty basic-auth credentials**. Set
  `HERMES_DASHBOARD_BASIC_AUTH_*` or bind the port to localhost before exposing
  the host.
- **Postgres publishes `5432` to the host** by default. Change `POSTGRES_PORT`
  or drop the port mapping on a shared machine.
- **goose runs tools for real.** With the default `GOOSE_MODE=auto` and
  `GOOSE_PERMISSION_MODE=auto_allow`, the goose agent runs shell commands and
  edits files without asking. Its reach is the goose container plus
  `./www/goose-workspace`; keep it that way (no extra host mounts). If A2A
  callers are not trusted, use `GOOSE_PERMISSION_MODE=deny` (every tool call
  is rejected) or goose's own `GOOSE_MODE=chat` (no tools at all).
- **goose publishes `3284` to the host**, protected only by
  `GOOSE_SERVER__SECRET_KEY`. Use a long random secret, and drop the port
  mapping if nothing outside the compose network needs it. The secret is also
  stored in plain text in the `goose-data` volume (`server-secret.txt`).
- **omp runs tools for real, and asks first.** With the default
  `OMP_SIDE_APPROVAL_MODE=always-ask`, every gated tool call raises an approval
  dialog that the bridge answers per `OMP_PERMISSION_MODE` — `auto_allow`
  approves it. Its reach is the omp container plus `./www/omp-workspace`; keep
  it that way (no extra host mounts). With `OMP_SIDE_APPROVAL_MODE=yolo` no
  dialog is raised at all, so `OMP_PERMISSION_MODE` has no effect and every
  tool (including `bash`, `eval` and the browser) runs unattended.
- **omp publishes `3310` to the host**, protected only by
  `OMP_SIDECAR_SECRET_KEY`. Use a long random secret, and drop the port
  mapping if nothing outside the compose network needs it. The secret is also
  stored in plain text in the `omp-data` volume (`server-secret.txt`).
- **RLS is the tenant boundary.** A caller that can set an arbitrary `Part-Id`
  reads that partition's data — treat `Part-Id` as authorization-relevant input
  in any front-end you put in front of this.

---

## ⚠️ Known limitations

- **`tasks/list` via JSON-RPC returns `{}`** (empty). The underlying GraphQL
  `a2aTaskList` query works (verified returning tasks), but the A2A SDK's
  `on_list_tasks` → `ListTasksResponse` path needs the right `ListTasksRequest`
  params (e.g. `contextId`). `tasks/get` (single task) and `message/send` /
  `message/stream` work fully. For a full listing, query
  `POST /{ep}/a2a_core_graphql` with `query { a2aTaskList(limit: N) { a2aTaskList { taskId status } total } }`.
- **`GATEWAY_WORKERS > 1` breaks streaming and rate limiting** unless shared
  backends and sticky sessions are configured — task state, rate counters, and
  the SSE registry are per-process.
- **SSE is per-partition, not per-task.** All subscribers of `{ep}#{Part-Id}`
  see every task's events for that partition.
- **Compose `env_file` does not strip inline comments** — see the warning in
  [Editing `.env`](#️-editing-env-read-this-first). The test scripts' own loader
  *does*, so a bad line can pass a test and still break the container.
- **Module versions are unpinned** (`@main`); builds are not reproducible
  across time. After an upstream change, rebuild with a new `MODULE_STAMP`
  (or `--no-cache`) to re-pull.
- **Only one bridge is the env-var fallback default at a time.** Requests that
  name no agent go to `A2A_DEFAULT_AGENT_UUID`; address the other bridges by
  their seeded `agent_uuid` (see
  [side by side](#-running-several-bridges-side-by-side)).
- **goose: `GOOSE_PERMISSION_MODE=ask` needs a long-lived gateway process.**
  The pending approval lives in the process holding the goose stream, so it
  does not work under serverless dispatch.
- **goose: a cancel that arrives before goose starts the run is a no-op**, and
  a new message while a goose run is still active cancels that run first.
- **goose's ACP-over-HTTP transport is a draft.** The bridge is verified
  against goose 1.53.0 only; re-run `make goose-test` after bumping
  `GOOSE_VERSION`.
- **omp: `OMP_PERMISSION_MODE=ask` needs a long-lived gateway process.** The
  pending approval lives in the process holding the omp stream, so it does not
  work under serverless dispatch.
- **omp's bridge is verified against omp 18.18.2 only** (unit and executor
  suites plus the O1 spike transcript). The live end-to-end run is still open —
  re-run `make omp-test` after bumping `OMP_VERSION`.

---

## 💡 Troubleshooting

| Symptom | Resolution |
|---|---|
| Build fails cloning the git modules | Check `./.ssh` has a valid deploy key with read access to the ideabosque repos (see [Private repos over SSH](#-private-repos-over-ssh)), and that outbound network / proxy access to `github.com:22` works. |
| `Permission denied (publickey)` during build | The deploy key in `./.ssh` isn't authorized for the repo, or ssh picked the wrong key — add `./.ssh/config` (from `config.example`) pointing `IdentityFile` at the right key. |
| Gateway unhealthy / restarts | `make gateway-logs`; check `HERMES_API_URL` / `HERMES_API_KEY`, `OPENCLAW_API_URL` / `OPENCLAW_API_KEY`, and the `PG_*` credentials. |
| `401 Unauthorized` | Get a fresh token via `POST /auth/token` (they expire after `ACCESS_TOKEN_EXP` minutes); check `JWT_SECRET_KEY` / Cognito settings. |
| Auth works in test scripts but not curl | The scripts fall back to a minted JWT from `JWT_SECRET_KEY`; your curl token may just be expired. |
| A2A tasks hang or error (Hermes) | Confirm Hermes is reachable from the gateway (`HERMES_API_URL`) and `API_SERVER_KEY` matches `HERMES_API_KEY` exactly — including no trailing inline comment. |
| A2A tasks hang or error (OpenClaw) | Confirm OpenClaw is reachable (`OPENCLAW_API_URL`) and `OPENCLAW_API_KEY` matches its `gateway.auth.token` — see [Step 6](#step-6--openclaw-setup). |
| goose task fails with "HTTP 401" / authentication | `GOOSE_SECRET_KEY` (gateway) ≠ `GOOSE_SERVER__SECRET_KEY` (goose). If you let goose generate it, read it with `docker exec container-goose cat /root/.config/goose/server-secret.txt`, set both vars, and recreate the gateway. |
| goose replies are empty or the model errors | No provider configured: set `GOOSE_MODEL_PROVIDER` + its key before the **first** start, or run `docker exec -it container-goose goose configure`. Provider setup is skipped once `config.yaml` exists in `goose-data`. |
| omp task fails with "HTTP 401" / authentication | `OMP_SECRET_KEY` (gateway) ≠ `OMP_SIDECAR_SECRET_KEY` (omp). If you let the sidecar generate it, read it with `docker exec container-omp cat /data/server-secret.txt`, set both vars, and recreate the gateway. |
| omp replies are empty or the model errors | No provider configured: set `OMP_COMPAT_BASE_URL` / `OMP_COMPAT_API_KEY` / `OMP_COMPAT_MODEL` (or omp's own provider keys) before the **first** start, and check `OMP_SIDE_MODEL`. |
| A turn starts a new conversation | Send back the previous reply's `contextId` (or the same `metadata.thread_uuid`) and keep the same `Part-Id`; for goose, also check the `goose-share` volume was not reset. Needs an `a2a_protocol_plugin` build with the conversation-key fix (rebuild with a new `MODULE_STAMP`). |
| Hermes/OpenClaw auth fails for no visible reason | An inline `#` comment in `.env` was absorbed into the value. Put comments on their own line. |
| SSE connects but no chunks arrive | Send with `"stream": true`, connect the listener *before* sending, and check `A2A_STREAMING_ENABLED=true`. |
| `tasks/get` says "Task not found" | Verify the task exists: `SELECT * FROM a2a_tasks WHERE task_id='...'` in the `postgres` container. If not, rebuild with `--no-cache` to pick up an upstream fix. |
| `tasks/list` returns `{}` (empty) | Known SDK limitation — the GraphQL list works; query `POST /{ep}/a2a_core_graphql` with `a2aTaskList` instead. See [Known limitations](#-known-limitations). |
| `make status` / `make shell`: "No such container" | You renamed the container in `.env`. Make doesn't read `.env` — run `A2A_GATEWAY_CONTAINER_NAME=<name> make shell`. |
| Bundled Hermes not starting | Ensure `COMPOSE_PROFILES` includes `hermes`, and that `www/hermes` + `www/projects` exist. |
| Bundled OpenClaw not starting | Ensure `COMPOSE_PROFILES` includes `openclaw`, and that `www/openclaw` + `www/projects` exist. |
| Bundled Postgres not starting | Ensure `COMPOSE_PROFILES` includes `postgres` and `PG_HOST=postgres`. |
| Bundled pi / omp not starting | Ensure `COMPOSE_PROFILES` includes `pi` (or `omp`), and that `www/pi-workspace` (or `www/omp-workspace`) exists. Both share the `./pi` image — the `omp` profile builds the variant with `AGENT_DIALECT=omp`. |
| Gateway can't reach `postgres` / `hermes` / `openclaw` / `goose` / `pi` / `omp` by name | Those hostnames only resolve when the matching profile is active. Otherwise point `PG_HOST` / `HERMES_API_URL` / `OPENCLAW_API_URL` / `GOOSE_API_URL` / `PI_API_URL` / `OMP_API_URL` at `host.docker.internal` or a real host. |
| Test script can't resolve host `hermes` / `openclaw` / `goose` / `omp` | Expected — pass `--hermes-url http://127.0.0.1:8642` / `--openclaw-url http://127.0.0.1:18789` / `--goose-url http://127.0.0.1:3284` / `--omp-url http://127.0.0.1:3310`, or let the helper auto-swap in the host-published port. |
| `relation "a2a_tasks" does not exist` | Set `initialize_tables=1` and restart the gateway. |
| Port already in use | Change `CONTAINER_PORT` (gateway), `HERMES_GATEWAY_PORT` / `HERMES_DASHBOARD_PORT` (hermes), `OPENCLAW_PORT` (openclaw), `GOOSE_PORT` (goose), `PI_PORT` (pi), `OMP_PORT` (omp), or `POSTGRES_PORT` in `.env`. |
| Route changes not taking effect | `routes.yaml` is bind-mounted read-only; edit the host file and restart the gateway process (no rebuild). |
| Addon module doesn't register | Check `docker exec a2a-gateway cat /var/log/supervisor/silvaengine-gateway.log` — a module or route that can't import is logged and skipped, not fatal. Confirm the file is under `./addons/`, ends in `.yaml`/`.yml`, and doesn't end in `.example`/`.disabled`/`.bak`. |

---

## 📝 License

MIT — see [LICENSE](LICENSE).

## Local engine source overlay

The gateway can import cloned engines without installing their source into the image,
using the same read-only source overlay as docker-mcp-kg-gateway. Configure `.env`:

```dotenv
SILVAENGINE_SRC=../silvaengine
EXTRA_MODULES_DIR=./www/projects
PYTHONPATH=/app/extra_modules/supplier_rating_engine
```

`SILVAENGINE_SRC` is the host directory containing framework repositories and mounts
read-only at `/app/src`. `EXTRA_MODULES_DIR` contains addon repositories and mounts
read-only at `/app/extra_modules`. Both accept absolute paths or paths relative to
the Compose file. Route manifests still live in `addons/` (`ADDONS_HOST_DIR`).

Clone the engine into `www/projects/supplier_rating_engine`, or set `EXTRA_MODULES_DIR`
to a host directory containing that repository. PYTHONPATH uses Linux
container paths and colon separators. For a src-layout package, include its `/src`
directory too. Only listed import roots override installed packages. Package
dependencies must already be installed in the gateway image, and the engine still
needs an addon route under `addons/` (see its README).

After changing the mount or environment, recreate the gateway:

```bash
docker compose up -d --no-deps a2a-gateway
```

Subsequent source edits need a gateway restart to reload imports, without an image
rebuild. Data and log mounts are unchanged. Empty PYTHONPATH disables source imports.

### Existing local framework fixes

For local framework development, place the checkouts under `SILVAENGINE_SRC`.
Include the matching daemon alongside the A2A plugin so the gateway can import
`silvaengine_daemon.async_runtime` when it initializes the SDK.

```dotenv
PYTHONPATH=/app/src/silvaengine_daemon:/app/extra_modules/supplier_rating_engine:/app/src/a2a_protocol_plugin:/app/src/silvaengine_gateway
```

These mounts preserve local source fixes across image rebuilds; changes made only
inside a running container do not survive recreation. The local checkouts must
contain the required fixes. Omit the framework paths from `PYTHONPATH` to use the
framework packages installed in the image.

To enable asynchronous execution for Goose alone, set `A2A_ASYNC_TASKS_ENABLED=true`
and `A2A_ASYNC_AGENT_ALLOWLIST=a2a-goose-agent` in `.env`. Recreate the gateway
with `docker compose up -d --no-deps --force-recreate a2a-gateway`. Verify an
authenticated `tasks/get` request because `/health` alone does not exercise the SDK.

For automatic handoff, also set `A2A_ASYNC_AUTO_WAIT_SECONDS=15` before
recreating the gateway. New Goose `message/send` requests start one persisted
task. A quick success returns a Message. After 15 seconds the client receives
the Task and can follow its `id` with `tasks/get`. An explicit
`configuration.returnImmediately=true` skips the wait. Zero disables automatic
handoff. Keep the wait shorter than the client timeout and leave enough of the
execution budget for work to continue after handoff.

Run `python tests/goose/test_auto_wait_threshold.py` to check quick chat,
explicit immediate return, and a long chat with a bounded sleep. The script
uses the threshold from `.env` and approves only the requested sleep command.
It writes a sanitized JSON report in `docs/test_results/long_running_tasks/`.

### Live Goose chat across handoff

Run `python tests/goose/test_chatbot.py` with the same `.env` as the
gateway. With automatic handoff enabled the client subscribes before each
turn, handles permission prompts during the wait and after handoff, and
uses `tasks/get` to recover the final answer. `--hide-reasoning` suppresses
reasoning. The local test client includes a user ID in its generated token.
Externally supplied tokens need an authenticated `user_id` or `sub`.

For a custom client, use the same bearer token and `Part-Id` on both calls.
Open `GET /{endpoint_id}/a2a_sse?message_id={messageId}&agent_id={agentId}`
before `message/send`, wait for `connected`, then send that `messageId`
and agent with `metadata.stream=true`. Keep the connection open when
the HTTP request returns. To join a running task, use
`GET /{endpoint_id}/a2a_sse?task_id={returnedTaskId}`. The stream sends
new deltas only. Append `task_artifact` text to the answer, handling
`artifact.metadata.data_format=reasoning` separately. Send permission
decisions using the server's `task_id`. On `stream_gap`, disconnect, or
terminal `task_status`, use `tasks/get` to replace the displayed snapshot.

This requires matching gateway, daemon and plugin sources in the same
worker process. Scoped events never enter the shared replay history.
The unfiltered SSE route remains available for legacy requests.

### BanyanOS bridge testing

Run `docker-banyanos-gateway` separately. Set `BANYANOS_GRAPHQL_URL` and
`BANYANOS_WS_URL` to addresses reachable **from the A2A container**, such as
`http://host.docker.internal:18000` and `ws://host.docker.internal:18000` on
Docker Desktop. Set `BANYANOS_TOKEN`, `BANYANOS_ENDPOINT_ID`, and the published
`BANYANOS_AGENT_ID` in the existing runtime configuration, then seed the A2A
agent with `scripts/seed_agents.py`. The plugin requires its own backend token;
test-script login credentials do not configure the plugin's credential.

Host probes use `BANYANOS_GATEWAY_URL` (for example `http://127.0.0.1:18000`).
The host probe remaps `host.docker.internal` in `BANYANOS_WS_URL` to loopback;
the plugin keeps using the Docker address. TLS certificates must be trusted.

Set `BANYANOS_SHOW_REASONING=true` in `.env` to request BanyanOS reasoning and
stream it as tagged chunks, separate from the answer. Set it to `false` to
disable it. The model/provider must emit reasoning for any to appear. When the
flag is unset, `A2A_SHOW_REASONING` supplies the default. Agent metadata
`show_reasoning` and request metadata `show_reasoning` can override the default,
with the request taking precedence. Recreate the gateway after changing `.env`:
`docker compose up -d --no-deps --no-build a2a-gateway`.

The streaming scripts respect the server default and accept `--show-reasoning`
or `--no-show-reasoning`; the chatbot also supports `--hide-reasoning`.

```powershell
python scripts/run_banyanos_tests.py
python scripts/run_banyanos_tests.py --live
```

The runner expects the sibling `../silvaengine/a2a_protocol_plugin` and
`../silvaengine/silvaengine_daemon` checkouts, or accepts `--plugin-dir` and
`--daemon-dir`. Install their development dependencies, including pytest,
before running. `--live` creates local task/session/message records and uses
the configured model provider. It runs all five scripts in `tests/banyanos/`,
including two scripted chatbot turns, after offline regressions; each process
must exit successfully. Evidence is saved in
`docs/test_results/banyanos_test_evidence.json`. See
[the approved local scenario plan](docs/BANYANOS_TEST_SOP.md) for scope.


### Shared users and project-owned Docker environments

`LOCAL_USER_FILE=/app/data/users.json` is the generic shared local-user file. It may contain accounts for several installed projects; project names do not belong in the authentication filename. Preserve its contents when changing the path, and never commit user files or backups.

Keep project-specific settings out of the shared gateway `.env`. Each installed project may supply its own Compose overlay and private runtime environment files, separating engine settings from agent credentials. A site-owned `compose.projects.local.yaml` can include this repository's base Compose file plus the chosen project overlays; select it with `COMPOSE_FILE=compose.projects.local.yaml` in the local gateway `.env`. The local manifest is Git-ignored and contains paths rather than credentials. All project setup commands must use the same complete deployment manifest when they manage a shared stack.

The current Supplier Rating and Growth deployment follows this pattern. Their private `deployment/gateway.env` and `deployment/goose.env` files live in their respective Agent System projects. Shared authentication, infrastructure settings and optional source mount controls remain here. Source overlays remain optional; the generic `.env.example` leaves `PYTHONPATH` empty, while a configured local deployment may retain its required package paths.

### Gateway-only database profiles

The shared `.env` owns `PG_HOST`, `PG_PORT`, `PG_DB`, `PG_USER`, and
`PG_PASSWORD`. Additional engine logins belong in `gateway.database.env`,
which is ignored by Git and loaded only by the gateway service.
Copy `gateway.database.env.example` and configure Growth's existing
`IOG_DB_USER` and `IOG_DB_PASSWORD` there. Keep its restricted database role
and `iog, public` search path; this does not create users or change grants.
Remove duplicate credentials from project deployment env files.
Do not put these credentials in the shared `.env`, which also reaches agents.
`GATEWAY_DATABASE_ENV_FILE` in `.env` selects an alternative file path.
The file is optional for deployments without additional engine profiles.
Recreate the gateway after changing it; no image rebuild is required.
