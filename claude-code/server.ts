import { query } from "@anthropic-ai/claude-agent-sdk";
import { randomBytes, timingSafeEqual } from "node:crypto";
import { createServer } from "node:http";
import { DatabaseSync } from "node:sqlite";
import { readFileSync } from "node:fs";

const secret = process.env.CLAUDE_CODE_SECRET_KEY || "";
const model = process.env.CLAUDE_CODE_MODEL || "us.anthropic.claude-sonnet-5-5";
if (!secret) throw Error("Missing bridge secret");
function keyFile(path?: string) {
  if (!path) return undefined;
  const key = readFileSync(path, "utf8").trim();
  if (/[\r\n]/.test(key)) throw Error("Invalid Bedrock key");
  return key || undefined;
}
process.env.AWS_BEARER_TOKEN_BEDROCK = keyFile(process.env.BEDROCK_KEY_FILE)
  || keyFile(process.env.CLAUDE_CODE_SIDE_BEDROCK_KEY_FILE)
  || process.env.AWS_BEARER_TOKEN_BEDROCK || "";
if (!process.env.AWS_BEARER_TOKEN_BEDROCK) throw Error("Missing Bedrock token");
process.env.CLAUDE_CODE_USE_BEDROCK = "1";
process.env.AWS_REGION = process.env.BEDROCK_REGION?.trim() || process.env.AWS_REGION || "us-east-1";
if (!/^[a-z]{2}(?:-[a-z]+)+-\d+$/.test(process.env.AWS_REGION)) throw Error("Invalid AWS region");
process.env.CLAUDE_CONFIG_DIR = "/state/claude";
const db = new DatabaseSync("/state/index.db");
db.exec(`CREATE TABLE IF NOT EXISTS deployment (id INTEGER PRIMARY KEY, model TEXT);
  CREATE TABLE IF NOT EXISTS sessions (scope TEXT PRIMARY KEY, handle TEXT UNIQUE, thread TEXT);
  CREATE TABLE IF NOT EXISTS runs (handle TEXT, id TEXT, state TEXT, PRIMARY KEY(handle,id));
  UPDATE runs SET state='failed' WHERE state='running';`);
