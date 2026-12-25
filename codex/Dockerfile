FROM node:24-bookworm-slim
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates bubblewrap \
    && rm -rf /var/lib/apt/lists/* \
    && npm install --global @openai/codex@0.178.0 \
    && codex --version \
    && codex app-server generate-json-schema --out /opt/codex-schema \
    && mkdir /state /workspace \
    && chown node:node /state \
    && chmod 700 /state
WORKDIR /workspace
COPY driver.ts server.ts provider.ts live-probe.ts /opt/bridge/
USER node
CMD ["node", "/opt/bridge/server.ts"]
