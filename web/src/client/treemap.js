// Where every token goes: a squarified treemap, area = tokens, with a hover tooltip.
import { CATS } from "../lib/segment.mjs";
import { current } from "./model.js";
import { $, esc, fmt } from "./state.js";

function squarify(items, x, y, w, h, out) {
  items = items.filter((d) => d.v > 0);
  if (!items.length) return out;
  const total = items.reduce((a, d) => a + d.v, 0);
  const scale = (w * h) / total;
  let rest = items.map((d) => ({ ...d, a: d.v * scale }));
  while (rest.length) {
    const side = Math.min(w, h);
    let row = [rest[0]], best = worst(row, side), i = 1;
    while (i < rest.length) {
      const cand = [...row, rest[i]], wv = worst(cand, side);
      if (wv > best) break;
      row = cand; best = wv; i++;
    }
    const ra = row.reduce((a, d) => a + d.a, 0);
    if (w >= h) { const cw = ra / h; let cy = y; for (const d of row) { const ch = d.a / cw; out.push({ ...d, x, y: cy, w: cw, h: ch }); cy += ch; } x += cw; w -= cw; }
    else { const ch = ra / w; let cx = x; for (const d of row) { const cw = d.a / ch; out.push({ ...d, x: cx, y, w: cw, h: ch }); cx += cw; } y += ch; h -= ch; }
    rest = rest.slice(row.length);
  }
  return out;
}
function worst(row, side) {
  const s = row.reduce((a, d) => a + d.a, 0), mx = Math.max(...row.map((d) => d.a)), mn = Math.min(...row.map((d) => d.a));
  return Math.max((side * side * mx) / (s * s), (s * s) / (side * side * mn));
}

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
      html += `<div class="tile" data-i="${p.i}" style="left:${t.x}px;top:${t.y}px;width:${t.w}px;height:${t.h}px;--c:${col}">
        ${big ? `<b>${esc(p.label)}</b><span>${fmt(p.tok)}</span>` : ""}</div>`;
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
