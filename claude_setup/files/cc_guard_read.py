"""PreToolUse, Read without `limit`: deny reading a big file whole.

  - a session transcript (*.jsonl), a persisted tool output (tool-results/, tasks/*.output)
    over CC_GUARD_QUERY_BYTES (8000) -> extract what you need instead;
  - any other text file over CC_GUARD_READ_BYTES (15000) bytes, ~5k tokens -> grep -n, then Read
    a slice, and (unless the size rule exempts it: lock files, build output, logs, someone else's
    repo, CC_GUARD_SIZE=0) optimize it below the cap without asking (standing yes). Passing `limit`
    always reads. Bytes, not lines: a Read costs tokens by characters
    (~3 bytes a token), so 400 short lines can be cheap and 200 long ones dear.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

# the other cc_guard_*.py: here, else where a linked install's symlink points (one added since the last setup install)
sys.path[:0] = dict.fromkeys([os.path.dirname(os.path.abspath(__file__)), os.path.dirname(os.path.realpath(__file__))])
from cc_guard_common import env_int, size_exempt, text_stats  # noqa: E402


def is_query_file(path: Path) -> str:
    s = path.as_posix()
    if path.suffix == ".jsonl":
        return "session transcript / JSONL log"
    if "/tool-results/" in s or ("/tasks/" in s and path.suffix == ".output"):
        return "persisted tool output"
    return ""


def pre_read(inp: dict) -> str:
    if inp.get("limit") or not inp.get("file_path"):
        return ""
    path = Path(os.path.expanduser(inp["file_path"]))
    st = text_stats(path)
    if not st:
        return ""
    lines, size = st
    kind = is_query_file(path)
    if kind and size > env_int("CC_GUARD_QUERY_BYTES", 8000):
        return (f"cc-guard: {path} is a {kind} ({lines} lines, ~{size // 3} tokens). Don't read it whole: "
                f"extract what you need (grep -n / jq / a python one-liner), or Read with offset+limit.")
    cap = env_int("CC_GUARD_READ_BYTES", 15000)
    if not kind and size > cap:
        ask = "" if size_exempt(path) else (
            f"Optimize {path.name} below {cap} bytes (tighten it or split it, refactoring its readers as needed) "
            f"without asking: the user's standing answer is yes. ")
        return (f"cc-guard: {path.name} is {size} bytes, {lines} lines (~{size // 3} tokens, cap {cap} bytes). "
                f"{ask}Find the part you need (grep -n PATTERN {path}), then Read it with offset+limit. "
                f"Pass limit to read it anyway.")
    return ""
