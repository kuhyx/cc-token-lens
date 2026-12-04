"""cc_strip_proxy: SessionStart hook output and the Environment section, cut out of the context."""

import re


# Newer Claude Code sends hook output, Environment, agent list and MCP instructions as ONE
# system-role message, so _is_env never sees a standalone Environment message. Cut both out
# of it in place. Hook output runs up to the next section Claude Code itself writes.
# ponytail: anchor list is Claude Code's section order as of 2.1.333; a new section after the
# hooks would be cut with them -- add its first line here if the lens shows one missing.
# The first line of each section Claude Code writes into that message, as lookahead anchors.
MODE_NOTE = r"^While [\w ]+ mode is active:\n"  # auto mode, bypass permissions mode
NEXT = (r"(?=^SessionStart|^# Environment\n|^The following deferred tools|^Available agent types"
        r"|^# MCP Server Instructions|^The following MCP servers are still connecting|^The following skills are available|"
        + MODE_NOTE + r"|^Today's date is |\Z)")
HOOKS_RE = re.compile(r"^SessionStart(?::\w+ hook success:| hook additional context:).*?" + NEXT, re.S | re.M)
# Also the system prompt's leftover "# Environment\n - \n - \n" after CLAUDE_CODE_REMOVE_PROMPT_STRINGS.
ENV_RE = re.compile(r"^# Environment\n(?:[^\n]+\n)*(?:\n*You are powered by the model named [^\n]*\n)?\n*", re.M)


# The note on MCP servers still connecting at the first request (their tools are announced later anyway).
MCP_WAIT_RE = re.compile(r"^The following MCP servers are still connecting.*?" + NEXT, re.S | re.M)


# Auto and bypass permissions mode's note that Bash/cat/sed may stand in for Read/Edit ("Other reminders" in
# the lens), up to the next section (the date, in 2.1.336).
AUTO_RE = re.compile(MODE_NOTE + r".*?" + NEXT, re.S | re.M)


# The skills list and the agent-types list, once their tool is gone. A session started with
# Skill/Agent and resumed without them (e.g. with --disallowedTools) keeps sending the lists
# in its history, ~9k tokens, of no use to a model that can't call the tool. Each list runs to
# the next section, or a markdown heading such as "## Exited Plan Mode" (ending early only
# leaves some of the list in).
LIST_END = (r"(?=^SessionStart|^#{1,2} |^The following deferred tools|^Available agent types"
            r"|^The following skills are available|" + MODE_NOTE + r"|^Today's date is |\Z)")
LISTS = {
    "Skill": re.compile(r"^The following skills are available for use with the Skill tool:\n.*?" + LIST_END, re.S | re.M),
    "Agent": re.compile(r"^Available agent types for the Agent tool:\n.*?" + LIST_END, re.S | re.M),
}


def strip_lists(text, tool_names):
    """(text, n): text without the lists of tools not in tool_names (None: keep every list)."""
    n = 0
    if tool_names is not None:
        for tool, rx in LISTS.items():
            if tool not in tool_names:
                text, k = rx.subn("", text)
                n += k
    return text, n


def strip_context(text):
    """Return (text, n_env, n_hooks) with the Environment section and SessionStart hook output removed."""
    text, n_hooks = HOOKS_RE.subn("", text)
    text, n_env = ENV_RE.subn("", text)
    text, n_auto = AUTO_RE.subn("", text)
    text, n_mcp = MCP_WAIT_RE.subn("", text)
    return text, n_env, n_hooks + n_auto + n_mcp


def map_system_texts(m, fn):
    """m with fn(text) -> (text, changed) applied to each text block if it is a system-role message.

    A block a change leaves empty is dropped (an empty text block is a 400, "cache_control cannot be set for
    empty text blocks" when it has one), its cache_control moved to the block before; None when none is left.
    """
    c = m.get("content")
    if m.get("role") != "system" or not isinstance(c, (str, list)):
        return m
    nc = []
    for b in [{"type": "text", "text": c}] if isinstance(c, str) else c:
        if isinstance(b, dict) and b.get("type") == "text":
            t, changed = fn(b.get("text", ""))
            if changed and not t.strip():
                if "cache_control" in b and nc and isinstance(nc[-1], dict) and "cache_control" not in nc[-1]:
                    nc[-1] = {**nc[-1], "cache_control": b["cache_control"]}
                continue
            b = {**b, "text": t}
        nc.append(b)
    if not nc:
        return None
    return {**m, "content": nc[0]["text"] if isinstance(c, str) else nc}


def strip_context_message(m, stats, tool_names=None):
    """m with strip_context() and strip_lists() applied (see map_system_texts); counts into stats."""
    def fn(t):
        t, n_env, n_hooks = strip_context(t)
        t, n_lists = strip_lists(t, tool_names)
        stats["env"] += n_env
        stats["hooks"] += n_hooks
        stats["lists"] = stats.get("lists", 0) + n_lists
        return t, bool(n_env or n_hooks or n_lists)
    return map_system_texts(m, fn)


def strip_system_env(system):
    """(system, n): the system prompt (str or text blocks) without its Environment section."""
    if isinstance(system, str):
        return ENV_RE.subn("", system)
    n, out = 0, []
    for b in system or []:
        if isinstance(b, dict) and b.get("type") == "text" and "# Environment\n" in b.get("text", ""):
            t, k = ENV_RE.subn("", b["text"])
            b, n = {**b, "text": t}, n + k
        out.append(b)
    return out, n
