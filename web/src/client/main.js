// Event wiring and start-up.
import { CATS } from "../lib/segment.mjs";
import { loadFolders, captureNow, countPrompt } from "./capture.js";
import { current } from "./model.js";
import { renderAll } from "./render.js";
import { $, esc, fmt, S } from "./state.js";
import { renderTreemap } from "./treemap.js";

// ---------- interactions ----------
function jump(i) {
  const el = $("blk-" + i);
  if (!el) return;
  el.open = true;
  el.scrollIntoView({ behavior: "smooth", block: "start" });
  el.classList.add("flash"); setTimeout(() => el.classList.remove("flash"), 1200);
}
document.addEventListener("click", (e) => {
  const t = e.target.closest("[data-i]");
  if (t) jump(+t.dataset.i);
});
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

let deb, cdeb;
$("prompt").addEventListener("input", (e) => {
  S.prompt = e.target.value;
  clearTimeout(deb); deb = setTimeout(() => S.parts.length && renderAll(false), 60);
  clearTimeout(cdeb); cdeb = setTimeout(countPrompt, 500);
});
$("refresh").onclick = () => captureNow();
$("folder").addEventListener("change", () => captureNow(null, true));
$("mode").addEventListener("click", (e) => {
  const b = e.target.closest("button"); if (!b) return;
  S.mode = b.dataset.mode;
  for (const x of $("mode").children) x.classList.toggle("on", x === b);
  captureNow(null, true);
});
$("expand").onclick = () => document.querySelectorAll(".blk").forEach((d) => (d.open = true));
$("collapse").onclick = () => document.querySelectorAll(".blk").forEach((d) => (d.open = false));
$("rawbtn").onclick = () => { $("raw").hidden = !$("raw").hidden; $("blocks").hidden = !$("raw").hidden; };
$("copy").onclick = () => navigator.clipboard.writeText($("raw").hidden ? current().parts.map((p) => p.text).join("\n") : $("raw").textContent);
addEventListener("resize", () => S.parts.length && renderTreemap(current()));

loadFolders().then(() => captureNow(null, true));
