"""The capped session's own background agents (cc-token-lens `continue`).

At the cap the gate marks the session (STATE_DIR/capped-<session>: the old claude's pid and the time). From then
on every tool call of that session's subagents is refused with a reply format (cc_continue_gate.py), and the
launcher waits for them before it opens the new session (cc_continue_settle.py). (2026-12-06: the old session's
background agents kept running in the old process; the new session could not see them, took them for dead and
started four duplicates in the same worktrees.)

A subagent's transcript is <session>/subagents/agent-<id>.jsonl beside <session>.jsonl, with agent-<id>.meta.json
(description, worktreePath/worktreeBranch, "finished": true once it ended or was stopped).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path

STATE_DIR = Path.home() / ".claude" / "cache" / "cc-continue"
RECENT = 30 * 60      # a transcript untouched this long is no running agent
TAIL_BYTES = 2_000_000
SHELLS = {"sh", "bash", "zsh", "dash", "fish", "ksh"}
CD_RE = re.compile(r"^\s*cd\s+(?:\"([^\"]+)\"|'([^']+)'|(\S+))")  # an agent's Bash call that starts in its worktree

MOVED = (
    "the session that started this agent reached its context cap and is handing off to a new session, which "
    "cannot see this agent. Every further tool call of yours is refused. Do not try more tools: end now with your "
    "final reply, starting with the line 'HANDOFF (parent session moved)', written for a fresh agent that "
    "continues the work and has none of your context: the goal (in full, with the user's constraints), the "
    "working directory / worktree path and branch, what is done (commits, files written), what is verified and "
    "how, what is in progress and its exact state (e.g. staged but not committed), what is left in order, the "
    "next step, and every fact, number or decision it would otherwise have to rediscover. End the reply with the "
    "line 'New session: start a fresh agent in the same directory with this handoff in full; it continues the "
    "work.'")


# --------------------------------------------------------------------------
# the marker
# --------------------------------------------------------------------------
def marker(session: str) -> Path:
    return STATE_DIR / f"capped-{session}"


def mark_capped(transcript: Path) -> None:
    """Once per session (the first cap time stays): from now on its subagents are refused."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        with open(marker(transcript.stem), "x", encoding="utf-8") as f:
            f.write(json.dumps({"pid": claude_pid(), "time": time.time(), "transcript": str(transcript)}))
    except FileExistsError:
        pass


