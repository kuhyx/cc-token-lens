#!/usr/bin/env python3
"""UserPromptSubmit hook: tell the model when cc_strip_proxy sent tool text unshortened.

cc_strip_proxy shortens tool definitions piece by piece (TOOL_SPECS). Text it doesn't
know yet (after a Claude Code update) is sent as it is and listed in
~/.claude/cache/cc_strip_proxy/pending.json. While that file lists anything, this hook
adds one short note per session (interactive only, not `claude -p`) so the model adds the
short versions at once, before its task (the user's standing order), and tells the user. Prints nothing otherwise: costs 0 tokens.
Env (tests): CC_STRIP_PENDING=<pending.json path>.
"""
import hashlib, json, os, sys

PENDING = os.environ.get("CC_STRIP_PENDING") or os.path.expanduser("~/.claude/cache/cc_strip_proxy/pending.json")
TOLD = PENDING + ".told"  # "<session_id> <pending hash>" lines: one note per session per change
# every piece ever sent unshortened (pending.json can be emptied by the next request)
PENDING_LOG = os.path.join(os.path.dirname(PENDING), "pending.log")


def main():
    if os.environ.get("CLAUDE_CODE_ENTRYPOINT", "").startswith("sdk"):
        return  # claude -p / SDK runs: no one to tell, and it would change scripted output
    try:
        sid = json.load(sys.stdin).get("session_id") or ""
    except ValueError:
        sid = ""
    try:
        with open(PENDING) as f:
            pending = {k: v for k, v in json.load(f).items() if v}
    except (OSError, ValueError):
        return
    if not pending:
        return
    h = hashlib.sha256(json.dumps(pending, sort_keys=True).encode()).hexdigest()[:12]
    key = f"{sid} {h}"
    try:
        with open(TOLD) as f:
            if key in f.read().split("\n"):
                return
    except OSError:
        pass
    with open(TOLD, "a") as f:
        f.write(key + "\n")
    n = sum(map(len, pending.values()))
    chars = sum(len(x) for v in pending.values() for x in v)
    note = (f"cc_strip_proxy: Claude Code changed tool text it can't shorten yet, so {n} piece(s) "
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
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": note}}))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass  # never block a prompt
