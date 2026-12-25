import { spawn } from "node:child_process";
import { createInterface } from "node:readline";
import { mkdirSync } from "node:fs";
import { providerOptions, type Provider } from "./provider.ts";

type Frame = Record<string, any>;
type Output = (text: string) => void;

export class Answer {
  private items = new Map<string, { phase?: string; text: string; done: boolean }>();
  private emitted = false;
  private output: Output;

  constructor(output: Output) {
    this.output = output;
  }

  accept(method: string, params: Frame) {
    const { item, itemId, delta } = params;
    if (method === "item/agentMessage/delta") {
      const current = this.items.get(itemId);
      if (!current || current.done || typeof delta !== "string") return;
      current.text += delta;
      if (this.visible(current.phase)) this.write(delta);
    } else if (item?.type === "agentMessage" && method === "item/started") {
      if (this.items.has(item.id)) throw Error("Duplicate start");
      this.items.set(item.id, { phase: item.phase, text: "", done: false });
    } else if (item?.type === "agentMessage" && method === "item/completed") {
      const current = this.items.get(item.id);
      if (current?.done || typeof item.text !== "string") throw Error("Invalid completion");
      const phase = item.phase ?? current?.phase;
      if (current?.phase && current.phase !== phase) throw Error("Phase changed");
      const prior = current?.text ?? "";
      if (!item.text.startsWith(prior)) throw Error("Conflicting text");
      if (this.visible(phase)) {
        this.write(this.visible(current?.phase) ? item.text.slice(prior.length) : item.text);
      }
      this.items.set(item.id, { phase, text: item.text, done: true });
    }
  }

  private visible(phase?: string) {
    return phase === "final_answer" || phase === "partial_answer";
  }

  private write(text: string) {
    if (text) this.output(text);
    if (text.trim()) this.emitted = true;
  }

  finish() {
    const items = [...this.items.values()];
    if (items.some(item => !item.done)) throw Error("Incomplete answer");
    if (!this.emitted && items.length === 1 && !items[0].phase) this.write(items[0].text);
    if (!this.emitted) throw Error("Missing answer");
  }
}

export type Turn = {
  home: string; thread: string | null; message: string; signal: AbortSignal;
  save: (thread: string) => void; output: Output; summary?: Output;
};

