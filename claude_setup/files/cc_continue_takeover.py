"""Route takeover for cc_continue_launch.py: continue in the capped session's own terminal when the shell that
started it gives no request file ($CC_CONTINUE_INPLACE, route inplace), e.g. a shell opened before its `claude`
wrapper learned that, or a plain `claude` with no wrapper at all. Linux only, standard library only.

The shell cannot be told to start the next session: hooks run in a session of their own with no controlling
terminal, and the kernel refuses injected keystrokes (dev.tty.legacy_tiocsti=0). So the launcher does it:
  1. opens the session's terminal (/dev/pts/N) and stops (SIGSTOP) the process that started claude, its shell,
     so that it reads nothing meanwhile;
  2. ends the old claude (SIGTERM, then SIGKILL, as route inplace);
  3. runs the new session on that terminal with the old session's environment, and passes window size changes
     on (SIGWINCH reaches only the terminal's foreground process group, which the launcher is not in). Each
     session gets $CC_CONTINUE_INPLACE, so its own cap continues here again (route inplace, this loop);
  4. when the last session exits, or anything fails, resumes (SIGCONT) the shell: it reaps the old claude and
     shows its prompt as after any exit.
A watchdog (this file, run as `watch`) resumes the shell and ends the sessions if the launcher dies unasked
(SIGKILL, OOM), so the terminal is never left with a stopped shell. A `--debug-file` on the old claude's command
line (the user's wrapper adds one) gets a fresh one in the same folder for each new session.
"""
from __future__ import annotations

import os
import select
import signal
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
CLAUDE_DIR = os.path.join(HOME, ".claude")
INPLACE_DIR = os.path.join(CLAUDE_DIR, "cache", "cc-continue", "inplace")
WRAPPER_FLAGS = os.path.join(CLAUDE_DIR, "wrapper-flags")
CTL = os.path.join(CLAUDE_DIR, "scripts", "cc_strip_ctl.py")
RESET = b"\033[?1000l\033[?1002l\033[?1003l\033[?1006l\033[?1004l\033[?2004l\033[?25h"
_started: dict[int, int] = {}  # claude pid -> its start time, read when the launcher started
PENDING = None  # the Session that serve() runs once the launcher has printed its route


def stat(pid: int) -> tuple[str, int, int, int] | None:
    """(state, ppid, tty_nr, start time) of a process, or None."""
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as f:
            rest = f.read().rsplit(")", 1)[1].split()  # comm may hold spaces and parens
        return rest[0], int(rest[1]), int(rest[4]), int(rest[19])
    except (OSError, ValueError, IndexError):
        return None


