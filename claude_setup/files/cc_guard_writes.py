"""Notes on how files get written (PostToolUse, once per file per session, as additionalContext).

PreToolUse, Bash: a heredoc that writes a file (`cat > f <<EOF`, `tee f <<EOF`) -> snapshot the
  old text for PostToolUse (if that never comes, e.g. a denied call, it is swept). Never blocks.
PostToolUse:
  - that heredoc rewrote an existing file but changed under half its lines -> Edit is cheaper;
  - an Edit or heredoc grew a file past CC_GUARD_MAX_CHARS (15000) bytes -> put new code in a
    new module, so the file stays readable whole. CC_GUARD_SIZE=0 turns this note off.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

# the other cc_guard_*.py: here, else where a linked install's symlink points (one added since the last setup install)
sys.path[:0] = dict.fromkeys([os.path.dirname(os.path.abspath(__file__)), os.path.dirname(os.path.realpath(__file__))])
from cc_guard_common import CD_RE, env_int, size_exempt, text_stats, unquote  # noqa: E402

STATE_DIR = Path.home() / ".claude" / "cache" / "cc-guard"
HEREDOC_RE = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")
REDIR_RE = re.compile(r"(?<![0-9>&])>(?![>&])\s*([^\s;&|<>()]+)")
TEE_RE = re.compile(r"\btee\s+((?:-[^\s]+\s+)*)([^\s;&|<>()]+)")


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


def size_note(path: Path, grew: bool) -> str:
    st = text_stats(path)
    if not st or not grew or size_exempt(path):
        return ""
    lines, size = st
    cap = env_int("CC_GUARD_MAX_CHARS", 15000)
    if size <= cap:
        return ""
    return (f"cc-guard: {path.name} is now {size} bytes, {lines} lines (~{size // 3} tokens, limit {cap} bytes). "
            f"Put new code in a new module rather than growing this file, and split it below the cap "
            f"(refactoring its readers as needed) without asking: the user's standing answer is yes.")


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
