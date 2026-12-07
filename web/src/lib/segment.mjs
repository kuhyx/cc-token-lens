// Shared by server and browser: split an Anthropic /v1/messages request body
// into labelled parts and give each an offline token estimate.

export const PLACEHOLDER = "CCTL_PROMPT_PLACEHOLDER_7f3a";

export const CATS = {
  prompt:   { name: "Your prompt",            color: "#ff6b81" },
  claudemd: { name: "CLAUDE.md files",        color: "#b18cff" },
  tools:    { name: "Tool definitions",       color: "#ffb547" },
  system:   { name: "System prompt",          color: "#5aa9ff" },
  context:  { name: "Environment & context",  color: "#3ddc97" },
  hooks:    { name: "SessionStart hooks",     color: "#c9a26b" },
  agents:   { name: "Agent types list",       color: "#8fd14f" },
  skills:   { name: "Skills list",            color: "#ff8bd1" },
  mcp:      { name: "MCP instructions",       color: "#38d6e8" },
  deferred: { name: "Deferred-tools list",    color: "#ff9259" },
  reminders:{ name: "Other reminders",        color: "#e2e86b" },
  header:   { name: "Header",                 color: "#9aa7bd" },
};

// Tools that were considered for merging into one definition (see FIXED.separateTool)
const MERGE_CANDIDATES = new Set(["Bash", "Read", "Edit", "Write"]);

const PRETOK =/\s?[A-Za-z]+|\s?\d{1,3}|\s?[^\sA-Za-z\d]+|\s+/g;

/** Offline token heuristic (relative weights; calibrated against real usage). */
export function estimateTokens(text) {
  if (!text) return 0;
  let n = 0;
  for (const m of text.matchAll(PRETOK)) {
    const s = m[0], core = s.trim();
    if (!core) n += s.length < 8 ? 1 : s.length / 8;
    else if (/[A-Za-z]/.test(core[0])) n += 1 + Math.floor(Math.max(0, core.length - 1) / 6);
    else if (/\d/.test(core[0])) n += 1;
    else {
      let ascii = 0;
      for (const c of core) if (c.charCodeAt(0) < 128) ascii++;
      n += Math.max(1, ascii / 2) + ([...core].length - ascii) * 1.2;
    }
  }
  return n;
}

