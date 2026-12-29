"""cc_strip_proxy: what gets removed or shortened (pure functions, also used by cc-token-lens)."""

import copy
import re

from cc_strip_conf import KEEP_EMAIL
from cc_strip_context import strip_context, strip_context_message, strip_system_env
from cc_strip_defer import defer_tools, split_mark  # noqa: F401 (defer_tools: for the server and the lens)
from cc_strip_specs import DROP, KEEP, TOOL_SPECS


REMINDER_HEAD = "<system-reminder>\nAs you answer the user's questions, you can use the following context:\n"
EMAIL_RE = re.compile(r"# userEmail\n.*?(?=\n# |\n\nClaude Code attached this context)", re.S)

EMPTY_REMINDER_RE = re.compile(re.escape(REMINDER_HEAD) + r"\s*\n*Claude Code attached this context.*?</system-reminder>\n?", re.S)

# `AUTO_RULES_RE`: the `## Auto mode rules` text in a user turn.
# A `permissions.deny` list brings it back on each turn.
# The cut keeps the `deny` rules in force. It drops just this text.
AUTO_RULES_RE = re.compile(r"<system-reminder>\n## Auto mode rules\n.*?</system-reminder>\n?", re.S)


# --------------------------------------------------------------------------
# stripping (also imported by cc-token-lens: keep it a pure function)
# --------------------------------------------------------------------------
def _texts(content):
    if isinstance(content, str):
        return [content]
    return [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]


def _is_env(msg):
    """Nothing but the Environment section. Claude Code 2.1.336 opens the system message that also carries the
    deferred-tools list, the agent and skill lists and the date with it: that one is cut in place
    (strip_context_message), not dropped whole."""
    t = _texts(msg.get("content", []))
    return bool(t) and all(x.startswith("# Environment update")
                           or (x.startswith("# Environment\n") and not strip_context(x)[0].strip()) for x in t)


def _strip_email(text):
    if "# userEmail\n" not in text:
        return text
    text = EMAIL_RE.sub("", text, count=1)
    text = re.sub(r"(following context:\n)\n+", r"\1", text)
    return EMPTY_REMINDER_RE.sub("", text)  # nothing else left in the reminder -> drop it


def strip_messages(messages, keep_email=KEEP_EMAIL, tool_names=None):
    """(new_messages, stats); input unchanged. tool_names: the request's tools (see strip_lists)."""
    stats = {"env": 0, "email": 0, "hooks": 0, "lists": 0, "auto_rules": 0}
    out = []
    for m in messages:
        if _is_env(m):
            stats["env"] += 1
            continue
        if (m := strip_context_message(m, stats, tool_names)) is None:  # the cut emptied it: an empty text block is a 400
            continue
        c = m.get("content")
        if m.get("role") == "user" and isinstance(c, list):
            nc = []
            for b in c:
                if isinstance(b, dict) and b.get("type") == "text" and "## Auto mode rules\n" in b.get("text", ""):
                    t, k = AUTO_RULES_RE.subn("", b["text"])
                    stats["auto_rules"] += k
                    if k and not t.strip():
                        if "cache_control" in b and nc and isinstance(nc[-1], dict) and "cache_control" not in nc[-1]:
                            nc[-1] = {**nc[-1], "cache_control": b["cache_control"]}
                        continue
                    b = {**b, "text": t}
                nc.append(b)
            if not nc:
                continue
            c = nc
            m = {**m, "content": c}
        if not keep_email and isinstance(c, list):
            nc = []
            for b in c:
                if isinstance(b, dict) and b.get("type") == "text" and "# userEmail\n" in b.get("text", ""):
                    t = _strip_email(b["text"])
                    stats["email"] += 1
                    if not t.strip():
                        continue
                    b = {**b, "text": t}
                nc.append(b)
            if not nc:
                continue
            m = {**m, "content": nc}
        out.append(m)
    # dropping a message can leave two user turns in a row; merge them like the API does
    merged = []
    for m in out:
        if merged and merged[-1].get("role") == m.get("role") == "user":
            a, b = merged[-1]["content"], m["content"]
            a = [{"type": "text", "text": a}] if isinstance(a, str) else list(a)
            b = [{"type": "text", "text": b}] if isinstance(b, str) else list(b)
            merged[-1] = {**merged[-1], "content": a + b}
        else:
            merged.append(m)
    return merged, stats


# --------------------------------------------------------------------------
# tool definitions (also imported by cc-token-lens: keep it a pure function)
# --------------------------------------------------------------------------
# permissions.deny does not remove EndConversation from the request, so drop it here. Not once ToolSearch loaded it
# (defer_loading): the transcript names it from then on, and without it every later turn is a 400.
DROP_TOOLS = frozenset({"EndConversation"})


