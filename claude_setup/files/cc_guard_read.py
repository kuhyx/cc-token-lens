"""PreToolUse, Read without `limit`: deny reading a big file whole.

  - a session transcript (*.jsonl) over CC_GUARD_QUERY_BYTES (8000) -> extract what you need instead;
  - a persisted tool output (tool-results/, tasks/*.output) over it: not denied, a refusal only costs a
    call (33 on 2026-12-24). The Read gets a `limit`: the lines that fit in the cap, and a note where to go on;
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


def fitting_part(path: Path, inp: dict, lines: int, cap: int) -> dict | None:
    """The PreToolUse fields that cut this Read to the whole lines fitting in `cap` bytes; {} when all of
    them fit from `offset` on, None when not even the first does."""
    first = max(int(inp.get("offset") or 1), 1)
    used = count = 0
    with path.open("rb") as f:
        for number, line in enumerate(f, 1):
            if number < first:
                continue
            used += len(line)
            if used > cap:
                break
            count += 1
        else:
            return {}
    if not count:
        return None
    last = first + count - 1
    return {"updatedInput": {**inp, "limit": count},
            "additionalContext": (f"cc-guard: this Read shows lines {first}-{last} of {lines} ({path.name} is over the "
                                  f"{cap}-byte cap). For the rest: grep -n what you need, or Read with offset={last + 1}.")}


def pre_read(inp: dict) -> str | dict:
    """A reason to deny, or the fields of a rewritten call, or "" to let it through."""
    if inp.get("limit") or not inp.get("file_path"):
        return ""
    path = Path(os.path.expanduser(inp["file_path"]))
    st = text_stats(path)
    if not st:
        return ""
    lines, size = st
    kind = is_query_file(path)
    query_cap = env_int("CC_GUARD_QUERY_BYTES", 8000)
    if kind == "persisted tool output" and size > query_cap:
        part = fitting_part(path, inp, lines, query_cap)
        if part is not None:
            return part or ""
    if kind and size > query_cap:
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
