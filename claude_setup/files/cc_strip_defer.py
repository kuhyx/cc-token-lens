"""cc_strip_proxy: tools that cost tokens only once the model loads them (defer_loading + ToolSearch).

Only in sessions started by the `claude` wrapper, recognised by WRAPPER_MARK, the text of the wrapper's
--system-prompt-file (strip_system takes the block out again, so it is never sent). The release pipeline's turns
pass that same file (its lean_session.py, since 2026-12-01), so they are wrapper sessions too. Sessions without it
see the same tools as before.
"""

import re

from cc_strip_context import LISTS, map_system_texts

WRAPPER_MARK = "cctl:wrapper"

# Sent in full by Claude Code. Deferred, each costs only its name in the deferred-tools list:
# 4-10 tokens (count_tokens, Opus 5.5, 2026-12-01) instead of 621-2,038 for the definition.
# Rule: a tool goes here (or out of profile.DENY_TOOLS) only if its list entry costs <= 20 tokens.
# Not Artifact (and ArtifactComments/ArtifactData): enabling it (profile "enableArtifact") also puts a ~140-token
# paragraph about it in the system prompt, deferred or not.
DEFER = frozenset({"Agent", "AskUserQuestion", "ListAgents", "ReportFindings", "ScheduleWakeup", "Skill",
                   "Workflow"})

# No longer denied in settings.json, for the wrapper's sake (profile.DENY_TOOLS). Elsewhere they stay out
# of the deferred-tools list and deferred, so they cost nothing there either.
UNDENIED = frozenset({"AskUserQuestion", "CronCreate", "CronDelete", "CronList", "DesignSync", "EnterPlanMode", "EnterWorktree", "ExitPlanMode",
                      "ExitWorktree", "NotebookEdit", "PushNotification", "RemoteTrigger", "ScheduleWakeup",
                      "Workflow"})

# One tool per line, "Name" or "Name: what it is for", up to the blank line after them.
DEF_RE = re.compile(r"^(The following deferred tools[^\n]*\n)((?:[^\n]+(?:\n|\Z))*)", re.M)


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
    Otherwise: UNDENIED tools get defer_loading and leave every deferred-tools list.
    """
    stats = {"defer": 0, "unlisted": 0}
    names = {t.get("name") for t in tools if isinstance(t, dict)}
    if "ToolSearch" not in names:  # nothing could load a deferred tool (and the API rejects defer_loading)
        return tools, messages, stats
    hide = (DEFER & names) if wrapper else (UNDENIED & names)
    add = sorted(DEFER & names) if wrapper else []
    moved = {tool: [] for tool in LISTS if wrapper and tool in DEFER & names}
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
                new = sorted(set(lines) | {n for n in add if n not in map(_name, lines)}, key=_name)
            else:
                new = [ln for ln in lines if _name(ln) not in UNDENIED]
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
        if isinstance(t, dict) and moved.get(t.get("name")):
            t = {**t, "description": t.get("description", "").rstrip("\n") + "\n\n"
                 + "\n".join(x.strip("\n") for x in moved[t["name"]])}
        new_tools.append(t)
    return new_tools, out, stats