def capped(session: str) -> dict | None:
    try:
        return json.loads(marker(session).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {}  # half written: still capped


# --------------------------------------------------------------------------
# processes (Linux /proc, else ps; nothing on Windows, where no pid is recorded)
# --------------------------------------------------------------------------
def table() -> dict:
    """{pid: (ppid, state, comm, args)} of every process."""
    out = {}
    if os.path.isdir("/proc/self"):
        for name in os.listdir("/proc"):
            if not name.isdigit():
                continue
            try:
                with open(f"/proc/{name}/stat", encoding="utf-8", errors="replace") as f:
                    stat = f.read()
                with open(f"/proc/{name}/cmdline", "rb") as f:
                    args = f.read().rstrip(b"\0").replace(b"\0", b" ").decode("utf-8", "replace")
            except OSError:
                continue
            rest = stat[stat.rindex(")") + 2:].split()
            out[int(name)] = (int(rest[1]), rest[0], stat[stat.index("(") + 1:stat.rindex(")")], args)
        return out
    if os.name == "nt":
        return out
    try:
        ps = subprocess.run(["ps", "-A", "-ww", "-o", "pid=", "-o", "ppid=", "-o", "stat=", "-o", "args="],
                            capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return out
    for line in ps.splitlines():
        f = line.split(None, 3)
        if len(f) == 4 and f[0].isdigit() and f[1].isdigit():
            out[int(f[0])] = (int(f[1]), f[2][:1], os.path.basename(f[3].split()[0]), f[3])
    return out


def is_claude(comm: str, args: str) -> bool:
    head = args.split()[:2]
    return comm == "claude" or any(os.path.basename(a) in ("claude", "claude.exe") or "claude-code" in a for a in head)


def claude_pid(start: int | None = None) -> int | None:
    """The Claude Code process this hook runs under: the nearest ancestor that is claude."""
    procs = table()
    pid, seen = start or os.getppid(), set()
    while pid and pid > 1 and pid not in seen and pid in procs:
        seen.add(pid)
        ppid, _state, comm, args = procs[pid]
        if is_claude(comm, args):
            return pid
        pid = ppid
    return None


def alive(pid: int | None) -> bool:
    if not pid or os.name == "nt":
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    state = table().get(pid)
    return not (state and state[1] in ("Z", "X"))  # a zombie writes nothing


def descendants(pid: int, procs: dict | None = None) -> list:
    procs = procs if procs is not None else table()
    kids, todo = [], [pid]
    while todo:
        parent = todo.pop()
        for p, (ppid, *_rest) in procs.items():
            if ppid == parent and p not in kids:
                kids.append(p)
                todo.append(p)
    return kids


def command_of(args: str) -> str:
    """The command a Bash tool call runs, out of Claude Code's `zsh -c 'source snapshot ... eval '...'` wrapper."""
    start = args.find("eval '")
    if start >= 0:
        args = re.split(r"' (?:< /dev/null )?&& pwd -P", args[start + 6:], maxsplit=1)[0].replace("'\"'\"'", "'")
    return " ".join(args.split())


def shells(pid: int | None) -> list:
    """The shells still running under the old claude (background Bash tasks, monitors): (pid, cwd, command)."""
    if not alive(pid):
        return []
    procs = table()
    found = []
    for p, (ppid, _state, comm, args) in procs.items():
        if ppid == pid and comm in SHELLS:
            try:
                cwd = os.readlink(f"/proc/{p}/cwd")
            except OSError:
                cwd = ""
            found.append((p, cwd, command_of(args)))
    return found


# --------------------------------------------------------------------------
# the agents
# --------------------------------------------------------------------------
def agents_dir(transcript: Path) -> Path:
    return transcript.with_suffix("") / "subagents"


def _records(path: Path) -> list:
    with path.open("rb") as fh:
        fh.seek(max(0, path.stat().st_size - TAIL_BYTES))
        lines = fh.read().splitlines()
    out = []
    for raw in lines:
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        if isinstance(rec, dict) and rec.get("type") in ("user", "assistant"):
            out.append(rec)
    return out


def scan(path: Path, gone: bool = False, now: float | None = None) -> dict:
    """One agent: its description, folder, and `state`: running / finished / handed off / stopped.
    `gone`: the claude process it ran in has ended."""
    try:
        meta = json.loads(path.with_suffix(".meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = {}
    mtime = path.stat().st_mtime
    texts, calls, interrupted, workdir = [], False, False, meta.get("worktreePath") or ""
    cd = ""
    for rec in _records(path):
        msg = rec.get("message") or {}
        content = msg.get("content")
        blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
        if rec["type"] == "user":
            texts, calls = [], False
            first = blocks[0].get("text", "") if blocks else (content if isinstance(content, str) else "")
            interrupted = str(first).startswith("[Request interrupted")
            continue
        interrupted = False
        calls = calls or msg.get("stop_reason") == "tool_use"
        for b in blocks:
            if b.get("type") == "text" and b.get("text", "").strip():
                texts.append(b["text"].strip())
            elif b.get("type") == "tool_use":
                calls = True
                m = CD_RE.match(str((b.get("input") or {}).get("command", ""))) if b.get("name") == "Bash" else None
                cd = next((g for g in m.groups() if g), cd) if m else cd
        workdir = meta.get("worktreePath") or (cd if cd.startswith(("/", "~")) else "") or rec.get("cwd") or workdir
    reply = "\n\n".join(texts) if texts and not calls else ""
    if reply:
        state = "handed off" if reply.lstrip("*# ").startswith("HANDOFF") else "finished"
    elif meta.get("finished") or interrupted:
        state = "stopped"
    elif gone or (now or time.time()) - mtime > RECENT:
        state = "stopped"  # nothing written for long, or its claude is gone
    else:
        state = "running"
    return {"id": path.stem[len("agent-"):], "path": str(path), "description": meta.get("description") or "",
            "workdir": workdir, "branch": meta.get("worktreeBranch") or "", "mtime": mtime, "state": state,
            "reply": reply}


def agents(transcript: Path, pid: int | None = None) -> list:
    folder = agents_dir(transcript)
    if not folder.is_dir():
        return []
    now, gone = time.time(), bool(pid) and not alive(pid)
    out = []
    for path in sorted(folder.glob("agent-*.jsonl")):
        try:
            out.append(scan(path, gone, now))
        except OSError:
            continue
    return out
