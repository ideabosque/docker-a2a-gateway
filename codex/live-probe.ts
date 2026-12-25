import { once } from "node:events";
import { randomBytes } from "node:crypto";
import { bridge } from "./server.ts";
import { driver } from "./driver.ts";
import { providerBinding, providerFromEnv } from "./provider.ts";

const provider = providerFromEnv(process.env);
if (process.env.CODEX_PROBE_DIRECT === "1") {
  if (!provider.baseUrl || !provider.key) throw Error("Custom provider required");
  try {
    const result = await fetch(`${provider.baseUrl}/responses`, {
      method: "POST", headers: { Authorization: `Bearer ${provider.key}`, "Content-Type": "application/json" },
      body: JSON.stringify({ model: provider.model, input: "Reply OK.", stream: true, store: false }),
      signal: AbortSignal.timeout(20000),
    });
    console.log(`Direct streaming HTTP ${result.status}`);
    await result.body?.cancel();
    if (!result.ok) process.exitCode = 1;
  } catch (error) {
    const cause = (error as Error & { cause?: { code?: string } }).cause;
    console.error(`Direct streaming failed: ${cause?.code || "network"}`);
    process.exitCode = 1;
  }
  process.exit();
}
const debug = process.env.CODEX_PROBE_DEBUG === "1" ? (label: string) => console.log(label) : undefined;
const server = bridge("/state", "isolated-probe", driver(provider, "codex", debug), providerBinding(provider));
server.listen(0, "127.0.0.1");
await once(server, "listening");
const address = server.address();
if (!address || typeof address === "string") throw Error("No listener");
const base = `http://127.0.0.1:${address.port}`;
const headers = { "X-Secret-Key": "isolated-probe", "X-Session-Scope": "a".repeat(64) };
try {
  const session = await fetch(`${base}/sessions`, { method: "POST", headers });
  if (!session.ok) throw Error("Session failed");
  const { sessionId } = await session.json() as { sessionId: string };
  const marker = `probe-${randomBytes(8).toString("hex")}`;
  async function prompt(message: string) {
    const response = await fetch(`${base}/sessions/${sessionId}/prompt`, {
      method: "POST", headers: { ...headers, "Content-Type": "application/json",
        "X-Run-Id": randomBytes(16).toString("hex") },
      body: JSON.stringify({ message }),
      signal: AbortSignal.timeout(60000),
    });
    if (!response.ok) throw Error(`Prompt HTTP ${response.status}`);
    const stream = await response.text();
    const events = stream.split("\n").filter(line => line.startsWith("data: "))
      .map(line => JSON.parse(line.slice(6)));
    const end = events.find(event => event.type === "run_end");
    if (!end || end.error || end.aborted) throw Error("Turn failed");
    return events.filter(event => event.type === "message_update")
      .map(event => event.assistantMessageEvent?.delta || "").join("");
  }
  if (!(await prompt(`Remember ${marker}. Reply OK.`)).trim()) throw Error("Empty reply");
  if (!(await prompt("What marker did I ask you to remember?")).includes(marker))
    throw Error("Resume verification failed");
  console.log("PASS: provider inference and thread resume");
} catch {
  console.error("FAIL: provider inference or thread resume; inspect configuration and access");
  process.exitCode = 1;
} finally {
  server.close();
}
