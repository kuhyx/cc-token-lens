#!/usr/bin/env python3
"""Token guard (cc-token-lens `guard` component): a PreToolUse + PostToolUse hook.

It prints nothing unless a rule fires, so normal requests carry no extra tokens. One module per rule:

  cc_guard_read.py    PreToolUse Read: deny reading a big file or transcript whole
  cc_guard_git.py     PreToolUse Bash: deny a git commit/push carrying a file over 15000 bytes
  cc_guard_writes.py  PreToolUse Bash heredoc snapshot; PostToolUse notes on whole-file
                      rewrites and files grown past 15000 bytes
  cc_guard_common.py  what they share: text or binary, size, exemptions

CC_GUARD=0 turns the hook off. Any internal error exits 0 (fail open).
"""
from __future__ import annotations

import json
import os
import sys

# the other cc_guard_*.py: here, else where a linked install's symlink points (one added since the last setup install)
sys.path[:0] = dict.fromkeys([os.path.dirname(os.path.abspath(__file__)), os.path.dirname(os.path.realpath(__file__))])


def main() -> int:
    if os.environ.get("CC_GUARD") == "0":
        return 0
    # imported here, inside the fail-open try: a missing module must not break the session
    from cc_guard_git import pre_git
    from cc_guard_read import pre_read
    from cc_guard_writes import once, post, pre_bash
    event = json.load(sys.stdin)
    ev, tool = event.get("hook_event_name"), event.get("tool_name")
    inp = event.get("tool_input") or {}
    reason = ""
    if ev == "PreToolUse" and tool == "Read":
        reason = pre_read(inp)
    elif ev == "PreToolUse" and tool == "Bash":
        reason = pre_git(str(inp.get("command", "")), event.get("cwd", ""))
    if isinstance(reason, dict):  # not refused: the call goes on, rewritten
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", **reason}}))
    elif reason:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": reason}}))
    elif ev == "PreToolUse" and tool == "Bash":
        pre_bash(event)
    elif ev == "PostToolUse":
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