const binding = `${process.env.AWS_REGION}:${model}`;
const old = db.prepare("SELECT model FROM deployment WHERE id=1").get();
if (old && old.model !== binding) throw Error("Use a new state volume for a different model");
db.prepare("INSERT OR IGNORE INTO deployment VALUES (1,?)").run(binding);
const active = new Map<string, { id: string; abort: AbortController; done: Promise<void> }>();
const server = createServer(async (req, res) => {
  const reply = (status: number, value: object = {}) => {
    res.writeHead(status, { "Content-Type": "application/json" });
    res.end(JSON.stringify(value));
  };
  const event = (value: object) => res.write(`data: ${JSON.stringify(value)}\n\n`);
  try {
    const provided = Buffer.from(String(req.headers["x-secret-key"] || ""));
    const expected = Buffer.from(secret);
    if (provided.length !== expected.length || !timingSafeEqual(provided, expected)) return reply(401);
    if (req.method === "GET" && req.url === "/health") return reply(200, { ok: true });
    const scope = String(req.headers["x-session-scope"] || "");
    if (!/^[0-9a-f]{64}$/.test(scope)) return reply(403);
    if (req.method === "POST" && req.url === "/sessions") {
      db.prepare("INSERT OR IGNORE INTO sessions VALUES (?,?,NULL)").run(scope, randomBytes(16).toString("hex"));
      return reply(200, { sessionId: db.prepare("SELECT handle FROM sessions WHERE scope=?").get(scope)!.handle });
    }
    const match = /^\/sessions\/([0-9a-f]{32})(?:\/(prompt|abort))?$/.exec(req.url || "");
    if (!match) return reply(404);
    const [, handle, action] = match;
    const session = db.prepare("SELECT thread FROM sessions WHERE handle=? AND scope=?").get(handle, scope);
    if (!session) return reply(404);
    if (!action && req.method === "GET") return reply(200, { sessionId: handle });
    const id = String(req.headers["x-run-id"] || "");
    if (!/^[0-9a-f]{32}$/.test(id)) return reply(400);
    if (!action && req.method === "DELETE") return reply(active.get(handle)?.id === id ? 409 : 200);
    if (req.method !== "POST") return reply(405);
    if (action === "abort") {
      const turn = active.get(handle);
      if (turn?.id === id) { turn.abort.abort("cancel"); await turn.done; }
      db.prepare("INSERT OR IGNORE INTO runs VALUES (?,?,'aborted')").run(handle, id);
      return reply(200, { aborted: db.prepare("SELECT state FROM runs WHERE handle=? AND id=?").get(handle, id)?.state === "aborted" });
    }
    if (action !== "prompt") return reply(404);
    let body = "";
    for await (const chunk of req) {
      body += chunk.toString();
      if (body.length > 131072) return reply(413);
    }
    let payload;
    try { payload = JSON.parse(body); } catch { return reply(400); }
    if (typeof payload?.message !== "string" || !payload.message.trim() || Object.keys(payload).length !== 1)
      return reply(400);
    if (active.has(handle) || active.size >= 4) return reply(409);
    if (!db.prepare("INSERT OR IGNORE INTO runs VALUES (?,?,'running')").run(handle, id).changes) return reply(409);
    const abort = new AbortController();
    const { promise: done, resolve } = Promise.withResolvers<void>();
    active.set(handle, { id, abort, done });
    const timer = setTimeout(() => abort.abort("timeout"), 270000);
    res.on("close", () => abort.abort("disconnect"));
    res.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-store" });
    res.flushHeaders();
    let success = false;
    let emitted = "";
    try {
      const stream = query({
        prompt: payload.message,
        options: {
          model, cwd: "/workspace", settingSources: [], tools: [], disallowedTools: ["*"],
          strictMcpConfig: true, mcpServers: {}, plugins: [],
          permissionMode: "dontAsk", canUseTool: async () => ({ behavior: "deny", message: "Tools disabled" }),
          includePartialMessages: true, maxTurns: 1, abortController: abort,
          ...(session.thread ? { resume: String(session.thread) } : {}),
        },
      });
      for await (const message of stream) {
        if (message.type === "system" && message.subtype === "init") {
          if (session.thread && session.thread !== message.session_id) throw Error("Unexpected session");
          db.prepare("UPDATE sessions SET thread=? WHERE handle=?").run(message.session_id, handle);
        } else if (message.type === "stream_event" && message.parent_tool_use_id == null) {
          const frame = message.event as any;
          if (frame.type === "content_block_delta" && frame.delta?.type === "text_delta") {
            emitted += frame.delta.text;
            event({ type: "message_update", assistantMessageEvent: { type: "text_delta", delta: frame.delta.text } });
          }
        } else if (message.type === "result") {
          if (message.subtype !== "success" || message.is_error || !message.result.startsWith(emitted)) throw Error("Invalid result");
          const suffix = message.result.slice(emitted.length);
          if (suffix) event({ type: "message_update", assistantMessageEvent: { type: "text_delta", delta: suffix } });
          success = true;
        }
      }
    } catch { success = false; }
    finally {
      clearTimeout(timer);
      const canceled = abort.signal.reason === "cancel";
      active.delete(handle);
      db.prepare("UPDATE runs SET state=? WHERE handle=? AND id=?")
        .run(canceled ? "aborted" : success && !abort.signal.aborted ? "completed" : "failed", handle, id);
      resolve();
      event({ type: "run_end", aborted: canceled, ...(!success && !canceled ? { error: "Claude Code turn failed" } : {}) });
      res.end();
    }
  } catch {
    if (!res.headersSent) reply(500); else res.destroy();
  }
});
server.listen(3320, "0.0.0.0");
