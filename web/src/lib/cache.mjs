// The last capture per folder and mode, so opening the UI shows it at once while the
// setup is unchanged. In memory with the request itself (and Claude Code's credentials)
// so typed prompts count exactly; on disk only the response, never credentials.
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const FILE = path.join(os.homedir(), ".claude", "cc-token-lens", "captures.json");
const memory = new Map();
let disk = null;

function onDisk() {
  if (disk) return disk;
  try { disk = JSON.parse(fs.readFileSync(FILE, "utf8")); } catch { disk = {}; }
  return disk;
}

const key = (cwd, mode) => `${mode}\0${path.resolve(cwd)}`;

/** The last capture of this folder and mode, even when the setup changed since:
 *  {response, body?, req?, source: "memory"|"disk", stale}. null if there never was one.
 *  Memory first (it has the credentials typed prompts are counted with), then disk. */
export function cachedCapture(cwd, mode, setup) {
  const m = memory.get(key(cwd, mode)), d = onDisk()[key(cwd, mode)];
  if (m && (m.setup === setup || d?.setup !== setup)) return { ...m, source: "memory", stale: m.setup !== setup };
  return d ? { response: d.response, source: "disk", stale: d.setup !== setup } : null;
}

/** True when memory holds an up-to-date capture: nothing to gain from running another. */
export function isFresh(cwd, mode, setup) {
  return memory.get(key(cwd, mode))?.setup === setup;
}

/** Folders of the most recent saved captures, newest first. */
export function recentCaptureFolders(n) {
  const seen = [];
  const all = Object.entries(onDisk()).sort((a, b) => (b[1].response?.capturedAt || 0) - (a[1].response?.capturedAt || 0));
  for (const [k] of all) {
    const cwd = k.slice(k.indexOf("\0") + 1);
    if (!seen.includes(cwd)) seen.push(cwd);
    if (seen.length >= n) break;
  }
  return seen;
}

export function rememberCapture(cwd, mode, setup, response, body, req) {
  memory.set(key(cwd, mode), { setup, response, body, req });
  onDisk()[key(cwd, mode)] = { setup, response };
  try {
    fs.mkdirSync(path.dirname(FILE), { recursive: true });
    fs.writeFileSync(FILE, JSON.stringify(disk), { mode: 0o600 });
  } catch {}
}
