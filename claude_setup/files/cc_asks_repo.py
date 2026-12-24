"""Which repo an ask belongs to, and keeping its asks file out of that repo's git (cc_asks.py)."""
from __future__ import annotations

import subprocess
from pathlib import Path


def root(cwd: str | Path) -> Path:
    """The git top level of `cwd`, else `cwd` itself."""
    try:
        out = subprocess.run(["git", "-C", str(cwd), "rev-parse", "--show-toplevel"], capture_output=True,
                             text=True, timeout=5, check=False)
        if out.returncode == 0 and out.stdout.strip():
            return Path(out.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    return Path(cwd)


def exclude(top: Path, name: str) -> None:
    """Keep the file out of git without touching the repo's .gitignore."""
    try:
        out = subprocess.run(["git", "-C", str(top), "rev-parse", "--git-common-dir"], capture_output=True,
                             text=True, timeout=5, check=False)
        if out.returncode != 0:
            return
        ex = (top / out.stdout.strip()) / "info" / "exclude"
        have = ex.read_text() if ex.exists() else ""
        if f"/{name}*" not in have.split("\n"):  # the file and its .tmp
            ex.parent.mkdir(parents=True, exist_ok=True)
            ex.write_text(have + ("" if have.endswith("\n") or not have else "\n") + f"/{name}*\n")
    except (OSError, subprocess.SubprocessError):
        pass
