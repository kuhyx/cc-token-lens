"""`cc_asks.py after <id> <log> -- <cmd>`: a long check runs detached and closes the ask itself."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import cc_asks


def after(ask: str, cwd: str | Path, log: str | Path, cmd: list[str]) -> int:
    """Hand a long check (an e2e, a deploy) to a detached run and stop waiting on it (kuhy, 2026-12-18:
    "make it so that you can work without waiting for anything"). The ask is marked waiting on that run
    at once, so the are-we-done hook lets the session go; the run (its own session, it outlives Claude)
    closes the ask when `cmd` exits 0, else marks it waiting with the log to read. Returns 1 if no such ask."""
    if not cc_asks.change([ask], cwd, f"running in the background: {' '.join(cmd)} (log {log}); closes itself on a pass"):
        return 1
    with open(log, "ab") as out:
        subprocess.Popen([sys.executable, str(Path(cc_asks.__file__).resolve()), "_finish", ask, str(log), "--", *cmd],
                         cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True)
    return 0


def finish(ask: str, cwd: str | Path, log: str | Path, cmd: list[str]) -> int:
    """The detached half of after(): run `cmd`, then close the ask or say why it is still open."""
    try:
        rc = subprocess.run(cmd, cwd=str(cwd), stdin=subprocess.DEVNULL, check=False).returncode
    except OSError as e:
        rc = f"not run ({e})"
    if rc == 0:
        cc_asks.change([ask], cwd)
    else:
        cc_asks.change([ask], cwd, f"the background check failed (exit {rc}): {' '.join(cmd)}; read {log}, fix, rerun")
    return 0 if rc == 0 else 1
