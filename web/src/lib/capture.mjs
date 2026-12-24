// Dry-run capture: run Claude Code against a local fake Anthropic API.
// Claude Code never reaches Anthropic: ANTHROPIC_BASE_URL -> 127.0.0.1, and all
// other outbound HTTP(S) goes to a dead proxy. Zero tokens are spent.
// The main request's headers (incl. Claude Code's own auth) are kept in memory
// only, so count.mjs can ask the free count_tokens endpoint for the exact size.
import http from "node:http";
import { spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";

const WIN = process.platform === "win32";

const sse = (model) => {
  const ev = (t, d) => `event: ${t}\ndata: ${JSON.stringify({ type: t, ...d })}\n\n`;
  return ev("message_start", { message: { id: "msg_dryrun", type: "message", role: "assistant", model, content: [], stop_reason: null, stop_sequence: null, usage: { input_tokens: 0, output_tokens: 0 } } }) +
    ev("content_block_start", { index: 0, content_block: { type: "text", text: "" } }) +
    ev("content_block_delta", { index: 0, delta: { type: "text_delta", text: "ok" } }) +
    ev("content_block_stop", { index: 0 }) +
    ev("message_delta", { delta: { stop_reason: "end_turn", stop_sequence: null }, usage: { output_tokens: 1 } }) +
    ev("message_stop", {});
};

// The flags the `claude` shell wrapper adds to every session (installed by
// `cc-token-lens setup install`, component "wrapper"). The capture runs
// the bare binary, so it adds them itself: from the file the wrapper reads on every call.
const FLAGS_FILE = path.join(os.homedir(), ".claude", "wrapper-flags");
export function wrapperFlags() {
  try { return fs.readFileSync(FLAGS_FILE, "utf8").split(/\r?\n/).filter(Boolean); } catch { return []; }
}

/** The real Claude Code binary (never a shell function/alias of the same name):
 *  newest native-installer version, else the first `claude` on PATH. */
export function findClaude() {
  const v = path.join(os.homedir(), ".local", "share", "claude", "versions");
  try {
    const vs = fs.readdirSync(v).filter((x) => /^\d/.test(x)).sort((a, b) => a.localeCompare(b, undefined, { numeric: true }));
    for (const x of vs.reverse()) {
      const p = path.join(v, x);
      if (fs.statSync(p).isFile()) return p;
      const exe = path.join(p, WIN ? "claude.exe" : "claude");
      if (fs.existsSync(exe)) return exe;
    }
  } catch {}
  const exts = WIN ? (process.env.PATHEXT || ".EXE;.CMD;.BAT").toLowerCase().split(";") : [""];
  const dirs = (process.env.PATH || "").split(path.delimiter);
  if (WIN) dirs.push(path.join(os.homedir(), ".local", "bin"));
  for (const d of dirs) for (const e of exts) {
    const p = path.join(d, "claude" + e);
    try { if (fs.statSync(p).isFile()) return p; } catch {}
  }
  return "claude";
}

/** How to give the interactive TUI a pseudo-terminal: util-linux `script` (Linux),
 *  BSD `script` (macOS). Windows has no `script`: the capture uses print mode. */
function ptyCommand(bin, args) {
  if (process.platform === "darwin") return ["script", ["-q", "/dev/null", bin, ...args]];
  const cmd = [bin, ...args].map((a) => `'${a.replace(/'/g, `'\\''`)}'`).join(" ");
  return ["script", ["-qfec", cmd, "/dev/null"]];
}

function hasScript() {
  if (WIN) return false;
  return (process.env.PATH || "/usr/bin:/bin").split(path.delimiter).some((d) => fs.existsSync(path.join(d, "script")));
}

/** Claude Code asks whether to trust a folder it hasn't seen accepted. In the home folder
 *  "Yes" can only last one session, so it asks every time: answer it there. Anywhere else
 *  trust is the user's call: fail at once instead of waiting for the timeout.
 *  The listener stays for the probe's whole life, or a full pipe would block `script`. */
function watchTrustPrompt(child, cwd, finish) {
  const isHome = path.resolve(cwd) === path.resolve(os.homedir());
  let seen = "", asked = false;
  // the TUI moves the cursor instead of printing spaces: compare without escapes and whitespace
  const screen = () => seen.replace(/\x1b\][^\x07]*\x07/g, "").replace(/\x1b\[[0-9;?]*[ -\/]*[@-~]/g, "").replace(/\s+/g, "");
  child.stdout.on("data", (chunk) => {
    seen = (seen + chunk.toString("utf8")).slice(-8000);
    if (asked || !screen().includes("Itrustthisfolder")) return;
    asked = true;
    if (!isHome) return finish(new Error("Claude Code asks whether to trust this folder. Open Claude Code there once, answer Yes, then re-capture."));
    // The prompt draws before it reads keys: press Down until "Yes" is selected, then Enter.
    let tries = 0;
    const tick = setInterval(() => {
      const s = screen();
      if (s.lastIndexOf("❯Yes,Itrustthisfolder") > s.lastIndexOf("❯No,exit")) { clearInterval(tick); child.stdin.write("\r"); }
      else if (++tries > 20) clearInterval(tick);
      else child.stdin.write("\x1b[B");
    }, 250);
    child.on("exit", () => clearInterval(tick));
  });
}

/** Kill the probe and everything it started. */
function killTree(child) {
  if (!child?.pid) return;
  if (WIN) { spawn("taskkill", ["/pid", String(child.pid), "/T", "/F"], { stdio: "ignore", windowsHide: true }); return; }
  try { process.kill(-child.pid, "SIGKILL"); } catch { try { child.kill("SIGKILL"); } catch {} }
}

/** .cmd/.bat (npm's Windows shim) can only be started through cmd.exe. */
function spawnBin(bin, args, opts) {
  if (WIN && /\.(cmd|bat)$/i.test(bin)) {
    const q = (a) => `"${String(a).replace(/"/g, '""')}"`;
    return spawn(process.env.ComSpec || "cmd.exe", ["/d", "/s", "/c", `"${[bin, ...args].map(q).join(" ")}"`],
      { ...opts, windowsVerbatimArguments: true, windowsHide: true });
  }
  return spawn(bin, args, { ...opts, windowsHide: true });
}

