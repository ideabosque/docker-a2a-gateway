FROM node:24-bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/bridge
RUN npm install --omit=dev --save-exact @anthropic-ai/claude-agent-sdk@0.3.358 \
    && mkdir /state /workspace && chown node:node /state /workspace && chmod 700 /state
COPY server.ts ./
WORKDIR /workspace
USER node
CMD ["node", "/opt/bridge/server.ts"]
