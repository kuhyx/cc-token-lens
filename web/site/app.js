import { fromDrop, fromInput } from "./pick.js";
import { squarify } from "./squarify.js";
import * as store from "./store.js";

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
const fmt = (n) => Math.round(n).toLocaleString("en-US");
const COLORS = ["#5aa9ff", "#ffb547", "#b18cff", "#3ddc97", "#ff6b81", "#38d6e8", "#ff8bd1", "#e2e86b", "#ff9259", "#8fd14f", "#c9a26b", "#9aa7bd"];
const STRIP = "cc-token-lens:strip"; // sandbox.js adds the app prefix

const worker = new Worker("worker.js", { type: "module" });
const waiting = new Map();
let seq = 0;
worker.onmessage = ({ data }) => {
  if (data.progress) return busy("Reading", data.progress);
  const w = waiting.get(data.id);
  waiting.delete(data.id);
  data.error ? w.reject(new Error(data.error)) : w.resolve(data.ok);
};
worker.onerror = (e) => fail(new Error("⚠ Worker: " + (e.message || "?")));
const ask = (cmd, args) => new Promise((resolve, reject) => {
  waiting.set(++seq, { resolve, reject });
  worker.postMessage({ id: seq, cmd, args });
});

const S = { sessions: [], path: null, rid: null, data: null, sample: false, colors: {} };

const STEPS = ["Starting", "Reading", "Splitting"];
// Under the wait nothing is reached, by pointer or by key (WCAG 2.4.12); focus then returns.
let held = null;
function cover(on) {
  const main = document.querySelector("main");
  if (on === main.inert) return;
  if (on) held = document.activeElement;
  main.inert = on;
  if (!on) held?.focus?.({ preventScroll: true });
}
/** Shows the wait at this step, `done` (0 to 1) of it over; no step ends the wait. */
function busy(step, done = 0) {
  const wait = $("loading");
  wait.hidden = !step;
  cover(Boolean(step));
  if (!step) return wait.replaceChildren();
  // A new bar for each wait: it counts the time from when it is put on the page.
  const bar = wait.firstChild ?? wait.appendChild(document.createElement("app-progress"));
  const at = STEPS.indexOf(step);
  bar.setAttribute("steps", STEPS.join());
  bar.setAttribute("at", at);
  bar.setAttribute("value", (at + done) / STEPS.length);
}
function fail(err) { busy(""); $("error").hidden = false; $("errortext").textContent = err.message; }
const run = (fn) => async (...a) => { $("error").hidden = true; try { await fn(...a); } catch (e) { fail(e); } busy(""); };

// ---- logs -----------------------------------------------------------------
async function useEntries(entries, note) {
  busy("Reading");
  S.sessions = (await ask("list", { entries })).sort((a, b) => b.mtime - a.mtime);
  $("status").textContent = note;
  $("forget").hidden = S.sample;
  await fillSessions();
}

async function picked(entries) {
  if (!entries.length) throw new Error("∅ Missing: *.jsonl · ~/.claude/projects");
  S.sample = false;
  let kept = false;
  try { kept = await store.save(entries); } catch { /* private window or full disk */ }
  await useEntries(entries, `${fmt(entries.length)} · ` + (kept ? "💾 Saved" : "⚠ Unsaved"));
}

async function sample() {
  const names = await (await fetch("sample/index.json")).json();
  const entries = [];
  for (const [i, path] of names.entries()) {
    const text = await (await fetch("sample/" + path)).text();
    const file = new File([text], path.split("/").pop());
    entries.push({ path, file, mtime: Date.now() - (i + 1) * 3600e3 });
  }
  S.sample = true;
  await useEntries(entries, "⚗️ Sample");
}

const when = (ms) => new Date(ms).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });

async function fillSessions() {
  const subs = $("subs").checked;
  const list = S.sessions.filter((s) => subs || !s.path.includes("subagents/"));
  const shown = list.length ? list : S.sessions;
  $("sessions").innerHTML = shown.map((s) => `<option value="${esc(s.path)}">${esc(when(s.mtime))} · ${fmt(s.size / 1024)} kB · ${esc(s.path.includes("subagents/") ? "↳ " : "")}${esc(s.title || s.path.split("/").pop())}</option>`).join("");
  await openSession(shown[0].path);
}

async function openSession(path) {
  S.path = path;
  $("sessions").value = path;
  busy(S.ready ? "Reading" : "Starting");
  const rows = await ask("open", { path });
  S.ready = true;
  const none = !rows.length;
  $("nothing").hidden = !none;
  $("result").hidden = none;
  if (none) return;
  $("requests").innerHTML = rows.map(rowHtml).join("");
  await showRequest(rows[rows.length - 1].id);
}

function rowHtml(r) {
  const [n, time, source, input, read, write, unc, out] = r.values;
  return `<tr class="tap" data-rid="${esc(r.id)}" tabindex="0"><td>${esc(n)}</td><td>${esc(time)}</td><td class="src">${esc(source)}</td><td>${esc(input)}</td><td class="more">${esc(read)}</td><td class="more">${esc(write)}</td><td class="more">${esc(unc)}</td><td>${esc(out)}</td></tr>`;
}

