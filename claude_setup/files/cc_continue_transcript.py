"""Reading a Claude Code transcript for cc_continue_handoff.py: the main thread's records,
what the user typed, and one line per tool call."""
from __future__ import annotations

import json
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
