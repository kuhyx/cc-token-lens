"""Before the new session opens: the old session's background agents end, and the handoff says how each one ended.

cc_continue_launch.py calls settle() first. The gate marked the old session at the cap (cc_continue_agents.py),
so each of its agents gets its next tool call refused and ends with a handoff reply. settle() waits until none
is running ($CC_CONTINUE_SUBAGENT_WAIT seconds, default 900: an agent inside a long Bash command sees the refusal
only after it). Past that it ends the old claude and everything under it (SIGTERM, then SIGKILL), so nothing keeps
writing. Then it adds a section to the handoff: each agent that was running at the cap or ended after it (the old
session never saw its result), with its folder, its transcript, how it ended and its final reply, whole in
<handoff stem>.agent-<id>.md beside the handoff. Shells still running under the old claude are listed too.
"""
from __future__ import annotations

import os
import signal
import time
from pathlib import Path

import cc_continue_agents as ag
from cc_continue_fit import MAX_BYTES, fits, squeeze
from cc_continue_notes import locked

SECTION = "## Background agents of the previous session"
UNSTOPPED = "still running: could not stop it, check before redoing"
JOB = "## Your job"
JOB_LINE = ("First the section above on the previous session's background agents: they are not tasks of this "
            "session, so do not wait for them; continue each one that is not done with a fresh agent, as it says.")
SECTION_BYTES = MAX_BYTES // 2   # the rest of the handoff keeps the other half
EXCERPTS = (900, 500, 250, 0)
MAX_REPLY = 14_000     # a reply file stays readable in one call


def settle(transcript: Path, handoff: Path, wait: float | None = None, log=None) -> dict:
    """Wait for (or end) the old session's agents, then write the handoff's section. Returns what it did."""
    info = ag.capped(transcript.stem) or {}
    pid, since = info.get("pid"), float(info.get("time") or time.time())
    if not ag.agents_dir(transcript).is_dir():
        return {"agents": 0}
    wait = float(os.environ.get("CC_CONTINUE_SUBAGENT_WAIT", "900")) if wait is None else wait
    poll = max(0.05, min(5.0, wait / 20))
    found = ag.agents(transcript, pid)
    at_cap = {a["id"] for a in found if a["state"] == "running"}
    if at_cap and log:
        log({"waiting": sorted(at_cap)})
    deadline = time.monotonic() + wait
    while any(a["state"] == "running" for a in found) and time.monotonic() < deadline:
        time.sleep(poll)
        found = ag.agents(transcript, pid)
    left = {a["id"] for a in found if a["state"] == "running"}
    killed, shells = [], []
    if left and ag.alive(pid):
        shells = ag.shells(pid)
        killed = end(pid)
        found = ag.agents(transcript, pid)
    elif ag.alive(pid):
        shells = ag.shells(pid)
    for a in found:
        if a["id"] in left and a["state"] in ("running", "stopped"):
            a["state"] = "killed at timeout" if killed else UNSTOPPED
    shown = [a for a in found if a["id"] in at_cap or a["mtime"] >= since]
    if shown or shells:
        write(handoff, shown, shells, bool(killed))
    return {"agents": len(shown), "waited_for": sorted(at_cap), "killed": killed, "shells": len(shells)}


def end(pid: int) -> list:
    """SIGTERM the old claude and everything under it (not us), then SIGKILL what is left. Returns the pids."""
    procs = ag.table()
    mine = {os.getpid()}
    p = os.getpid()
    while p in procs and p > 1:  # our own ancestors, should the old claude be one
        p = procs[p][0]
        mine.add(p)
    targets = [q for q in [pid, *ag.descendants(pid, procs)] if q not in mine]
    for sig in (signal.SIGTERM, getattr(signal, "SIGKILL", signal.SIGTERM)):
        for q in targets:
            try:
                os.kill(q, sig)
            except OSError:
                pass
        stop = time.monotonic() + 5
        while any(ag.alive(q) for q in targets) and time.monotonic() < stop:
            time.sleep(0.1)
        if not any(ag.alive(q) for q in targets):
            break
    return targets


