// One capture turned into what the page shows: Claude Code's request (cc_strip_proxy's
// removals applied), its exact size from the free count_tokens endpoint, and its blocks.
// Captured with no prompt typed: the page counts a typed prompt through /api/count.
import { capture } from "./capture.mjs";
import { calibration } from "./calibrate.mjs";
import { segmentRequest, PLACEHOLDER } from "./segment.mjs";
import { applyProxyStrip } from "./proxy.mjs";
import { countTokens, deferOverheadPair, withPromptBody, withoutPromptBody } from "./count.mjs";

/** {response, body, req}: `setup` is the fingerprint taken before the capture started. */
export async function buildResponse(cwd, mode, setup) {
  const t0 = Date.now();
  const cap = await capture({ cwd, prompt: PLACEHOLDER, mode });
  if (!cap.main) throw new Error("Claude Code did not send a request (folder not trusted yet? open Claude Code there once).");
  // Show what actually leaves the machine: cc_strip_proxy's removals applied.
  const { body, stats: proxy } = applyProxyStrip(cap.main.body);
  const { metadata, ...shown } = body; // metadata carries device/account ids; keep it out of the UI
  // EXACT counts from the free count_tokens endpoint (no tokens spent).
  // fixed: everything except the prompt; null when the prompt is the whole message.
  // total: with a typed prompt; always null here (no prompt is typed during a capture).
  const exact = { fixed: null, total: null, prompt: "" };
  // Deferred tool definitions cost nothing, but while ANY tool is deferred the API adds a flat
  // overhead of its own (measured 93 tokens, 2026-11-29). Measure it: same request, deferred tools removed.
  const hasDeferred = (body.tools || []).some((t) => t.defer_loading);
  try {
    const nb = withoutPromptBody(body);
    const ref = nb ?? withPromptBody(body, ".");
    const { withDefer, noDefer } = deferOverheadPair(ref);
    // the overhead is a detail: its counts failing must not cost the exact totals
    const optional = (b) => countTokens(b, cap.main).catch(() => null);
    // When the prompt is the whole first message (interactive mode once the proxy has
    // removed the userEmail reminder), the request can't be counted without it: the API
    // rejects empty text. Count it with a one-character prompt instead and subtract
    // that character. "." and "a" are 1 token each: both counted 1647, "hi" 1648
    // (2026-11-29). This reproduced a real billed request exactly.
    const [f, t, r, ra, wd, nd] = await Promise.all([
      nb ? countTokens(nb, cap.main) : null,
      null,
      !nb ? countTokens(ref, cap.main) : null,
      !nb ? countTokens(withPromptBody(body, "a"), cap.main) : null,
      hasDeferred ? optional(withDefer) : null,
      hasDeferred ? optional(noDefer) : null,
    ]);
    exact.total = t;
    exact.fixed = f;
    // only trusted when two different 1-character prompts agree (each is then 1 token)
    if (f == null && r != null && r === ra) { exact.fixed = r - 1; exact.fixedVia = "one-character prompt"; }
    if (wd != null && nd != null) exact.deferOverhead = Math.max(0, wd - nd);
  } catch (e) {
    exact.error = String(e?.message || e);
  }
  const parts = segmentRequest(body, { stripSystem: false });
  if (exact.deferOverhead) {
    const names = (body.tools || []).filter((t) => t.defer_loading).map((t) => t.name);
    // right after the tool definitions, so the block list stays in wire order
    const at = parts.map((p) => p.cat).lastIndexOf("tools") + 1;
    parts.splice(at, 0, { cat: "tools", label: "Deferred-loading overhead", where: "added by the API",
      exactTok: exact.deferOverhead, fixed: "deferOverhead", est: 0,
      text: `Not in the request body: the API adds this while at least one tool has defer_loading: true.\n` +
        `Measured: this request counted with and without its deferred tools (${names.join(", ")}).\n` +
        `The deferred definitions themselves cost 0.` });
  }
  const response = {
    exact,
    ms: Date.now() - t0,
    capturedAt: Date.now(),
    mode: cap.mode,
    model: body.model,
    version: cap.main.headers["user-agent"] || "",
    // full system prompt: the strip regex removed text that IS sent and billed
    parts,
    raw: shown,
    calib: calibration(),
    sideRequests: cap.all.length - 1,
    proxy, // {env, email} removed by cc_strip_proxy, or null when settings.json doesn't use it
    setup, // baseline the page watches for changes
  };
  return { response, body, req: cap.main };
}
