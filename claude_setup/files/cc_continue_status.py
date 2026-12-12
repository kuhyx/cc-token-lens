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
