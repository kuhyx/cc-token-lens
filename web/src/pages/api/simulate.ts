import type { APIRoute } from "astro";
import fs from "node:fs";
import { setupFingerprint } from "../../lib/setup.mjs";
import { last } from "../../lib/last.mjs";
import { cachedCapture } from "../../lib/cache.mjs";
import { ensure, warm } from "../../lib/warm.mjs";

// What Claude Code would send from `cwd` in `mode`. With `cached`, the last capture is
// returned at once (flagged `stale` when the setup changed since) while a fresh one
// runs in the background; the page then asks again without `cached` and joins that run.
export const POST: APIRoute = async ({ request }) => {
  // custom header => browsers must preflight => other sites can't trigger this
  if (request.headers.get("x-cctl") !== "1") return new Response("forbidden", { status: 403 });
  const { cwd, mode: asked, cached } = await request.json();
  if (typeof cwd !== "string" || !fs.existsSync(cwd) || !fs.statSync(cwd).isDirectory())
    return Response.json({ error: `Folder not found: ${cwd}` }, { status: 400 });
  const t0 = Date.now();
  const mode = asked === "print" ? "print" : "interactive";
  const hit = cached ? cachedCapture(cwd, mode, setupFingerprint(cwd).hash) : null;
  if (hit) {
    // from disk there are no credentials: /api/count must not count another folder's request
    last.body = hit.body ?? null; last.req = hit.req ?? null; last.at = Date.now();
    if (hit.stale || !hit.req) ensure(cwd, mode, { now: true }); // the page asks for it next
    warm(cwd, mode === "print" ? "interactive" : "print");
    return Response.json({ ...hit.response, cached: hit.source, stale: hit.stale, ms: Date.now() - t0 });
  }
  try {
    const { response, body, req } = await ensure(cwd, mode, { now: true });
    last.body = body; last.req = req; last.at = Date.now();
    return Response.json(response);
  } catch (e: any) {
    return Response.json({ error: String(e?.message || e) }, { status: 500 });
  }
};
