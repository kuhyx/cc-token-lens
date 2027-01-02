// "The exact request": every block in wire order, with its text and why it can't be removed.
import { FIXED } from "../lib/fixed.mjs";
import { CATS } from "../lib/segment.mjs";
import { $, S, esc, fmt } from "./state.js";

// The mark on a block that stays in the request, by its `fixed` key.
const BADGES = {
  identity: ["🔒", "required"],
  separateTool: ["🧩", "separate"],
  deferOverhead: ["📏", "measured"],
};

function blockHtml(p) {
  const col = CATS[p.cat].color;
  const open = p.cat === "prompt" || p.cat === "claudemd";
  const text = p.isPrompt && !S.prompt ? "∅ Empty" : p.text;
  const fx = p.fixed && FIXED[p.fixed];
  return `<details class="blk card has-tone" id="blk-${p.i}" style="--tone:${col}" ${open ? "open" : ""}>
    <summary><i class="dot"></i><span class="cat">${esc(CATS[p.cat].name)}</span><span class="lab">${esc(p.label)}</span>
      ${fx ? `<span><i class="dot is-warning"></i> ${BADGES[p.fixed].join(" ")}</span>` : ""}
      <span class="where">${esc(p.where)}</span><span class="tok">${p.zero ? "0 · ⊘ deferred" : (p.exactTok != null ? "" : "≈ ") + fmt(p.tok)}</span></summary>
    <pre>${esc(text)}</pre>${fx ? fixedHtml(fx) : ""}</details>`;
}
function fixedHtml(fx) {
  return `<div class="why">
    <p><b>Why</b> ${esc(fx.why)}</p>
    <p><b>Evidence</b></p><ul>${fx.proof.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
    ${fx.sources.length ? "<p><b>Sources</b></p>" : ""}${fx.sources.map((s) => `<div class="src">
      <a href="${esc(s.url)}" target="_blank" rel="noopener noreferrer">${esc(s.title)}</a> <span class="url">${esc(s.url)}</span>
      ${s.quotes.map((q) => `<blockquote>“${esc(q)}”</blockquote>`).join("")}</div>`).join("")}
    <p class="muted small">${esc(fx.checked)}</p></div>`;
}
export function renderBlocks(m) {
  $("blocks").innerHTML = m.parts.map(blockHtml).join("");
  $("raw").textContent = JSON.stringify(S.raw, null, 2);
}
export function updatePromptBlock(m) {
  for (const p of m.parts) if (p.isPrompt) {
    const el = $("blk-" + p.i);
    if (el) el.outerHTML = blockHtml(p);
  }
}

// open a block and scroll to it (treemap tiles and category rows carry its index)
export function jumpToBlock(i) {
  const el = $("blk-" + i);
  if (!el) return;
  el.open = true;
  el.scrollIntoView({ behavior: "smooth", block: "start" });
  el.classList.add("is-on"); setTimeout(() => el.classList.remove("is-on"), 1200);
}
