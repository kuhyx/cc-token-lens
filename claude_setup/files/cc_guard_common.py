"""What the guard's rules share: text or binary, size, the size-limit exemptions, env limits."""
from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

BINARY_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".pdf", ".ipynb"}
SIZE_SKIP_PARTS = {".git", "node_modules", "dist", "build", ".venv", "venv", "__pycache__", ".next"}
SIZE_SKIP_NAMES = {"package-lock.json", "pnpm-lock.yaml", "yarn.lock", "Cargo.lock", "poetry.lock", "uv.lock"}
SIZE_SKIP_EXT = {".lock", ".map", ".svg", ".csv", ".tsv", ".jsonl", ".log", ".txt", ".min.js", ".min.css"}
CD_RE = re.compile(r"^\s*cd\s+(\S+)\s*$")


def env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def unquote(s: str) -> str:
    return s[1:-1] if len(s) > 1 and s[0] == s[-1] and s[0] in "'\"" else s


def text_stats(path: Path) -> tuple[int, int] | None:
    """(lines, bytes) of a text file, None for a missing or binary one."""
    try:
        if not path.is_file() or path.suffix.lower() in BINARY_EXT:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    lines = data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)
    return None if b"\0" in data[:4096] else (lines, len(data))


def size_exempt(path: Path) -> bool:
    s = path.as_posix()
    tmp = {Path(tempfile.gettempdir()).as_posix(), "/tmp", "/var/tmp"}
    return (os.environ.get("CC_GUARD_SIZE") == "0" or path.name in SIZE_SKIP_NAMES
            or any(s.endswith(e) for e in SIZE_SKIP_EXT) or bool(SIZE_SKIP_PARTS & set(path.parts))
            or (any(s.startswith(t.rstrip("/") + "/") for t in tmp)  # scratch files, unless under ~
                and not s.startswith(Path.home().as_posix().rstrip("/") + "/")))
