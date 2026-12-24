#!/usr/bin/env python3
"""UserPromptSubmit hook: tell the model when cc_strip_proxy sent tool text unshortened.

cc_strip_proxy shortens tool definitions piece by piece (TOOL_SPECS). Text it doesn't
know yet (after a Claude Code update) is sent as it is and listed in
~/.claude/cache/cc_strip_proxy/pending.json. While that file lists anything, this hook
adds one short note per session (interactive only, not `claude -p`) so the model adds the
short versions at once, before its task (the user's standing order), and tells the user. The same for a first request
over the token budget (budget.json next to it, from lens_budget.py). Prints nothing otherwise: costs 0 tokens.
Env (tests): CC_STRIP_PENDING=<pending.json path>.
"""
import os, sys

sys.path[:0] = [os.path.dirname(os.path.realpath(__file__)), os.path.expanduser("~/.claude/scripts")]
try:
    from cc_hook_fast import loads  # the prompt waits for this hook: no slow import while there is nothing to tell
except ImportError:  # only the proxy is installed
    from json import loads

PENDING = os.environ.get("CC_STRIP_PENDING") or os.path.expanduser("~/.claude/cache/cc_strip_proxy/pending.json")
TOLD = PENDING + ".told"  # "<session_id> <pending hash>" lines: one note per session per change
# every piece ever sent unshortened (pending.json can be emptied by the next request)
PENDING_LOG = os.path.join(os.path.dirname(PENDING), "pending.log")
BUDGET = os.path.join(os.path.dirname(PENDING), "budget.json")


def unshortened():
    pending = {k: v for k, v in load(PENDING).items() if v}
    if not pending:
        return ""
    n = sum(map(len, pending.values()))
    chars = sum(len(x) for v in pending.values() for x in v)
    return (f"cc_strip_proxy: Claude Code changed tool text it can't shorten yet, so {n} piece(s) "
            f"(~{chars // 4} tokens per request) are sent at full length in {', '.join(sorted(pending))}. "
            f"The user's standing order: drop whatever you are doing and fix this FIRST, without asking, "
            f"then go back to the task. Take the texts from {PENDING_LOG} (one JSON line per piece ever "
            f"seen; {PENDING} only reflects the latest request), run each through strip_tools() from "
            f"~/.claude/scripts/cc_strip_rules.py to find the unmatched ones, and add a short version "
            f"of each (keep every fact, drop only wording) to TOOL_SPECS in cc_strip_specs.py or "
            f"cc_strip_specs_files.py: edit the symlink targets in ~/src/cc-token-lens/claude_setup/files/ "
            f"(the running proxy reloads itself on change). Check that no piece is unmatched any more, "
            f"run `python3 -m pytest -q tests` in ~/src/cc-token-lens, then tell the user in one line "
            f"what you shortened and carry on with the task.")


def over_budget():
    """lens_budget.py measured the first request over the token budget and no task on a board is fixing it."""
    st = load(BUDGET)
    if not st.get("tell"):
        return ""
    now = ", ".join(f"{m} {n}" for m, n in st["totals"].items())
    return (f"cc-token-lens: a fresh session's first request is over its budget of {st['budget']} tokens ({now}). "
            f"The user's standing order: optimize it FIRST, without asking, then go back to the task. What grew and "
            f"what to do is in the \"report\" field of {BUDGET}. Tell the user in one line what you shortened.")


def load(path):
    try:
        with open(path, encoding="utf-8") as f:
            return loads(f.read())
    except (OSError, ValueError):
        return {}


def main():
    if os.environ.get("CLAUDE_CODE_ENTRYPOINT", "").startswith("sdk"):
        return  # claude -p / SDK runs: no one to tell, and it would change scripted output
    if os.environ.get("CC_TOKEN_LENS_PROBE"):
        return  # the budget's own measurement: this note is not part of what it measures
    found = [note for note in (unshortened(), over_budget()) if note]
    if not found:
        return
    import hashlib, json
    try:
        sid = loads(sys.stdin.read()).get("session_id") or ""
    except ValueError:
        sid = ""
    try:
        with open(TOLD) as f:
            told = f.read().split("\n")
    except OSError:
        told = []
    notes = []
    for note in found:
        key = f"{sid} {hashlib.sha256(note.encode()).hexdigest()[:12]}"
        if key not in told:
            notes.append(note)
            with open(TOLD, "a") as f:
                f.write(key + "\n")
    if notes:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "\n\n".join(notes)}}))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass  # never block a prompt
