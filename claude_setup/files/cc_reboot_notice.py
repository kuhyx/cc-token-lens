"""Tell each running Claude session once that the PC reboots soon.

2026-12-07: kuhy asked that before a planned reboot every running session
is told, then stopped, then resumed after the reboot. planned-reboot.sh
(system-maintenance) writes the notice file; cc_continue_gate.py, a hook on
every prompt and tool call of every session, asks reboot_notice() and puts
the text in front of the model once per session. Hook settings load at
session start, so a new hook would not reach the sessions already running;
the gate script is read fresh on each call.

Notice file (CC_REBOOT_NOTICE, default ~/.claude/cache/reboot-notice.json):
  {"id": "<unique>", "until": <epoch s>, "text": "..."}
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path


def _notice_path() -> Path:
    return Path(os.environ.get("CC_REBOOT_NOTICE", Path.home() / ".claude" / "cache" / "reboot-notice.json"))


def boot_time() -> float:
    """When this boot started (epoch s), from /proc/stat btime; 0 if unknown."""
    try:
        for line in Path("/proc/stat").read_text().splitlines():
            if line.startswith("btime "):
                return float(line.split()[1])
    except OSError:
        pass
    return 0.0


def reboot_notice(event: dict, now: float | None = None, boot: float | None = None) -> str:
    """The notice text the first time this session asks while it is live, else "".

    A notice written before the current boot is spent: the reboot it announced
    is over (2026-12-07 22:06, new sessions paused for a reboot already done).
    """
    path = _notice_path()
    try:
        n = json.loads(path.read_text(encoding="utf-8"))
        written = path.stat().st_mtime
    except (OSError, ValueError):
        return ""
    if written < (boot if boot is not None else boot_time()):
        return ""
    if (now if now is not None else time.time()) > float(n.get("until", 0)) or not n.get("text"):
        return ""
    clean = lambda s: re.sub(r"[^A-Za-z0-9_.-]", "_", str(s))  # noqa: E731
    told = path.with_name("reboot-notice-told") / clean(n.get("id", "x")) / clean(event.get("session_id") or "none")
    if told.exists():
        return ""
    told.parent.mkdir(parents=True, exist_ok=True)
    told.touch()
    return str(n["text"])
