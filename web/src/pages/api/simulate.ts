import type { APIRoute } from "astro";
import fs from "node:fs";
import { capture } from "../../lib/capture.mjs";
import { calibration } from "../../lib/calibrate.mjs";
import { setupFingerprint } from "../../lib/setup.mjs";
import { segmentRequest, PLACEHOLDER } from "../../lib/segment.mjs";
import { applyProxyStrip } from "../../lib/proxy.mjs";
import { countTokens, withPromptBody, withoutPromptBody } from "../../lib/count.mjs";
import { last } from "../../lib/last.mjs";

export const POST: APIRoute = async ({ request }) => {
  // custom header => browsers must preflight => other sites can't trigger this
  if (request.headers.get("x-cctl") !== "1") return new Response("forbidden", { status: 403 });
  const { cwd, mode, prompt } = await request.json();
  if (typeof cwd !== "string" || !fs.existsSync(cwd) || !fs.statSync(cwd).isDirectory())
    return Response.json({ error: `Folder not found: ${cwd}` }, { status: 400 });
  const t0 = Date.now();
  try {
    const cap = await capture({ cwd, prompt: PLACEHOLDER, mode: mode === "print" ? "print" : "interactive" });
    if (!cap.main) return Response.json({ error: "Claude Code did not send a request (folder not trusted yet? open Claude Code there once)." }, { status: 502 });
    // Show what actually leaves the machine: cc_strip_proxy's removals applied.
    const { body, stats: proxy } = applyProxyStrip(cap.main.body);
    const { metadata, ...shown } = body; // metadata carries device/account ids; keep it out of the UI
    last.body = body; last.req = cap.main; last.at = Date.now();
    // EXACT counts from the free count_tokens endpoint (no tokens spent).
    // fixed: everything except the prompt; null when the prompt is the whole message.
    // total: with the prompt typed so far (only if non-empty: the API rejects empty text).
    const exact: { fixed: number | null; total: number | null; prompt: string; deferOverhead?: number; fixedVia?: string; error?: string } =
      { fixed: null, total: null, prompt: typeof prompt === "string" ? prompt : "" };
    // Deferred tool definitions cost nothing, but while ANY tool is deferred the API adds a flat
    // overhead of its own (measured 93 tokens, 2026-11-29). Measure it: same request, deferred tools removed.
    const hasDeferred = (body.tools || []).some((t: any) => t.defer_loading);
    try {
      const nb = withoutPromptBody(body);
      const ref = nb ?? withPromptBody(body, ".");
      const noDefer = { ...ref, tools: (ref.tools || []).filter((t: any) => !t.defer_loading) };
      if (!noDefer.tools.length) delete noDefer.tools;
      // When the prompt is the whole first message (interactive mode once the proxy has
      // removed the userEmail reminder), the request can't be counted without it: the API
      // rejects empty text. Count it with a one-character prompt instead and subtract
      // that character. "." and "a" are 1 token each: both counted 1647, "hi" 1648
      // (2026-11-29). This reproduced a real billed request exactly.
      const [f, t, r, ra, nd] = await Promise.all([
        nb ? countTokens(nb, cap.main) : null,
        exact.prompt.trim() ? countTokens(withPromptBody(body, exact.prompt), cap.main) : null,
        !nb ? countTokens(ref, cap.main) : null,
        !nb ? countTokens(withPromptBody(body, "a"), cap.main) : null,
        hasDeferred ? countTokens(noDefer, cap.main) : null,
      ]);
      exact.total = t;
      exact.fixed = f;
      // only trusted when two different 1-character prompts agree (each is then 1 token)
      if (f == null && r != null && r === ra) { exact.fixed = r - 1; exact.fixedVia = "one-character prompt"; }
      if (nd != null) exact.deferOverhead = Math.max(0, (f ?? r) - nd);
    } catch (e: any) {
      exact.error = String(e?.message || e);
    }
    const parts = segmentRequest(body, { stripSystem: false });
    if (exact.deferOverhead) {
      const names = (body.tools || []).filter((t: any) => t.defer_loading).map((t: any) => t.name);
      // right after the tool definitions, so the block list stays in wire order
      const at = parts.map((p: any) => p.cat).lastIndexOf("tools") + 1;
      parts.splice(at, 0, { cat: "tools", label: "Deferred-loading overhead", where: "added by the API",
        exactTok: exact.deferOverhead, fixed: "deferOverhead", est: 0,
        text: `Not in the request body: the API adds this while at least one tool has defer_loading: true.\n` +
          `Measured: this request counted with and without its deferred tools (${names.join(", ")}).\n` +
          `The deferred definitions themselves cost 0.` });
    }
    return Response.json({
      exact,
      ms: Date.now() - t0,
      mode: cap.mode,
      model: body.model,
      version: cap.main.headers["user-agent"] || "",
      // full system prompt: the strip regex removed text that IS sent and billed
      parts,
      raw: shown,
      calib: calibration(),
      sideRequests: cap.all.length - 1,
      proxy, // {env, email} removed by cc_strip_proxy, or null when settings.json doesn't use it
      setup: setupFingerprint(cwd).hash, // baseline the page watches for changes
    });
  } catch (e: any) {
    return Response.json({ error: String(e?.message || e) }, { status: 500 });
  }
};
