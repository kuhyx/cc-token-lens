#!/usr/bin/env python3
"""Start a fresh Claude Code session on a handoff file, in a terminal next to you.

Part of cc-token-lens's `continue` setup component (standard library only).

    cc_continue_launch.py <handoff.md> <cwd> [--model M] [--transcript T] [--dry-run]

With --transcript (the capped session's), the old session's background agents
end first and the handoff gets a section on each (cc_continue_settle.py).
CC_CONTINUE_NOTIFY=1: desktop notifications of the wait and the route.

Runs `claude [--model M] [--name cont-<stem>] "Implement <handoff.md>"`, adding
the `claude` wrapper's lean flags when ~/.claude/min-system-prompt.txt exists.
If cc_strip_ctl.py is installed, the proxy is ensured first. When claude exits,
the tab stays open with your shell.

Where it opens: the first route below that applies AND starts. A route that
fails to start falls through to the next one.
  inplace    the capped session's own terminal, as if you typed /clear there
             (cc_continue_routes.py r_inplace; Linux, a `claude` wrapper)
  takeover   the same without that wrapper: its shell waits stopped
             (cc_continue_takeover.py; Linux)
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
  iterm      macOS iTerm2: a new tab;  terminal  macOS: a Terminal.app window
  wt         Windows Terminal: a new tab;  console  Windows: a console window
  emulator   Linux/BSD with a display: $TERMINAL, x-terminal-emulator, then
             the first installed one cc_continue_routes.EMULATORS knows
  headless   always works: a detached `claude -p` writing <handoff>.log
             (notified only with CC_CONTINUE_NOTIFY=1); resume it with
             `claude --resume <id>`
Force one with CC_CONTINUE_ROUTE=<name> (it still falls back to headless).
A route's word is not taken for it. Each terminal route gets a one-shot ticket
file next to the handoff; its script deletes the ticket before it runs claude.
If the ticket is still there after $CC_CONTINUE_VERIFY seconds (default 30;
0 = trust the route), the launcher deletes it and tries the next route. A file
is deleted once, so exactly one of them wins: a tab that opens late finds no
ticket, says so and starts nothing, and there are never two sessions.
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

HERE = os.path.dirname(os.path.abspath(__file__))
# cc_continue_routes.py: here, else where a linked install's symlink points (one added since the last setup install)
sys.path[:0] = dict.fromkeys([HERE, os.path.dirname(os.path.realpath(__file__))])
from cc_continue_routes import ROUTES, _notify, inplace_ticket, put_ticket  # noqa: E402 (needs the sys.path line)
HOME = os.path.expanduser("~")
CLAUDE_DIR = os.path.join(HOME, ".claude")
WRAPPER_FLAGS = os.path.join(CLAUDE_DIR, "wrapper-flags")  # what the `claude` wrapper adds, one per line
CTL = os.path.join(CLAUDE_DIR, "scripts", "cc_strip_ctl.py")
WINDOWS = os.name == "nt"
MACOS = sys.platform == "darwin"
# Runtime variables of the capped session: the new one must not think it is its child.
RUNTIME_ENV = ("CLAUDECODE", "CLAUDE_PID", "CC_CONTINUE_INPLACE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_ENTRYPOINT",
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


def own_args(binary: list[str], handoff: str, model: str | None) -> list[str]:
    """The new session's own flags, before the prompt: what a `claude` shell wrapper is given (route inplace)."""
    args = ["--model", model] if model else []
    stem = os.path.splitext(os.path.basename(handoff))[0]
    if supports(binary, "--name"):
        args += ["--name", f"cont-{stem}"]
    return args


def session_args(handoff: str, model: str | None, binary: list[str] | None = None) -> list[str]:
    binary = binary or claude_argv()
    args = list(binary) + own_args(binary, handoff, model)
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


# no parentheses: the .cmd echoes it inside a ( ... ) block
SUPERSEDED = "This continuation already started elsewhere or was given up on here; nothing to do in this tab."


