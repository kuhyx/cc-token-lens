// Size of a fresh session's first request, as sent, in both modes (lens_budget.py runs this).
//   node budget.mjs <cwd> <model> [--parts]   -> one JSON object on stdout
// Dry run + the free count_tokens endpoint: no tokens are spent. `model` only picks the tokenizer,
// so the numbers stay comparable when your default model changes. --parts: also what each tool costs.
import { capture } from "./capture.mjs";
import { countTokens, withPromptBody } from "./count.mjs";
import { applyProxyStrip } from "./proxy.mjs";
import { PLACEHOLDER } from "./segment.mjs";

// cc_strip_pending.py adds a note to a session's first prompt while something is over budget or unshortened;
// counted here, that note would keep the request over budget.
process.env.CC_TOKEN_LENS_PROBE = "1";

const [cwd, model, ...rest] = process.argv.slice(2);
const TINY = { name: "x", input_schema: { type: "object" } };
const HELLO = [{ role: "user", content: "hello" }];

async function count(body, req) {
  for (let i = 0; ; i++) {
    try { return await countTokens(body, req); } catch (e) {
      if (i >= 3 || !/HTTP (429|5\d\d)|timeout|fetch failed/i.test(e.message)) throw e;
      await new Promise((r) => setTimeout(r, 2000 * (i + 1)));
    }
  }
}

async function measure(mode) {
  const r = await capture({ cwd, prompt: PLACEHOLDER, mode });
  if (!r.main) throw new Error(`${mode}: Claude Code sent no request`);
  const { body: sent, stats } = applyProxyStrip(r.main.body);
  const body = { ...withPromptBody(sent, "hello"), model };
  const out = { ranAs: r.mode, total: await count(body, r.main), proxy: stats !== null };
  out.body = { system: body.system, tools: body.tools, messages: body.messages };
  if (rest.includes("--parts")) {
    const base = await count({ model, messages: HELLO, tools: [TINY] }, r.main);
    const active = (body.tools || []).filter((t) => !t.defer_loading);
    const ns = await Promise.all(active.map(({ cache_control, ...t }) => count({ model, messages: HELLO, tools: [TINY, t] }, r.main)));
    out.parts = Object.fromEntries(active.map((t, i) => [t.name, ns[i] - base]));
  }
  return out;
}

const modes = {};
for (const m of ["interactive", "print"]) modes[m] = await measure(m);
process.stdout.write(JSON.stringify({ model, modes }), () => process.exit(0));
