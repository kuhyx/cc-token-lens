"""cc-token-lens web UI launcher: build it when needed, start (or reuse) its server, open an app window.

Used by lens_cli.py (`cc-token-lens`, `cc-token-lens web`, `--dev`). Needs Node >= 22.
"""
from __future__ import annotations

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
NODE_MIN = (22, 23, 4)  # astro 7's engines field


def _version(text):
    try:
        return tuple(int(x) for x in text.strip().lstrip("v").split(".")[:3])
    except ValueError:
        return (0,)


def _nvm_node():
    """The newest nvm-installed node that meets NODE_MIN, or None."""
    root = os.path.join(os.environ.get("NVM_DIR") or os.path.join(os.path.expanduser("~"), ".nvm"), "versions", "node")
    try:
        best = max(os.listdir(root), key=_version, default=None)
    except OSError:
        return None
    node = best and os.path.join(root, best, "bin", "node")
    if node and _version(best) >= NODE_MIN and os.access(node, os.X_OK):
        return node
    return None


def _alive(url, timeout=3.0):
    # /api/folders scans the Claude projects dir and routinely takes ~0.3s; a tight timeout
    # makes a healthy server look dead, and a second one then dies on EADDRINUSE.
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
    if _version(out) < NODE_MIN:
        newer = _nvm_node()
        if newer:
            os.environ["PATH"] = os.path.dirname(newer) + os.pathsep + os.environ.get("PATH", "")
            return newer
        raise SystemExit(f"Node {out or '?'} is too old; the web UI needs >= {'.'.join(map(str, NODE_MIN))}. "
                         "`cc-token-lens classic` works without Node.")
    return node


def _pnpm():
    """The pnpm command: the one on PATH, else npm fetches the version package.json names.

    pnpm, because npm cannot install the shared UI parts from a folder of their repo.
    """
    pnpm = shutil.which("pnpm") or shutil.which("pnpm.cmd")
    if pnpm:
        return [pnpm]
    npm = shutil.which("npm") or shutil.which("npm.cmd")
    if not npm:
        raise SystemExit("npm is not on PATH (it comes with Node.js).")
    with open(os.path.join(WEB, "package.json"), encoding="utf-8") as f:
        wanted = json.load(f)["packageManager"]
    return [npm, "exec", "--yes", wanted, "--"]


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
    return [os.path.join(WEB, p) for p in ("src", "astro.config.mjs", "package.json", "pnpm-lock.yaml")
            if os.path.exists(os.path.join(WEB, p))]


def _prepare(dev, log=print):
    """pnpm install on first run; `astro build` when the build is missing or older than the sources."""
    node = _node()
    # web-ui, not astro: an install from before the shared parts has astro but lacks them.
    if not os.path.isdir(os.path.join(WEB, "node_modules", "@kuhyx", "web-ui")):
        log("installing web UI dependencies (pnpm install, first run only)...")
        # CI=true: replace an older npm-made node_modules without asking.
        subprocess.run([*_pnpm(), "install", "--frozen-lockfile"], cwd=WEB, check=True, shell=WINDOWS,
                       env=dict(os.environ, CI="true"))
    entry = os.path.join(WEB, "dist", "server", "entry.mjs")
    if not dev and (not os.path.exists(entry) or os.path.getmtime(entry) < _newest_mtime(*_sources())):
        log("building the web UI...")
        subprocess.run([node, os.path.join(WEB, "node_modules", "astro", "bin", "astro.mjs"), "build"],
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
                if not _alive(url, 1.0):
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
    deadline = time.time() + 30
    while time.time() < deadline:
        if p.poll() is not None:
            break
        if _alive(url):
            if p.poll() is None:  # record it only if our process is the one serving
                with open(SERVER_STATE, "w", encoding="utf-8") as f:
                    json.dump(dict(want, pid=p.pid, port=port), f)
            return url
        time.sleep(0.1)
    # Our process exited (e.g. EADDRINUSE): reuse whatever is already serving the port.
    if _alive(url, 5.0):
        return url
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
