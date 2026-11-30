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

/** {response, body, req} from memory, {response} from disk, or null if the setup changed. */
export function cachedCapture(cwd, mode, setup) {
  const m = memory.get(key(cwd, mode));
  if (m?.setup === setup) return m;
  const d = onDisk()[key(cwd, mode)];
  return d?.setup === setup ? { response: d.response } : null;
}

export function rememberCapture(cwd, mode, setup, response, body, req) {
  memory.set(key(cwd, mode), { setup, response, body, req });
  onDisk()[key(cwd, mode)] = { setup, response };
  try {
    fs.mkdirSync(path.dirname(FILE), { recursive: true });
    fs.writeFileSync(FILE, JSON.stringify(disk), { mode: 0o600 });
  } catch {}
}
