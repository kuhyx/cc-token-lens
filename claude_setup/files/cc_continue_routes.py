"""Terminal routes for cc_continue_launch.py: the ways to open the fresh session, tried in order.

Route inplace: the `claude` wrapper runs each session with $CC_CONTINUE_INPLACE=<request file> and loops: the
launcher writes the next session there (cwd, then one arg per line) and ends the old one (SIGTERM); the wrapper
starts the new one in the same terminal, as if you typed /clear. Linux (/proc) only.

Each route takes the launch context (handoff, cwd, argv, env, name, script, bat) and
returns a detail string, or raises / returns None so the next route is tried.
"""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
import time
import uuid

# cc_continue_linux.py: here, else where a linked install's symlink points (one added since the last setup install)
sys.path[:0] = dict.fromkeys([os.path.dirname(os.path.abspath(__file__)), os.path.dirname(os.path.realpath(__file__))])
WINDOWS = os.name == "nt"
MACOS = sys.platform == "darwin"
# Linux/BSD emulators: how each one takes a working dir and a command (argv after it).
EMULATORS = {
    "gnome-terminal": lambda cwd: [f"--working-directory={cwd}", "--"],
    "ptyxis": lambda cwd: ["--new-window", f"--working-directory={cwd}", "--"],
    "kgx": lambda cwd: [f"--working-directory={cwd}", "--"],
    "konsole": lambda cwd: ["--workdir", cwd, "-e"],
    "xfce4-terminal": lambda cwd: [f"--working-directory={cwd}", "-x"],
    "mate-terminal": lambda cwd: [f"--working-directory={cwd}", "-x"],
    "lxterminal": lambda cwd: [f"--working-directory={cwd}", "-e"],
    "terminator": lambda cwd: [f"--working-directory={cwd}", "-x"],
    "tilix": lambda cwd: ["-w", cwd, "-e"],
    "alacritty": lambda cwd: ["--working-directory", cwd, "-e"],
    "kitty": lambda cwd: ["--directory", cwd],
    "wezterm": lambda cwd: ["start", "--cwd", cwd, "--"],
    "foot": lambda cwd: [f"--working-directory={cwd}"],
    "ghostty": lambda cwd: [f"--working-directory={cwd}", "-e"],
    "rio": lambda cwd: ["--working-dir", cwd, "-e"],
    "contour": lambda cwd: ["--working-directory", cwd],
    "qterminal": lambda cwd: ["-w", cwd, "-e"],
    "deepin-terminal": lambda cwd: ["-w", cwd, "-e"],
    "urxvt": lambda cwd: ["-cd", cwd, "-e"],
    "st": lambda cwd: ["-d", cwd, "-e"],
    "x-terminal-emulator": lambda cwd: ["-e"],
    "xterm": lambda cwd: ["-e"],
}
# Emulators whose -e takes ONE string, not an argv.
ONE_STRING_E = {"tilix", "qterminal", "deepin-terminal", "lxterminal"}


# --------------------------------------------------------------------------
# routes: each returns a detail string, or raises / returns None to fall through
# --------------------------------------------------------------------------
def _detach_kw():
    if WINDOWS:
        return {"creationflags": 0x00000008 | 0x00000200}  # DETACHED_PROCESS | NEW_PROCESS_GROUP
    return {"start_new_session": True}


def _spawn_gui(cmd: list[str], cwd: str, env: dict, settle: float = 1.0) -> bool:
    """Start a terminal program; a quick non-zero exit means it could not open."""
    p = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, **_detach_kw())
    t = time.time()
    while time.time() - t < settle:
        rc = p.poll()
        if rc is not None:
            return rc == 0
        time.sleep(0.05)
    return True


def _run_ok(cmd: list[str], env: dict, cwd: str | None = None) -> bool:
    try:
        return subprocess.run(cmd, env=env, cwd=cwd, capture_output=True, timeout=15).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _is_session(pid: int, request: str) -> bool:
    """True while `pid` is the live claude the wrapper started with CC_CONTINUE_INPLACE=`request`
    (a reused pid, or a zombie whose environ reads empty, is not)."""
    try:
        with open(f"/proc/{pid}/environ", "rb") as f:
            return f"CC_CONTINUE_INPLACE={request}".encode() in f.read().split(b"\0")
    except OSError:
        return False


