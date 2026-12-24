"""What the guard's rules share: text or binary, size, the size-limit exemptions, env limits."""
from __future__ import annotations

import functools
import os
import re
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


def repo_top(path: Path) -> Path | None:
    for d in [path, *path.parents]:
        if (d / ".git").exists():
            return d
    return None


@functools.lru_cache(maxsize=None)
def origin_url(top: Path) -> str:
    import subprocess  # slow to load, and few calls get here
    try:
        r = subprocess.run(["git", "-C", str(top), "config", "--get", "remote.origin.url"],
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def foreign_repo(path: Path) -> bool:
    """CC_GUARD_SIZE_REPOS (a regex) names the origins the size rule is for; a repo whose origin it misses
    is someone else's, whose file sizes are not ours to set. Unset, or a repo with no origin: the rule holds."""
    wanted = os.environ.get("CC_GUARD_SIZE_REPOS")
    top = repo_top(path) if wanted else None
    url = origin_url(top) if top else ""
    return bool(url) and not re.search(wanted, url)


def size_exempt(path: Path) -> bool:
    import tempfile
    s = path.as_posix()
    tmp = {Path(tempfile.gettempdir()).as_posix(), "/tmp", "/var/tmp"}
    return (os.environ.get("CC_GUARD_SIZE") == "0" or path.name in SIZE_SKIP_NAMES or foreign_repo(path)
            or any(s.endswith(e) for e in SIZE_SKIP_EXT) or bool(SIZE_SKIP_PARTS & set(path.parts))
            or (any(s.startswith(t.rstrip("/") + "/") for t in tmp)  # scratch files, unless under ~
                and not s.startswith(Path.home().as_posix().rstrip("/") + "/")))
