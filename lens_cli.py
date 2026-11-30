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
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
import webbrowser

HERE = os.path.dirname(os.path.realpath(__file__))
WEB = os.path.join(HERE, "web")
WINDOWS = os.name == "nt"
MACOS = sys.platform == "darwin"
STATE = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache"), "cc-token-lens")
SERVER_STATE = os.path.join(STATE, "server.json")
NODE_MIN = (22, 23)  # astro 7's engines field


# --------------------------------------------------------------------------
# web UI
# --------------------------------------------------------------------------
def _alive(url, timeout=0.5):
    try:
        with urllib.request.urlopen(url + "/api/folders", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def _node():
    node = shutil.which("node")
    if not node:
        raise SystemExit("Node.js is not on PATH. Install Node >= 22 (https://nodejs.org), "
                         "or use `cc-token-lens classic` (Python only).")
    out = subprocess.run([node, "--version"], capture_output=True, text=True).stdout.strip().lstrip("v")
    try:
        ver = tuple(int(x) for x in out.split(".")[:2])
    except ValueError:
        ver = (0, 0)
    if ver < NODE_MIN:
        raise SystemExit(f"Node {out or '?'} is too old; the web UI needs >= {'.'.join(map(str, NODE_MIN))}. "
                         "`cc-token-lens classic` works without Node.")
    return node


def _npm():
    npm = shutil.which("npm") or shutil.which("npm.cmd")
    if not npm:
        raise SystemExit("npm is not on PATH (it comes with Node.js).")
    return npm


def _newest_mtime(*roots):
    newest = 0.0
    for root in roots:
        if os.path.isfile(root):
            newest = max(newest, os.path.getmtime(root))
            continue
        for d, _dirs, files in os.walk(root):
            for f in files:
                newest = max(newest, os.path.getmtime(os.path.join(d, f)))
    return newest


def _sources():
    return [os.path.join(WEB, p) for p in ("src", "astro.config.mjs", "package.json", "package-lock.json")
            if os.path.exists(os.path.join(WEB, p))]


def _prepare(dev, log=print):
    """npm ci on first run; `astro build` when the build is missing or older than the sources."""
    if not os.path.isdir(os.path.join(WEB, "node_modules", "astro")):
        log("installing web UI dependencies (npm ci, first run only)...")
        subprocess.run([_npm(), "ci", "--no-audit", "--no-fund"], cwd=WEB, check=True, shell=WINDOWS)
    entry = os.path.join(WEB, "dist", "server", "entry.mjs")
    if not dev and (not os.path.exists(entry) or os.path.getmtime(entry) < _newest_mtime(*_sources())):
        log("building the web UI...")
        subprocess.run([_node(), os.path.join(WEB, "node_modules", "astro", "bin", "astro.mjs"), "build"],
                       cwd=WEB, check=True)
    return entry


def _load_server():
    try:
        with open(SERVER_STATE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _kill(pid):
    try:
        if WINDOWS:
            subprocess.run(["taskkill", "/pid", str(pid), "/T", "/F"], capture_output=True)
        else:
            os.killpg(pid, 15)
    except (OSError, ProcessLookupError):
        pass


def _detached_popen(cmd, env, logf):
    kw = {"cwd": WEB, "env": env, "stdin": subprocess.DEVNULL, "stdout": logf, "stderr": subprocess.STDOUT}
    if WINDOWS:
        kw["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED | NEW_GROUP | NO_WINDOW
    else:
        kw["start_new_session"] = True
    return subprocess.Popen(cmd, **kw)


def start_server(port, dev, log=print):
    url = f"http://127.0.0.1:{port}"
    entry = _prepare(dev, log)
    st = _load_server()
    want = {"mode": "dev" if dev else "build", "build": 0 if dev else os.path.getmtime(entry)}
    if _alive(url):
        if st.get("port") == port and {k: st.get(k) for k in want} != want and st.get("pid"):
            log("restarting the running server (mode or build changed)")
            _kill(st["pid"])
            for _ in range(50):
                if not _alive(url, 0.2):
                    break
                time.sleep(0.1)
        else:
            return url
    node = _node()
    if dev:
        cmd = [node, os.path.join(WEB, "node_modules", "astro", "bin", "astro.mjs"), "dev",
               "--host", "127.0.0.1", "--port", str(port)]
    else:
        cmd = [node, entry]
    env = dict(os.environ, HOST="127.0.0.1", PORT=str(port), CC_TOKEN_LENS_PYTHON=sys.executable)
    os.makedirs(STATE, exist_ok=True)
    logpath = os.path.join(STATE, "server.log")
    with open(logpath, "ab") as logf:
        p = _detached_popen(cmd, env, logf)
    with open(SERVER_STATE, "w", encoding="utf-8") as f:
        json.dump(dict(want, pid=p.pid, port=port), f)
    for _ in range(300):
        if _alive(url, 0.3):
            return url
        if p.poll() is not None:
            break
        time.sleep(0.1)
    # astro >= 7 runs one dev server per project: reuse the one already running.
    with open(logpath, encoding="utf-8", errors="replace") as f:
        f.seek(max(0, os.path.getsize(logpath) - 4000))
        m = re.findall(r"already running at (http://[\w.:]+)", f.read())
    if dev and m and _alive(m[-1]):
        return m[-1]
    raise SystemExit(f"the web UI did not start; see {logpath}")


def _app_browsers():
    """Chromium-family browsers that support --app=URL (a window without tabs/toolbar)."""
    if WINDOWS:
        bases = [os.environ.get(v) for v in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
        rel = [r"Google\Chrome\Application\chrome.exe", r"Microsoft\Edge\Application\msedge.exe",
               r"BraveSoftware\Brave-Browser\Application\brave.exe", r"Chromium\Application\chrome.exe"]
        return [os.path.join(b, r) for r in rel for b in bases if b and os.path.isfile(os.path.join(b, r))]
    if MACOS:
        apps = ["Google Chrome", "Chromium", "Microsoft Edge", "Brave Browser"]
        found = []
        for root in ("/Applications", os.path.expanduser("~/Applications")):
            found += [os.path.join(root, f"{a}.app", "Contents", "MacOS", a) for a in apps
                      if os.path.isfile(os.path.join(root, f"{a}.app", "Contents", "MacOS", a))]
        return found
    names = ["chromium", "chromium-browser", "google-chrome-stable", "google-chrome", "brave-browser",
             "brave", "microsoft-edge-stable", "microsoft-edge"]
    return [p for p in (shutil.which(n) for n in names) if p]


def open_window(url):
    profile = os.path.join(STATE, "browser")
    for b in _app_browsers():
        args = [b, f"--app={url}", "--disable-extensions", "--no-first-run", f"--user-data-dir={profile}"]
        if not (WINDOWS or MACOS):
            args.insert(2, "--class=TokenLens")
        try:
            _detached_popen(args, dict(os.environ), subprocess.DEVNULL)
            return
        except OSError:
            continue
    webbrowser.open(url)


def cmd_web(a):
    url = start_server(a.port, a.dev)
    print(url)
    if not a.no_window:
        open_window(url)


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
    return ap


def main(argv=None):
    a = parser().parse_args(argv)
    if a.cmd in (None, "web"):
        return cmd_web(a)
    return {"classic": cmd_classic, "dump": cmd_dump, "setup": cmd_setup}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
