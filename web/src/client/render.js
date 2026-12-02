import { FIXED } from "../lib/fixed.mjs";
import { CATS } from "../lib/segment.mjs";
import { current } from "./model.js";
import { $, esc, fmt, S } from "./state.js";
import { renderTreemap } from "./treemap.js";

// ---------- render ----------
export function renderAll(full) {
  const m = current();
  renderHero(m); renderTreemap(m); renderCats(m);
  if (full) { renderBlocks(m); renderFoot(); }
  else updatePromptBlock(m);
}

export function renderHero(m) {
  const mine = m.cats.find((c) => c.id === "prompt")?.tok || 0;
  document.querySelector(".big .approx").textContent = m.exact ? "" : "≈";
  $("total").textContent = fmt(m.total);
  $("total").title = m.exact ? "exact: Anthropic's count_tokens endpoint (free, no tokens spent)" : "offline estimate";
  $("fixed").textContent = fmt(m.total - mine);
  $("mine").textContent = fmt(mine);
  $("pct").textContent = (100 * m.total / 200000).toFixed(1) + "%";
  const bits = m.cats.filter((c) => c.tok >= 1).map((c) => {
    let s = `<b style="color:${CATS[c.id].color}">${fmt(c.tok)}</b> on ${esc(CATS[c.id].name.toLowerCase())}`;
    if (c.id === "tools") {
      const top = c.items.filter((x) => x.tok > 0).sort((a, b) => b.tok - a.tok).slice(0, 4);
      s += ` (${top.map((x) => `${esc(x.label)} ${fmt(x.tok)}`).join(", ")}${c.items.length > 4 ? ", …" : ""})`;
    }
    return s;
  });
  $("sentence").innerHTML = `Your Claude Code session spends ${bits.join(", ")} — in total <b>${fmt(m.total)}</b> tokens, every time a new session starts.`;
  // donut
  const R = 85, C = 2 * Math.PI * R;
  let off = 0, svg = `<circle cx="110" cy="110" r="${R}" fill="none" stroke="#1b2333" stroke-width="30"/>`;
  for (const c of m.cats) {
    const len = m.total ? (c.tok / m.total) * C : 0;
    if (len < 0.5) continue;
    svg += `<circle cx="110" cy="110" r="${R}" fill="none" stroke="${CATS[c.id].color}" stroke-width="30"
      stroke-dasharray="${Math.max(0, len - 1.5)} ${C}" stroke-dashoffset="${-off}" transform="rotate(-90 110 110)"><title>${esc(CATS[c.id].name)}: ${fmt(c.tok)}</title></circle>`;
    off += len;
  }
  svg += `<text x="110" y="106" text-anchor="middle" class="dn">${fmt(m.total)}</text><text x="110" y="128" text-anchor="middle" class="dl">tokens</text>`;
  $("donut").innerHTML = svg;
  $("legend").innerHTML = m.cats.filter((c) => c.tok >= 1).map((c) =>
    `<li><i style="background:${CATS[c.id].color}"></i>${esc(CATS[c.id].name)}<span>${(100 * c.tok / m.total).toFixed(1)}%</span></li>`).join("");
}


export function renderCats(m) {
  $("cats").innerHTML = m.cats.map((c) => {
    const col = CATS[c.id].color;
    const items = [...c.items].sort((a, b) => b.tok - a.tok);
    const max = Math.max(1, ...items.map((x) => x.tok));
    return `<div class="card cat" style="--c:${col}">
      <div class="cathead"><i></i><h3>${esc(CATS[c.id].name)}</h3><b>${fmt(c.tok)}</b></div>
      <div class="catpct">${(100 * c.tok / (m.total || 1)).toFixed(1)}% of the request</div>
      <ul>${items.slice(0, 14).map((x) => `<li data-i="${x.i}" title="${esc(x.note || x.where)}">
          <span class="lab">${esc(x.label)}${x.zero ? ' <em>deferred</em>' : ""}</span>
          <span class="bar"><span style="width:${(100 * x.tok / max).toFixed(1)}%"></span></span>
          <span class="num">${fmt(x.tok)}</span></li>`).join("")}
        ${items.length > 14 ? `<li class="more">+ ${items.length - 14} more (${fmt(items.slice(14).reduce((a, x) => a + x.tok, 0))})</li>` : ""}
      </ul></div>`;
  }).join("");
}

export function blockHtml(p) {
  const col = CATS[p.cat].color;
  const open = p.cat === "prompt" || p.cat === "claudemd";
  const text = p.isPrompt && !S.prompt ? "(empty — type your prompt above)" : p.text;
  const fx = p.fixed && FIXED[p.fixed];
  return `<details class="blk" id="blk-${p.i}" style="--c:${col}" ${open ? "open" : ""}>
    <summary><i></i><span class="cat">${esc(CATS[p.cat].name)}</span><span class="lab">${esc(p.label)}</span>
      ${fx ? `<span class="fixed">${fx.icon || "🔒"} ${esc(fx.badge)}</span>` : ""}
      <span class="where">${esc(p.where)}</span><span class="tok">${p.zero ? "0 · deferred" : (p.exactTok != null ? "" : "≈ ") + fmt(p.tok)}</span></summary>
    <pre>${esc(text)}</pre>${fx ? fixedHtml(fx) : ""}</details>`;
}
export function fixedHtml(fx) {
  return `<div class="why">
    <p><b>${esc(fx.heading || "Why it can't be removed.")}</b> ${esc(fx.why)}</p>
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
export function renderFoot() {
  const c = S.calib, d = S.data, m = current(), e = S.exact || {};
  const head = `Captured from Claude Code <b>${esc(d.version.split(" ")[0] || "")}</b> (${esc(d.mode)}, model ${esc(d.model)}) in ${d.ms} ms. Content is exact. `;
  const est = `offline estimate (Claude's tokenizer isn't public), calibrated against the exact API usage of your last ${c.n} real sessions: ` +
    `typical error ±${(100 * c.medianErr).toFixed(1)}%, 90% within ±${(100 * c.p90Err).toFixed(1)}%`;
  const err = e.error || S.countErr;
  let body;
  if (m.exact) body = `The total is <b>exact</b>: Anthropic's free count_tokens endpoint (no tokens spent) counted this very request` +
    (m.fixedExact ? (e.fixedVia ? ` (the part before your prompt: counted with a ${esc(e.fixedVia)}, minus its 1 token, because the API ` +
      `can't count an empty prompt)` : ` with and without your prompt`) : ``) + `. Per-part numbers are an ${est}, scaled to add up to the exact ` +
    (m.fixedExact ? `numbers.` : `total.`);
  else if (!S.prompt.trim() && !m.fixedExact && !err) body = `Type a prompt to get the <b>exact</b> total (in this mode the prompt is the whole first message, so the request can't be counted without it). Until then: ${est}.`;
  else body = `Token counts are an ${est}.`;
  $("foot").innerHTML = head + body + (err ? ` <span class="bad">Exact count unavailable: ${esc(err)}</span>` : "");
}
