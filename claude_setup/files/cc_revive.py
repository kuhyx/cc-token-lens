#!/usr/bin/env python3
"""Manual Claude Code sessions survive a reboot, as todoImplementer's cards do (kuhy, 2026-12-19: "sessions I start
manually just in terminal ... also survive reboots, restarts etc. and behave like sessions in todo implementer").

A board card that a reboot cut off is resumed with `claude --resume <id>`; a session he started by hand in a
terminal was simply gone, and resuming the old one of a handoff chain looked stuck (cc_continue_status.successor).

  hook SessionStart   record the session: ~/.claude/cache/cc-revive/<id>.json (id, cwd, boot id, claude pid)
  hook SessionEnd     forget it, unless the system is going down or a planned reboot stops it (a closed window,
                      /exit, a handoff end it; a power cut sends no SessionEnd at all, so its record stays)
  boot                (XDG autostart, at login) for each record of an earlier boot: open a terminal running
                      `claude --resume <newest session of its handoff chain>` in its cwd, once; a session that
                      was mid-turn gets a note telling it to carry on

His interactive `claude` runs in a pane of the board's tmux (`tmux -L todoimpl`, session `ti-s-*`; the zsh wrapper
~/.oh-my-zsh/custom/claude-tty-fix.zsh), so closing its window only detaches: no SessionEnd, the record stays, and
the session comes back after a reboot too. The resumed one goes through the same wrapper, so it is in tmux again.
A session he marked Done on the board (~/.claude/session-status.json) is not revived.

Never for a board card's own session (TODOIMPL_* env, a run dir under ~/.cache/todoImplementer: the board resumes
those itself, todoimpl/term/revive.py) nor headless ones (-p, sdk entrypoints). CC_REVIVE=0 turns it off. Any
error exits 0: a hook must never wedge a session.
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
HOME = Path.home()
STATE = HOME / ".claude" / "cache" / "cc-revive"
BOARD_ROOT = HOME / ".cache" / "todoImplementer"
NOTE = ("The PC restarted while you were working (reboot or power cut). What you ran in the background is gone: check it, "
        "then carry on from where you stopped.")
TMUX_SOCKET = os.environ.get("CC_TMUX_SOCKET") or "todoimpl"  # the board's tmux (todoimpl/term/host.py SOCKET)
PENDING = Path("/var/lib/session-resume/reboot-pending")  # planned-reboot.sh (system-maintenance) is about to reboot
MAX_AGE = 14 * 86400  # a record older than this (a long-off PC) is not revived


def boot_id() -> str:
    try:
        return Path(os.environ.get("CC_REVIVE_BOOT_ID_FILE") or "/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return ""


def _cmdline(pid: str) -> list[str]:
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace").split("\0")
    except OSError:
        return []


def manual(event: dict, env: dict) -> bool:
    """A session he started by hand in a terminal (not the board's, not headless)."""
    if env.get("CC_REVIVE") == "0" or any(k.startswith("TODOIMPL_") for k in env):
        return False
    if env.get("CLAUDE_CODE_ENTRYPOINT", "cli") != "cli":
        return False
    cwd = Path(event.get("cwd") or "/")
    if cwd == BOARD_ROOT or BOARD_ROOT in cwd.parents:
        return False
    args = _cmdline(env.get("CLAUDE_PID", ""))
    return not ({"-p", "--print"} & set(args))


def hosted(env: dict) -> bool:
    """The board started it in its tmux (Send to a quit session: `ti-s-<id8>`), not his terminal or the wrapper."""
    return f"/{TMUX_SOCKET}," in env.get("TMUX", "") and env.get("CC_TMUX_WRAPPED") != "1"


def on_start(event: dict, env: dict) -> None:
    sid = event.get("session_id") or ""
    if not sid or not manual(event, env):
        return
    STATE.mkdir(parents=True, exist_ok=True)
    rec = {"session_id": sid, "cwd": event.get("cwd") or str(HOME), "boot_id": boot_id(),
           "pid": env.get("CLAUDE_PID", ""), "transcript": event.get("transcript_path") or "", "time": time.time(),
           "hosted": hosted(env)}
    tmp = STATE / f".{sid}.tmp"
    tmp.write_text(json.dumps(rec), encoding="utf-8")
    os.replace(tmp, STATE / f"{sid}.json")


def going_down() -> bool:
    try:
        out = subprocess.run(["systemctl", "is-system-running"], capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return out.strip() == "stopping"


def on_end(event: dict, env: dict) -> None:
    rec = STATE / f"{event.get('session_id') or '-'}.json"
    # planned-reboot.sh stops every claude before the system goes down. session-resume reopens the ones in a plain
    # terminal then; those in the board's tmux it leaves to `boot` here.
    planned = PENDING.exists() and f"/{TMUX_SOCKET}," in env.get("TMUX", "")
    if rec.exists() and not planned and not going_down():
        rec.unlink(missing_ok=True)


def was_busy(rec: dict) -> bool:
    """Its claude was mid-turn when the PC went down: ~/.claude/sessions/<pid>.json outlives a reboot."""
    try:
        d = json.loads((HOME / ".claude" / "sessions" / f"{rec.get('pid')}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return d.get("sessionId") == rec["session_id"] and d.get("status") == "busy"


def marked_done(sid: str) -> bool:
    """He closed it on the board (Done): ~/.claude/session-status.json, todoimpl/sessions/termsession.done."""
    try:
        marks = json.loads((HOME / ".claude" / "session-status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(marks, dict) and isinstance(marks.get(sid), dict) and marks[sid].get("mark") == "done"


def newest(rec: dict) -> tuple[str, str]:
    """(session id, cwd) to resume: the newest session of its handoff chain, else itself."""
    try:
        import cc_continue_status as status
        found = status.successor(HOME / ".claude" / "handoff" / f"auto-{rec['session_id']}.md")
    except Exception:
        found = None
    return found or (rec["session_id"], rec.get("cwd") or str(HOME))


def detached(sid: str, cwd: str, line: str) -> list[str]:
    """A board-hosted session comes back where it was: `ti-s-<id8>` in the board's tmux (termsession.key)."""
    name = f"ti-s-{sid[:8]}"
    run = f"zsh -ic {shlex.quote(line)}"
    if shutil.which("systemd-run"):  # his app.slice, not the tmux unit's capped todoimpl.slice
        run = f"systemd-run --user --scope --quiet --collect --slice=app.slice -- {run}"
    return ["tmux", "-L", TMUX_SOCKET, "new-session", "-d", "-s", name, "-x", "200", "-y", "50", "-c", cwd, run]


def command(sid: str, cwd: str, note: str, in_tmux: bool = False) -> list[str]:
    line = f"claude --resume {shlex.quote(sid)}" + (f" {shlex.quote(note)}" if note else "")
    if in_tmux:
        return detached(sid, cwd, line)
    shell = f"cd {shlex.quote(cwd)} 2>/dev/null; {line}; exec zsh -i"
    term = os.environ.get("CC_REVIVE_TERMINAL") or ("terminator" if shutil.which("terminator") else "")
    if not term:
        return []
    return [term, f"--working-directory={cwd}", "-x", "zsh", "-lic", shell] if term == "terminator" \
        else [term, "-e", "zsh", "-lic", shell]


def server_up() -> None:
    """The board's tmux runs from its own unit (todoimpl-tmux.service: its config); start it, never tmux itself."""
    try:
        subprocess.run(["systemctl", "--user", "start", "todoimpl-tmux.service"], capture_output=True, timeout=15,
                       check=False)
    except (OSError, subprocess.SubprocessError):
        pass


def boot(dry_run: bool = False) -> list[list[str]]:
    """Open each session an earlier boot cut off; each record is taken once, whatever happens next."""
    now, me, opened, done = time.time(), boot_id(), [], set()
    for path in sorted(STATE.glob("*.json")) if STATE.is_dir() else []:
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            path.unlink(missing_ok=True)
            continue
        if rec.get("boot_id") == me:
            continue  # this boot's own sessions, alive or ended unseen
        if not dry_run:
            path.unlink(missing_ok=True)  # taken: never twice, even if the terminal fails
        if now - float(rec.get("time") or 0) > MAX_AGE:
            continue
        sid, cwd = newest(rec)
        if sid in done or marked_done(sid) or marked_done(rec["session_id"]) or (cwd and not Path(cwd).is_dir()):
            continue  # one chain once; closed on the board; its folder is gone (--resume finds it only there)
        done.add(sid)
        cmd = command(sid, cwd if Path(cwd).is_dir() else str(HOME), NOTE if was_busy(rec) else "",
                      in_tmux=bool(rec.get("hosted")))
        if not cmd:
            continue
        opened.append(cmd)
        if dry_run:
            continue
        if rec.get("hosted"):
            server_up()
            subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=15, check=False)
        else:
            subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
    return opened


def main() -> int:
    if sys.argv[1:2] == ["boot"]:
        for cmd in boot(dry_run="--dry-run" in sys.argv):
            print(shlex.join(cmd))
        return 0
    event = json.load(sys.stdin)
    name = event.get("hook_event_name")
    if name == "SessionStart":
        on_start(event, dict(os.environ))
    elif name == "SessionEnd":
        on_end(event, dict(os.environ))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # fail open
        sys.exit(0)
