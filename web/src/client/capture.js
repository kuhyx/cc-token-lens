// Capturing: ask the server for what Claude Code would send from the chosen folder and mode.
import { current } from "./model.js";
import { countPrompt } from "./prompt-count.js";
import { renderAll } from "./render.js";
import { $, S, clock, esc, fmt, watchMsg } from "./state.js";

export async function loadFolders() {
  const r = await fetch("/api/folders").then((r) => r.json());
  $("folders").innerHTML = r.folders.map((f) => `<option value="${esc(f)}">`).join("");
  $("folder").value = localStorage.getItem("cctl.folder") || r.folders[0] || r.home;
}

// useCache: the server answers at once with the last capture of this folder and mode
// (even a stale one, flagged `stale`) and refreshes it in the background. The newest call
// wins: a slower answer to an older one (other folder or mode) is dropped.
let seq = 0;
// Under the wait nothing is reached, by pointer or by key (WCAG 2.4.12); focus then returns.
let held = null;
function cover(on) {
  const main = document.querySelector("main");
  if (on === main.inert) return;
  if (on) held = document.activeElement;
  main.inert = on;
  if (!on) held?.focus?.({ preventScroll: true });
}
export async function captureNow(auto, useCache = false) {
  const my = ++seq, cwd = $("folder").value, mode = S.mode;
  S.busy = true; S.pending = null;
  const why = auto && auto.changed ? auto.changed : null;
  let fromCache = null;
  if (auto?.refresh) { if (!auto.stale) watchMsg("⟳ Saved", "busy"); }
  else if (why) watchMsg(`⟳ ${esc(why.join(", ") || "config")}`, "busy");
  // the overlay only for a real wait: a cached answer arrives before it would show
  const overlay = auto ? null : setTimeout(() => { if (my !== seq) return;
    $("loading").innerHTML = '<app-progress aria-label="Capturing"></app-progress>'; $("loading").hidden = false;
    cover(true);
  }, 150);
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
      watchMsg(`✓ ${clock()} · ${esc(why.join(", ") || "setup")}${delta}`, "fresh");
    } else if (d.stale) watchMsg(`⟳ ${clock(d.capturedAt)}`, "busy");
    else watchMsg(`👁️ ${clock(d.capturedAt)}`);
  } catch (e) {
    if (my !== seq) return;
    $("error").hidden = false; $("errortext").textContent = e.message;
    watchMsg(`⚠ Failed ${clock()}`, "bad");
    try { S.setup = (await fetch("/api/setup?cwd=" + encodeURIComponent(S.cwd)).then((r) => r.json())).hash || S.setup; } catch {}
  } finally {
    clearTimeout(overlay);
    if (my === seq) { $("loading").hidden = true; $("loading").replaceChildren(); cover(false); S.busy = false; }
  }
  if (fromCache && my === seq) captureNow(fromCache);
}