def _dropped(t):
    return isinstance(t, dict) and t.get("name") in DROP_TOOLS and not t.get("defer_loading")


# Claude Code words Bash, Agent and Monitor differently in `claude -p` and interactive mode.
# Rewrite both to the same, shorter wording: Bash and Agent as in interactive mode, Monitor as in
# -p mode (interactive adds a PushNotification paragraph; that tool is denied anyway,
# and states a 30 min cap instead of 10).
# (Bash is handled by TOOL_SPECS below, which also makes both modes identical.)
TOOL_TEXT_SUBS = {
    # Agent: -p words the fork/background note apart and adds a run_in_background parameter
    # (DROP_PARAMS); send the shorter interactive wording, where subagents always run in the background.
    "Agent": [
        ("A fork keeps its tool output out of your context. If you are the fork, execute directly — don't re-delegate.",
         "A fork runs in the background and keeps its tool output out of your context. If you are the fork, execute directly — don't re-delegate. Subagents run in the background; you'll be notified when one completes. Never fabricate or predict a pending agent's results — the notification is never something you write yourself; if the user asks before it arrives, say it's still running."),
        ("\n- Subagents run in the background by default; you'll be notified when one completes. Pass `run_in_background: false` only when your very next action depends on the result and nothing else could usefully happen while it runs — otherwise background it so the user can interject. Never fabricate or predict a pending agent's results — the notification is never something you write yourself; if the user asks before it arrives, say it's still running.", ""),
    ],
    "Monitor": [
        ("\n\nWhen an event lands that the user would want to act on now — an error appeared, "
         "the status they were waiting on flipped — send a PushNotification. Not every event "
         "is worth a push; the ones that change what they'd do next are.", ""),
        # cap wording: use the shorter -p text (10 min) in every mode. Interactive really
        # allows 30 min; the model just re-arms a little more often there.
        ("(default 5 minutes, at most 30 minutes)", "(default 5 minutes, at most 10 minutes)"),
        ("Deadlines above 1800000ms are capped to 1800000ms.",
         "Deadlines above 600000ms are capped to 600000ms."),
    ],
}


# Tool parameters removed from the schema (the tool still works with its default).
DROP_PARAMS = {"Agent": ("run_in_background",)}


# Identity line (system block 0): `claude -p` sends the Agent SDK one. Send the
# interactive one in every mode. Only an exact whole-block match is replaced.
IDENTITY_SUBS = {
    "You are a Claude agent, built on Anthropic's Claude Agent SDK.":
        "You are Claude Code, Anthropic's official CLI for Claude.",
    "You are Claude Code, Anthropic's official CLI for Claude, running within the Claude Agent SDK.":  # -p with
        "You are Claude Code, Anthropic's official CLI for Claude.",  # --append-system-prompt
}

# What CLAUDE_CODE_REMOVE_PROMPT_STRINGS leaves of Claude Code's default prompt: " - " bullets with their text
# removed. A block left with nothing else goes (same request as the wrapper's); appended text stays.
BULLET_LEFT_RE = re.compile(r"^[ \t]*-[ \t]*\n", re.M)


def strip_system(system):
    """Return (new_system, stats). Does not modify the input. stats["wrapper"]: the `claude` wrapper's
    marker block (its --system-prompt-file) was there, and is taken out (see cc_strip_defer)."""
    stats = {"identity": 0, "wrapper": 0}
    system, stats["sysenv"] = strip_system_env(system)
    if isinstance(system, str):
        system, mark = split_mark(system)
        stats["wrapper"] = int(mark)
        if mark:
            return system, stats
        if system in IDENTITY_SUBS:
            stats["identity"] = 1
            return IDENTITY_SUBS[system], stats
        return system, stats
    out = []
    for b in system or []:
        if isinstance(b, dict) and b.get("type") == "text":
            t, mark = split_mark(b.get("text", ""))
            if mark:
                stats["wrapper"] = 1
                if t.strip():
                    b = {**b, "text": t}
                else:  # never sent empty (a 400 with cache_control): its cache_control moves back one block
                    if "cache_control" in b and out and isinstance(out[-1], dict) and "cache_control" not in out[-1]:
                        out[-1] = {**out[-1], "cache_control": b["cache_control"]}
                    continue
        if out and isinstance(b, dict) and b.get("type") == "text" and BULLET_LEFT_RE.search(b.get("text", "")):
            t = BULLET_LEFT_RE.sub("", b["text"]).strip("\n")
            stats["leftover"] = stats.get("leftover", 0) + 1
            if not t.strip():
                if "cache_control" in b and isinstance(out[-1], dict) and "cache_control" not in out[-1]:
                    out[-1] = {**out[-1], "cache_control": b["cache_control"]}
                continue
            b = {**b, "text": t}
        if isinstance(b, dict) and b.get("type") == "text" and b.get("text") in IDENTITY_SUBS:
            b = {**b, "text": IDENTITY_SUBS[b["text"]]}
            stats["identity"] += 1
        out.append(b)
    return out, stats


