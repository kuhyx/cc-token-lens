"""Keeping a handoff (cc_continue_handoff.py) small enough to read in one call."""
from __future__ import annotations

from pathlib import Path

# The whole file stays under cc_guard's Read cap (CC_GUARD_READ_BYTES, 15000), so the fresh session reads it in one
# call: the handoff's budgets shrink by these scales till it fits, then prompts go, and last its middle is cut.
MAX_BYTES = 14_000
SCALES = (1.0, 0.7, 0.5, 0.35, 0.25, 0.15, 0.1, 0.05)


def thin(asks: list, keep: int, where: Path | str = "") -> list:
    """The first ask, a note for those cut, and the newest `keep` asks."""
    cut = len(asks) - 1 - keep
    if cut <= 0:
        return asks
    full = f"{where} has" if where else "the handoffs and transcripts named above have"
    note = (f"Prompts {2}-{1 + cut}", f"[{cut} prompts cut to fit the handoff; {full} them in full]")
    return [asks[0], note, *asks[len(asks) - keep:]]


def fits(text: str) -> bool:
    return len(text.encode("utf-8")) <= MAX_BYTES


def squeeze(text: str) -> str:
    """Cut the text's middle (the log and actions) so it fits; its head (the ask) and tail (repo, job) stay."""
    head, sep, tail = text.partition("\n## Repo state at handoff")
    tail = sep + tail
    note = "\n[... cut to fit the handoff under its size cap; see the previous transcript]\n"
    room = MAX_BYTES - len(tail.encode("utf-8")) - len(note.encode("utf-8"))
    kept = head.encode("utf-8")[:max(0, room)].decode("utf-8", errors="ignore")
    return (kept + note + tail).encode("utf-8")[:MAX_BYTES].decode("utf-8", errors="ignore")
