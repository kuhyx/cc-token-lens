// Auto-refresh: poll a cheap fingerprint of the Claude Code setup; once a change has
// settled for one poll (editors write in bursts), re-capture.
import { captureNow } from "./capture.js";
import { S } from "./state.js";

async function watchTick() {
  if (S.busy || !S.setup || !S.cwd) return;
  try {
    const r = await fetch("/api/setup?cwd=" + encodeURIComponent(S.cwd)).then((r) => r.json());
    if (!r.hash) return;
    if (r.hash === S.setup) { S.pending = null; return; }
    if (S.pending && S.pending.hash === r.hash) return captureNow({ changed: S.pending.changed });
    S.pending = { hash: r.hash, changed: [...new Set([...(S.pending?.changed || []), ...r.changed])] };
  } catch {}
}

export function startWatching() {
  setInterval(watchTick, 1500);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) watchTick(); });
}
