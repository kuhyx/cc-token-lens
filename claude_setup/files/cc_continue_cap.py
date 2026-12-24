"""What the cap gate (cc_continue_gate.py, see there) does once a session nears its context cap: the warning, the
handoff and the new session, the refusal to a subagent, the planned-reboot notice. Loaded only then."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from cc_hook_fast import last_call  # noqa: E402

STATE_DIR = Path.home() / ".claude" / "cache" / "cc-continue"
WINDOWS = os.name == "nt"


def _detached(cmd: list[str], log: Path):
    import subprocess  # only here: the notice, shown while Claude waits, does without it
    kw = {"stdin": subprocess.DEVNULL, "stderr": subprocess.STDOUT}
    with log.open("ab") as out:
        if WINDOWS:
            # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP, and out of Claude Code's job
            # object if it allows that, so ending the hook does not end the launcher.
            for flags in (0x00000008 | 0x00000200 | 0x01000000, 0x00000008 | 0x00000200):
                try:
                    return subprocess.Popen(cmd, stdout=out, creationflags=flags, **kw)
                except OSError:
                    continue
            raise OSError("could not start the launcher")
        return subprocess.Popen(cmd, stdout=out, start_new_session=True, **kw)


def stopped_call(event: dict) -> dict | None:
    """The tool call a PreToolUse event asks about: the one the cap stops. The transcript often does not hold it yet.
    (A subagent's call never gets here: main() sends those to subagent_gate.)"""
    if event.get("hook_event_name") != "PreToolUse" or not event.get("tool_name"):
        return None
    return {"name": event["tool_name"], "input": event.get("tool_input") or {}}


def warn_note(transcript: Path, ctx: int, cap: int) -> str:
    """Once per session, short of the cap: what tells the model to finish, or to save what a successor needs."""
    from cc_continue_notes import MAX_NOTES, notes_file  # not the whole handoff writer: Claude waits for this
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        (STATE_DIR / f"warned-{transcript.stem}").mkdir()  # atomic: one note per session
    except FileExistsError:
        return ""
    headless = os.environ.get("CC_CONTINUE_HANDOFF_DIR")
    notes = notes_file(transcript, Path(headless) if headless else None)
    return (f"Context is at {ctx // 1000}k of the {cap // 1000}k cap. At the cap this session is stopped mid-step and a "
            "fresh one continues from a mechanical handoff that holds your narration but none of your tool results. If "
            "the rest of the work fits in the context left, finish it now. Otherwise write now to "
            f"{notes} (at most {MAX_NOTES} bytes) what a successor needs: the facts and numbers you "
            "established, what you decided and why, the files you wrote, and what is left, in order. When one of those "
            "changes, update it with a small Edit sent in the same message as your next tool call. Saving notes is not a "
            "handoff: keep working until the cap stops you; if you end your turn first, nothing continues.")


def warn(event: dict, transcript: Path, ctx: int, cap: int) -> None:
    """Print the note where the model reads it; the prompt or tool call goes on."""
    line = int(os.environ.get("CC_CONTINUE_WARN", str(cap * 8 // 10)))  # 0 = never
    no_handoff = os.environ.get("CC_CONTINUE", "1") == "0" and not os.environ.get("CC_CONTINUE_HANDOFF_DIR")
    if not line or ctx < line or no_handoff:
        return
    note = warn_note(transcript, ctx, cap)
    if note and event.get("hook_event_name") == "UserPromptSubmit":
        print(note)
    elif note:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": note}}))


def cap_agents(transcript: Path) -> None:
    """From now on this session's own agents are refused and end with a handoff reply (cc_continue_agents.py)."""
    try:
        import cc_continue_agents
        cc_continue_agents.mark_capped(transcript)
    except Exception:  # the handoff matters more
        pass


def auto_continue(event: dict, transcript: Path, model: str) -> str:
    """Write the handoff and start the continuation; returns the user-facing note."""
    from cc_continue_transcript import start_dir, work_dir
    cwd = work_dir(transcript, event.get("cwd") or "")  # not the handoff dir a last cd went to
    headless = os.environ.get("CC_CONTINUE_HANDOFF_DIR")
    if headless:  # a headless runner (the release pipeline) continues the work itself: no terminal tab
        import cc_continue_handoff as handoff
        cap_agents(transcript)
        path = handoff.write(transcript, cwd, event.get("prompt") or "", Path(headless), stopped_call(event))
        return f"handoff: {path}"
    if os.environ.get("CC_CONTINUE", "1") == "0":
        return "/clear to continue"
    import cc_continue_handoff as handoff
    import cc_continue_status as status
    target = handoff.handoff_file(transcript)
    # before the memo: a refused chain must not leave a memo that blocks the retry
    max_depth = int(os.environ.get("CC_CONTINUE_MAX_DEPTH", "100"))
    if handoff.chain_depth(transcript) >= max_depth:
        return f"auto-continue chain hit {max_depth} handoffs; /clear to continue by hand"
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    memo = STATE_DIR / f"continued-{target.stem}"
    try:
        memo.mkdir()  # atomic: one launch per session, even with parallel tool calls
    except FileExistsError:
        state = status.launch_state(memo)
        if not state.startswith("failed"):
            call = stopped_call(event)
            if handoff.on_notes(call, handoff.notes_file(transcript)):  # a parallel call wrote the handoff already:
                handoff.write(transcript, cwd, "", None, call)  # this update joins it
            return status.already_note(target, state)
        # the last launch failed: release and retry once more below
        for p in memo.iterdir():
            p.unlink()
    cap_agents(transcript)
    path = handoff.write(transcript, cwd, event.get("prompt") or "", None, stopped_call(event))
    cmd = [sys.executable, str(HERE / "cc_continue_launch.py"), str(path), start_dir(transcript, str(cwd)),
           "--transcript", str(transcript)]
    if model:
        cmd += ["--model", model]
    pid = None if WINDOWS else __import__("cc_continue_routes").session_pid()  # route inplace ends it
    cmd += ["--claude-pid", str(pid)] if pid else []
    _detached(cmd, memo / "launch.json")
    return f"continuing automatically in a new session {status.when_where(transcript, bool(pid))}; handoff: {path}"


SUBAGENT_HANDOFF = (
    "this agent is out of context. Every further tool call of yours is refused. Do not try more tools: end now "
    "with your final reply, starting with the line 'HANDOFF (context cap)', written for a fresh agent that "
    "continues the work and has none of your context: the goal (in full, with the user's constraints), the "
    "working directory / worktree path and branch, what is done (commits, files written), what is verified and "
    "how, what is in progress and its exact state (e.g. staged but not committed), what is left in order, the "
    "next step, and every fact, number or decision it would otherwise have to rediscover. End the reply with the "
    "line 'Parent: start a fresh agent in the same directory with this handoff in full; it continues the work.'")


def subagent_transcript(event: dict) -> Path:
    """A subagent's own transcript: <session>/subagents/agent-<id>.jsonl beside the parent's <session>.jsonl."""
    given = event.get("agent_transcript_path")
    if given:
        return Path(given)
    return Path(event["transcript_path"]).with_suffix("") / "subagents" / f"agent-{event['agent_id']}.jsonl"


def subagent_gate(event: dict, cap: int) -> int:
    """The same cap on a subagent's own context (2026-12-06; before, subagents were exempt because the gate
    measured the PARENT's context and killed two healthy agents mid-commit with continue:false). At the cap the
    call is only denied, never continue:false (that ends the agent with no report): with every tool refused the
    agent's last move is its final reply, the handoff its parent continues from with a fresh agent."""
    if event.get("hook_event_name") != "PreToolUse":
        return 0
    if (STATE_DIR / f"capped-{Path(event['transcript_path']).stem}").exists():  # its session moved on: end it
        from cc_continue_agents import MOVED
        deny = {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                "permissionDecisionReason": "parent session moved: " + MOVED}
        print(json.dumps({"hookSpecificOutput": deny}))
        return 0
    if os.environ.get("CC_CONTINUE_SUBAGENTS", "1") == "0":
        return 0
    transcript = subagent_transcript(event)
    if not transcript.is_file():
        return 0
    ctx, _ = last_call(transcript, sidechain=True)
    if ctx < cap:
        line = int(os.environ.get("CC_CONTINUE_WARN", str(cap * 8 // 10)))  # 0 = never
        if line and ctx >= line:
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            try:
                (STATE_DIR / f"warned-{transcript.parent.parent.name}-{transcript.stem}").mkdir()  # once per agent
            except FileExistsError:
                return 0
            note = (f"Context is at {ctx // 1000}k of the {cap // 1000}k cap. At the cap every tool call of this "
                    "agent is refused and you must end with a handoff reply for a fresh agent. If the rest fits, "
                    "finish it now; otherwise reach a clean point soon (commit or save work in progress) so the "
                    "handoff is easy to continue from.")
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": note}}))
        return 0
    reason = f"context {ctx // 1000}k >= {cap // 1000}k cap: {SUBAGENT_HANDOFF}"
    deny = {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}
    print(json.dumps({"hookSpecificOutput": deny}))
    return 0


def run(event: dict) -> int:
    """One event the gate could not settle at a glance; the hook's exit code."""
    from cc_reboot_notice import reboot_notice  # inside the fail-open try
    cap = int(os.environ.get("CC_CONTINUE_CAP", "150000"))
    if event.get("agent_id"):  # a subagent: its own context is measured, never the parent's
        return subagent_gate(event, cap)
    transcript = Path(event["transcript_path"])
    ctx, model = last_call(transcript)
    if ctx < cap:
        notice = reboot_notice(event)  # planned reboot: once per session, in place of the warning
        if notice and event.get("hook_event_name") == "UserPromptSubmit":
            print(notice)
        elif notice:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": notice}}))
        else:
            warn(event, transcript, ctx, cap)
        if (STATE_DIR / f"capped-{transcript.stem}").exists():  # under the cap again (/compact): its agents may work
            (STATE_DIR / f"capped-{transcript.stem}").unlink()
        return 0
    # cc_continue_handoff.py keys on "context <n>k >= <n>k cap" to tell a
    # cap-denied tool call (it never ran) from a real tool error: keep that prefix.
    try:
        note = auto_continue(event, transcript, model)
    except Exception as exc:  # the gate itself must still close
        note = f"auto-continue failed ({exc.__class__.__name__}: {exc}); /clear to continue"
    reason = f"context {ctx // 1000}k >= {cap // 1000}k cap: {note}"
    if event.get("hook_event_name") == "UserPromptSubmit":
        print(reason, file=sys.stderr)
        return 2
    deny = {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}
    print(json.dumps({"continue": False, "stopReason": reason, "hookSpecificOutput": deny}))
    return 0
