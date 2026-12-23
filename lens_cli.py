"""cc-token-lens command line: start the UI, or install our lean Claude Code setup.

    cc-token-lens                      web UI (builds it on first run), opens an app window
    cc-token-lens --dev                web UI via `astro dev` (reloads on every source change)
    cc-token-lens classic [file]       the original Tk UI (Python only, no Node needed)
    cc-token-lens dump <file> [n]      print one request's token breakdown
    cc-token-lens setup plan|install|uninstall|status [--only C,..] [--skip C,..]

Works on Linux, macOS and Windows with Python >= 3.9 (the web UI also needs Node >= 22).
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.realpath(__file__))


# --------------------------------------------------------------------------
# web UI (lens_web.py)
# --------------------------------------------------------------------------
def cmd_web(a):
    from lens_web import cmd_web as run
    return run(a)


# --------------------------------------------------------------------------
# classic UI / dump
# --------------------------------------------------------------------------
def _classic_argv(extra):
    return [sys.executable, "-I", os.path.join(HERE, "cc_token_lens.py"), *extra]


def cmd_classic(a):
    return subprocess.call(_classic_argv([*(["--no-strip"] if a.no_strip else []), *([a.file] if a.file else [])]))


def cmd_dump(a):
    return subprocess.call(_classic_argv(["--dump", a.file, *([a.n] if a.n else [])]))


# --------------------------------------------------------------------------
# setup
# --------------------------------------------------------------------------
def _split(v):
    return [x.strip() for x in v.split(",") if x.strip()] if v else None


def cmd_setup(a):
    sys.path.insert(0, HERE)
    from claude_setup import install as inst, profile
    if a.action == "status":
        st = inst.status(a.port)
        for c in profile.ORDER:
            s = st[c]
            mark = "installed" if s["installed_by_lens"] else "         "
            print(f"  {c:8} {mark}  settings {s['settings_applied']:>6}  {s['detail']}")
        return 0
    from claude_setup.refguard import Blocked
    if a.action == "uninstall":
        try:
            kept = inst.uninstall()
        except Blocked as e:
            print(e, file=sys.stderr)
            return 3
        for k in kept:
            print("  kept: " + k)
        print("done. Open a new terminal so the `claude` wrapper is gone.")
        return 0
    comps = inst.resolve(_split(a.only), _split(a.skip))
    port = a.port or 47823
    print("cc-token-lens setup will apply:\n" + inst.describe(comps, port))
    print(f"\nEverything is recorded in {inst.MANIFEST}; `cc-token-lens setup uninstall` reverts it.")
    if a.action == "plan":
        return 0
    if not a.yes:
        if not sys.stdin.isatty():
            raise SystemExit("not a terminal: re-run with --yes to apply")
        if input("Apply? [y/N] ").strip().lower() not in ("y", "yes"):
            print("nothing changed")
            return 1
    try:
        problems = inst.install(comps, port=port, link=a.link, use_service=not a.no_service)
    except Blocked as e:
        print(e, file=sys.stderr)
        return 3
    for p in problems:
        print("  PROBLEM: " + p)
    print("done." + (" Open a new terminal to get the `claude` wrapper." if "wrapper" in comps else ""))
    return 1 if problems else 0


# --------------------------------------------------------------------------
def parser():
    ap = argparse.ArgumentParser(prog="cc-token-lens", description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__.split("\n", 2)[2])
    sub = ap.add_subparsers(dest="cmd")
    for p in (ap, sub.add_parser("web", help="web UI (default)")):
        p.add_argument("--dev", action="store_true", default=os.environ.get("CC_TOKEN_LENS_DEV") == "1",
                       help="run `astro dev` (live reload) instead of the production build")
        p.add_argument("--port", type=int, default=int(os.environ.get("CC_TOKEN_LENS_PORT", "4517")))
        p.add_argument("--no-window", action="store_true", help="only start the server and print its URL")
    c = sub.add_parser("classic", help="Tk UI")
    c.add_argument("file", nargs="?")
    c.add_argument("--no-strip", action="store_true")
    d = sub.add_parser("dump", help="print one request's token breakdown")
    d.add_argument("file")
    d.add_argument("n", nargs="?")
    s = sub.add_parser("setup", help="install / remove our lean Claude Code setup (proxy, cut prompts, ...)")
    s.add_argument("action", choices=["plan", "install", "uninstall", "status"])
    s.add_argument("--only", help="comma-separated components: proxy,prompts,wrapper,lean,deny,guard,continue")
    s.add_argument("--skip", help="comma-separated components to leave out")
    s.add_argument("--port", type=int, help="cc_strip_proxy port (default 47823)")
    s.add_argument("--no-service", action="store_true", help="no autostart entry; the wrapper starts the proxy")
    s.add_argument("--link", action="store_true", help="symlink the scripts to this checkout instead of copying")
    s.add_argument("-y", "--yes", action="store_true", help="do not ask")
    b = sub.add_parser("budget", help="is a fresh session's first request within the token budget? (free check)")
    b.add_argument("--here", action="store_true", help="with this checkout's strip code, not the installed one")
    b.add_argument("--auto", action="store_true", help="what the timer runs: measure if due, optimize if over")
    b.add_argument("--timer", choices=["on", "off"], help="add / remove the systemd user timer that runs --auto")
    return ap


def cmd_budget(a):
    import lens_budget
    return lens_budget.main(a)


def main(argv=None):
    a = parser().parse_args(argv)
    if a.cmd in (None, "web"):
        return cmd_web(a)
    return {"classic": cmd_classic, "dump": cmd_dump, "setup": cmd_setup, "budget": cmd_budget}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
