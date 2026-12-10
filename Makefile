.PHONY: build up down logs gateway-logs status restart shell health clean rebuild dev \
        hermes-up hermes-down openclaw-up openclaw-down goose-up goose-down pi-up pi-down \
        goose-test goose-chat pi-test pi-chat omp-up omp-down omp-test omp-chat \
        goose-actor-test \
        postgres-up postgres-down init
# Overridable from the environment, e.g.
#   A2A_GATEWAY_CONTAINER_NAME=my-gateway make shell
#   CONTAINER_PORT=9000 make health
# Note: make does NOT read .env — export the variable if you changed it there.
A2A_GATEWAY_CONTAINER_NAME ?= a2a-gateway
CONTAINER_PORT             ?= 8765

# Generate a fresh .env with random tokens from .env.example.
# Pass LLM credentials via args:
#   make init OPENAI_COMPAT_API_KEY=ollama-... OPENAI_COMPAT_MODEL=glm-5.2
# Or set them in .env afterwards.
init:
	python scripts/generate_env.py --force $(if $(OPENAI_COMPAT_API_KEY),--openai-compat-api-key $(OPENAI_COMPAT_API_KEY)) $(if $(OPENAI_COMPAT_BASE_URL),--openai-compat-base-url $(OPENAI_COMPAT_BASE_URL)) $(if $(OPENAI_COMPAT_MODEL),--openai-compat-model $(OPENAI_COMPAT_MODEL))

# Build the Docker image
build:
	docker compose build

# Start the gateway in the background
up:
	docker compose up -d

# Build and start with live logs (foreground)
dev:
	docker compose up --build

# Stop and remove containers
down:
	docker compose down

# Tail combined logs (gateway + optional hermes / openclaw / postgres)
logs:
	docker compose logs -f

# Tail just the gateway process log inside the container
gateway-logs:
	docker exec $(A2A_GATEWAY_CONTAINER_NAME) supervisorctl tail -f silvaengine-gateway

# Supervisor process status
status:
	docker exec $(A2A_GATEWAY_CONTAINER_NAME) supervisorctl status

# Restart the gateway process without rebuilding the container
restart:
	docker exec $(A2A_GATEWAY_CONTAINER_NAME) supervisorctl restart silvaengine-gateway

# Open a shell in the gateway container
shell:
	docker exec -it $(A2A_GATEWAY_CONTAINER_NAME) /bin/bash

# Hit the public health endpoint
health:
	curl -f http://localhost:$(CONTAINER_PORT)/health

# Stop containers and drop volumes + dangling images
clean:
	docker compose down -v
	docker image prune -f

# Full rebuild from scratch
rebuild: clean build up

# Bring up the bundled Hermes Agent sibling service (profile: hermes)
hermes-up:
	docker compose --profile hermes up -d hermes

# Stop the bundled Hermes sibling (gateway stays up)
hermes-down:
	docker compose --profile hermes stop hermes

# Bring up the bundled OpenClaw sibling service (profile: openclaw)
openclaw-up:
	docker compose --profile openclaw up -d openclaw

# Stop the bundled OpenClaw sibling (gateway stays up)
openclaw-down:
	docker compose --profile openclaw stop openclaw

# Bring up the bundled Goose sibling service (profile: goose) — `goose serve`
# ACP-over-HTTP server the gateway bridges to at http://goose:3284.
goose-up:
	docker compose --profile goose up -d goose

# Stop the bundled Goose sibling (gateway stays up)
goose-down:
	docker compose --profile goose stop goose

# Live E2E suite against the running gateway + goose sibling
goose-test:
	python tests/goose/test_gateway_live.py

# Authenticated actor-attribution E2E (two actors in one tenant + the same
# actor identity in a second tenant; see docs/ACTOR_ATTRIBUTION_TESTING.md)
goose-actor-test:
	python tests/goose/test_actor_attribution_live.py

# Interactive chatbot through the goose bridge (SSE streaming)
goose-chat:
	python tests/goose/test_chatbot.py

# Bring up the bundled pi sibling (profile: pi) — the pi sidecar (HTTP + SSE at
# / with X-Secret-Key auth), which drives `pi --mode rpc` child processes; the
# gateway bridges to it at http://pi:3300.
pi-up:
	docker compose --profile pi up -d pi

# Stop the bundled pi sibling (gateway stays up)
pi-down:
	docker compose --profile pi stop pi

# Bring up the bundled omp sibling (profile: omp) — the SAME sidecar as pi,
# in its `omp` dialect: it drives `omp --mode rpc` child processes; the
# gateway bridges to it at http://omp:3310.
omp-up:
	docker compose --profile omp up -d omp

# Stop the bundled omp sibling (gateway stays up)
omp-down:
	docker compose --profile omp stop omp

# Live E2E suite against the running gateway + omp sidecar
omp-test:
	python tests/omp/test_gateway_live.py

# Interactive chatbot through the omp bridge (SSE streaming)
omp-chat:
	python tests/omp/test_chatbot.py

# Live E2E suite against the running gateway + pi sidecar
pi-test:
	python tests/pi/test_gateway_live.py

# Interactive chatbot through the pi bridge (SSE streaming)
pi-chat:
	python tests/pi/test_chatbot.py

# Bring up the bundled PostgreSQL sibling service (profile: postgres)
postgres-up:
	docker compose --profile postgres up -d postgres

# Stop the bundled PostgreSQL sibling (gateway stays up)
postgres-down:
	docker compose --profile postgres stop postgres
