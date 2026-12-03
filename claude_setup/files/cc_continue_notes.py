"""The session's own notes for its successor (cc_continue_gate.py asks for them at 80% of the cap): where they
live, how the handoff shows them, and how a change to them that the cap stopped is still made."""
from __future__ import annotations

import time
from contextlib import contextmanager
from pathlib import Path

from cc_continue_files import sidecar

MAX_NOTES = 4_000        # bytes of the notes file the handoff shows, whole at every scale
RECENT = 30              # seconds: a handoff this young was written by a parallel call of the same stopped turn
SECTION_NOTES = "## The previous session's notes (its own words, written before the cap: trust them over the log below)"


def notes_file(transcript: Path, directory: Path | None = None) -> Path:
    return sidecar(transcript, directory, ".notes.md")


def notes_text(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""
    return text.encode("utf-8")[:MAX_NOTES].decode("utf-8", errors="ignore")


def on_notes(call: dict | None, notes: Path) -> bool:
    """Is the call a Write or Edit of the notes file?"""
    if not call or call.get("name") not in ("Write", "Edit"):
        return False
    try:
        target = Path(str((call.get("input") or {}).get("file_path") or "")).expanduser()
        return target.resolve() == notes.resolve()
    except (OSError, RuntimeError, ValueError):
        return False


def save_notes(call: dict | None, notes: Path) -> bool:
    """The cap stopped the session's own Write or Edit of its notes: make that change here. True when made."""
    if not on_notes(call, notes):
        return False
    inp = call.get("input") or {}
    if call["name"] == "Write":
        text = str(inp.get("content") or "")
    else:
        old, new = str(inp.get("old_string") or ""), str(inp.get("new_string") or "")
        try:
            text = notes.read_text(encoding="utf-8")
        except OSError:
            return False
        if not old or old not in text:
            return False
        text = text.replace(old, new) if inp.get("replace_all") else text.replace(old, new, 1)
    notes.parent.mkdir(parents=True, exist_ok=True)
    with open(notes, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return True


def renoted(handoff: str, notes: str, following: str) -> str:
    """The handoff with its notes section holding `notes` (added if it had none); `following` is the next heading."""
    end = handoff.find(following)
    if end < 0:
        return handoff
    start = handoff.find(SECTION_NOTES)
    head = handoff[:start if 0 <= start < end else end]
    return head + (f"{SECTION_NOTES}\n\n{notes}\n\n" if notes else "") + handoff[end:]


def young(path: Path) -> bool:
    try:
        return time.time() - path.stat().st_mtime < RECENT
    except OSError:
        return False


@contextmanager
def locked(path: Path, wait: float = 5.0):
    """One writer at a time per handoff: parallel tool calls each run the gate. A lock a dead writer left is
    passed after `wait` seconds and removed, so it never wedges the gate."""
    lock = path.with_suffix(".lock")
    end = time.monotonic() + wait
    while time.monotonic() < end:
        try:
            lock.mkdir()
            break
        except FileExistsError:
            time.sleep(0.02)
        except OSError:
            break
    try:
        yield
    finally:
        try:
            lock.rmdir()
        except OSError:
            pass