def posix_script(argv: list[str], cwd: str, ticket: str | None = None) -> str:
    """sh script: take the ticket, cd, ensure the proxy, run claude, then stay open in the user's shell."""
    # tmux/screen/zellij windows get their server's environment, not ours: drop the
    # capped session's runtime variables there too.
    # A Terminator tab is started by the running Terminator, with its PATH: pass ours.
    parts = [f"cd {shlex.quote(cwd)}", "unset " + " ".join(RUNTIME_ENV), f"export PATH={shlex.quote(clean_env()['PATH'])}"]
    if ticket:  # first, before anything slow: unlink is atomic, so this tab or the launcher gets it, never both
        parts.insert(0, f"rm -- {shlex.quote(ticket)} 2>/dev/null || {{ echo {shlex.quote(SUPERSEDED)}; "
                        f"exec \"${{SHELL:-/bin/sh}}\" -i; }}")
    if os.path.isfile(CTL):
        parts.append(f"{shlex.quote(sys.executable)} {shlex.quote(CTL)} ensure")
    reset = r"printf '\033[?1000l\033[?1002l\033[?1003l\033[?1006l\033[?2004l\033[?25h'; stty sane 2>/dev/null"
    return "; ".join(parts) + f"; {shlex.join(argv)}; {reset}; exec \"${{SHELL:-/bin/sh}}\" -i"


def write_batch(argv: list[str], cwd: str, handoff: str, ticket: str | None = None, route: str = "") -> str:
    """Windows: the same steps as a .cmd next to the handoff (no nested quoting); one per route,
    so a late window of an abandoned route never reads the next route's ticket."""
    def line(args):
        return subprocess.list2cmdline(args).replace("%", "%%")
    lines = ["@echo off", "chcp 65001 >nul"]
    if ticket:  # rename is atomic and fails when the launcher already removed the ticket
        lines += [f'move /y "{ticket}" "{ticket}.taken" >nul 2>&1 || (echo {SUPERSEDED} & goto :eof)',
                  f'del "{ticket}.taken" >nul 2>&1']
    lines.append(f'cd /d "{cwd}"')
    if os.path.isfile(CTL):
        lines.append(line([sys.executable, CTL, "ensure"]))
    lines.append(line(argv))
    bat = os.path.splitext(handoff)[0] + (f".{route}" if route else "") + ".cmd"
    with open(bat, "w", encoding="utf-8", newline="\r\n") as f:
        f.write("\n".join(lines) + "\n")
    return bat




def launch(handoff: str, cwd: str, model: str | None = None, dry_run: bool = False,
           claude_pid: int | None = None) -> dict:
    if not os.path.isdir(cwd):
        cwd = HOME
    binary = claude_argv()
    prompt = f"Implement {handoff}"
    argv = session_args(handoff, model, binary) + [prompt]
    stem = os.path.splitext(os.path.basename(handoff))[0]
    ctx = {"handoff": handoff, "cwd": cwd, "argv": argv, "env": clean_env(), "name": f"cont-{stem}"[:40],
           "script": posix_script(argv, cwd), "bat": "",  # both get the route's ticket below
           "claude_pid": claude_pid, "inplace": os.environ.get("CC_CONTINUE_INPLACE", ""), "binary": binary,
           "runtime_env": RUNTIME_ENV, "python": sys.executable,
           "own_args": own_args(binary, handoff, model) + [prompt]}
    forced = os.environ.get("CC_CONTINUE_ROUTE")
    routes = [r for r in ROUTES if not forced or r[0] in (forced, "headless")]
    if dry_run:
        return {"route": "dry-run", "detail": [n for n, _f in routes], "argv": argv, "script": ctx["script"]}
    verify = float(os.environ.get("CC_CONTINUE_VERIFY", "30"))
    errors = []
    for name, fn in routes:
        # A one-shot ticket per terminal route: its script unlinks it before running claude, and the
        # launcher unlinks it when it gives the route up. Exactly one unlink succeeds, so a tab that
        # opens late never starts a second session. Headless runs claude itself, after every earlier
        # ticket is settled: it needs none.
        ticket = None if name in ("headless", "takeover") else f"{os.path.splitext(handoff)[0]}.ticket-{name}"
        if name == "inplace":  # the wrapper's request file is the ticket
            ticket = inplace_ticket(ctx)
            if not ticket:
                continue  # no wrapper offering it, or the old session is gone
        elif ticket:
            put_ticket(ticket, name + "\n")
            ctx["script"] = posix_script(argv, cwd, ticket)
            if WINDOWS:
                ctx["bat"] = write_batch(argv, cwd, handoff, ticket, name)
        try:
            detail = fn(ctx)
        except Exception as e:  # a broken route must not stop the next one
            detail, err = None, f"{name}: {e!r}"
        else:
            err = None  # not applicable here (not in tmux, no display, ...): not an error
        if not detail:
            if ticket and not revoke(ticket):  # it said no, yet its terminal opened and took the ticket
                return {"route": name, "detail": f"{name} (reported failure, but the session started)",
                        "skipped_errors": errors}
            errors += [err] if err else []
            continue
        if ticket and verify > 0 and not wait_taken(ticket, verify):
            errors.append(f"{name}: reported {detail!r} but no session started within {verify:g}s; given up")
            continue
        return {"route": name, "detail": detail, "skipped_errors": errors}
    return {"route": "failed", "detail": "; ".join(errors)}


