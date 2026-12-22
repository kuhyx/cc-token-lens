// Squarified treemap layout: items {v} into the rectangle, area = v.
export function squarify(items, x, y, w, h, out) {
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
