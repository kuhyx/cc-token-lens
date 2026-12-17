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
  - the files the work wrote that are on disk, and the session's own notes
    (auto-<session>.notes.md, which the gate asks for at 80% of the cap);
  - the old transcript path, for grepping anything else.
Beside it, auto-<session>.asks.txt holds every prompt in full; a clipped prompt
names its lines there. Chained sessions carry the asks and the files forward: a
session whose first prompt is "Implement <auto handoff>" takes them from it.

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

sys.path.insert(0, str(Path(__file__).resolve().parent))  # cc_continue_transcript.py
from cc_continue_chain import (IMPLEMENT_RE, SECTION_PROMPTS, chain_depth, full_asks, inherited_prompts,  # noqa: E402,F401
                               inherited_text, split_inherited, tidy)
from cc_asks import handoff_asks  # noqa: E402
from cc_continue_fit import MAX_BYTES, SCALES, fits, squeeze, thin  # noqa: E402,F401
from cc_continue_files import (HANDOFF_DIR, MAX_FILES, SECTION_FILES, asks_doc, asks_file, epoch, listed,  # noqa: E402,F401
                               paths_in, result_text, written)
from cc_continue_notes import (MAX_NOTES, SECTION_NOTES, locked, notes_file, notes_text, on_notes, renoted,  # noqa: E402,F401
                               save_notes, young)
from cc_continue_transcript import (MAX_CMD, NOISE, WRITE_RE, action_line, clip, queued_text, records,  # noqa: E402,F401
                                    user_text)

MAX_PROMPT = 12_000      # one pasted prompt can be long; it IS the spec
MAX_NARRATION = 8_000    # total chars of assistant text kept (newest wins); re-read on every request
MAX_ACTIONS = 40         # newest tool one-liners kept
MAX_PENDING = 8_000      # interrupted tool input
CAP_RE = re.compile(r"context \d+k >= \d+k cap")  # the gate's deny reason; that call never ran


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


def compose(transcript: Path, cwd: Path, extra_prompt: str = "", directory: Path | None = None,
            interrupted: dict | None = None, saved: bool = False) -> tuple[str, str]:
    """The handoff, always under MAX_BYTES (its budgets shrink till it fits, else its middle is cut), and its asks file.
    `saved`: the stopped call was the session's notes update and write() made it, so it is not shown for redoing."""
    parts = collect(transcript, extra_prompt, interrupted)
    asks = parts["asks"]
    whole, ranges = asks_doc(asks)
    where, notes = asks_file(transcript, directory), notes_file(transcript, directory)
    if saved and on_notes(parts["pending"], notes):
        parts["pending"] = None
    shown = [f for f in parts["files"] if not f.startswith(f"{notes} (")]  # the notes lead the handoff already
    parts.update(asks_path=where, ranges=ranges, notes=notes_text(notes), files=shown, asks_open=handoff_asks(transcript, cwd))
    repo = git_state(cwd)
    for scale in SCALES:
        text = render(parts, transcript, cwd, repo, scale)
        if fits(text):
            return text, whole
    for keep in range(len(asks) - 2, -1, -1):  # the first ask and the newest `keep` stay, those between go
        text = render({**parts, "asks": thin(asks, keep, where)}, transcript, cwd, repo, SCALES[-1])
        if fits(text):
            return text, whole
    return squeeze(text), whole


def build(transcript: Path, cwd: Path, extra_prompt: str = "") -> str:
    return compose(transcript, cwd, extra_prompt)[0]


def collect(transcript: Path, extra_prompt: str, interrupted: dict | None = None) -> dict:
    prompts: list[str] = []
    narration: list[str] = []
    actions: list[str] = []
    todos = None
    pending = None  # last tool_use with no tool_result yet = the call the cap stopped
    answered: set[str] = set()
    model = ""
    touched: list[str] = []  # paths the session edited, or named in a Bash call that writes and in its output
    writers: set[str] = set()
    began = 0.0
    for rec in records(transcript):
        msg = rec.get("message") or {}
        began = began or epoch(rec.get("timestamp") or "")
        if rec.get("type") == "user":
            text = user_text(rec)
            if text:
                prompts.append(tidy(text))
                narration.append(f"**USER:** {clip(text, 300)}")
            content = msg.get("content")
            if isinstance(content, list):
                for b in content:
                    if isinstance(b, dict) and b.get("type") == "tool_result" and not (
                            b.get("is_error") and CAP_RE.search(str(b.get("content")))):
                        answered.add(b.get("tool_use_id", ""))
                        if b.get("tool_use_id") in writers:
                            touched += paths_in(result_text(b.get("content"))[:4000])
        elif rec.get("type") == "attachment" and (rec.get("attachment") or {}).get("type") == "queued_command":
            text = queued_text(rec)  # typed while the session worked (request (I), cs2-guard 2026-12-17, was lost)
            if text:
                prompts.append(tidy(text))
                narration.append(f"**USER (sent mid-turn):** {clip(text, 300)}")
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
                    inp = block.get("input") or {}
                    if block.get("name") in ("Edit", "Write", "NotebookEdit", "MultiEdit"):
                        touched.append(inp.get("file_path") or inp.get("notebook_path") or "")
                    elif block.get("name") == "Bash" and WRITE_RE.search(str(inp.get("command", ""))):
                        writers.add(block.get("id", ""))
                        touched += paths_in(str(inp.get("command", "")))
                    if block.get("name") == "TodoWrite":
                        todos = (block.get("input") or {}).get("todos")
    if extra_prompt.strip():
        prompts.append(tidy(extra_prompt.strip()))
    if pending and pending.get("id") in answered:
        pending = None
    if interrupted:  # the hook's own event: the transcript often lacks the call the cap stopped
        if not pending or (pending.get("name"), pending.get("input")) != (interrupted["name"], interrupted["input"]):
            actions.append(action_line(interrupted))
        pending = interrupted
    inherited = inherited_prompts(prompts[0]) if prompts else ""
    files = written(touched, began, listed(inherited_text(prompts[0])) if prompts else [])
    sources, asks = split_inherited(inherited) if inherited else ("", [])
    if inherited:
        asks = full_asks(prompts[0], asks)
        prompts = prompts[1:]
    asks += [(f"Prompt {len(asks) + i}", p) for i, p in enumerate(prompts, 1)]
    return {"sources": sources, "asks": asks, "narration": narration, "actions": actions,
            "todos": todos, "pending": pending, "model": model, "files": files}


