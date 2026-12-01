// Fingerprint of everything that shapes what Claude Code sends at session start
// for a given folder: settings, CLAUDE.md/AGENTS.md files, rules, skills, agents,
// commands, output styles, MCP config, plugins, managed policy and the Claude
// Code version. Single files are hashed by content (Claude Code rewrites some, e.g.
// remote-settings.json, on every start without changing them); directory trees are
// only stat'ed (mtime + size), so polling stays cheap.
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const HOME = os.homedir();
const CL = path.join(HOME, ".claude");
const MAX_ENTRIES = 4000;
const SKIP_DIRS = new Set(["node_modules", ".git", "__pycache__", ".venv", "venv"]);

function sig(p) {
  try { return crypto.createHash("sha256").update(fs.readFileSync(p)).digest("hex").slice(0, 16); }
  catch { return "-"; }
}

function walk(dir, out, depth = 0) {
  if (depth > 6 || out.size > MAX_ENTRIES) return;
  let names;
  try { names = fs.readdirSync(dir).sort(); } catch { out.set(dir, "-"); return; }
  out.set(dir, "dir:" + names.length);
  for (const n of names) {
    if (SKIP_DIRS.has(n)) continue;
    const p = path.join(dir, n);
    let st; try { st = fs.statSync(p); } catch { continue; } // follows symlinks
    if (st.isDirectory()) walk(p, out, depth + 1);
    else out.set(p, `${st.size}:${Math.round(st.mtimeMs)}`);
    if (out.size > MAX_ENTRIES) return;
  }
}

function ancestors(cwd) {
  const out = [];
  let d = path.resolve(cwd);
  for (;;) { out.push(d); const up = path.dirname(d); if (up === d) break; d = up; }
  return out;
}

// Claude Code's state file, picked as Claude Code picks it: ~/.claude/.config.json
// when it is a file that isn't empty or is writable, else the legacy ~/.claude.json.
function stateFile() {
  const cfg = path.join(CL, ".config.json");
  try { const st = fs.statSync(cfg); if (st.isFile() && (st.size > 0 || (st.mode & 0o222))) return cfg; } catch {}
  return path.join(HOME, ".claude.json");
}

// The state file changes on every start (counters, stats); hash only the keys
// that change the request: MCP servers and per-project MCP/trust/include flags.
function globalConfigSig(dirs) {
  let j;
  try { j = JSON.parse(fs.readFileSync(stateFile(), "utf8")); } catch { return "-"; }
  const keep = { mcpServers: j.mcpServers, claudeInChromeDefaultEnabled: j.claudeInChromeDefaultEnabled, projects: {} };
  for (const d of dirs) {
    const p = j.projects?.[d];
    if (!p) continue;
    keep.projects[d] = { mcpServers: p.mcpServers, enabledMcpjsonServers: p.enabledMcpjsonServers,
      disabledMcpjsonServers: p.disabledMcpjsonServers, hasTrustDialogAccepted: p.hasTrustDialogAccepted,
      hasClaudeMdExternalIncludesApproved: p.hasClaudeMdExternalIncludesApproved };
  }
  return crypto.createHash("sha256").update(JSON.stringify(keep)).digest("hex").slice(0, 16);
}

/** Returns Map(path -> signature). */
export function setupEntries(cwd) {
  const m = new Map();
  const file = (p) => m.set(p, sig(p));
  // user level
  for (const f of ["settings.json", "settings.local.json", "CLAUDE.md", "AGENTS.md", "remote-settings.json",
    "plugins/installed_plugins.json", "plugins/blocklist.json"]) file(path.join(CL, f));
  for (const d of ["rules", "skills", "agents", "commands", "output-styles"]) walk(path.join(CL, d), m);
  // cc_strip_proxy's code: the lens applies it to show what is sent, so a change is a setup change
  try { for (const f of fs.readdirSync(path.join(CL, "scripts")).sort()) if (/^cc_strip_.*\.py$/.test(f)) file(path.join(CL, "scripts", f)); } catch {}
  // managed policy
  walk("/etc/claude-code", m);
  // Claude Code version (lens always runs the newest installed one)
  try { m.set("claude-versions", fs.readdirSync(path.join(HOME, ".local/share/claude/versions")).sort().join(",")); } catch {}
  // project: cwd and every parent directory
  const dirs = ancestors(cwd);
  for (const d of dirs) {
    for (const f of ["CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", ".mcp.json", ".claude/CLAUDE.md",
      ".claude/settings.json", ".claude/settings.local.json"]) file(path.join(d, f));
    if (d === HOME) continue; // ~/.claude subdirs already walked above
    for (const sub of ["rules", "skills", "agents", "commands", "output-styles"]) {
      const p = path.join(d, ".claude", sub);
      if (fs.existsSync(p)) walk(p, m);
    }
  }
  m.set("Claude Code state file (mcp/trust keys)", globalConfigSig(dirs));
  return m;
}

export function hashEntries(m) {
  const h = crypto.createHash("sha256");
  for (const [k, v] of [...m].sort((a, b) => (a[0] < b[0] ? -1 : 1))) h.update(k + "\0" + v + "\n");
  return h.digest("hex").slice(0, 20);
}

const last = new Map(); // cwd -> Map, to report what changed between polls

/** {hash, changed: [paths that differ from the previous call for this cwd]} */
export function setupFingerprint(cwd) {
  const m = setupEntries(cwd);
  const prev = last.get(cwd);
  last.set(cwd, m);
  const changed = [];
  if (prev) {
    for (const [k, v] of m) if (prev.get(k) !== v) changed.push(k);
    for (const k of prev.keys()) if (!m.has(k)) changed.push(k);
  }
  return { hash: hashEntries(m), changed: changed.map((p) => p.replace(HOME, "~")).slice(0, 12), files: m.size };
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const t = Date.now();
  const r = setupFingerprint(process.argv[2] || process.cwd());
  console.log(r, Date.now() - t, "ms");
}
