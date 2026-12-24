#!/usr/bin/env python3
"""Token guard (cc-token-lens `guard` component): a PreToolUse + PostToolUse hook.

It prints nothing unless a rule fires, so normal requests carry no extra tokens. One module per rule:

  cc_guard_read.py    PreToolUse Read: deny reading a big file or transcript whole
  cc_guard_git.py     PreToolUse Bash: deny a git commit/push carrying a file over 15000 bytes
  cc_guard_writes.py  PreToolUse Bash heredoc snapshot; PostToolUse notes on whole-file
                      rewrites and files grown past 15000 bytes
  cc_guard_common.py  what they share: text or binary, size, exemptions

  cc_hook_fast.py     reads the event without the slow imports; may_fire() below then settles nearly every
                      call in about 10 ms, and only a call some rule may fire on loads the rules

CC_GUARD=0 turns the hook off. Any internal error exits 0 (fail open).
"""
import os
import sys

# the other cc_guard_*.py: here, else where a linked install's symlink points (one added since the last setup install)
sys.path[:0] = dict.fromkeys([os.path.dirname(os.path.abspath(__file__)), os.path.dirname(os.path.realpath(__file__))])


def limit(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def may_fire(ev: str, tool: str, inp: dict) -> bool:
    """False when no rule can have anything to say on this call: judged by the words of a command and the size
    of a file, never narrower than the rules themselves."""
    from cc_hook_fast import BINARY_EXT, size
    if tool == "Bash":
        command = str(inp.get("command", ""))
        git = ev == "PreToolUse" and "git" in command and ("commit" in command or "push" in command)
        return git or "<<" in command  # a heredoc: its targets before and after
    path = inp.get("file_path")
    if tool not in ("Read", "Edit") or not path or os.path.splitext(path)[1].lower() in BINARY_EXT:
        return False
    big = size(os.path.expanduser(path))
    if ev == "PreToolUse":
        return tool == "Read" and not inp.get("limit") and big > min(limit("CC_GUARD_QUERY_BYTES", 8000),
                                                                     limit("CC_GUARD_READ_BYTES", 15000))
    return tool == "Edit" and big > limit("CC_GUARD_MAX_CHARS", 15000)


def main() -> int:
    if os.environ.get("CC_GUARD") == "0":
        return 0
    # imported here, inside the fail-open try: a missing module must not break the session
    from cc_hook_fast import read_event
    event = read_event()
    ev, tool = event.get("hook_event_name"), event.get("tool_name")
    inp = event.get("tool_input") or {}
    if not may_fire(ev, tool, inp):
        return 0
    import json
    reason = ""  # each rule is loaded only for the call it judges: together they cost 25 ms more
    if ev == "PreToolUse" and tool == "Read":
        from cc_guard_read import pre_read
        reason = pre_read(inp)
    elif ev == "PreToolUse" and tool == "Bash" and "git" in str(inp.get("command", "")):
        from cc_guard_git import pre_git
        reason = pre_git(str(inp.get("command", "")), event.get("cwd", ""))
    if isinstance(reason, dict):  # not refused: the call goes on, rewritten
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", **reason}}))
    elif reason:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": reason}}))
    elif ev == "PreToolUse" and tool == "Bash":
        if "<<" in str(inp.get("command", "")):
            from cc_guard_writes import pre_bash
            pre_bash(event)
    elif ev == "PostToolUse":
        from cc_guard_writes import once, post
        notes = once(event, post(event))
        if notes:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                                     "additionalContext": "\n".join(notes)}}))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # fail open: a broken guard must never wedge a session
        sys.exit(0)
