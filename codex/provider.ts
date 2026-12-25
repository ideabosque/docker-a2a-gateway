import { readFileSync } from "node:fs";
import { createHash } from "node:crypto";

export type Provider = {
  kind: "openai" | "amazon-bedrock" | "custom";
  model: string;
  key?: string;
  baseUrl?: string;
  region?: string;
  profile?: string;
};

export function optionalKeyFile(path?: string): string | undefined {
  if (!path) return undefined;
  const key = readFileSync(path, "utf8").trim();
  if (!key) return undefined;
  if (/[\r\n]/.test(key)) throw Error("Invalid provider key");
  return key;
}

export function bedrockRegion(value: string): string {
  const region = value.trim();
  if (!/^[a-z]{2}(?:-[a-z]+)+-\d+$/.test(region)) throw Error("Invalid AWS region");
  return region;
}

export function providerFromEnv(env: NodeJS.ProcessEnv): Provider {
  const kind = env.CODEX_SIDE_PROVIDER?.trim() || "openai";
  const model = env.CODEX_SIDE_MODEL?.trim() || "";
  if (!model || /[\r\n]/.test(model)) throw Error("A Codex model is required");
  if (kind === "amazon-bedrock") {
    const region = env.BEDROCK_REGION?.trim() || env.CODEX_SIDE_AWS_REGION?.trim()
      || env.AWS_REGION || env.AWS_DEFAULT_REGION;
    if (!region || !/^[a-z]{2}(?:-[a-z]+)+-\d+$/.test(region))
      throw Error("A valid AWS region is required");
    if (env.CODEX_SIDE_BASE_URL) throw Error("Use custom for a custom base URL");
    return { kind, model, region, profile: env.CODEX_SIDE_AWS_PROFILE?.trim() || undefined };
  }
  if (kind === "bedrock") {
    if (env.CODEX_SIDE_BASE_URL) throw Error("Use custom for a custom base URL");
    const region = bedrockRegion(env.BEDROCK_REGION?.trim() || env.CODEX_SIDE_AWS_REGION?.trim() || "us-east-1");
    const key = optionalKeyFile(env.BEDROCK_KEY_FILE) || optionalKeyFile(env.CODEX_SIDE_API_KEY_FILE);
    if (!key) throw Error("Bedrock key file required");
    return { kind: "custom", model, key, region,
      baseUrl: `https://bedrock-mantle.${region}.api.aws/openai/v1` };
  }
  if (kind !== "openai" && kind !== "custom") throw Error("Unsupported Codex provider");
  const path = env.CODEX_SIDE_API_KEY_FILE;
  if (!path) throw Error("Provider key file required");
  const key = readFileSync(path, "utf8").trim();
  if (!key || /[\r\n]/.test(key)) throw Error("Invalid provider key");
  if (kind === "openai") {
    if (env.CODEX_SIDE_BASE_URL) throw Error("Use custom for a custom base URL");
    return { kind, model, key };
  }
  let url: URL;
  try { url = new URL(env.CODEX_SIDE_BASE_URL || ""); } catch { throw Error("Invalid provider URL"); }
  if (url.protocol !== "https:" || url.username || url.password || url.search || url.hash)
    throw Error("An HTTPS provider base URL without credentials is required");
  return { kind, model, key, baseUrl: url.toString().replace(/\/$/, "") };
}

export function providerOptions(provider: Provider): { args: string[]; env: NodeJS.ProcessEnv } {
  const args: string[] = [];
  const env: NodeJS.ProcessEnv = {};
  const setting = (name: string, value: string | boolean) => {
    args.push("-c", `${name}=${JSON.stringify(value)}`);
  };
  if (provider.kind === "custom") {
    setting("model_provider", "a2a_custom");
    setting("model_providers.a2a_custom.name", "A2A custom");
    setting("model_providers.a2a_custom.base_url", provider.baseUrl!);
    setting("model_providers.a2a_custom.env_key", "CODEX_PROVIDER_TOKEN");
    setting("model_providers.a2a_custom.wire_api", "responses");
    setting("model_providers.a2a_custom.supports_websockets", false);
    args.push("-c", "model_providers.a2a_custom.request_max_retries=0",
      "-c", "model_providers.a2a_custom.stream_max_retries=0");
    env.CODEX_PROVIDER_TOKEN = provider.key;
  } else if (provider.kind === "amazon-bedrock") {
    setting("model_provider", "amazon-bedrock");
    setting("model_providers.amazon-bedrock.aws.region", provider.region!);
    if (provider.profile) setting("model_providers.amazon-bedrock.aws.profile", provider.profile);
    for (const name of [
      "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_REGION",
      "AWS_DEFAULT_REGION", "AWS_ROLE_ARN", "AWS_WEB_IDENTITY_TOKEN_FILE",
      "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI", "AWS_CONTAINER_CREDENTIALS_FULL_URI",
      "AWS_CONTAINER_AUTHORIZATION_TOKEN", "AWS_CONTAINER_AUTHORIZATION_TOKEN_FILE",
      "AWS_BEARER_TOKEN_BEDROCK",
    ]) {
      if (process.env[name]) env[name] = process.env[name];
    }
  }
  return { args, env };
}

export function providerBinding(provider: Provider): string {
  const { kind, model, baseUrl, region, profile } = provider;
  return createHash("sha256").update(JSON.stringify({ kind, model, baseUrl, region, profile })).digest("hex");
}
