#!/usr/bin/env python3
"""Start a fresh Claude Code session on a handoff file, in a terminal next to you.

Part of cc-token-lens's `continue` setup component (standard library only).

    cc_continue_launch.py <handoff.md> <cwd> [--model M] [--dry-run]

Runs `claude [--model M] [--name cont-<stem>] "Implement <handoff.md>"`, adding
the `claude` wrapper's lean flags when ~/.claude/min-system-prompt.txt exists.
If cc_strip_ctl.py is installed, the proxy is ensured first. When claude exits,
the tab stays open with your shell.

Where it opens: the first route below that applies AND starts. A route that
fails to start falls through to the next one.
  custom     $CC_CONTINUE_TERMINAL: a command template, run through the shell;
             {script} = the shell-quoted command line, {cwd} = the folder
             e.g.  CC_CONTINUE_TERMINAL='footclient -D {cwd} sh -c {script}'
  tmux       inside tmux ($TMUX): a new window in your session
  screen     inside GNU screen ($STY): a new window
  zellij     inside zellij ($ZELLIJ): a new pane
  wezterm    inside WezTerm ($WEZTERM_PANE): a new tab
  kitty      inside kitty with remote control on: a new tab
  terminator inside Terminator: a tab beside you, else a window on your i3
             workspace (cc_continue_linux.py)
  iterm      macOS iTerm2 ($TERM_PROGRAM=iTerm.app): a new tab
  terminal   macOS: a new Terminal.app window
  wt         Windows Terminal ($WT_SESSION, or wt.exe on PATH): a new tab
  console    Windows: a new console window
  emulator   Linux/BSD with a display: $TERMINAL, x-terminal-emulator, then
             the first installed of a long list (gnome-terminal, konsole,
             ptyxis, xfce4-terminal, terminator, tilix, alacritty, kitty,
             wezterm, foot, ghostty, xterm, ...)
  headless   always works: a detached `claude -p` writing <handoff>.log, plus
             a desktop notification; resume it with `claude --resume <id>`
Force one with CC_CONTINUE_ROUTE=<name> (it still falls back to headless).
Prints one JSON line: {"route": ..., "detail": ...}.
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)  # cc_continue_linux.py
HOME = os.path.expanduser("~")
CLAUDE_DIR = os.path.join(HOME, ".claude")
MIN_PROMPT = os.path.join(CLAUDE_DIR, "min-system-prompt.txt")
CTL = os.path.join(CLAUDE_DIR, "scripts", "cc_strip_ctl.py")
WINDOWS = os.name == "nt"
MACOS = sys.platform == "darwin"
# Runtime variables of the capped session: the new one must not think it is its child.
RUNTIME_ENV = ("CLAUDECODE", "CLAUDE_PID", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_ENTRYPOINT",
               "CLAUDE_CODE_EXECPATH", "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_SSE_PORT",
               "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN", "CLAUDE_CODE_SESSION_ATTENDED")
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
# the command to run
# --------------------------------------------------------------------------
def claude_argv() -> list[str]:
    """The claude binary. $CC_CONTINUE_CLAUDE: a path or a JSON argv (tests)."""
    override = os.environ.get("CC_CONTINUE_CLAUDE")
    if override:
        return json.loads(override) if override.lstrip().startswith("[") else [override]
    extra = [os.path.join(HOME, ".local", "bin"), os.path.join(HOME, ".claude", "local")]
    path = os.pathsep.join([os.environ.get("PATH", "")] + extra)
    found = shutil.which("claude", path=path)
    if not found:
        raise RuntimeError("claude not found on PATH or in ~/.local/bin")
    return [found]


def supports(binary: list[str], flag: str) -> bool:
    try:
        out = subprocess.run([*binary, "--help"], capture_output=True, text=True, timeout=15,
                             encoding="utf-8", errors="replace").stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return flag in out


def session_args(handoff: str, model: str | None) -> list[str]:
    binary = claude_argv()
    args = list(binary)
    if model:
        args += ["--model", model]
    stem = os.path.splitext(os.path.basename(handoff))[0]
    if supports(binary, "--name"):
        args += ["--name", f"cont-{stem}"]
    if os.path.isfile(MIN_PROMPT):  # what the `claude` wrapper adds to interactive sessions
        args += ["--system-prompt-file", MIN_PROMPT, "--strict-mcp-config", "--disallowedTools=Skill,Agent,ListAgents,ReportFindings"]
    return args


def clean_env() -> dict:
    env = {k: v for k, v in os.environ.items() if k not in RUNTIME_ENV}
    extra = os.path.join(HOME, ".local", "bin")
    if extra not in env.get("PATH", "").split(os.pathsep):
        env["PATH"] = env.get("PATH", "") + os.pathsep + extra
    return env


def posix_script(argv: list[str], cwd: str) -> str:
    """sh script: cd, ensure the proxy, run claude, then stay open in the user's shell."""
    # tmux/screen/zellij windows get their server's environment, not ours: drop the
    # capped session's runtime variables there too.
    # A Terminator tab is started by the running Terminator, with its PATH: pass ours.
    parts = [f"cd {shlex.quote(cwd)}", "unset " + " ".join(RUNTIME_ENV), f"export PATH={shlex.quote(clean_env()['PATH'])}"]
    if os.path.isfile(CTL):
        parts.append(f"{shlex.quote(sys.executable)} {shlex.quote(CTL)} ensure")
    reset = r"printf '\033[?1000l\033[?1002l\033[?1003l\033[?1006l\033[?2004l\033[?25h'; stty sane 2>/dev/null"
    return "; ".join(parts) + f"; {shlex.join(argv)}; {reset}; exec \"${{SHELL:-/bin/sh}}\" -i"


