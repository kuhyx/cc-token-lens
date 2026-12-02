// The exact total for the typed prompt: the free count_tokens endpoint, through /api/count.
import { renderAll, renderFoot } from "./render.js";
import { S } from "./state.js";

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
