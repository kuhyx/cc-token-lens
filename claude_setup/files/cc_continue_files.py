"""Files beside a handoff (cc_continue_handoff.py): the chain's prompts in full, and which files the work wrote."""
from __future__ import annotations

import os
import re
from datetime import datetime
from pathlib import Path

MAX_FILES = 12           # newest files the session wrote
# an absolute or ~/ path inside a command or its output (on Windows also C:\x and C:/x)
DRIVE = r"(?<![\w.])[A-Za-z]:[\\/][\w@.+\-/\\~]*\w|" if os.name == "nt" else ""
PATH_RE = re.compile(DRIVE + r"(?:~(?=/)|(?<![\w.])/)[\w@.+\-/]*\w")
HOME_RE = re.compile(r"Path\.home\(\)\s*/\s*[\"']([^\"']+)[\"']")  # Path.home() / ".claude/x" in an inline script
HANDOFF_DIR = Path.home() / ".claude" / "handoff"
SECTION_FILES = "## Files this work wrote (on disk now, newest last)"
LISTED_RE = re.compile(r"(?m)^- (.+) \(\d+ bytes\)$")


def paths_in(text: str) -> list:
    """Path tokens of a command or its output."""
    return PATH_RE.findall(text) + ["~/" + rel for rel in HOME_RE.findall(text)]


def listed(handoff: str) -> list:
    """The paths a handoff's files section names: a successor's handoff carries those still on disk."""
    start = handoff.find(SECTION_FILES)
    if start < 0:
        return []
    end = handoff.find("\n## ", start + len(SECTION_FILES))
    return LISTED_RE.findall(handoff[start:end if end > 0 else None])


def sidecar(transcript: Path, directory: Path | None, suffix: str) -> Path:
    return (directory or HANDOFF_DIR) / f"auto-{transcript.stem}{suffix}"


def asks_file(transcript: Path, directory: Path | None = None) -> Path:
    """Every prompt of the chain in full: the handoff clips them and names their lines here."""
    return sidecar(transcript, directory, ".asks.txt")


def asks_doc(asks: list) -> tuple[str, dict]:
    """Every ask in full as one text, and each title's first and last line in it."""
    lines: list[str] = []
    ranges = {}
    for title, ask in asks:
        body = ask.split("\n")
        lines += [f"### {title}", ""]
        ranges[title] = (len(lines) + 1, len(lines) + len(body))
        lines += [*body, ""]
    return "\n".join(lines), ranges


def written(paths: list, since: float, carried: list = ()) -> list:
    """Those of the paths that are files changed since the session began, after the `carried` ones (an earlier
    session's) still on disk; each once with its size, newest mention last. An empty file is left out."""
    seen: dict[str, str] = {}
    for raw in [*carried, *paths]:
        try:
            path = Path(str(raw)).expanduser()
            stat = path.stat()
        except (OSError, RuntimeError, ValueError):  # no such file; "~3x" names no user; a NUL in the text
            continue
        fresh = stat.st_mtime >= since or raw in carried
        if path.is_file() and stat.st_size and fresh and path.suffix != ".jsonl" and "/tool-results/" not in path.as_posix():
            seen.pop(str(path), None)
            seen[str(path)] = f"{path} ({stat.st_size} bytes)"
    return list(seen.values())


def epoch(stamp: object) -> float:
    try:
        return datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def result_text(content: object) -> str:
    if isinstance(content, list):
        content = "\n".join(b.get("text", "") for b in content if isinstance(b, dict))
    return content if isinstance(content, str) else ""
