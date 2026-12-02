#!/usr/bin/env python3
"""Token guard (cc-token-lens `guard` component): a PreToolUse + PostToolUse hook.

It prints nothing unless a rule fires, so normal requests carry no extra tokens.

PreToolUse, Read without `limit`:
  - a session transcript (*.jsonl), a persisted tool output (tool-results/, tasks/*.output)
    over CC_GUARD_QUERY_BYTES (8000) -> deny: extract what you need instead;
  - any other text file over CC_GUARD_READ_BYTES (15000) bytes, ~5k tokens -> deny: grep -n,
    then Read a slice. Passing `limit` always reads. Bytes, not lines: a Read costs tokens by
    characters (~3 bytes a token), so 400 short lines can be cheap and 200 long ones dear.
PreToolUse, Bash: a heredoc that writes a file (`cat > f <<EOF`, `tee f <<EOF`) -> snapshot the
  old text for PostToolUse (if that never comes, e.g. a denied call, it is swept). Never blocks.
PostToolUse (one note per file per session, as additionalContext):
  - that heredoc rewrote an existing file but changed under half its lines -> Edit is cheaper;
  - an Edit or heredoc grew a file past CC_GUARD_MAX_CHARS (15000) bytes -> put new code in a
    new module, so the file stays readable whole. CC_GUARD_SIZE=0 turns this note off.
CC_GUARD=0 turns the hook off. Any internal error exits 0 (fail open).
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

STATE_DIR = Path.home() / ".claude" / "cache" / "cc-guard"
BINARY_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".pdf", ".ipynb"}
SIZE_SKIP_PARTS = {".git", "node_modules", "dist", "build", ".venv", "venv", "__pycache__", ".next"}
SIZE_SKIP_NAMES = {"package-lock.json", "pnpm-lock.yaml", "yarn.lock", "Cargo.lock", "poetry.lock", "uv.lock"}
SIZE_SKIP_EXT = {".lock", ".map", ".svg", ".csv", ".tsv", ".jsonl", ".log", ".txt", ".min.js", ".min.css"}
HEREDOC_RE = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")
REDIR_RE = re.compile(r"(?<![0-9>&])>(?![>&])\s*([^\s;&|<>()]+)")
TEE_RE = re.compile(r"\btee\s+((?:-[^\s]+\s+)*)([^\s;&|<>()]+)")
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
        return (f"cc-guard: {path.name} is {size} bytes, {lines} lines (~{size // 3} tokens, cap {cap} bytes). "
                f"Find the part you need (grep -n PATTERN {path}), then Read it with offset+limit. "
                f"Pass limit to read it anyway.")
    return ""


def heredoc_targets(command: str, cwd: str) -> list[Path]:
    """Files written by heredoc commands (`cat > f <<EOF`, `tee f <<EOF`); bodies are skipped."""
    out: list[Path] = []
    lines, i, base = command.split("\n"), 0, Path(cwd or ".")
    while i < len(lines):
        line = lines[i]
        m = HEREDOC_RE.search(line)
        if m:
            for piece in re.split(r"&&|;", line):
                cd = CD_RE.match(piece)
                if cd:
                    base = base / os.path.expanduser(unquote(cd.group(1)))
                    continue
                if not HEREDOC_RE.search(piece):
                    continue
                cands = [unquote(t) for t in REDIR_RE.findall(piece)]
                cands += [unquote(t) for flags, t in TEE_RE.findall(piece) if "-a" not in flags]
                for t in cands:
                    if t != "/dev/null" and not t.startswith("&"):
                        out.append(base / os.path.expanduser(t))
            end = m.group(2)
            i += 1
            while i < len(lines) and lines[i].strip() != end:
                i += 1
        i += 1
    return out


def state_file(event: dict, tag: str) -> Path:
    sid = re.sub(r"[^A-Za-z0-9_-]", "_", str(event.get("session_id") or "nosession"))
    key = event.get("tool_use_id") or hashlib.sha1(
        json.dumps(event.get("tool_input"), sort_keys=True).encode()).hexdigest()[:16]
    return STATE_DIR / sid / f"{tag}-{re.sub(r'[^A-Za-z0-9_-]', '_', str(key))}.json"


def pre_bash(event: dict) -> None:
    targets = heredoc_targets(str((event.get("tool_input") or {}).get("command", "")), event.get("cwd", ""))
    if not targets:
        return
    snap = {}
    for p in targets:
        try:
            snap[str(p)] = p.read_text(encoding="utf-8", errors="replace") if p.is_file() else None
        except OSError:
            snap[str(p)] = None
    sweep()
    f = state_file(event, "pre")
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(snap), encoding="utf-8")


def sweep() -> None:
    """Delete snapshots older than 2h (a Bash call runs at most 1h) and memos of sessions idle 7 days."""
    for f in STATE_DIR.glob("*/*.json"):
        try:
            if time.time() - f.stat().st_mtime > (7200 if f.name.startswith("pre-") else 7 * 86400):
                f.unlink()
                f.parent.rmdir()  # fails (and is skipped) while the session dir still holds files
        except OSError:
            pass


def size_exempt(path: Path) -> bool:
    s = path.as_posix()
    tmp = {Path(tempfile.gettempdir()).as_posix(), "/tmp", "/var/tmp"}
    return (os.environ.get("CC_GUARD_SIZE") == "0" or path.name in SIZE_SKIP_NAMES
            or any(s.endswith(e) for e in SIZE_SKIP_EXT) or bool(SIZE_SKIP_PARTS & set(path.parts))
            or (any(s.startswith(t.rstrip("/") + "/") for t in tmp)  # scratch files, unless under ~
                and not s.startswith(Path.home().as_posix().rstrip("/") + "/")))


def size_note(path: Path, grew: bool) -> str:
    st = text_stats(path)
    if not st or not grew or size_exempt(path):
        return ""
    lines, size = st
    cap = env_int("CC_GUARD_MAX_CHARS", 15000)
    if size <= cap:
        return ""
    return (f"cc-guard: {path.name} is now {size} bytes, {lines} lines (~{size // 3} tokens, limit {cap} bytes). "
            f"Put new code in a new module rather than growing this file.")


def rewrite_note(path: Path, old: str) -> str:
    try:
        new = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    old_l = old.splitlines()
    if len(old_l) < 30 or len(new) < 30:
        return ""
    same = sum(b.size for b in difflib.SequenceMatcher(None, old_l, new, autojunk=False).get_matching_blocks())
    changed = len(new) - same
    if changed * 2 >= len(new):
        return ""
    return (f"cc-guard: that heredoc rewrote {path.name} whole ({len(new)} lines) to change ~{changed}. "
            f"On an existing file, Edit sends only the changed lines.")


def post(event: dict) -> list[tuple[str, str]]:
    """(memo key, note) pairs."""
    tool, inp = event.get("tool_name"), event.get("tool_input") or {}
    notes: list[tuple[str, str]] = []
    if tool == "Edit" and inp.get("file_path"):
        p = Path(os.path.expanduser(inp["file_path"]))
        grew = len(str(inp.get("new_string", ""))) > len(str(inp.get("old_string", "")))
        notes.append((f"size:{p}", size_note(p, grew)))
    elif tool == "Bash":
        f = state_file(event, "pre")
        if not f.is_file():
            return []
        snap = json.loads(f.read_text(encoding="utf-8"))
        f.unlink()
        for ps, old in snap.items():
            p = Path(ps)
            if old is not None:
                notes.append((f"rewrite:{p}", rewrite_note(p, old)))
            st = text_stats(p)
            notes.append((f"size:{p}", size_note(p, bool(st) and st[1] > len((old or "").encode()))))
    return [(k, n) for k, n in notes if n]


def once(event: dict, notes: list[tuple[str, str]]) -> list[str]:
    sid = re.sub(r"[^A-Za-z0-9_-]", "_", str(event.get("session_id") or "nosession"))
    memo = STATE_DIR / sid / "noted.json"
    seen = set(json.loads(memo.read_text(encoding="utf-8"))) if memo.is_file() else set()
    fresh = [(k, n) for k, n in notes if k not in seen]
    if fresh:
        memo.parent.mkdir(parents=True, exist_ok=True)
        memo.write_text(json.dumps(sorted(seen | {k for k, _ in fresh})), encoding="utf-8")
    return [n for _, n in fresh]


def main() -> int:
    if os.environ.get("CC_GUARD") == "0":
        return 0
    event = json.load(sys.stdin)
    ev, tool = event.get("hook_event_name"), event.get("tool_name")
    if ev == "PreToolUse" and tool == "Read":
        reason = pre_read(event.get("tool_input") or {})
        if reason:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                                     "permissionDecision": "deny",
                                                     "permissionDecisionReason": reason}}))
    elif ev == "PreToolUse" and tool == "Bash":
        pre_bash(event)
    elif ev == "PostToolUse":
        notes = once(event, post(event))
        if notes:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                                     "additionalContext": "\n".join(notes)}}))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # fail open: a broken guard must never wedge a session
        sys.exit(0)