def inplace_request(ctx) -> str:
    """What the wrapper reads to start the new session in the old one's terminal: the cwd, then one arg per
    line. '' when the route does not apply: no wrapper offering it, the old session gone, or a newline in an arg."""
    req, pid = ctx.get("inplace"), ctx.get("claude_pid")
    if WINDOWS or not req or not pid or not os.path.isdir(os.path.dirname(req)) or not _is_session(pid, req):
        return ""
    lines = [ctx["cwd"], *ctx["own_args"]]
    return "" if any("\n" in x or "\r" in x for x in lines) else "\n".join(lines) + "\n"


def put_ticket(path: str, body: str) -> None:
    """Whole or not at all: a terminal (or the wrapper, route inplace) may take it any moment."""
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(body)
    os.replace(tmp, path)


def inplace_ticket(ctx) -> str | None:
    """The wrapper's request file, written: the route's ticket (the wrapper renames it away before it runs
    claude). None when the route does not apply."""
    body = inplace_request(ctx)
    if not body:
        return None
    put_ticket(ctx["inplace"], body)
    return ctx["inplace"]


def _ancestors():
    pid = os.getppid()
    for _ in range(20):
        if pid <= 1:
            return
        yield pid
        try:
            with open(f"/proc/{pid}/stat", encoding="utf-8") as f:
                pid = int(f.read().rsplit(")", 1)[1].split()[1])  # comm may hold spaces and parens
        except (OSError, ValueError, IndexError):
            return


def session_pid() -> int | None:
    """The capped claude, seen from its hook: the topmost ancestor started with $CC_CONTINUE_INPLACE,
    else $CLAUDE_PID (set for hooks) if it is an ancestor. Linux only."""
    req, pid = os.environ.get("CC_CONTINUE_INPLACE"), os.environ.get("CLAUDE_PID", "")
    if req:
        found = [p for p in _ancestors() if _is_session(p, req)]
        if found:
            return found[-1]
    return int(pid) if pid.isdigit() and int(pid) in _ancestors() else None


def r_inplace(ctx):
    """End the capped session; its `claude` wrapper then takes the request (the ticket) and starts the new one there."""
    import signal
    pid, req = ctx["claude_pid"], ctx["inplace"]
    time.sleep(float(os.environ.get("CC_CONTINUE_INPLACE_GRACE", "1")))  # the old session shows its stop note first
    for sig, wait in ((signal.SIGTERM, 10.0), (signal.SIGKILL, 3.0)):  # SIGTERM: claude restores the terminal
        if not _is_session(pid, req):
            break
        try:
            os.kill(pid, sig)
        except OSError:
            break
        deadline = time.monotonic() + wait
        while _is_session(pid, req) and time.monotonic() < deadline:
            time.sleep(0.1)
    return None if _is_session(pid, req) else f"in place: the capped session's terminal (pid {pid} ended)"


def r_takeover(ctx):
    """The capped session's terminal, its shell stopped meanwhile (cc_continue_takeover.py)."""
    if WINDOWS or MACOS or os.environ.get("CC_CONTINUE_TAKEOVER") == "0" or not os.path.isdir("/proc"):
        return None
    import cc_continue_takeover
    return cc_continue_takeover.take(ctx)


def r_custom(ctx):
    tpl = os.environ.get("CC_CONTINUE_TERMINAL")
    if not tpl:
        return None
    if WINDOWS:
        cmd = tpl.replace("{script}", subprocess.list2cmdline(["cmd", "/k", ctx["bat"]])).replace("{cwd}", f'"{ctx["cwd"]}"')
    else:
        cmd = tpl.replace("{script}", shlex.quote(ctx["script"])).replace("{cwd}", shlex.quote(ctx["cwd"]))
    return f"custom: {cmd}" if _spawn_gui(cmd if WINDOWS else ["/bin/sh", "-c", cmd], ctx["cwd"], ctx["env"]) else None


