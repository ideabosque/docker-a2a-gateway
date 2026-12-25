import assert from "node:assert/strict";
import test from "node:test";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { providerBinding, providerFromEnv, providerOptions } from "./provider.ts";

test("Bedrock uses the native provider without an OpenAI key", () => {
  const provider = providerFromEnv({
    CODEX_SIDE_PROVIDER: "amazon-bedrock", CODEX_SIDE_MODEL: "openai.gpt-5.5",
    CODEX_SIDE_AWS_REGION: "us-east-1",
  });
  const { args } = providerOptions(provider);
  assert.ok(args.includes('model_provider="amazon-bedrock"'));
  assert.ok(args.includes('model_providers.amazon-bedrock.aws.region="us-east-1"'));
  assert.throws(() => providerFromEnv({ CODEX_SIDE_PROVIDER: "amazon-bedrock", CODEX_SIDE_MODEL: "x" }));
  assert.notEqual(providerBinding(provider), providerBinding({ ...provider, region: "us-west-2" }));
});

test("custom provider requires HTTPS and keeps tokens out of arguments", () => {
  const directory = mkdtempSync(join(tmpdir(), "codex-provider-"));
  try {
    const file = join(directory, "key");
    writeFileSync(file, "test-token");
    const env = {
      CODEX_SIDE_PROVIDER: "custom", CODEX_SIDE_MODEL: "test-model",
      CODEX_SIDE_API_KEY_FILE: file, CODEX_SIDE_BASE_URL: "https://example.org/v1",
    };
    const provider = providerFromEnv(env);
    const options = providerOptions(provider);
    assert.equal(options.env.CODEX_PROVIDER_TOKEN, "test-token");
    assert.ok(!options.args.join(" ").includes("test-token"));
    assert.throws(() => providerFromEnv({ ...env, CODEX_SIDE_BASE_URL: "http://example.org" }));
    assert.throws(() => providerFromEnv({ ...env, CODEX_SIDE_BASE_URL: "https://user@example.org" }));
    assert.equal(providerBinding(provider), providerBinding({ ...provider, key: "rotated" }));
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});

test("unknown providers and missing credentials fail closed", () => {
  assert.throws(() => providerFromEnv({ CODEX_SIDE_PROVIDER: "unknown", CODEX_SIDE_MODEL: "x" }));
  assert.throws(() => providerFromEnv({ CODEX_SIDE_MODEL: "x" }));
});

test("shared Bedrock configuration uses the regional Mantle endpoint", () => {
  const directory = mkdtempSync(join(tmpdir(), "bedrock-provider-"));
  try {
    const shared = join(directory, "shared");
    const legacy = join(directory, "legacy");
    writeFileSync(shared, "shared-token");
    writeFileSync(legacy, "legacy-token");
    const env = {
      CODEX_SIDE_PROVIDER: "bedrock", CODEX_SIDE_MODEL: "openai.gpt-6.3-astra",
      BEDROCK_REGION: "us-east-1", BEDROCK_KEY_FILE: shared, CODEX_SIDE_API_KEY_FILE: legacy,
    };
    const provider = providerFromEnv(env);
    assert.equal(provider.kind, "custom");
    assert.equal(provider.baseUrl, "https://bedrock-mantle.us-east-1.api.aws/openai/v1");
    assert.equal(providerOptions(provider).env.CODEX_PROVIDER_TOKEN, "shared-token");
    assert.throws(() => providerFromEnv({ ...env, BEDROCK_REGION: "../invalid" }));
    assert.throws(() => providerFromEnv({ ...env, CODEX_SIDE_BASE_URL: "https://example.org" }));
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});
