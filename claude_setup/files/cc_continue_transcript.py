"""Reading a Claude Code transcript for cc_continue_handoff.py: the main thread's records,
what the user typed, and one line per tool call."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

MAX_CMD = 100            # command text kept for a Bash call that changes something
# A Bash call that may change files or the repo keeps (a clip of) its command; a read-only
# one with a description keeps only the description.
WRITE_RE = re.compile(r"(?<![0-9>&])>(?!&)|\btee\b|\bsed\s+-i|\b(?:mv|cp|rm|mkdir|touch|chmod|ln|patch)\s"
                      r"|\bgit\s+(?:commit|push|add|rm|mv|reset|checkout|merge|rebase|stash|apply)\b"
                      r"|\.write(?:_text|_bytes)?\(|open\([^)]*['\"][wa]")
NOISE = ("<local-command-caveat>", "<command-name>", "<local-command-stdout>",
         "operation blocked by hook", "Base directory for this skill:",
         "[Request interrupted by user")


def records(transcript: Path):
    with transcript.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict) and not rec.get("isSidechain"):
                yield rec


def clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[:limit] + f"\n[... {len(text) - limit} chars cut]"


def user_text(rec: dict) -> str:
    """The human-typed text of a user record, '' for tool results/meta/noise."""
    if rec.get("type") != "user" or rec.get("isMeta"):
        return ""
    content = (rec.get("message") or {}).get("content")
    if isinstance(content, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            return ""
        content = "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    if not isinstance(content, str) or not content.strip():
        return ""
    if any(m in content[:300] for m in NOISE):
        return ""
    return re.sub(r"<system-reminder>.*?</system-reminder>", "", content, flags=re.S).strip()


def queued_text(rec: dict) -> str:
    """The text of a message he sent while the session worked (an attachment, not a user record)."""
    att = rec.get("attachment") or {}
    if rec.get("isSidechain") or att.get("type") != "queued_command":
        return ""
    content = att.get("prompt")
    if isinstance(content, list):
        content = "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    if not isinstance(content, str) or any(m in content[:300] for m in NOISE + ("<task-notification>",)):
        return ""
    return re.sub(r"<system-reminder>.*?</system-reminder>", "", content, flags=re.S).strip()


def action_line(block: dict) -> str:
    name, inp = block.get("name", "?"), block.get("input") or {}
    if name in ("Edit", "Write", "Read", "NotebookEdit", "MultiEdit"):
        return f"{name} {inp.get('file_path') or inp.get('notebook_path', '')}"
    if name == "Bash":
        desc = inp.get("description") or ""
        raw = str(inp.get("command", ""))
        cmd = " ".join(raw.split())[:MAX_CMD]
        if desc and not WRITE_RE.search(raw.replace(">/dev/null", "").replace("> /dev/null", "")):
            return f"Bash: {desc}"
        return f"Bash: {desc} -- `{cmd}`" if desc else f"Bash: `{cmd}`"
    if name in ("Grep", "Glob"):
        return f"{name} {inp.get('pattern', '')} {inp.get('path', '')}".rstrip()
    if name == "Agent" or name == "Task":
        return f"{name}: {inp.get('description', '')}"
    return f"{name} {json.dumps(inp)[:160]}"


def work_dir(transcript: Path, current: str, _depth: int = 0, _before: str = "") -> Path:
    """Where the next session starts: the newest working directory of this session outside the handoff dir;
    if it never left the handoff dir, that of the session before it in the chain (records before its handoff).

    2026-12-18: a session cd'd into ~/.claude/handoff to write its notes just before the cap; the next session
    started there (the hook event's cwd is the last Bash cd), not in ~/src/mkidn-granty where the work was, and
    handed the same wrong directory on to the one after it."""
    handoffs = Path.home() / ".claude" / "handoff"

    def outside(d: str) -> bool:
        p = Path(d)
        return p != handoffs and handoffs not in p.parents and p.is_dir()

    if current and outside(current):
        return Path(current)
    try:
        with transcript.open("rb") as fh:
            fh.seek(max(0, transcript.stat().st_size - 2_000_000))
            lines = fh.read().splitlines()
    except OSError:
        lines = []
    for raw in reversed(lines):
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(rec, dict) or rec.get("isSidechain") or (_before and str(rec.get("timestamp") or "") > _before):
            continue
        d = rec.get("cwd")
        if isinstance(d, str) and d and outside(d):
            return Path(d)
    earlier = _depth < 20 and _predecessor(transcript)
    if earlier:
        found = work_dir(earlier[0], "", _depth + 1, earlier[1])
        if found != Path.home() or not current:
            return found
    return Path(current) if current else Path.home()


def start_dir(transcript: Path, cwd: str) -> str:
    """The folder the next session starts in: `cwd`, or this session's own start folder when `cwd` would ask.

    Claude Code asks "Trust this repository?" (first choice "No, exit") in a folder it does not know, and nobody
    answers that for a session that starts by itself. 2026-12-24: a session had cd'd into a worktree of another
    repository; its continuation sat at that question, and kuhy saw a card that waited for no reason. Trust is
    the user's to give, so nothing is written here. The handoff still names the folder the work is in."""
    if trusted(cwd):
        return cwd
    try:
        first = next((r["cwd"] for r in records(transcript) if isinstance(r.get("cwd"), str)), cwd)
    except OSError:
        return cwd
    return first if Path(first).is_dir() else cwd


def trusted(folder: str) -> bool:
    """Whether Claude Code starts in `folder` with no question; True also when its config does not say.

    In git (a worktree too) it goes by the repository's main checkout."""
    import subprocess  # slow to import, and the hooks rarely get here
    base = os.environ.get("CLAUDE_CONFIG_DIR")
    try:
        projects = json.loads(((Path(base) if base else Path.home()) / ".claude.json").read_text(encoding="utf-8"))["projects"]
        git = subprocess.run(["git", "-C", folder, "rev-parse", "--path-format=absolute", "--git-common-dir"],
                             capture_output=True, text=True, timeout=10, check=False).stdout.strip()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return True
    root = Path(git or folder)
    entry = projects.get((root.parent if root.name == ".git" else root).as_posix())
    return isinstance(entry, dict) and entry.get("hasTrustDialogAccepted") is True


def _predecessor(transcript: Path):
    """(previous transcript, its handoff's time as an ISO UTC string) if this session started from a handoff."""
    import datetime
    try:
        first = next((user_text(r) for r in records(transcript) if user_text(r)), "")
        m = re.match(r"^Implement (.*[\\/]handoff[\\/][^\\/]+\.md)\s*$", first.strip())
        if not m:
            return None
        handoff = Path(m.group(1)).expanduser()
        old = re.search(r"Previous transcript.*?`([^`]+)`", handoff.read_text(encoding="utf-8"))
        when = datetime.datetime.fromtimestamp(handoff.stat().st_mtime, datetime.timezone.utc)
    except (OSError, StopIteration):
        return None
    return (Path(old.group(1)), when.strftime("%Y-%m-%dT%H:%M:%S.999Z")) if old else None