def r_tmux(ctx):
    if not (os.environ.get("TMUX") and shutil.which("tmux")):
        return None
    ok = _run_ok(["tmux", "new-window", "-c", ctx["cwd"], "-n", ctx["name"], "sh", "-c", ctx["script"]], ctx["env"])
    return "tmux window " + ctx["name"] if ok else None


def r_screen(ctx):
    if not (os.environ.get("STY") and shutil.which("screen")):
        return None
    ok = _run_ok(["screen", "-X", "screen", "-t", ctx["name"], "sh", "-c", ctx["script"]], ctx["env"])
    return "screen window " + ctx["name"] if ok else None


def r_zellij(ctx):
    if not (os.environ.get("ZELLIJ") is not None and shutil.which("zellij")):
        return None
    ok = _run_ok(["zellij", "run", "--name", ctx["name"], "--cwd", ctx["cwd"], "--", "sh", "-c", ctx["script"]], ctx["env"])
    return "zellij pane " + ctx["name"] if ok else None


def r_wezterm(ctx):
    if not (os.environ.get("WEZTERM_PANE") and shutil.which("wezterm")):
        return None
    sh = ["cmd", "/k", ctx["bat"]] if WINDOWS else ["sh", "-c", ctx["script"]]
    ok = _run_ok(["wezterm", "cli", "spawn", "--cwd", ctx["cwd"], "--", *sh], ctx["env"])
    return "wezterm tab" if ok else None


def r_kitty(ctx):
    if not (os.environ.get("KITTY_WINDOW_ID") and shutil.which("kitty")):
        return None
    ok = _run_ok(["kitty", "@", "launch", "--type=tab", "--tab-title", ctx["name"], "--cwd", ctx["cwd"],
                  "sh", "-c", ctx["script"]], ctx["env"])
    return "kitty tab" if ok else None  # fails when remote control is off: next route


def _osascript(lines: list[str], env: dict) -> bool:
    if not shutil.which("osascript"):
        return False
    args = ["osascript"]
    for line in lines:
        args += ["-e", line]
    return _run_ok(args, env)