def revoke(ticket: str) -> bool:
    """Void an untaken ticket: True if it was still there, False if the route's script took it first."""
    try:
        os.unlink(ticket)
    except FileNotFoundError:
        return False
    except OSError:
        pass  # cannot remove it: nothing better to do than move on
    return True


def wait_taken(ticket: str, secs: float) -> bool:
    """True once the route's script took the ticket; at the deadline the ticket is voided instead."""
    deadline = time.monotonic() + secs
    while os.path.exists(ticket):
        if time.monotonic() >= deadline:
            return not revoke(ticket)  # it may be taken in the very last instant: then it counts
        time.sleep(0.2)
    return True


def settle_agents(transcript: str, handoff: str) -> None:
    """The old session's agents end and the handoff says how, before any route runs. Never blocks the launch."""
    from pathlib import Path
    def log(r):
        print(json.dumps(r), flush=True)  # into launch.json: the gate reads its last line, the route, later
        if r.get("waiting"):  # it can take minutes: say so, or it looks like nothing happens (2026-12-07)
            n, wait = len(r["waiting"]), float(os.environ.get("CC_CONTINUE_SUBAGENT_WAIT", "900"))
            _notify("Claude: the new session waits for background agents",
                    f"It opens once the old session's {n} background agent{'s' if n > 1 else ''} hand off "
                    f"(at most {max(1, int(wait) // 60)} min). Don't start the same work by hand.\n{handoff}",
                    clean_env())
    try:
        from cc_continue_settle import settle
        log({"settled": settle(Path(transcript), Path(handoff), log=log)})
    except Exception as e:
        log({"settle_failed": f"{e.__class__.__name__}: {e}"})


def main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("handoff")
    ap.add_argument("cwd")
    ap.add_argument("--model")
    ap.add_argument("--transcript")
    ap.add_argument("--claude-pid", type=int, help="the capped session's process (route inplace ends it)")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    handoff = os.path.abspath(a.handoff)
    if a.claude_pid:  # now, while that pid surely is the capped claude
        __import__("cc_continue_takeover").remember(a.claude_pid)
    if a.transcript and not a.dry_run:
        settle_agents(a.transcript, handoff)
    try:
        r = launch(handoff, os.path.abspath(a.cwd), a.model, a.dry_run, a.claude_pid)
    except Exception as e:  # e.g. claude not found: still report, so the gate can retry
        r = {"route": "failed", "detail": f"{e.__class__.__name__}: {e}"}
    if r["route"] == "failed" and not a.dry_run:
        _notify("Auto-continue failed", f"{r['detail']}\nRun: claude \"Implement {handoff}\"", clean_env())
    elif r["route"] not in ("headless", "dry-run"):  # headless sends its own
        _notify("Claude continues in a new session", f"Opened: {r['detail']}\n{handoff}", clean_env())
    print(json.dumps(r), flush=True)
    if r["route"] == "takeover":  # the new sessions run under this launcher, on the old terminal
        __import__("cc_continue_takeover").serve()
    return 0 if r["route"] != "failed" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
