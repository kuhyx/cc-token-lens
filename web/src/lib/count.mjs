// Exact input-token count for a captured request, from Anthropic's
// /v1/messages/count_tokens endpoint. That endpoint is free (no tokens are
// billed, it is only rate-limited) and runs the same tokenizer as a real call:
// for a real request body it returns exactly the input tokens that call billed.
//
// It authenticates with the headers Claude Code itself sent to the fake API
// during the capture (capture.mjs keeps them in memory only).
import { PLACEHOLDER } from "./segment.mjs";

const UPSTREAM = "https://api.anthropic.com";
// count_tokens accepts the parts of a request that are counted, nothing else
const FIELDS = ["model", "messages", "system", "tools", "thinking", "tool_choice",
  "mcp_servers", "context_management", "output_config"];
const HOP = new Set(["host", "content-length", "connection", "keep-alive", "accept-encoding",
  "transfer-encoding", "te", "trailer", "upgrade", "proxy-connection"]);

export async function countTokens(body, req) {
  const auth = req?.auth || {};
  if (!auth.authorization && !auth["x-api-key"]) throw new Error("no credentials captured from Claude Code");
  const headers = { ...Object.fromEntries(Object.entries(req.headers || {}).filter(([k]) => !HOP.has(k))),
    ...auth, "content-type": "application/json" };
  const payload = Object.fromEntries(Object.entries(body).filter(([k]) => FIELDS.includes(k)));
  const q = req.path.includes("beta=true") ? "?beta=true" : "";
  const r = await fetch(`${UPSTREAM}/v1/messages/count_tokens${q}`, {
    method: "POST", headers, body: JSON.stringify(payload), signal: AbortSignal.timeout(20000) });
  const txt = await r.text();
  if (!r.ok) throw new Error(`count_tokens HTTP ${r.status}: ${txt.slice(0, 200)}`);
  const n = JSON.parse(txt).input_tokens;
  if (!Number.isInteger(n)) throw new Error("count_tokens: no input_tokens in reply");
  return n;
}

/** The body with the prompt placeholder replaced by `prompt`. */
export function withPromptBody(body, prompt) {
  return JSON.parse(JSON.stringify(body, (k, v) => (typeof v === "string" && v.includes(PLACEHOLDER) ? v.split(PLACEHOLDER).join(prompt) : v)));
}

/** The request with and without its deferred tools: their count difference is the flat
 *  overhead the API adds while any tool is deferred. Blocks that add or remove a deferred
 *  tool mid-conversation are left out of both: count_tokens rejects a reference to a tool
 *  the body lacks, and the block's own tokens aren't part of the overhead. */
export function deferOverheadPair(body) {
  const deferred = new Set((body.tools || []).filter((t) => t.defer_loading).map((t) => t.name));
  const changesDeferred = (c) => (c.type === "tool_addition" || c.type === "tool_removal") && deferred.has(c.tool?.name);
  const messages = (body.messages || []).map((m) =>
    Array.isArray(m.content) ? { ...m, content: m.content.filter((c) => !changesDeferred(c)) } : m);
  const withDefer = { ...body, messages };
  const noDefer = { ...withDefer, tools: (body.tools || []).filter((t) => !t.defer_loading) };
  if (!noDefer.tools.length) delete noDefer.tools;
  return { withDefer, noDefer };
}

/** The body with the prompt's own text block removed (everything sent "before you
 *  type a word"), or null if that would leave an invalid request. */
export function withoutPromptBody(body) {
  const b = JSON.parse(JSON.stringify(body));
  for (const m of b.messages || []) {
    if (!Array.isArray(m.content)) continue;
    const i = m.content.findIndex((c) => c.type === "text" && c.text === PLACEHOLDER);
    if (i < 0) continue;
    if (m.content.length === 1) return null; // prompt is the whole message
    const [gone] = m.content.splice(i, 1);
    // keep the cache breakpoint where Claude Code put it
    if (gone.cache_control && !m.content.at(-1).cache_control) m.content.at(-1).cache_control = gone.cache_control;
    return b;
  }
  return null;
}
