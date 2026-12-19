"""What the cap gate (cc_continue_gate.py) tells you about the new session: when and where it opens, and how its
launch is going. Standard library only.

2026-12-07: the new session opened ~3 min after the cap (the launcher waited for a background agent of the old
session) on another workspace. The note said only "continuing automatically", so kuhy saw nothing, started the
same work by hand, and two sessions did it twice. Now the note says when (seconds, or after N agents) and where.
"""
from __future__ import annotations

import json
import os
from pathlib import Path


def launch_state(memo: Path) -> str:
    """'' while starting, else the launcher's route; 'failed: ...' if it gave up."""
    try:
        r = json.loads((memo / "launch.json").read_text(encoding="utf-8").strip().splitlines()[-1])
    except (OSError, ValueError, IndexError):
        return ""
    if r.get("waiting"):  # cc_continue_settle.py: the old session's agents end first
        return f"waiting for {len(r['waiting'])} background agents of this session to hand off"
    return r.get("route", "") if r.get("route") != "failed" else "failed: " + str(r.get("detail", ""))[:200]


def _first_prompt(path: Path) -> tuple[str, str]:
    """(first main-thread user text, its cwd) of a transcript; the prompt sits in its first few lines."""
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for i, line in enumerate(fh):
                if i > 40:
                    break
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(rec, dict) or rec.get("type") != "user" or rec.get("isSidechain"):
                    continue
                content = (rec.get("message") or {}).get("content")
                if isinstance(content, list):
                    content = "\n".join(b.get("text", "") for b in content if isinstance(b, dict))
                return (content if isinstance(content, str) else "").strip(), str(rec.get("cwd") or "")
    except OSError:
        pass
    return "", ""


def successor(handoff: Path, projects: Path | None = None) -> tuple[str, str] | None:
    """(session id, cwd) of the newest session in the chain started from `handoff`, None if none started yet.

    2026-12-19: the in-place session ran and handed off again, but kuhy resumed the old capped session after a
    reboot; every prompt there said only "already continuing ... (waiting for 8 background agents)", the stale
    last launcher line, so it looked stuck. Now the note names the session the work went on in."""
    projects = projects or Path.home() / ".claude" / "projects"
    found, seen = None, set()
    while handoff not in seen and len(seen) < 100:
        seen.add(handoff)
        try:
            since = handoff.stat().st_mtime - 5
            files = list(projects.glob("*/*.jsonl"))
        except OSError:
            break
        want = f"Implement {handoff}"
        nxt = None
        for p in files:
            try:
                if p.stat().st_mtime < since:
                    continue
            except OSError:
                continue
            text, cwd = _first_prompt(p)
            if text == want:
                nxt = (p.stem, cwd)
                break
        if not nxt:
            break
        found = nxt
        handoff = handoff.parent / f"auto-{nxt[0]}.md"  # did that one hand off too?
    return found


def continued_in(handoff: Path) -> str:
    """Where the work went on, for a prompt typed into a capped session; '' if no successor is found."""
    try:
        found = successor(handoff)
    except Exception:  # a hint only
        return ""
    if not found:
        return ""
    sid, cwd = found
    where = f"cd {cwd} && " if cwd else ""
    return f"the work continued in session {sid}; to open it: {where}claude --resume {sid}"


def already_note(handoff: Path, state: str) -> str:
    """The gate's note for a prompt typed into a session that already handed off."""
    moved = continued_in(handoff)
    if moved:
        return f"already continued; {moved} (handoff: {handoff})"
    return f"already continuing in a new session ({state or 'starting'}): {handoff}"


def when_where(transcript: Path, in_place: bool = False) -> str:
    """When and where the new session opens, for the stop note."""
    try:
        import cc_continue_agents as ag
        running = sum(a["state"] == "running" for a in ag.agents(transcript))
    except Exception:  # the note is a hint: it must never cost the handoff
        running = 0
    wait = int(float(os.environ.get("CC_CONTINUE_SUBAGENT_WAIT", "900")))
    when = (f"once the {running} background agent{'s' if running > 1 else ''} of this session hand off (they are "
            f"told to stop; at most {max(1, wait // 60)} min)" if running else "within seconds")
    if in_place:
        return f"{when}, in this terminal: this session ends and the new one starts in its place (else a new window)"
    return (f"{when}, in a terminal tab/window on the workspace you are on then; a desktop notification says where "
            "(don't start the same work by hand)")