def comm(pid: int) -> str:
    """The process name ("tmux: server"), or ''."""
    try:
        with open(f"/proc/{pid}/comm", encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return ""


def remember(pid: int) -> None:
    """Note the capped claude's start time now, while it surely is that claude: a reused pid is never signalled."""
    st = stat(pid)
    if st:
        _started[pid] = st[3]


def alive(pid: int, start: int) -> bool:
    st = stat(pid)
    return bool(st) and st[3] == start and st[0] not in "ZX"


def plan(pid: int) -> dict | None:
    """What a takeover needs, or None when it does not apply: claude on a terminal, started by a process
    (its shell) on the same terminal. Not a tmux pane's own process: tmux resumes it the moment it stops, so it
    would read the terminal beside the new session and eat its keys (2026-12-22: pasted prompts whose Enter never
    came). Route tmux opens a window instead."""
    start = _started.get(pid)
    st = stat(pid)
    if not st or st[3] != start or st[0] in "ZX" or not st[2]:
        return None
    try:
        tty = os.readlink(f"/proc/{pid}/fd/0")
        if not tty.startswith("/dev/") or os.readlink(f"/proc/{pid}/fd/1") != tty:
            return None
        with open(f"/proc/{pid}/environ", "rb") as f:
            env = dict(x.split(b"=", 1) for x in f.read().split(b"\0") if b"=" in x)
    except OSError:
        return None
    sh = stat(st[1])
    if st[1] <= 1 or not sh or sh[2] != st[2] or comm(sh[1]).startswith("tmux"):
        return None
    return {"pid": pid, "start": start, "tty": tty, "shell": st[1], "shell_start": sh[3], "debug_dir": debug_dir(pid),
            "env": {k.decode(errors="replace"): v.decode(errors="replace") for k, v in env.items()}}


def debug_dir(pid: int) -> str:
    """The folder of the old claude's --debug-file, or ''."""
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            argv = f.read().decode(errors="replace").split("\0")
    except OSError:
        return ""
    for i, a in enumerate(argv):
        path = argv[i + 1] if a == "--debug-file" and i + 1 < len(argv) else a[13:] if a.startswith("--debug-file=") else ""
        if path:
            return os.path.dirname(path)
    return ""


def _prune(folder: str, keep: int = 20) -> None:
    """Keep the newest `keep` claude-*.log in the folder, as the wrapper does before adding one."""
    try:
        logs = [os.path.join(folder, n) for n in os.listdir(folder) if n.startswith("claude-") and n.endswith(".log")]
        for old in sorted(logs, key=os.path.getmtime, reverse=True)[keep:]:
            os.remove(old)
    except OSError:
        pass


def watch(launcher: int, shell: int, start: int) -> None:
    """Wait for the launcher to end. If it was not dismissed first, it died unasked: end its sessions (its
    process group) and resume the shell."""
    try:
        fd = os.pidfd_open(launcher)  # exact: a reused pid is never mistaken for it
        select.select([fd], [], [])
    except (AttributeError, OSError):  # no pidfd (Python < 3.9, Linux < 5.3): poll
        while stat(launcher) and stat(launcher)[0] not in "ZX":
            time.sleep(0.5)
    try:
        os.killpg(launcher, signal.SIGTERM)
    except OSError:
        pass
    _resume(shell, start)


def _watchdog(shell: int, start: int):
    if os.getpgrp() != os.getpid():
        os.setpgid(0, 0)  # the sessions share the launcher's group: what the watchdog ends
    return subprocess.Popen([sys.executable, os.path.abspath(__file__), "watch", str(os.getpid()), str(shell),
                             str(start)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True)


def _end(pid: int, start: int) -> bool:
    for sig, wait in ((signal.SIGTERM, 10.0), (signal.SIGKILL, 3.0)):  # SIGTERM: claude restores the terminal
        if not alive(pid, start):
            return True
        try:
            os.kill(pid, sig)
        except OSError:
            pass
        deadline = time.monotonic() + wait
        while alive(pid, start) and time.monotonic() < deadline:
            time.sleep(0.1)
    return not alive(pid, start)


def _wait_state(pid: int, start: int, states: str, secs: float = 2.0) -> bool:
    deadline = time.monotonic() + secs
    while time.monotonic() < deadline:
        st = stat(pid)
        if not st or st[3] != start or st[0] in states:
            return bool(st) and st[3] == start
        time.sleep(0.02)
    return False


def take(ctx) -> str | None:
    """Steps 1-3 up to the first new session; the detail, or None (the shell resumed) to try the next route."""
    global PENDING
    import termios
    p = plan(ctx.get("claude_pid") or 0)
    if not p:
        return None
    fd = os.open(p["tty"], os.O_RDWR | os.O_NOCTTY)
    time.sleep(float(os.environ.get("CC_CONTINUE_INPLACE_GRACE", "1")))  # the old session shows its stop note
    shell, sstart = p["shell"], p["shell_start"]
    dog = None
    try:
        dog = _watchdog(shell, sstart)
        os.kill(shell, signal.SIGSTOP)
        if not _wait_state(shell, sstart, "T") or not _end(p["pid"], p["start"]):
            raise OSError("the shell did not stop, or claude did not end")
        env = {k: v for k, v in p["env"].items() if k not in ctx["runtime_env"]}
        if os.path.isfile(CTL):  # the proxy every session needs, as the wrapper ensures it
            subprocess.run([ctx["python"], CTL, "ensure"], env=env, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
        termios.tcflush(fd, termios.TCIFLUSH)  # mouse reports and keys sent to the dying session
        PENDING = Session(fd, shell, sstart, env, ctx["binary"], p["debug_dir"], dog)
        PENDING.start(ctx["argv"], ctx["cwd"])
    except Exception:
        _resume(shell, sstart)
        if dog:
            dog.terminate()
        os.close(fd)
        PENDING = None
        return None
    return f"takeover: the capped session's terminal {p['tty']} (its shell, pid {shell}, waits stopped)"


def _resume(pid: int, start: int) -> None:
    st = stat(pid)
    if st and st[3] == start:
        try:
            os.kill(pid, signal.SIGCONT)
        except OSError:
            pass


class Session:
    """The new sessions on the taken terminal, one after another, like the `claude` wrapper's loop."""

    def __init__(self, fd, shell, shell_start, env, binary, debug="", dog=None):
        self.fd, self.shell, self.shell_start, self.env, self.binary = fd, shell, shell_start, env, binary
        self.child, self.req, self.debug, self.dog = None, "", debug, dog

    def start(self, argv, cwd):
        os.makedirs(INPLACE_DIR, exist_ok=True)
        self.req = os.path.join(INPLACE_DIR, f"{os.getpid()}-{time.time_ns()}")
        env = dict(self.env, CC_CONTINUE_INPLACE=self.req)
        if self.debug and os.path.isdir(self.debug):  # as the wrapper names them: claude-<time>-<shell pid>.log
            log = os.path.join(self.debug, f"claude-{time.strftime('%Y%m%d-%H%M%S')}-{self.shell}.log")
            argv = [*argv[:len(self.binary)], "--debug-file", log, *argv[len(self.binary):]]
            _prune(self.debug)
        self.child = subprocess.Popen(argv, cwd=cwd if os.path.isdir(cwd) else HOME, env=env,
                                      stdin=self.fd, stdout=self.fd, stderr=self.fd)

    def _size(self):
        try:
            return os.get_terminal_size(self.fd)
        except OSError:
            return None

    def _run(self) -> None:
        size = self._size()
        while self.child.poll() is None:
            time.sleep(0.1)
            now = self._size()
            if now != size:  # the window was resized: claude redraws on SIGWINCH
                size = now
                self.child.send_signal(signal.SIGWINCH)
            st = stat(self.child.pid)
            if st and st[0] == "T":  # suspended (Ctrl+Z): no shell here would ever resume it
                self.child.send_signal(signal.SIGCONT)
            if not alive(self.shell, self.shell_start):  # the terminal closed
                self.child.send_signal(signal.SIGHUP)

    def _next(self):
        """(argv, cwd) the capped session asked for in its request file, or None."""
        try:
            os.rename(self.req, self.req + ".taken")  # atomic: the launcher may give the route up meanwhile
        except OSError:
            return None
        with open(self.req + ".taken", encoding="utf-8") as f:
            lines = f.read().splitlines()
        os.unlink(self.req + ".taken")
        try:
            with open(WRAPPER_FLAGS, encoding="utf-8") as f:
                flags = [x for x in f.read().splitlines() if x]
        except OSError:
            flags = []
        return [*self.binary, *flags, *lines[1:]], lines[0]

    def serve(self) -> None:
        def stop(*_):
            raise SystemExit(0)
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            signal.signal(sig, stop)
        try:
            while True:
                self._run()
                try:
                    os.write(self.fd, RESET)
                    subprocess.run(["stty", "sane"], stdin=self.fd, stderr=subprocess.DEVNULL, timeout=5)
                except (OSError, subprocess.SubprocessError):
                    pass
                nxt = self._next()
                if not nxt:
                    break
                os.write(self.fd, b"\033[H\033[2J\033[3Jclaude: context cap, continuing in place in "
                         + nxt[1].encode() + b"\r\n")
                self.start(*nxt)
        finally:
            if self.child and self.child.poll() is None:
                self.child.terminate()
            _resume(self.shell, self.shell_start)
            if self.dog:
                self.dog.terminate()  # dismissed: this was no death
            os.close(self.fd)


def serve() -> None:
    """Run the taken terminal's sessions to the end (route takeover chose it), then give the shell it back."""
    if PENDING:
        PENDING.serve()


if __name__ == "__main__" and sys.argv[1:2] == ["watch"]:
    watch(*map(int, sys.argv[2:5]))
