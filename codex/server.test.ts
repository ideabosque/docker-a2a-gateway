import assert from "node:assert/strict";
import test from "node:test";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { once } from "node:events";
import { bridge } from "./server.ts";

test("scoped sessions, cancellation and stale run fencing", async () => {
  const root = mkdtempSync(join(tmpdir(), "codex-bridge-"));
  const server = bridge(root, "test-secret", async turn => {
    turn.save("private-thread");
    await new Promise<void>((resolve, reject) => {
      if (turn.signal.aborted) return reject(Error("aborted"));
      turn.signal.addEventListener("abort", () => reject(Error("aborted")), { once: true });
    });
  }, "test-binding");
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const address = server.address();
  assert.ok(address && typeof address !== "string");
  const base = `http://127.0.0.1:${address.port}`;
  const headers = {
    "X-Secret-Key": "test-secret", "X-Session-Scope": "a".repeat(64),
    "X-Run-Id": "1".repeat(32), "Content-Type": "application/json",
  };
  try {
    assert.equal((await fetch(`${base}/health`)).status, 401);
    const created = await fetch(`${base}/sessions`, { method: "POST", headers });
    const { sessionId } = await created.json() as { sessionId: string };
    const path = `${base}/sessions/${sessionId}`;
    assert.equal((await fetch(path, {
      headers: { ...headers, "X-Session-Scope": "b".repeat(64) },
    })).status, 404);
    const prompt = await fetch(`${path}/prompt`, {
      method: "POST", headers, body: JSON.stringify({ message: "test" }),
    });
    assert.equal(prompt.status, 200);
    assert.equal((await fetch(`${path}/prompt`, {
      method: "POST", headers: { ...headers, "X-Run-Id": "2".repeat(32) },
      body: JSON.stringify({ message: "overlap" }),
    })).status, 409);
    const stale = await fetch(`${path}/abort`, {
      method: "POST", headers: { ...headers, "X-Run-Id": "3".repeat(32) },
    });
    assert.equal((await stale.json() as { aborted: boolean }).aborted, true);
    const aborted = await fetch(`${path}/abort`, { method: "POST", headers });
    assert.equal((await aborted.json() as { aborted: boolean }).aborted, true);
    assert.match(await prompt.text(), /"aborted":true/);
    assert.equal((await fetch(`${path}/prompt`, {
      method: "POST", headers: { ...headers, "X-Run-Id": "3".repeat(32) },
      body: JSON.stringify({ message: "late" }),
    })).status, 409);
  } finally {
    server.close();
    server.closeAllConnections();
    await once(server, "close");
    rmSync(root, { recursive: true, force: true });
  }
});