/** Remove what the throw-away interactive probe wrote: its transcript and its
 *  prompt-history line. Only touches entries carrying the probe's session id. */
export function cleanupProbe(sid, startedAt) {
  if (!/^[0-9a-f-]{36}$/.test(sid)) return;
  const home = os.homedir();
  const proj = path.join(home, ".claude", "projects");
  setTimeout(() => {
    for (const d of fs.readdirSync(proj)) {
      for (const p of [path.join(proj, d, sid + ".jsonl"), path.join(proj, d, sid)]) {
        try { if (fs.statSync(p).mtimeMs >= startedAt - 5000) fs.rmSync(p, { recursive: true, force: true }); } catch {}
      }
    }
    const hist = path.join(home, ".claude", "history.jsonl");
    for (let attempt = 0; attempt < 5; attempt++) {
      try {
        const before = fs.statSync(hist).size;
        const txt = fs.readFileSync(hist, "utf8");
        if (!txt.includes(sid)) return;
        const kept = txt.split("\n").filter((l) => !(l.includes(sid) && l.includes('"sessionId":"' + sid + '"'))).join("\n");
        const tmp = hist + ".cctl-tmp";
        fs.writeFileSync(tmp, kept);
        if (fs.statSync(hist).size !== before) { fs.rmSync(tmp); continue; } // someone appended: retry
        fs.renameSync(tmp, hist);
        return;
      } catch { return; }
    }
  }, 700);
}