def _as_str(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def r_iterm(ctx):
    if not (MACOS and os.environ.get("TERM_PROGRAM") == "iTerm.app"):
        return None
    ok = _osascript(['tell application "iTerm2"',
                     "  if (count of windows) = 0 then create window with default profile",
                     "  tell current window",
                     "    set t to (create tab with default profile)",
                     f"    tell current session of t to write text {_as_str(ctx['script'])}",
                     "  end tell",
                     "end tell"], ctx["env"])
    return "iTerm2 tab" if ok else None


def r_terminal(ctx):
    if not MACOS:
        return None
    ok = _osascript([f'tell application "Terminal" to do script {_as_str(ctx["script"])}',
                     'tell application "Terminal" to activate'], ctx["env"])
    return "Terminal.app window" if ok else None


def r_wt(ctx):
    if not WINDOWS:
        return None
    wt = shutil.which("wt") or shutil.which("wt.exe")
    if not wt or not (os.environ.get("WT_SESSION") or os.environ.get("CC_CONTINUE_ROUTE") == "wt"):
        return None
    ok = _spawn_gui([wt, "-w", "0", "new-tab", "-d", ctx["cwd"], "--title", ctx["name"],
                     "cmd", "/k", ctx["bat"]], ctx["cwd"], ctx["env"], settle=2.0)
    return "Windows Terminal tab" if ok else None


def r_console(ctx):
    if not WINDOWS:
        return None
    p = subprocess.Popen(["cmd", "/k", ctx["bat"]], cwd=ctx["cwd"], env=ctx["env"],
                         creationflags=0x00000010)  # CREATE_NEW_CONSOLE
    return f"console window (pid {p.pid})"


def emulator_candidates(env=os.environ) -> list[str]:
    names = []
    if env.get("TERMINAL"):
        names.append(env["TERMINAL"])
    # the emulator you are in first: these variables are set inside it
    for var, name in (("TERMINATOR_UUID", "terminator"), ("KITTY_WINDOW_ID", "kitty"),
                      ("ALACRITTY_WINDOW_ID", "alacritty"), ("KONSOLE_VERSION", "konsole"),
                      ("GNOME_TERMINAL_SCREEN", "gnome-terminal"), ("TILIX_ID", "tilix"),
                      ("PTYXIS_VERSION", "ptyxis"), ("GHOSTTY_RESOURCES_DIR", "ghostty"),
                      ("WEZTERM_EXECUTABLE", "wezterm"), ("FOOT_PID", "foot")):
        if env.get(var):
            names.append(name)
    prog = (env.get("TERM_PROGRAM") or "").lower()
    if prog in EMULATORS:
        names.append(prog)
    names += ["x-terminal-emulator", *EMULATORS]
    out = []
    for n in names:
        p = shutil.which(n)
        if p and p not in out:
            out.append(p)
    return out


def emulator_argv(exe: str, cwd: str, script: str) -> list[str]:
    base = os.path.basename(exe)
    pre = EMULATORS.get(base, lambda _cwd: ["-e"])(cwd)
    if base in ONE_STRING_E:
        return [exe, *pre, "sh -c " + shlex.quote(script)]
    return [exe, *pre, "sh", "-c", script]


def r_terminator(ctx):
    if WINDOWS or MACOS:
        return None
    import cc_continue_linux
    return cc_continue_linux.terminator_launch(ctx["cwd"], ctx["script"], ctx["env"])


def r_emulator(ctx):
    if WINDOWS or MACOS or not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return None
    for exe in emulator_candidates():
        try:
            if _spawn_gui(emulator_argv(exe, ctx["cwd"], ctx["script"]), ctx["cwd"], ctx["env"]):
                return f"{os.path.basename(exe)} window"
        except OSError:
            continue
    return None


def _notify(title: str, body: str, env: dict):
    """Desktop notification, off unless CC_CONTINUE_NOTIFY=1 (the user, 2026-12-12: ignored, only clutter).

    What it would say is in the launcher's JSON line (its log) either way."""
    if os.environ.get("CC_CONTINUE_NOTIFY") != "1":
        return
    try:
        if MACOS:
            _osascript([f"display notification {_as_str(body)} with title {_as_str(title)}"], env)
        elif not WINDOWS and shutil.which("notify-send"):
            subprocess.run(["notify-send", "-a", "Claude", title, body], env=env, timeout=5, capture_output=True)
    except (OSError, subprocess.SubprocessError):
        pass


def r_headless(ctx):
    sid = str(uuid.uuid4())
    log = os.path.splitext(ctx["handoff"])[0] + ".log"
    scope = []
    if not (WINDOWS or MACOS):  # its own systemd scope: closing the old terminal doesn't end it
        import cc_continue_linux
        scope = cc_continue_linux.systemd_scope(ctx["name"])
    with open(log, "ab") as f:
        subprocess.Popen([*scope, *ctx["argv"][:-1], "--session-id", sid, "-p", ctx["argv"][-1]], cwd=ctx["cwd"],
                         env=ctx["env"], stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT,
                         **_detach_kw())
    resume = f"cd {ctx['cwd']} && claude --resume {sid}"
    _notify("Claude continues in the background", f"Log: {log}\nResume: {resume}", ctx["env"])
    return f"headless, log {log}; resume: {resume}"


ROUTES = [("inplace", r_inplace), ("takeover", r_takeover), ("custom", r_custom), ("tmux", r_tmux), ("screen", r_screen), ("zellij", r_zellij),
          ("wezterm", r_wezterm), ("kitty", r_kitty), ("terminator", r_terminator), ("iterm", r_iterm),
          ("terminal", r_terminal), ("wt", r_wt), ("console", r_console), ("emulator", r_emulator), ("headless", r_headless)]
