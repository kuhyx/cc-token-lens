"""Linux desktop extras for cc_continue_launch.py (standard library only).

terminator_launch: inside Terminator, open the continuation where you are.
  `terminator --new-tab` always opens in Terminator's FIRST window, and the D-Bus
  new_tab(uuid) call (the only one that targets a window) drops the command. So:
  a tab when your window IS the first one and (with i3) sits on the workspace you
  are on now; otherwise a new window, moved to the i3 workspace you are on when it
  opens and focused, so it never opens somewhere unseen (2026-12-07: it opened
  minutes late on another workspace and kuhy redid the work by hand).
  Uses busctl and terminator; i3-msg optional.
systemd_scope: on systemd, `systemd-run --user --scope` puts the headless session
  in its own unit, so closing the old terminal (its cgroup) doesn't end it.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import time

DBUS_PATH = "/net/tenshu/Terminator2"


def _run(argv: list[str], timeout: float = 10) -> str | None:
    """stdout of argv, or None when it is missing, fails or times out."""
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def dbus_call(method: str, *args: str):
    """A Terminator D-Bus method's decoded return value, or None."""
    name = os.environ.get("TERMINATOR_DBUS_NAME", "")
    if not name:
        return None
    argv = ["busctl", "--user", "--json=short", "call", name,
            os.environ.get("TERMINATOR_DBUS_PATH", DBUS_PATH), name, method]
    if args:
        argv += ["v", "s", *args]  # Terminator declares uuid arguments as variants
    out = _run(argv)
    try:
        data = json.loads(out)["data"] if out else None
    except (ValueError, KeyError, TypeError):
        return None
    return data[0] if data else None


def choose_route(caller: str, terminals: list[str], window_of: dict[str, str]) -> str:
    """'tab' if `terminator --new-tab` lands in the caller's window, else 'window'."""
    if caller and terminals and window_of.get(caller) and window_of.get(caller) == window_of.get(terminals[0]):
        return "tab"
    return "window"


def _walk(node: dict, ws=None):
    if node.get("type") == "workspace":
        ws = node.get("name")
    yield ws, node
    for child in node.get("nodes", []) + node.get("floating_nodes", []):
        yield from _walk(child, ws)


def i3_tree() -> dict | None:
    out = _run(["i3-msg", "-t", "get_tree"]) if shutil.which("i3-msg") else None
    try:
        return json.loads(out) if out else None
    except ValueError:
        return None


def terminator_windows(tree: dict) -> dict:
    """X window id -> (workspace, title) of every Terminator window."""
    return {n["window"]: (ws, n.get("name", "")) for ws, n in _walk(tree)
            if n.get("window") and (n.get("window_properties") or {}).get("class") == "Terminator"}


def _norm(title: str) -> str:
    return re.sub(r"^\W+", "", title)  # the leading status glyph changes between reads


def workspace_of_title(tree: dict | None, title: str) -> str | None:
    """Workspace of the one Terminator window titled `title`, else None."""
    if not tree or not title:
        return None
    hits = {ws for ws, t in terminator_windows(tree).values() if _norm(t) == _norm(title)}
    return hits.pop() if len(hits) == 1 else None


def focused_workspace() -> str | None:
    """The i3 workspace you are on now, or None without i3."""
    out = _run(["i3-msg", "-t", "get_workspaces"]) if shutil.which("i3-msg") else None
    try:
        return next((w.get("name") for w in json.loads(out) if w.get("focused")), None) if out else None
    except (ValueError, AttributeError):
        return None


def place(route: str, caller_ws: str | None, user_ws: str | None) -> tuple[str, str | None]:
    """(route, workspace to show it on): a tab only beside you; a window goes where you are, else by the caller."""
    if route == "tab" and caller_ws and user_ws and caller_ws != user_ws:
        route = "window"  # the caller's window is on another workspace: a tab there would go unseen
    return route, (user_ws or caller_ws) if route == "window" else caller_ws


def gather_plan() -> tuple[str, str | None]:
    """(route, i3 workspace it shows on, or None) from live Terminator/i3 state."""
    caller = os.environ.get("TERMINATOR_UUID", "")
    raw = dbus_call("get_terminals")
    terminals = [t for t in raw if isinstance(t, str)] if isinstance(raw, list) else []
    window_of = {}
    for u in {caller, terminals[0] if terminals else ""} - {""}:
        win = dbus_call("get_window", u)
        if isinstance(win, str):
            window_of[u] = win
    caller_ws = None
    if caller in window_of:
        title = dbus_call("get_window_title", caller)
        caller_ws = workspace_of_title(i3_tree(), title if isinstance(title, str) else "")
    return place(choose_route(caller, terminals, window_of), caller_ws, focused_workspace())


def move_new_window(before: set, workspace: str, wait: float = 6.0) -> bool:
    """Move the Terminator window that appeared since `before` to `workspace`, and focus it."""
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        tree = i3_tree()
        new = sorted(set(terminator_windows(tree)) - before) if tree else []
        if new:
            if terminator_windows(tree)[new[0]][0] != workspace:
                _run(["i3-msg", f"[id={new[0]}] move to workspace {workspace}"])
            _run(["i3-msg", f"[id={new[0]}] focus"])
            return True
        time.sleep(0.2)
    return False


def terminator_launch(cwd: str, script: str, env: dict) -> str | None:
    """Run the sh `script` in a Terminator tab/window beside the caller; the route, or None."""
    if not (os.environ.get("TERMINATOR_UUID") and os.environ.get("TERMINATOR_DBUS_NAME")
            and shutil.which("terminator") and shutil.which("busctl")):
        return None
    route, workspace = gather_plan()
    tree = i3_tree() if route == "window" and workspace else None
    before = set(terminator_windows(tree)) if tree else set()
    # one string: a --new-tab command travels to the running Terminator, which runs it itself
    argv = ["terminator", *(["--new-tab"] if route == "tab" else []), "--working-directory", cwd,
            "-x", "sh -c " + shlex.quote(script)]
    try:
        r = subprocess.run(argv, env=env, capture_output=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    if route == "window" and workspace:
        move_new_window(before, workspace)
    return f"Terminator {route}" + (f" on workspace {workspace}" if workspace else "")


def systemd_scope(name: str) -> list[str]:
    """Prefix that runs a command in its own transient user scope; [] without systemd."""
    if os.name == "nt" or not shutil.which("systemd-run") or _run(["systemctl", "--user", "show-environment"], 5) is None:
        return []
    unit = "claude-continue-" + re.sub(r"[^A-Za-z0-9_-]", "_", name)[:80]
    return ["systemd-run", "--user", "--scope", "--quiet", "--collect", f"--unit={unit}-{os.getpid()}"]
