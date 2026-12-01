#!/usr/bin/env python3
"""Build a continuation handoff from a transcript -- zero model tokens.

Part of cc-token-lens's `continue` setup component. cc_continue_gate.py calls
this when a session reaches the context cap: it writes
~/.claude/handoff/auto-<session>.md mechanically from the transcript and the
repo state, then cc_continue_launch.py opens a fresh
`claude "Implement <file>"` beside the old session.

A transcript scrape that keeps only the first ask and a few snippets is too
thin to continue from, so this keeps:
  - every real user prompt, verbatim (the ask AND each follow-up);
  - every assistant narration line, in order -- that is the plan and the
    progress log the model already wrote for the user;
  - every tool action as a one-liner (Edit/Write paths, Bash descriptions);
  - the tool call the cap interrupted, with its full input, so the successor
    can redo exactly that step;
  - the last TodoWrite list, `git status` / recent log of the cwd;
  - the old transcript path, for grepping anything else.
Chained sessions carry the original ask forward: a session whose first prompt
is "Implement <auto handoff>" inlines that file's user prompts section.

Usage (manual): cc_continue_handoff.py <transcript.jsonl> [<cwd>] [--prompt TEXT]
prints the path it wrote.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

HANDOFF_DIR = Path.home() / ".claude" / "handoff"
MAX_PROMPT = 12_000      # one pasted prompt can be long; it IS the spec
MAX_NARRATION = 8_000    # total chars of assistant text kept (newest wins); re-read on every request
MAX_ACTIONS = 40         # newest tool one-liners kept
MAX_CMD = 100            # command text kept for a Bash call that changes something
# A Bash call that may change files or the repo keeps (a clip of) its command; a read-only
# one with a description keeps only the description.
WRITE_RE = re.compile(r"(?<![0-9>&])>(?!&)|\btee\b|\bsed\s+-i|\b(?:mv|cp|rm|mkdir|touch|chmod|ln|patch)\s"
                      r"|\bgit\s+(?:commit|push|add|rm|mv|reset|checkout|merge|rebase|stash|apply)\b"
                      r"|\.write(?:_text|_bytes)?\(|open\([^)]*['\"][wa]")
MAX_PENDING = 8_000      # interrupted tool input
NOISE = ("<local-command-caveat>", "<command-name>", "<local-command-stdout>",
         "operation blocked by hook", "Base directory for this skill:",
         "[Request interrupted by user")
SECTION_PROMPTS = "## What the user asked (verbatim, oldest first)"
CAP_RE = re.compile(r"context \d+k >= \d+k cap")  # the gate's deny reason; that call never ran
# Windows paths and paths with spaces too: C:\Users\A B\.claude\handoff\auto-x.md
IMPLEMENT_RE = re.compile(r"^Implement (.*[\\/]handoff[\\/][^\\/]+\.md)\s*$")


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


def git_state(cwd: Path) -> str:
    def run(*args: str) -> str:
        try:
            out = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5)
        except (OSError, subprocess.SubprocessError):
            return ""
        return out.stdout.strip() if out.returncode == 0 else ""
    if not run("rev-parse", "--git-dir"):
        return "(not a git repo)"
    status = run("status", "--short", "--branch") or "(clean)"
    log = run("log", "--oneline", "-8") or "(no commits yet)"
    return f"$ git status --short --branch\n{status}\n\n$ git log --oneline -8\n{log}"


def inherited_prompts(first_prompt: str) -> str:
    """The prompts section of the handoff this session was started from."""
    m = IMPLEMENT_RE.match(first_prompt.strip())
    if not m:
        return ""
    path = Path(m.group(1)).expanduser()
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    start = text.find(SECTION_PROMPTS)
    if start < 0:
        return f"(started from {path}; read it for the original ask)"
    end = text.find("\n## ", start + len(SECTION_PROMPTS))
    body = text[start + len(SECTION_PROMPTS):end if end > 0 else None].strip()
    return f"(carried over from {path})\n{body}"


def build(transcript: Path, cwd: Path, extra_prompt: str = "") -> str:
    prompts: list[str] = []
    narration: list[str] = []
    actions: list[str] = []
    todos = None
    pending = None  # last tool_use with no tool_result yet = the call the cap stopped
    answered: set[str] = set()
    model = ""
    for rec in records(transcript):
        msg = rec.get("message") or {}
        if rec.get("type") == "user":
            text = user_text(rec)
            if text:
                prompts.append(text)
                narration.append(f"**USER:** {clip(text, 300)}")
            content = msg.get("content")
            if isinstance(content, list):
                for b in content:
                    if isinstance(b, dict) and b.get("type") == "tool_result" and not (
                            b.get("is_error") and CAP_RE.search(str(b.get("content")))):
                        answered.add(b.get("tool_use_id", ""))
        elif rec.get("type") == "assistant" and isinstance(msg.get("content"), list):
            model = msg.get("model") or model
            for block in msg["content"]:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text" and block.get("text", "").strip():
                    narration.append(block["text"].strip())
                elif block.get("type") == "tool_use":
                    line = action_line(block)
                    m = re.match(r"(.*) \((\d+)x\)$", actions[-1]) if actions else None
                    if actions and (actions[-1] == line or (m and m.group(1) == line)):
                        actions[-1] = f"{line} ({int(m.group(2)) + 1 if m else 2}x)"
                    else:
                        actions.append(line)
                    pending = block
                    if block.get("name") == "TodoWrite":
                        todos = (block.get("input") or {}).get("todos")
    if extra_prompt.strip():
        prompts.append(extra_prompt.strip())
    if pending and pending.get("id") in answered:
        pending = None

    out = ["# Continue: automatic handoff at the context cap",
           "",
           "Written mechanically by cc_continue_handoff.py (no model summary).",
           f"Previous transcript (grep it for any detail not here): `{transcript}`",
           f"Working directory: `{cwd}`" + (f" · previous model: {model}" if model else ""),
           "",
           SECTION_PROMPTS, ""]
    inherited = inherited_prompts(prompts[0]) if prompts else ""
    if inherited:
        out += [inherited, ""]
        prompts = prompts[1:]
    for i, p in enumerate(prompts, inherited.count("### Prompt ") + 1):
        out += [f"### Prompt {i}", "", clip(p, MAX_PROMPT), ""]

    kept, total = [], 0
    for line in reversed(narration):
        total += len(line)
        if total > MAX_NARRATION:
            kept.append(f"[... {len(narration) - len(kept)} earlier lines cut; see transcript]")
            break
        kept.append(line)
    out += ["## Progress log (the previous session's own narration, oldest first)", ""]
    out += ["\n".join(f"- {l}" if not l.startswith("**USER") else f"\n{l}\n" for l in reversed(kept)), ""]

    out += ["## Tool actions (newest last)", ""]
    if len(actions) > MAX_ACTIONS:
        out.append(f"- [... {len(actions) - MAX_ACTIONS} earlier actions]")
    out += [f"- {a}" for a in actions[-MAX_ACTIONS:]] + [""]

    if pending:
        out += ["## INTERRUPTED: this call was stopped by the cap and never ran -- redo it if still right", "",
                f"Tool: `{pending.get('name')}`", "```json",
                clip(json.dumps(pending.get("input"), indent=1, ensure_ascii=False), MAX_PENDING), "```", ""]
    if todos:
        out += ["## Last todo list", ""]
        out += [f"- [{t.get('status', '?')}] {t.get('content', '')}" for t in todos if isinstance(t, dict)] + [""]

    out += ["## Repo state at handoff", "", "```", git_state(cwd), "```", "",
            "## Your job",
            "Continue and FINISH the work above in this fresh session. Nothing carried over",
            "except this file, so: re-read the files you touch, trust the disk and git over",
            "this log, and do not redo steps the log shows done. Do not just summarise --",
            "pick up at the interrupted call / next unfinished step and keep going.", ""]
    return "\n".join(out)


def handoff_file(transcript: Path) -> Path:
    return HANDOFF_DIR / f"auto-{transcript.stem}.md"


def write(transcript: Path, cwd: Path, extra_prompt: str = "", directory: Path | None = None) -> Path:
    path = directory / handoff_file(transcript).name if directory else handoff_file(transcript)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(build(transcript, cwd, extra_prompt), encoding="utf-8")
    tmp.replace(path)
    return path


def chain_depth(transcript: Path) -> int:
    """How many auto handoffs deep this session is (0 = a human started it)."""
    depth, seen = 0, set()
    for rec in records(transcript):
        text = user_text(rec)
        if text:
            m = IMPLEMENT_RE.match(text)
            while m and depth < 50:
                path = Path(m.group(1)).expanduser()
                if path in seen or not path.name.startswith("auto-"):
                    break
                seen.add(path)
                depth += 1
                try:
                    old = re.search(r"Previous transcript.*?`([^`]+)`", path.read_text(encoding="utf-8"))
                    first = next((user_text(r) for r in records(Path(old.group(1))) if user_text(r)), "") if old else ""
                except OSError:
                    break
                m = IMPLEMENT_RE.match(first)
            return depth
    return depth


def _reconfigure_stdout():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass


if __name__ == "__main__":
    _reconfigure_stdout()
    ap = argparse.ArgumentParser()
    ap.add_argument("transcript", type=Path)
    ap.add_argument("cwd", type=Path, nargs="?", default=Path.cwd())
    ap.add_argument("--prompt", default="")
    ap.add_argument("--stdout", action="store_true")
    a = ap.parse_args()
    if a.stdout:
        print(build(a.transcript, a.cwd, a.prompt))
    else:
        print(write(a.transcript, a.cwd, a.prompt))
