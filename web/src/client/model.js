// The page model: each part's tokens, scaled so they add up to the exact counts.
import { withPrompt } from "../lib/segment.mjs";
import { S } from "./state.js";

// Exact numbers come from the free count_tokens endpoint (S.exact):
//   fixed = everything except the prompt, total = with the current prompt.
// Per-part numbers are the offline estimate scaled to add up to them.
function exactFor() {
  const e = S.exact || {}, typed = S.prompt.trim() !== "";
  const total = typed ? (e.prompt === S.prompt ? e.total : null) : e.fixed;
  return { fixed: e.fixed ?? null, total: total ?? null };
}
export function current() {
  // exactTok: measured with count_tokens (e.g. the deferred-loading overhead), never scaled
  const parts = withPrompt(S.parts, S.prompt).map((p, i) => ({ ...p, i, tok: p.exactTok ?? (p.zero ? 0 : p.est * S.k) }));
  const ex = exactFor();
  const scale = (list, target) => { const s = list.reduce((a, p) => a + p.tok, 0); if (s > 0) for (const p of list) p.tok *= Math.max(0, target) / s; };
  const measured = parts.filter((p) => p.exactTok != null), known = measured.reduce((a, p) => a + p.tok, 0);
  const mineP = parts.filter((p) => p.cat === "prompt"), restP = parts.filter((p) => p.cat !== "prompt" && p.exactTok == null);
  if (ex.fixed != null) {
    scale(restP, ex.fixed - known);
    if (ex.total != null) {
      const left = Math.max(0, ex.total - ex.fixed);
      if (mineP.reduce((a, p) => a + p.tok, 0) > 0) scale(mineP, left); else if (mineP[0]) mineP[0].tok = left;
    }
  } else if (ex.total != null) scale(parts.filter((p) => p.exactTok == null), ex.total - known);
  const cats = {};
  for (const p of parts) {
    const c = (cats[p.cat] ||= { id: p.cat, tok: 0, items: [] });
    c.tok += p.tok; c.items.push(p);
  }
  const list = Object.values(cats).sort((a, b) => b.tok - a.tok);
  const total = ex.total != null ? ex.total : parts.reduce((a, p) => a + p.tok, 0);
  return { parts, cats: list, total, exact: ex.total != null, fixedExact: ex.fixed != null };
}