// ---- one request ------------------------------------------------------------
async function showRequest(rid) {
  S.rid = rid;
  for (const tr of $("requests").children) tr.classList.toggle("is-on", tr.dataset.rid === rid);
  const on = $("requests").querySelector("tr.is-on"), box = $("reqbox");
  if (on) box.scrollTop = on.offsetTop - box.clientHeight / 2;
  busy("Splitting");
  S.data = await ask("show", { rid, strip: $("strip").checked });
  const groups = S.data.rows.filter((r) => !r.parent);
  S.colors = Object.fromEntries(groups.map((g, i) => [g.id, COLORS[i % COLORS.length]]));
  $("summary").innerHTML = S.data.summary.map(([t, tag]) => `<p class="${tag}">${esc(t)}</p>`).join("");
  $("tree").innerHTML = groups.map((g) => groupHtml(g, S.data.rows.filter((r) => r.parent === g.id))).join("");
  $("partnote").textContent = S.data.note;
  $("params").textContent = S.data.params ? "Params: " + JSON.stringify(S.data.params) : "";
  const byName = Object.fromEntries(groups.map((g) => [g.text, S.colors[g.id]]));
  $("parts").innerHTML = S.data.parts.map((p, i) => partHtml({ ...p, color: byName[p.group] }, i)).join("");
  drawMap();
}

function groupHtml(g, items) {
  const [tok, share, , basis] = g.values;
  return `<details class="grp" style="--tone:${S.colors[g.id]}"><summary><i class="dot"></i><span class="lab">${esc(g.text)}</span><span class="tok">${esc(tok)}</span><span class="share">${esc(share)}%</span><span class="basis">${esc(basis)}</span><progress value="${Math.min(100, +share)}" max="100" aria-label="${esc(g.text)} ${esc(share)}%"></progress></summary>
    <ul>${items.map((r) => `<li><button class="list-row" data-group="${esc(g.text)}" data-label="${esc(r.text)}"><span>${esc(r.text)}</span><b>${esc(r.values[0])}</b></button></li>`).join("")}</ul></details>`;
}

const BASIS = { measured: "✓ measured", deferred: "⊘ deferred", overhead: "+ overhead" };
function partHtml(p, i) {
  return `<details class="blk card has-tone" data-i="${i}" id="blk-${i}" style="--tone:${p.color || "#9aa7bd"}"><summary><i class="dot"></i><span class="cat">${esc(p.group)}</span><span class="lab">${esc(p.label)}</span><span class="tok">${BASIS[p.kind] ? "" : "≈ "}${fmt(p.tokens)}${BASIS[p.kind] ? " · " + BASIS[p.kind] : ""}</span></summary><pre></pre></details>`;
}

async function fillText(el) {
  const pre = el.querySelector("pre");
  if (!el.open || pre.textContent) return;
  const text = await ask("text", { i: +el.dataset.i });
  pre.textContent = text.length > 60000 ? text.slice(0, 60000) + `\n… +${fmt(text.length - 60000)}` : text;
}

function jump(group, label) {
  const i = S.data.parts.findIndex((p) => p.group === group && (label == null || p.label === label || p.label.replace(/^#\d+ /, "") === label));
  const el = i >= 0 && $("blk-" + i);
  if (!el) return;
  el.open = true;
  el.scrollIntoView({ behavior: "smooth", block: "start" });
}

function drawMap() {
  const el = $("treemap"), groups = S.data.rows.filter((r) => !r.parent);
  const num = (r) => +r.values[0].replace(/,/g, "");
  const tiles = squarify(groups.map((g) => ({ v: num(g), g })).sort((a, b) => b.v - a.v), 0, 0, el.clientWidth, el.clientHeight, []);
  el.innerHTML = tiles.map((t) => `<button type="button" class="tile bare" data-group="${esc(t.g.text)}" title="${esc(t.g.text)}: ${esc(t.g.values[0])} tokens" style="left:${t.x}px;top:${t.y}px;width:${t.w}px;height:${t.h}px;--tone:${S.colors[t.g.id]}">${t.w > 70 && t.h > 34 ? `<b>${esc(t.g.text)}</b><span>${esc(t.g.values[0])}</span>` : ""}</button>`).join("");
}

// ---- wiring -----------------------------------------------------------------
$("folder").onchange = $("files").onchange = run(async (e) => { const got = fromInput(e.target.files); e.target.value = ""; await picked(got); });
$("pickfolder").onclick = () => $("folder").click();
$("pickfiles").onclick = () => $("files").click();
addEventListener("dragover", (e) => { e.preventDefault(); $("drop").classList.add("is-on"); });
addEventListener("dragleave", () => $("drop").classList.remove("is-on"));
addEventListener("drop", run(async (e) => { e.preventDefault(); $("drop").classList.remove("is-on"); await picked(await fromDrop(e.dataTransfer)); }));
$("forget").onclick = run(async () => { await store.clear(); await sample(); });
$("sessions").onchange = run((e) => openSession(e.target.value));
$("subs").onchange = run(fillSessions);
$("strip").checked = localStorage.getItem(STRIP) !== "0";
$("strip").onchange = run(async () => { localStorage.setItem(STRIP, $("strip").checked ? "1" : "0"); if (S.rid) await showRequest(S.rid); });
$("requests").onclick = run(async (e) => { const tr = e.target.closest("tr"); if (tr) await showRequest(tr.dataset.rid); });
$("requests").onkeydown = (e) => { if (e.key === "Enter") e.target.click(); };
for (const id of ["tree", "treemap"]) $(id).addEventListener("click", (e) => { const b = e.target.closest("button[data-group]"); if (b) jump(b.dataset.group, b.dataset.label); });
$("parts").addEventListener("toggle", (e) => run(fillText)(e.target), true);
let width = innerWidth;
addEventListener("resize", () => { if (innerWidth !== width && S.data) { width = innerWidth; drawMap(); } });

run(async () => {
  let kept = [];
  try { kept = await store.load(); } catch { /* storage off */ }
  if (!kept.length) return sample();
  await useEntries(kept, `${fmt(kept.length)} · 💾 Saved`);
})();
