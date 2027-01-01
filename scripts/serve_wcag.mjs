// Serve the built app with an invented capture, for the WCAG check
// (repo-contract.toml [wcag]). HOME is a fresh folder and PATH holds no
// Claude Code, so no real setup, session log or credential is read.
import { spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.join(path.dirname(fileURLToPath(import.meta.url)), "..");
const home = fs.mkdtempSync(path.join(os.tmpdir(), "cctl-wcag-"));
process.env.HOME = home;
// The same PATH as the server's, so the saved capture is not called stale.
const PATH = "/nonexistent";
process.env.PATH = PATH;

const { segmentRequest } = await import("../web/src/lib/segment.mjs");
const { setupFingerprint } = await import("../web/src/lib/setup.mjs");

const text = (t) => ({ type: "text", text: t });
const body = {
  model: "claude-demo",
  tools: [
    { name: "Bash", description: "Run a command. ".repeat(60), input_schema: {} },
    { name: "Read", description: "Read a file. ".repeat(30), input_schema: {} },
  ],
  system: [
    text("You are Claude Code, Anthropic's official CLI for Claude."),
    text("# Rules\nWrite plain words. ".repeat(20)),
  ],
  messages: [
    { role: "system", content: "# Environment\nPlatform: linux\n\n## Skills\n- demo: an invented skill" },
    { role: "user", content: [text("<system-reminder>\nContents of CLAUDE.md: invented project notes.\n</system-reminder>")] },
  ],
};
const parts = segmentRequest(body);
const response = {
  exact: { fixed: 2400, total: null, prompt: "" },
  ms: 1, capturedAt: Date.now(), mode: "interactive", model: body.model,
  version: "claude-cli/0.0.0", parts, raw: body,
};
const file = path.join(home, ".claude/cc-token-lens/captures.json");
fs.mkdirSync(path.dirname(file), { recursive: true });
fs.writeFileSync(file, JSON.stringify({ [`interactive\0${home}`]: { setup: setupFingerprint(home).hash, response } }));

const server = spawn(process.execPath, [path.join(ROOT, "web/dist/server/entry.mjs")], {
  stdio: "inherit",
  env: { HOME: home, PATH, HOST: "127.0.0.1", PORT: "8976" },
});
const stop = () => server.kill();
process.on("SIGTERM", stop);
process.on("SIGINT", stop);
server.on("exit", (code) => {
  fs.rmSync(home, { recursive: true, force: true });
  process.exit(code ?? 0);
});
