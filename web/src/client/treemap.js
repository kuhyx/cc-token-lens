// Where every token goes: a squarified treemap, area = tokens, with a hover tooltip.
import { CATS } from "../lib/segment.mjs";
import { squarify } from "../lib/squarify.js";
import { current } from "./model.js";
import { $, esc, fmt } from "./state.js";

export function renderTreemap(m) {
  const el = $("treemap"), W = el.clientWidth, H = el.clientHeight;
  // group by category first, then items inside each category block
  const groups = squarify(m.cats.map((c) => ({ v: c.tok, c })), 0, 0, W, H, []);
  let html = "";
  for (const g of groups) {
    const items = g.c.items.map((p) => ({ v: p.tok, p })).sort((a, b) => b.v - a.v);
    const tiles = squarify(items, g.x, g.y, g.w, g.h, []);
    for (const t of tiles) {
      const p = t.p, col = CATS[p.cat].color, big = t.w > 70 && t.h > 34;
      html += `<button type="button" class="tile bare" data-i="${p.i}" style="left:${t.x}px;top:${t.y}px;width:${t.w}px;height:${t.h}px;--tone:${col}">
        ${big ? `<b>${esc(p.label)}</b><span>${fmt(p.tok)}</span>` : ""}</button>`;
    }
  }
  el.innerHTML = html;
}

export function wireTreemapTooltip() {
  const tip = $("tip");
  $("treemap").addEventListener("mousemove", (e) => {
    const t = e.target.closest(".tile");
    if (!t) return (tip.hidden = true);
    const p = current().parts[+t.dataset.i];
    tip.hidden = false;
    tip.innerHTML = `<b style="color:${CATS[p.cat].color}">${esc(CATS[p.cat].name)}</b><div>${esc(p.label)}</div><div class="tt">≈ ${fmt(p.tok)} tokens</div><div class="muted small">${esc(p.text.slice(0, 160))}…</div>`;
    tip.style.left = Math.min(e.clientX + 14, innerWidth - 340) + "px";
    tip.style.top = e.clientY + 14 + "px";
  });
  $("treemap").addEventListener("mouseleave", () => (tip.hidden = true));
}
