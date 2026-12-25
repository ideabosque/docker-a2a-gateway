import { randomBytes, timingSafeEqual } from "node:crypto";
import { createServer } from "node:http";
import { DatabaseSync } from "node:sqlite";
import { driver, type Turn } from "./driver.ts";
import { providerBinding, providerFromEnv } from "./provider.ts";

type Session = { handle: string; scope: string; thread: string | null; created: number };
type Active = { id: string; control: AbortController; done: Promise<void> };

export function bridge(root: string, secret: string, run: (turn: Turn) => Promise<void>, binding: string) {
  if (!secret.trim()) throw Error("Missing Codex bridge secret");
  const db = new DatabaseSync(`${root}/index.db`);
  db.exec(`
    CREATE TABLE IF NOT EXISTS deployment (id INTEGER PRIMARY KEY, binding TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS sessions (
      scope TEXT PRIMARY KEY, handle TEXT UNIQUE, thread TEXT, created INTEGER
    );
    CREATE TABLE IF NOT EXISTS runs (
      handle TEXT, id TEXT, state TEXT, PRIMARY KEY(handle, id)
    );
    UPDATE runs SET state='failed' WHERE state='running';
  `);
  const stored = db.prepare("SELECT binding FROM deployment WHERE id=1").get();
  if (!stored && db.prepare("SELECT count(*) AS count FROM sessions").get()!.count !== 0)
    throw Error("Existing sessions have no provider binding; use a new state volume");
  if (stored && stored.binding !== binding)
    throw Error("Provider configuration changed; use a new state volume");
  db.prepare("INSERT OR IGNORE INTO deployment VALUES (1, ?)").run(binding);
  const active = new Map<string, Active>();
  const server = createServer(async (request, response) => {
    function reply(status: number, data: object = {}) {
      response.writeHead(status, { "Content-Type": "application/json" });
      response.end(JSON.stringify(data));
    }
    const event = (data: object) => response.write(`data: ${JSON.stringify(data)}\n\n`);
    try {
      const { headers, method, url } = request;
      const provided = Buffer.from(headers["x-secret-key"] as string || "");
      const expected = Buffer.from(secret);
      if (provided.length !== expected.length || !timingSafeEqual(provided, expected)) return reply(401);
      if (method === "GET" && url === "/health") return reply(200, { ok: true });
      const scope = String(headers["x-session-scope"] || "");
      if (!/^[0-9a-f]{64}$/.test(scope)) return reply(403);
      if (method === "POST" && url === "/sessions") {
        db.prepare("INSERT OR IGNORE INTO sessions VALUES (?, ?, NULL, ?)").run(
          scope, randomBytes(16).toString("hex"), Date.now(),
        );
        const row = db.prepare("SELECT handle FROM sessions WHERE scope=?").get(scope)!;
        return reply(200, { sessionId: row.handle });
      }
      const match = /^\/sessions\/([0-9a-f]{32})(?:\/(prompt|abort))?$/.exec(url || "");
      if (!match) return reply(404);
      const [, handle, action] = match;
      const session = db.prepare("SELECT * FROM sessions WHERE handle=? AND scope=?")
        .get(handle, scope) as Session | undefined;
      if (!session || Date.now() - session.created > 86400000 && !active.has(handle)) return reply(404);
      if (!action && method === "GET") return reply(200, { sessionId: handle });
      const id = String(headers["x-run-id"] || "");
      if (!/^[0-9a-f]{32}$/.test(id)) return reply(400);
      if (!action && method === "DELETE") {
        if (active.get(handle)?.id === id) return reply(409);
        return reply(200);
      }
      if (method !== "POST") return reply(405);
      if (action === "abort") {
        const current = active.get(handle);
        if (current?.id === id) {
          current.control.abort("cancel");
          await current.done;
        }
        db.prepare("INSERT OR IGNORE INTO runs VALUES (?, ?, 'aborted')").run(handle, id);
        const row = db.prepare("SELECT state FROM runs WHERE handle=? AND id=?").get(handle, id);
        return reply(200, { aborted: row?.state === "aborted" });
      }
      if (action !== "prompt") return reply(404);
      let body = "";
      request.setEncoding("utf8");
      for await (const chunk of request) {
        body += chunk;
        if (body.length > 131072) return reply(413);
      }
      let payload;
      try { payload = JSON.parse(body); } catch { return reply(400); }
      if (typeof payload?.message !== "string" || !payload.message.trim()
          || Object.keys(payload).length !== 1) return reply(400);
      if (active.has(handle) || active.size >= 4) return reply(409);
      if (!db.prepare("INSERT OR IGNORE INTO runs VALUES (?, ?, 'running')").run(handle, id).changes)
        return reply(409);
      const control = new AbortController();
      const { promise: done, resolve } = Promise.withResolvers<void>();
      active.set(handle, { id, control, done });
      const deadline = setTimeout(() => control.abort("timeout"), 270000);
      response.on("close", () => control.abort("disconnect"));
      response.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-store" });
      response.flushHeaders();
      let success = false;
      try {
        const fresh = db.prepare("SELECT thread FROM sessions WHERE handle=?").get(handle)!;
        await run({
          home: `${root}/${handle}`, thread: fresh.thread as string | null,
          message: payload.message, signal: control.signal,
          save: thread => db.prepare("UPDATE sessions SET thread=? WHERE handle=?").run(thread, handle),
          output: delta => {
            if (!control.signal.aborted) event({
              type: "message_update", assistantMessageEvent: { type: "text_delta", delta },
            });
          },
          summary: delta => {
            if (!control.signal.aborted) event({
              type: "reasoning_summary_delta", delta,
            });
          },
        });
        success = !control.signal.aborted;
      } catch {
        success = false;
      } finally {
        clearTimeout(deadline);
        const aborted = control.signal.reason === "cancel";
        active.delete(handle);
        resolve();
        db.prepare("UPDATE runs SET state=? WHERE handle=? AND id=?")
          .run(aborted ? "aborted" : success ? "completed" : "failed", handle, id);
        event({ type: "run_end", aborted, ...(!success && !aborted ? { error: "Codex turn failed" } : {}) });
        response.end();
      }
    } catch {
      if (!response.headersSent) reply(500);
      else response.destroy();
    }
  });
  server.once("close", () => db.close());
  return server;
}

if (import.meta.main) {
  const provider = providerFromEnv(process.env);
  bridge("/state", process.env.CODEX_SECRET_KEY || "", driver(provider),
    providerBinding(provider)).listen(3330, "0.0.0.0");
}