def write_batch(argv: list[str], cwd: str, handoff: str) -> str:
    """Windows: the same steps as a .cmd next to the handoff (no nested quoting)."""
    def line(args):
        return subprocess.list2cmdline(args).replace("%", "%%")
    lines = ["@echo off", "chcp 65001 >nul", f'cd /d "{cwd}"']
    if os.path.isfile(CTL):
        lines.append(line([sys.executable, CTL, "ensure"]))
    lines.append(line(argv))
    bat = os.path.splitext(handoff)[0] + ".cmd"
    with open(bat, "w", encoding="utf-8", newline="\r\n") as f:
        f.write("\n".join(lines) + "\n")
    return bat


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


ROUTES = [("custom", r_custom), ("tmux", r_tmux), ("screen", r_screen), ("zellij", r_zellij),
          ("wezterm", r_wezterm), ("kitty", r_kitty), ("terminator", r_terminator), ("iterm", r_iterm),
          ("terminal", r_terminal), ("wt", r_wt), ("console", r_console), ("emulator", r_emulator), ("headless", r_headless)]


def launch(handoff: str, cwd: str, model: str | None = None, dry_run: bool = False) -> dict:
    if not os.path.isdir(cwd):
        cwd = HOME
    argv = session_args(handoff, model) + [f"Implement {handoff}"]
    stem = os.path.splitext(os.path.basename(handoff))[0]
    ctx = {"handoff": handoff, "cwd": cwd, "argv": argv, "env": clean_env(), "name": f"cont-{stem}"[:40],
           "script": posix_script(argv, cwd), "bat": write_batch(argv, cwd, handoff) if WINDOWS and not dry_run else ""}
    forced = os.environ.get("CC_CONTINUE_ROUTE")
    routes = [r for r in ROUTES if not forced or r[0] in (forced, "headless")]
    if dry_run:
        return {"route": "dry-run", "detail": [n for n, _f in routes], "argv": argv, "script": ctx["script"]}
    errors = []
    for name, fn in routes:
        try:
            detail = fn(ctx)
        except Exception as e:  # a broken route must not stop the next one
            errors.append(f"{name}: {e!r}")
            continue
        if detail:
            return {"route": name, "detail": detail, "skipped_errors": errors}
    return {"route": "failed", "detail": "; ".join(errors)}


def main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("handoff")
    ap.add_argument("cwd")
    ap.add_argument("--model")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    handoff = os.path.abspath(a.handoff)
    try:
        r = launch(handoff, os.path.abspath(a.cwd), a.model, a.dry_run)
    except Exception as e:  # e.g. claude not found: still report, so the gate can retry
        r = {"route": "failed", "detail": f"{e.__class__.__name__}: {e}"}
    if r["route"] == "failed" and not a.dry_run:
        _notify("Auto-continue failed", f"{r['detail']}\nRun: claude \"Implement {handoff}\"", clean_env())
    print(json.dumps(r), flush=True)
    return 0 if r["route"] != "failed" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
