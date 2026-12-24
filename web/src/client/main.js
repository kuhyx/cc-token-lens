// Start-up and event wiring.
import { jumpToBlock } from "./blocks.js";
import { captureNow, loadFolders } from "./capture.js";
import { current } from "./model.js";
import { countPrompt } from "./prompt-count.js";
import { renderAll } from "./render.js";
import { $, S } from "./state.js";
import { renderTreemap, wireTreemapTooltip } from "./treemap.js";
import { startWatching } from "./watch.js";

document.addEventListener("click", (e) => {
  const t = e.target.closest("[data-i]");
  if (t) jumpToBlock(+t.dataset.i);
});
wireTreemapTooltip();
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
  for (const x of $("mode").children) { x.classList.toggle("is-on", x === b); x.setAttribute("aria-pressed", x === b); }
  captureNow(null, true);
});
$("expand").onclick = () => document.querySelectorAll(".blk").forEach((d) => (d.open = true));
$("collapse").onclick = () => document.querySelectorAll(".blk").forEach((d) => (d.open = false));
$("rawbtn").onclick = () => { $("raw").hidden = !$("raw").hidden; $("blocks").hidden = !$("raw").hidden; };
$("copy").onclick = () => navigator.clipboard.writeText($("raw").hidden ? current().parts.map((p) => p.text).join("\n") : $("raw").textContent);
addEventListener("resize", () => S.parts.length && renderTreemap(current()));

startWatching();
loadFolders().then(() => captureNow(null, true));