def _sub_strings(x, subs, hits):
    if isinstance(x, str):
        for old, new in subs:
            if old in x:
                x = x.replace(old, new)
                hits[0] += 1
        return x
    if isinstance(x, dict):
        return {k: _sub_strings(v, subs, hits) for k, v in x.items()}
    if isinstance(x, list):
        return [_sub_strings(v, subs, hits) for v in x]
    return x


MAX_SAFE_INTEGER =9007199254740991  # zod's default integer bound: no meaning for the model


def _apply(value, ctx):
    return value(ctx) if callable(value) else value


def _apply_spec(t, spec, ctx, unmatched):
    """Return (new_tool, n_replaced). Unknown pieces are kept as they are and listed in unmatched."""
    name, n = t.get("name"), 0
    pieces = []  # (text, known)
    for line in (t.get("description") or "").split("\n"):
        new = None
        if line in spec.get("lines", {}):
            new = _apply(spec["lines"][line], ctx)
        else:
            for rx, fn in spec.get("line_res", []):
                m = rx.fullmatch(line)
                if m:
                    new = fn(m, ctx)
                    break
        if new is None or new is KEEP:
            pieces.append((line, new is KEEP or not line.strip()))
            if new is None and line.strip():
                unmatched.append((name, f"description line: {line}"))
        else:
            n += 1
            if new:
                pieces.append((new, True))
    # blank lines only survive next to text that was kept as it is (keeps its layout)
    out_lines = []
    for i, (txt, known) in enumerate(pieces):
        if not txt.strip():
            near = [k for _, k in pieces[max(0, i - 1):i] + pieces[i + 1:i + 2] if _.strip()]
            if all(near):
                continue
        out_lines.append(txt)
    schema = copy.deepcopy(t.get("input_schema") or {})
    schema.pop("$schema", None)  # JSON-schema dialect URL: no meaning for the model
    for pname, prop in (schema.get("properties") or {}).items():
        if isinstance(prop, dict) and prop.get("maximum") == MAX_SAFE_INTEGER:
            del prop["maximum"]
        if not isinstance(prop, dict) or "description" not in prop:
            continue
        d, new = prop["description"], None
        known = spec.get("params", {}).get(pname, {})
        if d in known:
            new = _apply(known[d], ctx)
        else:
            for rx, fn in spec.get("param_res", {}).get(pname, []):
                m = rx.fullmatch(d)
                if m:
                    new = fn(m, ctx)
                    break
        if new is None or new is KEEP:
            if new is None:
                unmatched.append((name, f"parameter {pname}: {d}"))
            continue
        n += 1
        if new is DROP:
            del prop["description"]
        else:
            prop["description"] = new
    return {**t, "description": "\n".join(out_lines).strip("\n"), "input_schema": schema}, n


def strip_tools(tools, unmatched=None):
    """Return (new_tools, stats). Does not modify the input. Pieces of a TOOL_SPECS tool that
    were sent unshortened (unknown text) are appended to `unmatched` as (tool, text) if given."""
    stats = {"tools": 0, "text": 0, "rewrite": 0, "kept": 0}
    unmatched = [] if unmatched is None else unmatched
    names = {t.get("name") for t in tools or [] if isinstance(t, dict) and not _dropped(t)}
    ctx = {"names": names, "vars": {}}
    out = []
    for t in tools or []:
        name = t.get("name") if isinstance(t, dict) else None
        if _dropped(t):
            stats["tools"] += 1
            continue
        subs = TOOL_TEXT_SUBS.get(name)
        if subs:
            hits = [0]
            t = _sub_strings(t, subs, hits)
            stats["text"] += hits[0]
        props = (t.get("input_schema") or {}).get("properties") or {}
        drop = [p for p in DROP_PARAMS.get(name, ()) if p in props]
        if drop:
            t = {**t, "input_schema": {**t["input_schema"], "properties": {k: v for k, v in props.items() if k not in drop}}}
            stats["text"] += len(drop)
        spec = TOOL_SPECS.get(name)
        if spec:
            before = len(unmatched)
            t, n = _apply_spec(t, spec, ctx, unmatched)
            stats["rewrite"] += n
            stats["kept"] += len(unmatched) - before
        out.append(t)
    return out, stats
