// The summary: hero numbers and donut, per-category cards, and the footer on how exact it is.
import { CATS } from "../lib/segment.mjs";
import { renderBlocks, updatePromptBlock } from "./blocks.js";
import { current } from "./model.js";
import { $, S, esc, fmt } from "./state.js";
import { renderTreemap } from "./treemap.js";

export function renderAll(full) {
  const m = current();
  renderHero(m); renderTreemap(m); renderCats(m);
  if (full) { renderBlocks(m); renderFoot(); }
  else updatePromptBlock(m);
}

function renderHero(m) {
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
  let off = 0, svg = `<circle cx="110" cy="110" r="${R}" fill="none" style="stroke:var(--border)" stroke-width="30"/>`;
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
    `<li><i class="dot" style="--tone:${CATS[c.id].color}"></i>${esc(CATS[c.id].name)}<span>${(100 * c.tok / m.total).toFixed(1)}%</span></li>`).join("");
}

function renderCats(m) {
  $("cats").innerHTML = m.cats.map((c) => {
    const col = CATS[c.id].color;
    const items = [...c.items].sort((a, b) => b.tok - a.tok);
    const max = Math.max(1, ...items.map((x) => x.tok));
    return `<div class="card cat has-tone" style="--tone:${col}">
      <div class="cathead"><i class="dot"></i><h3>${esc(CATS[c.id].name)}</h3><b>${fmt(c.tok)}</b></div>
      <div class="catpct">${(100 * c.tok / (m.total || 1)).toFixed(1)}% of the request</div>
      <ul>${items.slice(0, 14).map((x) => `<li class="list-row" data-i="${x.i}" title="${esc(x.note || x.where)}">
          <span class="lab">${esc(x.label)}${x.zero ? ' <em class="pill">sent, not in context</em>' : ""}</span>
          <span class="bar"><span style="width:${(100 * x.tok / max).toFixed(1)}%"></span></span>
          <span class="num">${fmt(x.tok)}</span></li>`).join("")}
        ${items.length > 14 ? `<li class="more">+ ${items.length - 14} more (${fmt(items.slice(14).reduce((a, x) => a + x.tok, 0))})</li>` : ""}
      </ul></div>`;
  }).join("");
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
