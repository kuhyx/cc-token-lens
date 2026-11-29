import type { APIRoute } from "astro";
import { last } from "../../lib/last.mjs";
import { countTokens, withPromptBody } from "../../lib/count.mjs";

// Exact input tokens of the last captured request with `prompt` filled in
// (free count_tokens endpoint, no tokens spent).
export const POST: APIRoute = async ({ request }) => {
  if (request.headers.get("x-cctl") !== "1") return new Response("forbidden", { status: 403 });
  const { prompt } = await request.json();
  if (typeof prompt !== "string" || !prompt.trim() || prompt.length > 200000)
    return Response.json({ error: "prompt must be a non-empty string" }, { status: 400 });
  if (!last.body) return Response.json({ error: "nothing captured yet" }, { status: 409 });
  try {
    return Response.json({ prompt, total: await countTokens(withPromptBody(last.body, prompt), last.req) });
  } catch (e: any) {
    return Response.json({ error: String(e?.message || e) }, { status: 502 });
  }
};
