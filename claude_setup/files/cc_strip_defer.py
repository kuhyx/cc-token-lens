"""cc_strip_proxy: tools that cost tokens only once the model loads them (defer_loading + ToolSearch).

Only in sessions started by the `claude` wrapper, recognised by WRAPPER_MARK, the text of the wrapper's
--system-prompt-file (strip_system takes the block out again, so it is never sent). The release pipeline's turns
pass that same file (its lean_session.py, since 2026-12-01), so they are wrapper sessions too. Sessions without it
see the same tools as before.
"""

import json
import os
import re

from cc_strip_conf import CACHE_DIR
from cc_strip_context import LISTS, map_system_texts

WRAPPER_MARK = "cctl:wrapper"

# Sent in full by Claude Code. Deferred, each costs only its name in the deferred-tools list:
# 4-10 tokens (count_tokens, Opus 5.5, 2026-12-01) instead of 621-2,038 for the definition.
# Rule: a tool goes here (or out of profile.DENY_TOOLS) only if its name in the list costs <= 10 tokens.
# Not Artifact (and ArtifactComments/ArtifactData): enabling it (profile "enableArtifact") also puts a ~140-token
# paragraph about it in the system prompt, deferred or not.
DEFER = frozenset({"Agent", "AskUserQuestion", "ListAgents", "ReportFindings", "ScheduleWakeup", "Skill",
                   "Workflow"})

# Never deferred: the tools every session works with, and the one that loads the others.
CORE = frozenset({"Bash", "Edit", "Read", "ToolSearch", "Write"})

# More names for DEFER, written by `cc-token-lens budget --auto` (lens_budget.py) when a tool that is new in
# Claude Code pushes the first request over the token budget. Read per request: no reload needed.
AUTO_DEFER_FILE = os.path.join(CACHE_DIR, "auto_defer.json")


def auto_defer():
    try:
        with open(AUTO_DEFER_FILE, encoding="utf-8") as f:
            return frozenset(n for n in json.load(f) if isinstance(n, str)) - CORE
    except (OSError, ValueError, TypeError):
        return frozenset()


# No longer denied in settings.json, for the wrapper's sake (profile.DENY_TOOLS). Elsewhere they stay out
# of the deferred-tools list and deferred, so they cost nothing there either. Every tool Claude Code puts in
# the deferred-tools list belongs here: the ones no capture shows yet are shouldDefer:!0 in 2.1.336's own tool
# definitions (SendToProject*, EndConversation, the MCP resource tools: those only with a server that has them).
UNDENIED = frozenset({"AskUserQuestion", "CronCreate", "CronDelete", "CronList", "DesignSync", "EndConversation",
                      "EnterPlanMode", "EnterWorktree", "ExitPlanMode", "ExitWorktree", "FetchInboxMessage",
                      "ListMcpResourcesTool", "McpTaskCheck", "NotebookEdit", "PushNotification",
                      "ReadMcpResourceDirTool", "ReadMcpResourceTool", "RemoteTrigger", "ScheduleWakeup",
                      "SendToProject", "SendToProjectContext", "SendUserFile", "Workflow"})

# Only some sessions have these: interactive ones (the first five), or one with an MCP server that offers resources
# (a plain `claude`, not the wrapper's --strict-mcp-config). Out of the list everywhere (still deferred, ToolSearch
# loads them), so every session's request is the same: interactive or -p, wrapper or not.
UNLISTED = frozenset({"AskUserQuestion", "EnterPlanMode", "ExitPlanMode", "FetchInboxMessage", "SendUserFile",
                      "ListMcpResourcesTool", "ReadMcpResourceDirTool", "ReadMcpResourceTool"})

# The wrapper's deferred-tools list: this header, then every name on ONE line ("Agent AskUserQuestion ..."), no
# descriptions. Claude Code's header is ~84 tokens and one name per line costs a newline token each; this way every
# name costs 4-10 tokens (count_tokens, 2026-12-04). ToolSearch's own description explains the select: query.
LIST_HEAD = "The following deferred tools are now available via ToolSearch (load a schema before calling the tool):\n"

# One tool per line, "Name" or "Name: what it is for", up to the first line that is not one (a blank line, or
# text that follows the list with no blank line between: a name has no space, so prose ends the list there).
DEF_RE = re.compile(r"^(The following deferred tools[^\n]*\n)((?:[\w.-]+(?:: [^\n]*)?(?:\n|\Z))*)", re.M)


def split_mark(text):
    """(text, True) without WRAPPER_MARK if it starts with it (Claude Code may append its own paragraphs to the
    --system-prompt-file text), else (text, False)."""
    if text.startswith(WRAPPER_MARK):
        return text[len(WRAPPER_MARK):].lstrip("\n"), True
    return text, False


def _name(line):
    return line.split(":", 1)[0].strip()


def defer_tools(tools, messages, wrapper):
    """(tools, messages, stats); inputs unchanged.

    wrapper: DEFER tools get defer_loading and a line in the first deferred-tools list; the skills and
    agent lists move from the messages into the Skill/Agent description, so they arrive with the tool.
    Otherwise (a session the wrapper did not start, e.g. a script's plain `claude -p`): DEFER and UNDENIED tools
    get defer_loading and leave every deferred-tools list, and the skills and agent lists are dropped.
    """
    stats = {"defer": 0, "unlisted": 0}
    names = {t.get("name") for t in tools if isinstance(t, dict)}
    if "ToolSearch" not in names:  # nothing could load a deferred tool (and the API rejects defer_loading)
        return tools, messages, stats
    mine = (DEFER | auto_defer()) if wrapper else DEFER
    hide = ((mine | UNLISTED) & names) if wrapper else ((DEFER | UNDENIED) & names)
    add = sorted(mine & names) if wrapper else []
    moved = {tool: [] for tool in LISTS if tool in mine & names}  # elsewhere collected, then dropped
    listed = [False]

    def fn(text):
        changed = False
        for tool, out in moved.items():
            out.extend(m.group(0) for m in LISTS[tool].finditer(text))
            text, k = LISTS[tool].subn("", text)
            changed |= bool(k)

        def edit(m):
            nonlocal changed
            lines = [ln for ln in m.group(2).splitlines() if ln.strip()]
            if wrapper:
                if listed[0]:  # a later list (tools added mid-session) stays as Claude Code wrote it
                    return m.group(0)
                listed[0] = True
                text = LIST_HEAD + " ".join(sorted(({_name(ln) for ln in lines} | set(add)) - UNLISTED)) + "\n"
                changed |= text != m.group(0)
                return text
            else:
                new = [ln for ln in lines if _name(ln) not in DEFER | UNDENIED]
                stats["unlisted"] += len(lines) - len(new)
                if not new:
                    changed = True
                    return ""
            if new == lines:
                return m.group(0)
            changed = True
            return m.group(1) + "".join(n + "\n" for n in new)

        text = DEF_RE.sub(edit, text)
        return text, changed

    out = []
    for m in messages:
        if (m := map_system_texts(m, fn)) is not None:
            out.append(m)
    new_tools = []
    for t in tools:
        if isinstance(t, dict) and t.get("name") in hide and not t.get("defer_loading"):
            t = {**t, "defer_loading": True}
            stats["defer"] += 1
        if wrapper and isinstance(t, dict) and moved.get(t.get("name")):
            t = {**t, "description": t.get("description", "").rstrip("\n") + "\n\n"
                 + "\n".join(x.strip("\n") for x in moved[t["name"]])}
        new_tools.append(t)
    return new_tools, out, stats
