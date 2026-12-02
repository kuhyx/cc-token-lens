import { current } from "./model.js";
import { renderAll, renderFoot } from "./render.js";
import { $, esc, fmt, S, clock, watchMsg } from "./state.js";

// ---------- data ----------
export async function loadFolders() {
  const r = await fetch("/api/folders").then((r) => r.json());
  $("folders").innerHTML = r.folders.map((f) => `<option value="${esc(f)}">`).join("");
  $("folder").value = localStorage.getItem("cctl.folder") || r.folders[0] || r.home;
}
// useCache: the server answers at once with the last capture of this folder and mode
// (even a stale one, flagged `stale`) and refreshes it in the background. The newest call
// wins: a slower answer to an older one (other folder or mode) is dropped.
let seq = 0;
export async function captureNow(auto, useCache = false) {
  const my = ++seq, cwd = $("folder").value, mode = S.mode;
  S.busy = true; S.pending = null;
  const why = auto && auto.changed ? auto.changed : null;
  let fromCache = null;
  if (auto?.refresh) { if (!auto.stale) watchMsg("Showing the saved capture · refreshing…", "busy"); }
  else if (why) watchMsg(`Setup changed (${esc(why.join(", ") || "config")}) — re-capturing…`, "busy");
  // the overlay only for a real wait: a cached answer arrives before it would show
  const overlay = auto ? null : setTimeout(() => { if (my === seq) $("loading").hidden = false; }, 150);
  $("error").hidden = true;
  const before = S.lastTotal;
  try {
    const res = await fetch("/api/simulate", { method: "POST", headers: { "content-type": "application/json", "x-cctl": "1" },
      body: JSON.stringify({ cwd, mode, prompt: S.prompt, cached: useCache }) });
    const d = await res.json();
    if (my !== seq) return;
    S.cwd = cwd;
    if (!res.ok) throw new Error(d.error || res.statusText);
    S.data = d; S.parts = d.parts; S.k = d.calib.k; S.calib = d.calib; S.raw = d.raw; S.setup = d.setup;
    S.exact = d.exact || null;
    // a saved capture can be stale (date, git status, hook output) and from disk has no
    // credentials for typed prompts: show it at once, then refresh in the background
    fromCache = d.cached ? { refresh: true, stale: !!d.stale } : null;
    // prompt typed while capturing: count that one too
    if (S.prompt.trim() && S.exact && S.exact.prompt !== S.prompt) countPrompt();
    localStorage.setItem("cctl.folder", cwd);
    const y = scrollY; renderAll(true); if (why || auto?.refresh) scrollTo(0, y);
    S.lastTotal = current().total;
    if (why) {
      const delta = before == null ? "" : ` · ${S.lastTotal - before >= 0 ? "+" : "−"}${fmt(Math.abs(S.lastTotal - before))} tokens`;
      watchMsg(`Auto-refreshed ${clock()} — ${esc(why.join(", ") || "setup")} changed${delta}`, "fresh");
    } else if (d.stale) watchMsg(`Showing the capture from ${clock(d.capturedAt)} (setup changed since) · refreshing…`, "busy");
    else watchMsg(`Watching your Claude Code setup · captured ${clock(d.capturedAt)}`);
  } catch (e) {
    if (my !== seq) return;
    $("error").hidden = false; $("error").textContent = "⚠ " + e.message;
    watchMsg(`Capture failed ${clock()} — will retry on the next setup change`, "bad");
    try { S.setup = (await fetch("/api/setup?cwd=" + encodeURIComponent(S.cwd)).then((r) => r.json())).hash || S.setup; } catch {}
  } finally {
    clearTimeout(overlay);
    if (my === seq) { $("loading").hidden = true; S.busy = false; }
  }
  if (fromCache && my === seq) captureNow(fromCache);
}

// ---------- auto-refresh on setup changes ----------
// Poll a cheap fingerprint; once a change has settled for one poll
// (editors write in bursts), re-capture.
export async function watchTick() {
  if (S.busy || !S.setup || !S.cwd) return;
  try {
    const r = await fetch("/api/setup?cwd=" + encodeURIComponent(S.cwd)).then((r) => r.json());
    if (!r.hash) return;
    if (r.hash === S.setup) { S.pending = null; return; }
    if (S.pending && S.pending.hash === r.hash) return captureNow({ changed: S.pending.changed });
    S.pending = { hash: r.hash, changed: [...new Set([...(S.pending?.changed || []), ...r.changed])] };
  } catch {}
}
setInterval(watchTick, 1500);
document.addEventListener("visibilitychange", () => { if (!document.hidden) watchTick(); });

// exact total for the typed prompt (free count_tokens call, debounced)

export async function countPrompt() {
  const p = S.prompt;
  if (!p.trim() || !S.exact || S.exact.error) return;
  try {
    const r = await fetch("/api/count", { method: "POST", headers: { "content-type": "application/json", "x-cctl": "1" },
      body: JSON.stringify({ prompt: p }) }).then((r) => r.json());
    if (r.error) { S.countErr = r.error; renderFoot(); return; } // e.g. rate limit: next keystroke retries
    S.countErr = null;
    if (S.exact && r.prompt === S.prompt) { S.exact.prompt = r.prompt; S.exact.total = r.total; renderAll(false); renderFoot(); }
  } catch {}
}
