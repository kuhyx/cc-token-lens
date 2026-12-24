#!/usr/bin/env python3
"""Context cap + zero-token auto-continue (cc-token-lens `continue` component).

A UserPromptSubmit and PreToolUse hook. It reads the newest main-thread
assistant `usage` from the transcript tail. Under the cap it prints nothing. At or over the cap ($CC_CONTINUE_CAP,
default 150000 tokens):
  1. it writes ~/.claude/handoff/auto-<session>.md straight from the transcript
     (cc_continue_handoff.py, no model call, so no tokens are spent);
  2. it starts cc_continue_launch.py detached: a fresh `claude "Implement
     <handoff>"` in place of this one ($CC_CONTINUE_INPLACE, set by the
     `claude` wrapper), else in a new tab/window, headless last. Background
     agents are refused from then on and end with a handoff reply; the
     launcher waits for them (cc_continue_settle.py); the stop note says so;
  3. it stops the current turn: UserPromptSubmit -> exit 2 (prompt blocked,
     reason shown to you only); PreToolUse -> {"continue": false} plus a deny,
     so the pending tool never runs. The handoff records that call for redo.
Once per session (a memo dir); a prompt typed into the capped session later is
told where the work continues. A launch that failed is retried on the next
prompt. A chain stops after $CC_CONTINUE_MAX_DEPTH (default 100) handoffs in a
row. CC_CONTINUE=0 keeps the cap but never launches. A headless runner that
continues the work itself sets $CC_CONTINUE_HANDOFF_DIR (with CC_CONTINUE=0, so
an older gate never launches either): the handoff goes there, its path in the
stop reason, and nothing is launched. Any internal error exits
0 (fail open): a broken gate must never wedge a session.

Under the cap with nothing to say, which is nearly every call, this file and
cc_hook_fast.py decide alone (about 10 ms); cc_continue_cap.py has the rest.
"""
import os
import sys

HERE = os.path.dirname(os.path.realpath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
CLAUDE = os.path.join(os.path.expanduser("~"), ".claude")


def notice_live() -> bool:
    """A planned-reboot notice (cc_reboot_notice.py) that may still have to be told."""
    from cc_hook_fast import loads
    path = os.environ.get("CC_REBOOT_NOTICE") or os.path.join(CLAUDE, "cache", "reboot-notice.json")
    try:
        with open(path, "rb") as f:
            until = float(loads(f.read()).get("until", 0))
    except (OSError, ValueError):
        return False
    import time
    return time.time() <= until


def quiet(event: dict) -> bool:
    """Nothing to say: no reboot notice, not capped, and under the warning line or warned already."""
    from cc_hook_fast import last_call
    state = os.path.join(CLAUDE, "cache", "cc-continue")
    parent, agent = event["transcript_path"], event.get("agent_id")
    stem = os.path.splitext(os.path.basename(parent))[0]
    if os.path.exists(os.path.join(state, "capped-" + stem)) or (not agent and notice_live()):
        return False
    own = parent
    if agent:  # a subagent: its own transcript is measured, never the parent's
        own = event.get("agent_transcript_path") or os.path.join(
            os.path.splitext(parent)[0], "subagents", f"agent-{agent}.jsonl")
        if not os.path.isfile(own):
            return True
        own_stem = os.path.splitext(os.path.basename(own))[0]
        stem = os.path.basename(os.path.dirname(os.path.dirname(own))) + "-" + own_stem
    cap = int(os.environ.get("CC_CONTINUE_CAP", "150000"))
    ctx, _ = last_call(own, sidechain=bool(agent))
    if ctx >= cap:
        return False
    line = int(os.environ.get("CC_CONTINUE_WARN", str(cap * 8 // 10)))  # 0 = never
    return not line or ctx < line or os.path.exists(os.path.join(state, "warned-" + stem))


def main() -> int:
    from cc_hook_fast import read_event  # inside the fail-open try
    event = read_event()
    if quiet(event):
        return 0
    from cc_continue_cap import run
    return run(event)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # fail open
        sys.exit(0)
