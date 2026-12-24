"""Which repo an ask belongs to, and keeping its asks file out of that repo's git (cc_asks.py)."""
from __future__ import annotations

import os
from pathlib import Path


def root(cwd: str | Path) -> Path:
    """The git top level of `cwd`, else `cwd` itself. Found by its `.git` (a file in a worktree): starting git costs
    a hook 15 ms."""
    real = Path(os.path.realpath(cwd))
    return next((d for d in (real, *real.parents) if (d / ".git").exists()), Path(cwd))


def exclude(top: Path, name: str) -> None:
    """Keep the file out of git without touching the repo's .gitignore."""
    import subprocess  # slow to import, and only a new ask needs it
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