/** Returns {main, all:[{path, body, headers}], mode, version} */
export function capture({ cwd, prompt, mode = "interactive", timeoutMs = 45000, extraSettings = {}, flags = wrapperFlags(), extraFlags = [] }) {
  // No pseudo-terminal available (Windows, or a Linux without util-linux): print mode.
  // It sends almost the same request; the UI shows which mode was used.
  if (mode !== "print" && !hasScript()) mode = "print";
  return new Promise((resolve, reject) => {
    const reqs = [];
    const startedAt = Date.now();
    // hooks of the probe can start their own `claude -p` sessions against the fake API:
    // only requests carrying the probe's own session id can be the main one
    const sid = randomUUID();
    const ours = (headers) => headers["x-claude-code-session-id"] === sid;
    // main request = the one with tools, or (when every tool is denied) the one carrying the prompt
    const hasPrompt = (b) => Array.isArray(b?.messages) && JSON.stringify(b.messages).includes(prompt);
    let child, done = false, timer;
    const finish = (err) => {
      if (done) return; done = true;
      clearTimeout(timer);
      killTree(child);
      server.close();
      const msgReqs = reqs.filter((r) => r.path.includes("/v1/messages") && !r.path.includes("count_tokens") && r.body && ours(r.headers));
      const main = msgReqs.find((r) => Array.isArray(r.body.tools) && r.body.tools.length) || msgReqs.find((r) => hasPrompt(r.body));
      if (err && !main) return reject(err);
      if (mode !== "print") cleanupProbe(sid, startedAt); // also after a failure: the id is ours either way
      resolve({ main: main || null, all: reqs, mode, sessionId: main ? sid : null });
    };
    const server = http.createServer((req, res) => {
      let chunks = [];
      req.on("data", (c) => chunks.push(c));
      req.on("end", () => {
        let body = null;
        try { body = JSON.parse(Buffer.concat(chunks).toString("utf8")); } catch {}
        const headers = { ...req.headers };
        // credentials live only in this non-enumerable field: never serialized,
        // never written to disk, never sent to the browser
        const auth = {};
        for (const k of ["authorization", "x-api-key"]) if (headers[k]) { auth[k] = headers[k]; delete headers[k]; }
        const entry = { path: req.url, method: req.method, body, headers };
        Object.defineProperty(entry, "auth", { value: auth, enumerable: false });
        reqs.push(entry);
        if (req.url.includes("count_tokens")) {
          res.writeHead(200, { "content-type": "application/json" });
          return res.end(JSON.stringify({ input_tokens: 0 }));
        }
        if (req.url.includes("/v1/messages") && body) {
          if (body.stream) {
            res.writeHead(200, { "content-type": "text/event-stream", "cache-control": "no-cache" });
            res.end(sse(body.model));
          } else {
            res.writeHead(200, { "content-type": "application/json" });
            res.end(JSON.stringify({ id: "msg_dryrun", type: "message", role: "assistant", model: body.model, content: [{ type: "text", text: "ok" }], stop_reason: "end_turn", stop_sequence: null, usage: { input_tokens: 0, output_tokens: 1 } }));
          }
          const isMain = ours(headers) && ((Array.isArray(body.tools) && body.tools.length) || hasPrompt(body));
          if (isMain) setTimeout(() => finish(), 300);
          return;
        }
        res.writeHead(404, { "content-type": "application/json" });
        res.end("{}");
      });
    });
    server.listen(0, "127.0.0.1", () => {
      const port = server.address().port;
      const env = { ...process.env,
        ANTHROPIC_BASE_URL: `http://127.0.0.1:${port}`,
        HTTPS_PROXY: "http://127.0.0.1:9", HTTP_PROXY: "http://127.0.0.1:9",
        https_proxy: "http://127.0.0.1:9", http_proxy: "http://127.0.0.1:9",
        NO_PROXY: "127.0.0.1,localhost", no_proxy: "127.0.0.1,localhost",
        DISABLE_AUTOUPDATER: "1" };
      // NOT set here: CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC and DISABLE_TELEMETRY.
      // Each one changes the request itself (e.g. Monitor loses its PushNotification
      // paragraph, -70 tokens), so the capture would differ from a real session.
      // The dead proxy above already keeps that traffic from leaving the machine.
      // Drop the runtime vars of a parent Claude Code session (this server may be
      // started from one); keep user config like CLAUDE_CODE_MAX_OUTPUT_TOKENS.
      const RUNTIME = /^CLAUDE_CODE_(SESSION_ID|CHILD_SESSION|CHILD_NOTES_DIR|MESSAGING_SOCKET|MESSAGING_TOKEN|SESSION_ATTENDED|EXECPATH|ENTRYPOINT)$/;
      for (const k of Object.keys(env)) if (RUNTIME.test(k) || k === "CLAUDECODE" || k === "CLAUDE_PID" || k === "CLAUDE_EFFORT") delete env[k];
      // The probe is no session of the user's: no entry in asks.md (cc_asks), none to reopen after a reboot
      // (cc_revive), and not the todoImplementer card's own session when a card's agent runs this.
      for (const k of Object.keys(env)) if (k.startsWith("TODOIMPL_")) delete env[k];
      Object.assign(env, { CC_ASKS: "0", CC_REVIVE: "0" });
      delete env.CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC; delete env.DISABLE_TELEMETRY;
      const bin = findClaude();
      // ~/.claude/settings.json `env` overrides the process environment, and it sets
      // HTTPS_PROXY (older installs: ANTHROPIC_BASE_URL) to cc_strip_proxy (-> the real API).
      // --settings outranks it, so the fake API URL and the dead proxy go there too, or the
      // dry run would spend tokens.
      // extraSettings: e.g. {sandbox: {enabled: true}} to see what a variant setup sends
      const pin = ["--settings", JSON.stringify({ ...extraSettings, env: { ...(extraSettings.env || {}),
        ANTHROPIC_BASE_URL: env.ANTHROPIC_BASE_URL, HTTPS_PROXY: env.HTTPS_PROXY, NO_PROXY: env.NO_PROXY } })];
      pin.push("--session-id", sid, ...flags, ...extraFlags);
      const args = mode === "print" ? ["-p", "--no-session-persistence", ...pin, prompt] : [...pin, prompt];
      if (mode === "print") {
        child = spawnBin(bin, args, { cwd, env, detached: !WIN, stdio: ["ignore", "ignore", "pipe"] });
      } else {
        // run the real interactive TUI inside a pseudo-terminal
        const [sh, shArgs] = ptyCommand(bin, args);
        child = spawn(sh, shArgs, { cwd, env: { ...env, TERM: "xterm-256color", COLUMNS: "120", LINES: "40" }, detached: true, stdio: ["pipe", "pipe", "ignore"] });
        watchTrustPrompt(child, cwd, finish);
      }
      child.on("exit", () => setTimeout(() => finish(new Error("claude exited before sending a request")), 200));
      child.on("error", (e) => finish(e));
      timer = setTimeout(() => finish(new Error("timeout waiting for Claude Code request")), timeoutMs);
    });
  });
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const [cwd = os.homedir(), mode = "interactive", prompt = "hello"] = process.argv.slice(2);
  const t = Date.now();
  capture({ cwd, mode, prompt }).then((r) => {
    console.log("ms", Date.now() - t, "requests:", r.all.map((x) => x.method + " " + x.path + " tools=" + (x.body?.tools?.length ?? "-")));
    if (r.main) { const b = r.main.body; console.log("system blocks", b.system?.length, "tools", b.tools.length, "msgs", b.messages.length, "model", b.model);
      fs.writeFileSync(path.join(os.tmpdir(), `cctl-capture-${mode}.json`), JSON.stringify(r, null, 1)); }
  }).catch((e) => { console.error("ERR", e.message); process.exit(1); });
}