def render(parts: dict, transcript: Path, cwd: Path, repo: str, scale: float) -> str:
    prompt_cap, narration_cap = int(MAX_PROMPT * scale), int(MAX_NARRATION * scale)
    actions_cap, pending_cap = max(5, int(MAX_ACTIONS * scale)), int(MAX_PENDING * scale)
    model, narration, actions = parts["model"], parts["narration"], parts["actions"]
    out = ["# Continue: automatic handoff at the context cap",
           "",
           "Written mechanically by cc_continue_handoff.py (no model summary).",
           f"Previous transcript (grep it for any detail not here): `{transcript}`",
           f"Working directory: `{cwd}`" + (f" · previous model: {model}" if model else ""),
           ""]
    if parts.get("notes"):
        out += [SECTION_NOTES, "", parts["notes"], ""]
    if parts.get("asks_open"):
        out += [parts["asks_open"], ""]
    out += [SECTION_PROMPTS, ""]
    if parts["sources"]:
        out += [parts["sources"], ""]
    for title, ask in parts["asks"]:
        span = parts.get("ranges", {}).get(title) if len(ask.strip()) > prompt_cap else None
        out += [f"### {title}", "", clip(ask, prompt_cap)
                + (f"\n[the whole prompt: {parts['asks_path']} lines {span[0]}-{span[1]}]" if span else ""), ""]

    kept, total = [], 0
    for line in reversed(narration):
        total += len(line)
        if total > narration_cap:
            kept.append(f"[... {len(narration) - len(kept)} earlier lines cut; see transcript]")
            break
        kept.append(line)
    out += ["## Progress log (the previous session's own narration, oldest first)", ""]
    out += ["\n".join(f"- {l}" if not l.startswith("**USER") else f"\n{l}\n" for l in reversed(kept)), ""]

    out += ["## Tool actions (newest last)", ""]
    if len(actions) > actions_cap:
        out.append(f"- [... {len(actions) - actions_cap} earlier actions]")
    out += [f"- {a}" for a in actions[-actions_cap:]] + [""]

    pending, todos = parts["pending"], parts["todos"]
    if pending:
        out += ["## INTERRUPTED: this call was stopped by the cap and never ran -- redo it if still right", "",
                f"Tool: `{pending.get('name')}`", "```json",
                clip(json.dumps(pending.get("input"), indent=1, ensure_ascii=False), pending_cap), "```", ""]
    if todos:
        out += ["## Last todo list", ""]
        out += [f"- [{t.get('status', '?')}] {t.get('content', '')}" for t in todos if isinstance(t, dict)] + [""]

    files = (parts.get("files") or [])[-max(3, int(MAX_FILES * scale)):]
    if files:
        out += [SECTION_FILES, ""] + [f"- {f}" for f in files] + [""]
    out += ["## Repo state at handoff", "", "```", repo, "```", "",
            "## Your job",
            "Continue and FINISH the work above in this fresh session. Nothing carried over",
            "except this file, so: re-read the files you touch, trust the disk and git over",
            "this log, and do not redo steps the log shows done. Do not just summarise --",
            "pick up at the interrupted call / next unfinished step and keep going.", ""]
    return "\n".join(out)


def handoff_file(transcript: Path) -> Path:
    return HANDOFF_DIR / f"auto-{transcript.stem}.md"


def write(transcript: Path, cwd: Path, extra_prompt: str = "", directory: Path | None = None,
          interrupted: dict | None = None) -> Path:
    """Write the handoff and, beside it, the chain's prompts in full; returns the handoff's path."""
    path = directory / handoff_file(transcript).name if directory else handoff_file(transcript)
    path.parent.mkdir(parents=True, exist_ok=True)
    notes = notes_file(transcript, directory)
    with locked(path):
        saved = save_notes(interrupted, notes)  # the cap stopped the session's own notes update: it is made here
        if saved and young(path):  # a parallel call of the same turn wrote the handoff: only its notes change
            text = renoted(path.read_text(encoding="utf-8"), notes_text(notes), SECTION_PROMPTS)
            files = {path: text if fits(text) else squeeze(text)}
        else:
            text, asks = compose(transcript, cwd, extra_prompt, directory, None if saved else interrupted, saved)
            files = {asks_file(transcript, directory): asks, path: text}
        for target, body in files.items():
            tmp = target.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:  # LF on Windows too: the cap is in bytes
                f.write(body)
            tmp.replace(target)
    return path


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
