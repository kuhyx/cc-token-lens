#!/usr/bin/env python3
"""Runs every test file in a process of its own, several at a time (one after another they take about a minute)."""

import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKERS = 6
SLOW_FIRST = ("test_watchdog.py", "test_continue_verify.py")


def run(name: str) -> tuple[str, int, str]:
    """One test file: its name, exit code and output."""
    done = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", name],
        cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=False)
    return name, done.returncode, done.stdout


def main() -> int:
    """Run them all; print the output of the red ones only."""
    began = time.monotonic()
    names = sorted((path.name for path in (ROOT / "tests").glob("test_*.py")), key=lambda n: (n not in SLOW_FIRST, n))
    total, red = 0, []
    with ThreadPoolExecutor(WORKERS) as pool:
        for name, code, output in pool.map(run, names):
            ran = re.search(r"^Ran (\d+) test", output, re.MULTILINE)
            total += int(ran[1]) if ran else 0
            if code:
                red.append(name)
                print(f"== {name}\n{output}")
    print(f"{total} tests in {len(names)} files, {time.monotonic() - began:.0f} s: "
          + (f"FAILED {' '.join(red)}" if red else "OK"))
    return bool(red)


if __name__ == "__main__":
    sys.exit(main())