export function driver(provider: Provider, binary = "codex", debug?: (label: string) => void) {
  return async function run(turn: Turn) {
    mkdirSync(turn.home, { recursive: true, mode: 0o700 });
    const configured = providerOptions(provider);
    const summary = process.env.CODEX_SIDE_REASONING_SUMMARY || "none";
    if (!["none", "auto", "concise", "detailed"].includes(summary)) throw Error("Invalid summary setting");
    const child = spawn(binary, [
      "app-server", "--listen", "stdio://",
      ...configured.args,
      "-c", 'cli_auth_credentials_store="ephemeral"',
      "-c", "features.shell_tool=false", "-c", "features.multi_agent=false",
      "-c", 'web_search="disabled"', "-c", 'sandbox_mode="read-only"',
      "-c", 'approval_policy="never"',
    ], {
      cwd: "/workspace", detached: true, stdio: ["pipe", "pipe", debug ? "pipe" : "ignore"],
      env: { HOME: turn.home, CODEX_HOME: turn.home, PATH: process.env.PATH,
        ...(debug ? { RUST_LOG: "warn" } : {}), ...configured.env },
    });
    const exited = new Promise<void>(resolve => child.once("close", () => resolve()));
    const stop = () => {
      if (!child.pid) return;
      try { process.kill(-child.pid, "SIGKILL"); } catch {}
    };
    child.on("error", stop);
    child.stderr?.on("data", (data: Buffer) => {
      const text = data.toString();
      const status = /\b(?:400|401|403|404|429|500|502|503)\b/.exec(text)?.[0];
      if (status) debug?.(`provider-http-${status}`);
      if (/auth|credential|unauthorized|forbidden/i.test(text)) debug?.("auth-diagnostic");
      if (/error|failed/i.test(text)) debug?.("runtime-error");
    });
    child.stdin.on("error", stop);
    const send = (frame: Frame) => child.stdin.write(JSON.stringify(frame) + "\n");
    let threadId = turn.thread;
    let turnId: string | undefined;
    let grace: NodeJS.Timeout | undefined;
    const interrupt = () => {
      if (turnId) send({ method: "turn/interrupt", id: 5, params: { threadId, turnId } });
      else stop();
      grace = setTimeout(stop, 3000);
    };
    turn.signal.addEventListener("abort", interrupt, { once: true });
    const answer = new Answer(turn.output);
    const options = { model: provider.model, cwd: "/workspace", approvalPolicy: "never", sandbox: "read-only" };
    let expected = 1;
    const pending: Frame[] = [];
    function notify(frame: Frame) {
      const { method, params } = frame;
      if (params?.threadId !== threadId) return false;
      if (method === "item/reasoning/summaryTextDelta" && params.turnId === turnId
          && typeof params.delta === "string") {
        turn.summary?.(params.delta);
      }
      if (method === "error" && params.turnId === turnId && !params.willRetry)
        throw Error("Provider turn failed");
      if (method === "turn/completed" && params.turn?.id === turnId) {
        if (params.turn.status !== "completed") throw Error("Unsuccessful turn");
        answer.finish();
        return true;
      }
      if (params.turnId === turnId) answer.accept(method, params);
      return false;
    }
    try {
      turn.signal.throwIfAborted();
      send({ method: "initialize", id: 1, params: {
        clientInfo: { name: "a2a_codex", title: "A2A Codex", version: "1.0.0" },
      } });
      for await (const line of createInterface({ input: child.stdout, crlfDelay: Infinity })) {
        const frame = JSON.parse(line);
        if (debug) {
          const method = typeof frame.method === "string" && /^[a-zA-Z/]+$/.test(frame.method)
            ? frame.method : "response";
          debug(`${method}${typeof frame.id === "number" ? ` id=${frame.id}` : ""}${frame.error ? " error" : ""}`);
          if (frame.method === "error" || frame.method === "warning" || frame.error) {
            const detail = JSON.stringify(frame);
            const status = /\b(?:400|401|403|404|408|409|422|429|500|502|503)\b/.exec(detail)?.[0];
            if (status) debug(`rpc-http-${status}`);
            for (const [label, pattern] of [
              ["authentication", /unauthorized|authentication|invalid.*token|credential|api.key/i],
              ["unsupported", /unsupported|not supported|not available/i],
              ["invalid-request", /invalid.request|invalid.*parameter|unknown.*field/i],
              ["model", /model.*not found|model.*does not exist|unknown model/i],
              ["network", /connection|network|dns|certificate/i],
              ["timeout", /timed out|timeout/i],
            ] as const) if (pattern.test(detail)) debug(`rpc-${label}`);
          }
        }
        if (frame.method && frame.id != null) {
          send({ id: frame.id, error: { code: -32601, message: "Request disabled" } });
          continue;
        }
        if (frame.method) {
          if (expected === 4 && !turnId) pending.push(frame);
          else if (turnId && notify(frame)) return;
          continue;
        }
        if (frame.id !== expected) continue;
        if (frame.error || !frame.result) throw Error("RPC failed");
        expected++;
        if (frame.id === 1) {
          send({ method: "initialized" });
          if (provider.kind === "openai") {
            send({ method: "account/login/start", id: 2, params: { type: "apiKey", apiKey: provider.key } });
          } else {
            expected = 3;
            send(threadId
              ? { method: "thread/resume", id: 3, params: { ...options, threadId } }
              : { method: "thread/start", id: 3, params: options });
          }
        } else if (frame.id === 2) {
          send(threadId
            ? { method: "thread/resume", id: 3, params: { ...options, threadId } }
            : { method: "thread/start", id: 3, params: options });
        } else if (frame.id === 3) {
          const actual = frame.result.thread?.id;
          if (!actual || (threadId && actual !== threadId)) throw Error("Cannot resume");
          threadId = actual;
          turn.save(actual);
          turn.signal.throwIfAborted();
          send({ method: "turn/start", id: 4, params: {
            threadId, ...(summary !== "none" ? { summary } : {}),
            approvalPolicy: "never", sandboxPolicy: { type: "readOnly", networkAccess: false },
            input: [{ type: "text", text: turn.message }],
          } });
        } else if (frame.id === 4) {
          turnId = frame.result.turn?.id;
          if (!turnId) throw Error("No turn");
          for (const event of pending) if (notify(event)) return;
        }
      }
      throw Error("Unexpected EOF");
    } finally {
      turn.signal.removeEventListener("abort", interrupt);
      clearTimeout(grace);
      child.stdin.end();
      const kill = setTimeout(stop, 1000);
      await exited;
      clearTimeout(kill);
    }
  };
}