const HEAD = /^# (.+)$/gm;
function splitHeadings(txt) {
  const heads = [...txt.matchAll(HEAD)];
  if (!heads.length) return [[firstLine(txt), txt]];
  const out = [];
  if (heads[0].index > 0 && txt.slice(0, heads[0].index).trim()) {
    const pre = txt.slice(0, heads[0].index);
    out.push([firstLine(pre), pre]);
  }
  heads.forEach((h, i) => {
    const end = i + 1 < heads.length ? heads[i + 1].index : txt.length;
    out.push([h[1].slice(0, 60), txt.slice(h.index, end)]);
  });
  return out;
}
const SECTIONS = [
  [/^SessionStart/, "hooks"], [/^# Environment\n/, "context"], [/^The following deferred tools/, "deferred"],
  [/^Available agent types/, "agents"], [/^# MCP Server Instructions/, "mcp"],
  [/^The following skills are available/, "skills"], [/^While auto mode/, "reminders"],
];
const sectionCat = (t) => SECTIONS.find(([re]) => re.test(t.replace(/^\n+/, "")))?.[1];
/** splitHeadings, but also starting a part at each SECTIONS line that isn't a "# " heading. */
function splitParagraphs(txt) {
  const starts = /^(?:# .+|SessionStart.*|The following deferred tools.*|Available agent types.*|The following skills are available.*|While auto mode.*)$/gm;
  const idx = [...txt.matchAll(starts)].map((m) => m.index);
  if (!idx.length || idx[0] > 0) idx.unshift(0);
  return idx.map((a, i) => { const part = txt.slice(a, idx[i + 1] ?? txt.length); return [firstLine(part), part]; })
    .filter(([, part]) => part.trim());
}
const firstLine = (t) => (t.trim().split("\n")[0] || "(text)").replace(/^#+\s*/, "").slice(0, 60);

const CLAUDEMD = /^Contents of (\S+?)(?: \(([^)]*)\))?:\s*$/gm;
const REMINDER = /<system-reminder>[\s\S]*?<\/system-reminder>/g;

function classifyReminder(rem) {
  const heads = [...rem.matchAll(CLAUDEMD)];
  if (heads.length) {
    const out = [{ cat: "claudemd", label: "CLAUDE.md preamble", text: rem.slice(0, heads[0].index) }];
    heads.forEach((h, i) => {
      const end = i + 1 < heads.length ? heads[i + 1].index : rem.length;
      out.push({ cat: "claudemd", label: h[1].replace(/^\/home\/[^/]+/, "~"), sub: h[2] || "", text: rem.slice(h.index, end) });
    });
    return out;
  }
  const body = rem.replace("<system-reminder>", "").trim();
  const h = body.split("\n").find((l) => l.trim().startsWith("# "));
  const title = (h ? h.trim().slice(2) : firstLine(body)).slice(0, 60);
  const low = body.slice(0, 500).toLowerCase();
  let cat = "reminders";
  if (low.includes("skill") && (low.includes("available") || low.includes("following skills"))) cat = "skills";
  else if (low.includes("deferred tool") || low.includes("via toolsearch")) cat = "deferred";
  else if (low.includes("mcp") && low.includes("instructions")) cat = "mcp";
  else if (low.includes("following context") || low.includes("useremail") || low.includes("currentdate")) cat = "context";
  return [{ cat, label: title, text: rem }];
}

function userText(text) {
  const out = [];
  let pos = 0;
  for (const m of text.matchAll(REMINDER)) {
    const before = text.slice(pos, m.index);
    if (before.trim()) out.push(promptPart(before));
    out.push(...classifyReminder(m[0]));
    pos = m.index + m[0].length;
  }
  const rest = text.slice(pos);
  if (rest.trim() || !out.length) out.push(promptPart(rest));
  return out;
}
function promptPart(t) {
  return { cat: "prompt", label: "Your prompt", text: t, isPrompt: t.includes(PLACEHOLDER) };
}

// System-block filter (same regex as SYSTEM_STRIP_RE in lens_util.py).
export const SYSTEM_STRIP_RE =
  /IMPORTANT: Assist with authorized security testing[\s\S]*?use a generic client name or ask the user\.\s*(?:-\s*)*/g;

/** Apply SYSTEM_STRIP_RE across all system blocks joined together (a match may
 *  span several blocks), then cut the matched characters out of each block. */
export function filterSystemBlocks(texts) {
  const joined = texts.join("");
  const spans = [...joined.matchAll(SYSTEM_STRIP_RE)].map((m) => [m.index, m.index + m[0].length]);
  if (!spans.length) return texts.slice();
  const out = [];
  let pos = 0;
  for (const t of texts) {
    const end = pos + t.length;
    let cur = pos, s = "";
    for (const [a, b] of spans) {
      if (b <= cur || a >= end) continue;
      if (a > cur) s += joined.slice(cur, a);
      cur = Math.max(cur, b);
    }
    if (cur < end) s += joined.slice(cur, end);
    out.push(s);
    pos = end;
  }
  return out;
}

/**
 * Split a request body into parts in wire order.
 * Each part: {cat, label, text, where, est, zero?, note?}
 * stripSystem: drop text matched by SYSTEM_STRIP_RE (display only — calibration
 * must see the full request, since the API counted it).
 */
export function segmentRequest(body, { stripSystem = false } = {}) {
  const parts = [];
  const push = (p, where) => parts.push({ ...p, where });
  const tools = body.tools || [];
  tools.forEach((t) => {
    const { cache_control, ...clean } = t;
    if (t.defer_loading) {
      push({ cat: "tools", label: t.name, text: JSON.stringify(clean, null, 1), zero: true,
        note: "deferred: the full definition is sent in the request, but the API keeps it out of the " +
          "model's context, so it costs 0 until ToolSearch fetches it (while any tool is deferred, " +
          "the API adds a flat overhead, shown as \"Deferred-loading overhead\")" }, "tools");
    } else push({ cat: "tools", label: t.name, text: JSON.stringify(clean, null, 1),
      ...(MERGE_CANDIDATES.has(t.name) && { fixed: "separateTool" }) }, "tools");
  });
  let sys = body.system || [];
  if (typeof sys === "string") sys = [{ type: "text", text: sys }];
  const orig = sys.map((b) => b.text || "");
  const texts = stripSystem ? filterSystemBlocks(orig) : orig;
  sys.forEach((b, i) => {
    const txt = texts[i];
    if (!txt.trim()) return; // block was entirely stripped
    if (txt.startsWith("x-anthropic-billing-header")) push({ cat: "header", label: "Billing header", text: txt }, `system[${i}]`);
    // Only Claude Code's own identity block; a short custom system prompt
    // (--system-prompt-file) is the system prompt, not a header.
    // (interactive: "You are Claude Code, …"; claude -p: "You are a Claude agent, built on …")
    else if (orig[i].length < 300 && i < 3 && /^You are (Claude Code\b|a Claude agent, built on Anthropic's Claude Agent SDK)/.test(orig[i]))
      push({ cat: "header", label: "Identity line", text: txt, fixed: "identity" }, `system[${i}]`);
    else for (const [title, part] of splitHeadings(txt)) push({ cat: "system", label: title, text: part }, `system[${i}]`);
  });
  (body.messages || []).forEach((m, mi) => {
    const content = typeof m.content === "string" ? [{ type: "text", text: m.content }] : m.content || [];
    content.forEach((c, ci) => {
      const where = `messages[${mi}] ${m.role}`;
      if (c.type !== "text") return push({ cat: "reminders", label: c.type, text: JSON.stringify(c, null, 1) }, where);
      if (m.role === "system") {
        // One message holds hook output, Environment, deferred tools, agents, MCP and skills:
        // a section keeps the category of the last line that opened one (## MCP subheads etc.).
        let cat = "context";
        for (const [title, part] of splitParagraphs(c.text)) {
          cat = sectionCat(part) || cat;
          push({ cat, label: title, text: part }, where);
        }
      } else userText(c.text).forEach((p) => push(p, where));
    });
  });
  for (const p of parts) p.est = p.zero ? 0 : estimateTokens(p.text);
  return parts;
}

/** Wire order for display: Anthropic renders tools, then system, then messages. */
export function withPrompt(parts, prompt) {
  return parts.map((p) => {
    if (!p.isPrompt) return p;
    const text = p.text.replace(PLACEHOLDER, prompt);
    return { ...p, text, est: estimateTokens(text) };
  });
}
