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
A route's word is not taken for it: after it reports success, the session must
show up within $CC_CONTINUE_VERIFY seconds (default 30; 0 = trust the route):
a process whose argument is the prompt or the tab's script (Linux /proc), or a
new transcript holding the prompt. If none does, the next route is tried.
(2026-12-05: `terminator --new-tab` exited 0, no tab ever opened, and the gate
told the user work was "already continuing".)
Prints one JSON line: {"route": ..., "detail": ...}.
"""
from __future__ import annotations

import glob
import json
import os
import shlex
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
# cc_continue_routes.py: here, else where a linked install's symlink points (one added since the last setup install)
sys.path[:0] = dict.fromkeys([HERE, os.path.dirname(os.path.realpath(__file__))])
from cc_continue_routes import ROUTES, _notify  # noqa: E402 (needs the sys.path line)
HOME = os.path.expanduser("~")
CLAUDE_DIR = os.path.join(HOME, ".claude")
WRAPPER_FLAGS = os.path.join(CLAUDE_DIR, "wrapper-flags")  # what the `claude` wrapper adds, one per line
CTL = os.path.join(CLAUDE_DIR, "scripts", "cc_strip_ctl.py")
WINDOWS = os.name == "nt"
MACOS = sys.platform == "darwin"
# Runtime variables of the capped session: the new one must not think it is its child.
RUNTIME_ENV = ("CLAUDECODE", "CLAUDE_PID", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_ENTRYPOINT",
               "CLAUDE_CODE_EXECPATH", "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_SSE_PORT",
               "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN", "CLAUDE_CODE_SESSION_ATTENDED")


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
    try:
        with open(WRAPPER_FLAGS, encoding="utf-8") as f:
            args += [line for line in f.read().splitlines() if line]
    except OSError:
        pass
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
    verify = float(os.environ.get("CC_CONTINUE_VERIFY", "30"))
    before = transcripts() if verify > 0 else set()
    errors = []
    for name, fn in routes:
        try:
            detail = fn(ctx)
        except Exception as e:  # a broken route must not stop the next one
            errors.append(f"{name}: {e!r}")
            continue
        if detail and name != "headless" and verify > 0 and not wait_started(ctx, before, verify):
            errors.append(f"{name}: reported {detail!r} but no session started within {verify:g}s")
            continue
        if detail:
            return {"route": name, "detail": detail, "skipped_errors": errors}
    return {"route": "failed", "detail": "; ".join(errors)}


# --------------------------------------------------------------------------
# did the session really start?
# --------------------------------------------------------------------------
def transcripts() -> set[str]:
    return set(glob.glob(os.path.join(CLAUDE_DIR, "projects", "*", "*.jsonl")))


def _proc_argvs() -> list[list[str]]:
    """argv of every readable process (Linux /proc); [] where there is none."""
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return []
    out = []
    for pid in pids:
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                out.append(f.read().decode("utf-8", "replace").split("\0"))
        except OSError:
            continue
    return out


def started(ctx: dict, before: set[str]) -> bool:
    """The new session runs: claude (or the tab's sh) holds the prompt/script as an argument,
    or a transcript created since `before` holds the prompt."""
    prompt = ctx["argv"][-1]
    marks = {prompt, ctx["script"]}
    if any(marks.intersection(a) for a in _proc_argvs()):
        return True
    needles = {prompt, json.dumps(prompt)[1:-1], json.dumps(prompt, ensure_ascii=False)[1:-1]}
    for path in transcripts() - before:
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                head = f.read(200_000)
        except OSError:
            continue
        if any(n in head for n in needles):
            return True
    return False


def wait_started(ctx: dict, before: set[str], secs: float) -> bool:
    deadline = time.monotonic() + secs
    while True:
        if started(ctx, before):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.25)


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