def reply_file(handoff: Path, agent: dict) -> Path:
    return handoff.with_name(f"{handoff.stem}.agent-{agent['id']}.md")


def where(agent: dict) -> str:
    out = f"`{agent['workdir']}`" if agent["workdir"] else "(unknown)"
    return out + (f" (branch `{agent['branch']}`)" if agent["branch"] else "")


def section(handoff: Path, agents: list, shells: list, killed: bool, excerpt: int) -> str:
    unstopped = any(a["state"] == UNSTOPPED for a in agents)
    out = [SECTION, "",
           "The previous session started these agents and never saw how they ended. "
           + ("One or more could not be stopped (marked below): before redoing their work, check that their "
              "transcript has stopped growing. " if unstopped else "None of them is running any more. ")
           + "They are not tasks of this session: do not wait for them or start the same work twice. Continue each "
           "that is not done by starting a fresh agent in its folder with its whole final reply (the reply file). "
           + ("Agents killed at the timeout wrote no handoff: first check `git status` in their folder and the "
              "tail of their transcript. " if killed else ""), ""]
    for a in agents:
        out += [f"### {a['description'] or a['id']}: {a['state']}",
                f"- folder: {where(a)}", f"- transcript: `{a['path']}`"]
        if a["reply"]:
            out.append(f"- final reply ({len(a['reply'])} chars): `{reply_file(handoff, a)}`")
            text = a["reply"] if len(a["reply"]) <= excerpt else a["reply"][:excerpt].rstrip() + " [...]"
            out += ["", *("> " + line for line in text.splitlines())] if excerpt else []
        out.append("")
    if shells:
        verb = "were killed with it" if killed else "still run under the old claude process"
        out += [f"Shells that {verb} (background Bash tasks, monitors):", ""]
        out += [f"- pid {p} in `{cwd}`: `{cmd[:200]}`" for p, cwd, cmd in shells] + [""]
    return "\n".join(out)


def strip(text: str) -> str:
    """The handoff without an earlier run's section (a retried launch writes it again)."""
    text = text.replace(JOB + "\n" + JOB_LINE + "\n", JOB + "\n")
    start = text.find(SECTION)
    end = text.find("\n" + JOB, start)
    return text[:start] + text[end + 1:] if start >= 0 and end >= 0 else text


def write(handoff: Path, agents: list, shells: list, killed: bool) -> None:
    for a in agents:
        if a["reply"]:
            head = f"# {a['description'] or a['id']}: {a['state']}\n\nFolder: {where(a)}\nTranscript: `{a['path']}`\n\n"
            body = (head + a["reply"]).encode("utf-8")
            if len(body) > MAX_REPLY:
                body = body[:MAX_REPLY - 60] + b"\n[... cut; the whole reply ends the transcript]\n"
            reply_file(handoff, a).write_bytes(body.decode("utf-8", "ignore").encode("utf-8"))
    for excerpt in EXCERPTS:
        part = section(handoff, agents, shells, killed, excerpt)
        if len(part.encode("utf-8")) <= SECTION_BYTES:
            break
    part = part.encode("utf-8")[:SECTION_BYTES].decode("utf-8", "ignore").rstrip() + "\n\n"
    with locked(handoff):
        text = strip(handoff.read_text(encoding="utf-8"))
        at = text.find("\n" + JOB + "\n")
        if at < 0:
            text = text.rstrip("\n") + "\n\n" + part
        else:
            text = text[:at + 1] + part + JOB + "\n" + JOB_LINE + "\n" + text[at + len(JOB) + 2:]
        text = text if fits(text) else squeeze(text)
        tmp = handoff.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:  # LF on Windows too: the cap is in bytes
            f.write(text)
        tmp.replace(handoff)
