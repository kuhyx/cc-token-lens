// Request blocks that cannot be removed, with the reason, the evidence and the
// sources. Shown in the page under the block's text. Quotes checked 2026-11-28.
export const FIXED = {
  identity: {
    badge: "can't be removed",
    why:
      "Claude Code adds this line to every request. Anthropic's API rejects Claude subscription logins " +
      "from anything other than Claude Code, and Anthropic has said it has safeguards against \"spoofing the " +
      "Claude Code harness\". This line is what that spoofing looked like in practice: tools that reused " +
      "subscription logins put this exact line first in their requests to pass as Claude Code, and community " +
      "testing found the API required it (sources below). Anthropic hasn't said which parts of a request it " +
      "checks, so the role of this specific line comes from community evidence. Removing or faking the line " +
      "means changing how your requests identify their client, which Anthropic's terms and Usage Policy prohibit.",
    proof: [
      "No Claude Code option removes it. Tested 2026-11-28 with claude-cli 2.1.332 against a local fake API: " +
        "with --system-prompt-file pointing at an empty file, with --system-prompt \"\", and with " +
        "--strict-mcp-config, this line is still the first system block. Only the custom system prompt disappears.",
      "The only remaining way would be a proxy that edits each request before it leaves (like cc_strip_proxy). " +
        "Doing that to this line is what the clauses below cover. Whether the API would accept such a request " +
        "was deliberately not tested.",
      "Cost: about 19 tokens, cached with the rest of the request prefix on later turns.",
    ],
    sources: [
      { title: "Anthropic Usage Policy", url: "https://www.anthropic.com/legal/aup", quotes: [
        "Intentionally bypass or interfere with capabilities, restrictions, or guardrails established within our products, including by circumvention of the account sign-up or log-in process or by instructing the model to produce harmful outputs (e.g., jailbreaking or prompt injection), without prior authorization from Anthropic",
        "Resell, proxy, or otherwise provide access to Claude through unauthorized means, including services that route requests through consumer subscriptions or misrepresent the product or client being used",
      ] },
      { title: "Anthropic Consumer Terms of Service", url: "https://www.anthropic.com/legal/consumer-terms", quotes: [
        "You also must not abuse, harm, interfere with, or disrupt our Services, including, for example, introducing viruses or malware, spamming or DDoSing Services, or bypassing any of our systems or protective measures.",
      ] },
      { title: "Claude Code docs: Legal and compliance", url: "https://code.claude.com/docs/en/legal-and-compliance", quotes: [
        "OAuth authentication is intended exclusively for purchasers of Claude Free, Pro, Max, Ultra, Team, and Enterprise subscription plans and is designed to support ordinary use of Claude Code and other native Anthropic applications.",
        "Nor does it prevent an end user from signing in to the unmodified Claude Code binary with their own Claude subscription",
      ] },
      { title: "Anthropic API error for subscription logins outside Claude Code (anthropics/claude-code#8052)",
        url: "https://github.com/anthropics/claude-code/issues/8052", quotes: [
        "This credential is only authorized for use with Claude Code and cannot be used for other API requests.",
      ] },
      { title: "Thariq (@trq212), then on the Claude Code team at Anthropic, on X (2026-01-09)",
        url: "https://x.com/trq212/status/2009689809875591565", quotes: [
        "Yesterday we tightened our safeguards against spoofing the Claude Code harness after accounts were banned for triggering abuse filters from third-party harnesses using Claude subscriptions.",
      ] },
      { title: "OpenCode commit removing Claude subscription login, 973715f (2026-02-19), commit message",
        url: "https://github.com/anomalyco/opencode/commit/973715f3da1839ef2eba62d4140fe7441d539411", quotes: [
        "anthropic legal requests",
      ] },
      { title: "Community: test script probing which system prompts the API accepts with a subscription login (gist, 2026-01-15)",
        url: "https://gist.github.com/R44VC0RP/bd391f6a23185c0fed6c6b5fb2bac50e", quotes: [
        "First system block MUST be exactly:",
        "const CC_HEADER = \"You are Claude Code, Anthropic's official CLI for Claude.\";",
      ] },
      { title: "Community: OpenCode sent this exact line as a system message (anthropic_spoof.txt) in its \"claude oauth support\" commit (2025-06-05; removed 2026-01-25 in 94dd0a8)",
        url: "https://github.com/anomalyco/opencode/blob/35b03e4cb3af58126a5292fe186530527c858645/packages/opencode/src/session/prompt/anthropic_spoof.txt", quotes: [
        "You are Claude Code, Anthropic's official CLI for Claude.",
      ] },
      { title: "Community: claude-code-mux#7, on why subscription logins were rejected (2025-11-22)",
        url: "https://github.com/9j/claude-code-mux/issues/7#issuecomment-3567103402", quotes: [
        "When using a subscription oauth token, the anthropic API looks for a specific string in the system prompt.",
      ] },
      { title: "Community: Crush config for Claude subscription login, charmbracelet/crush#457 (2025-09-04)",
        url: "https://github.com/charmbracelet/crush/issues/457#issuecomment-3253335129", quotes: [
        "\"system_prompt_prefix\": \"You are Claude Code, Anthropic's official CLI for Claude.\"",
      ] },
    ],
    checked: "Quotes checked 2026-11-28.",
  },
  separateTool: {
    icon: "🧩",
    badge: "kept separate",
    heading: "Why tools aren't merged into one definition.",
    why:
      "Bash, Read, Edit and Write (or the file tools alone, or Edit and Write, which both take file_path) could " +
      "be described as one tool, e.g. `File` with an `op` parameter, to drop the repeated schema wrapper. It isn't done because it saves almost nothing and " +
      "puts every tool call at risk.",
    proof: [
      "Claude Code runs a tool call by its name. A merged tool would only work if cc_strip_proxy translated " +
        "both ways on every request: hold back each streamed tool call until its arguments arrive (they decide " +
        "Read vs Edit vs Write, but the name comes first), rename it back, and rewrite every earlier Read/Edit/Write call in " +
        "the history, identically each time so the prompt cache still matches. A mistake there makes tool calls fail.",
      "Saving: each tool costs about 40 tokens just for existing (measured 2026-11-29 with count_tokens: " +
        "adding a tool with a one-word description and no parameters added 42 tokens, two added 84). A merged schema loses the per-tool `required` lists, so it needs an `op` parameter and text " +
        "saying which parameters belong to which operation, which adds most of that back. Bash shares no " +
        "parameters with the file tools, so merging it costs more than it saves.",
      "Tool definitions are the start of every request and are cached: after the first turn they cost about " +
        "10% of the normal price, so the net saving per request rounds to zero.",
      "Tool names are used everywhere else: the model is trained on them, Claude Code's system prompt and the " +
        "shortened Bash text (\"View and edit files with Read/Edit\") name them, permission rules " +
        "(Read(//home/…/**)), hooks matching Edit|Write, the terminal display, and this lens are all keyed by tool name.",
      "Shortening happens inside each tool instead: cc_strip_proxy's TOOL_SPECS keeps one entry per tool, so " +
        "when an update changes one tool's text only that piece is sent as it is and reported.",
    ],
    sources: [],
    checked: "Decided 2026-11-29.",
  },
  deferOverhead: {
    icon: "📏",
    badge: "measured",
    heading: "Where these tokens come from.",
    why:
      "Nothing in the request body: the API adds a flat block of its own whenever at least one tool has " +
      "defer_loading: true. The lens measures it on every capture by counting the request again without its " +
      "deferred tools. Claude Code always sends DeferredToolPlaceholder (a never-called stub that \"keeps " +
      "deferred tool loading active\"), so this is paid even when no real tool is deferred.",
    proof: [
      "Measured 2026-11-29 with count_tokens (claude-cli 2.1.332): no deferred tool 1555; placeholder 1648 (+93); " +
        "a tiny made-up deferred tool instead 1648 (+93); placeholder plus a deferred full copy of Bash 1648 (+93); " +
        "placeholder plus a second deferred tool 1648 (+93). The cost is flat: it doesn't depend on which tools " +
        "are deferred or how many, and the deferred definitions themselves count 0.",
      "The placeholder is added by Claude Code behind the remote feature flag tengu_deferred_stub_tool " +
        "(default on), and left out of the deferred-tools list the model sees. On Microsoft Foundry models " +
        "without tool search, Claude Code removes it together with every defer_loading flag.",
      "Likely reason (inferred from the code, not stated by Anthropic): keeping deferred loading always on means the tools part of the request doesn't change shape when a real " +
        "deferred tool (e.g. from an MCP server) shows up mid-session, which would otherwise cost a prompt-cache miss.",
    ],
    sources: [],
    checked: "Measured 2026-11-29.",
  },
};
