// What cc_strip_proxy removes before a request leaves the machine.
// The dry-run capture talks to a fake API, so it never passes through the proxy.
// To show what a real session SENDS, apply the proxy's own strip_messages()
// (imported from ~/.claude/scripts/cc_strip_proxy.py and its cc_strip_*.py modules, the single source of truth)
// whenever ~/.claude/settings.json routes Claude Code through the proxy.
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

// CC_STRIP_SCRIPT: another copy of it (`cc-token-lens budget --here`)
const PROXY_SCRIPT = process.env.CC_STRIP_SCRIPT || path.join(os.homedir(), ".claude/scripts/cc_strip_proxy.py");
const SETTINGS = path.join(os.homedir(), ".claude/settings.json");

const PY = `
import importlib.util, json, sys
spec = importlib.util.spec_from_file_location("cc_strip_proxy", sys.argv[1])
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
body = json.load(sys.stdin)
names = {t.get("name") for t in body["tools"] if isinstance(t, dict)} if "tools" in body else None
body["messages"], stats = m.strip_messages(body.get("messages", []), tool_names=names)
if "tools" in body and hasattr(m, "strip_tools"):
    body["tools"], tstats = m.strip_tools(body["tools"])
    stats.update(tstats)
if "system" in body and hasattr(m, "strip_system"):
    body["system"], sstats = m.strip_system(body["system"])
    stats.update(sstats)
if "tools" in body and hasattr(m, "defer_tools"):
    body["tools"], body["messages"], dstats = m.defer_tools(body["tools"], body.get("messages", []), 1)
    stats.update(dstats)
json.dump({"body": body, "stats": stats}, sys.stdout, ensure_ascii=False)
`;

/** The Python to run the proxy code with: the one that started cc-token-lens
 *  (CC_TOKEN_LENS_PYTHON, set by the launcher), else python3 / python on PATH. */
let PYTHON = null;
function python() {
  if (PYTHON) return PYTHON;
  const cands = [process.env.CC_TOKEN_LENS_PYTHON, "python3", "python", "py"].filter(Boolean);
  PYTHON = cands.find((c) => spawnSync(c, ["-c", "import sys; assert sys.version_info >= (3, 8)"], { timeout: 5000, windowsHide: true }).status === 0) || "python3";
  return PYTHON;
}

/** True when settings.json sends Claude Code's API traffic to cc_strip_proxy. */
export function proxyActive() {
  try {
    const port = process.env.CC_STRIP_PORT || "47823";
    const env = JSON.parse(fs.readFileSync(SETTINGS, "utf8"))?.env || {};
    const ours = new RegExp(`^https?://(127\\.0\\.0\\.1|localhost):${port}/?$`);
    return fs.existsSync(PROXY_SCRIPT) && [env.HTTPS_PROXY, env.ANTHROPIC_BASE_URL].some((u) => ours.test(u || "")); // the second: older installs
  } catch { return false; }
}

/** {body, stats}: body as the proxy would forward it; stats = what it removed, or null if no proxy. */
export function applyProxyStrip(body) {
  if (!proxyActive()) return { body, stats: null };
  const r = spawnSync(python(), ["-I", "-c", PY, PROXY_SCRIPT], { input: JSON.stringify(body), encoding: "utf8", timeout: 10000, windowsHide: true });
  if (r.status !== 0) throw new Error(`cc_strip_proxy strip failed: ${(r.stderr || r.error || "").toString().trim().slice(-300)}`);
  return JSON.parse(r.stdout);
}
