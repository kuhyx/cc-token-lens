"""Shared test helpers: an isolated HOME and a free port."""
import hashlib
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = os.path.join(ROOT, "claude_setup", "files")
SHIMS = os.path.join(ROOT, "tests", "shims")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def fake_home():
    """A temp dir plus the environment that makes every tool treat it as ~."""
    # realpath: macOS links /var to /private/var, and a Windows temp dir can be a short name (RUNNER~1)
    home = os.path.realpath(tempfile.mkdtemp(prefix="cctl-home-"))
    env = dict(os.environ, HOME=home, USERPROFILE=home, XDG_CONFIG_HOME=os.path.join(home, ".config"),
               XDG_CACHE_HOME=os.path.join(home, ".cache"), APPDATA=os.path.join(home, "AppData", "Roaming"),
               SHELL="/bin/bash", CC_STRIP_HANDOFF_WAIT="0")
    # CC_CONTINUE_INPLACE, CLAUDE_PID: a test run from a Claude session must never end that session (route inplace)
    for k in ("CC_STRIP_PORT", "CC_STRIP_CERT_DIR", "NOTIFY_SOCKET", "WATCHDOG_USEC", "CLAUDECODE",
              "CC_CONTINUE_INPLACE", "CLAUDE_PID",
              "ANTHROPIC_BASE_URL", "HTTPS_PROXY", "NO_PROXY", "DBUS_SESSION_BUS_ADDRESS"):
        env.pop(k, None)
    # tests/shims first on PATH (a no-op notify-send): cc_continue's "Claude continues ..." toasts never reach
    # the real desktop. Not in the fake home: a detached launcher notifies after the test removed that.
    env["PATH"] = SHIMS + os.pathsep + env.get("PATH", "")
    return home, env


def at_home(home):
    """A started patch that makes Path.home() of this process `home`: HOME, and USERPROFILE on Windows."""
    patch = mock.patch.dict(os.environ, HOME=home, USERPROFILE=home)
    patch.start()
    return patch


def run(args, env, **kw):
    return subprocess.run([sys.executable, *args], env=env, capture_output=True, text=True, timeout=120, **kw)


def write(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="\n") as f:
        f.write(text)
    if mode:
        os.chmod(path, mode)


def fake_bin(env, systemctl_cat=None, running=False):
    """A dir with fake `systemctl` and `crontab` first on PATH. systemctl logs each call;
    systemctl_cat: what `cat` prints (str: for our unit; dict: {unit: text});
    running: units report enabled, active and loaded (else disabled, inactive)."""
    d = tempfile.mkdtemp(prefix="cctl-bin-")
    log = os.path.join(d, "systemctl.log")
    if isinstance(systemctl_cat, str):
        systemctl_cat = {"cc-strip-proxy.service": systemctl_cat}
    for unit, text in (systemctl_cat or {}).items():
        write(os.path.join(d, "cat", unit), text)
    write(os.path.join(d, "systemctl"), f"""#!/bin/sh
echo "$*" >> '{log}'
case "$*" in
  *show-environment*) exit 0 ;;
  *is-enabled*) {'echo enabled; exit 0' if running else 'echo disabled; exit 1'} ;;
  *is-active*) {'echo active; exit 0' if running else 'echo inactive; exit 3'} ;;
  *NeedDaemonReload*) echo no; exit 0 ;;
  *" cat "*) for u; do :; done; [ -f '{d}/cat/'"$u" ] && cat '{d}/cat/'"$u" && exit 0
            echo "No files found for $u." >&2; exit 1 ;;
esac
exit 0
""", 0o755)
    write(os.path.join(d, "crontab"), "#!/bin/sh\nexit 1\n", 0o755)  # no crontab
    env = dict(env, PATH=d + os.pathsep + env.get("PATH", ""))
    assert shutil.which("systemctl", path=env["PATH"]) == os.path.join(d, "systemctl")
    return d, log, env


def snapshot(root, skip=()):
    """Every path under root (minus dirs named in skip): kind, link target or content hash, mode,
    mtime (so rewriting identical bytes, or re-creating a link, counts as a change)."""
    out = {}
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if os.path.join(d, x) not in skip]
        for n in dirs + files:
            p = os.path.join(d, n)
            t = os.lstat(p).st_mtime_ns
            if os.path.islink(p):
                out[p] = ("link", os.readlink(p), t)
            elif os.path.isfile(p):
                with open(p, "rb") as f:
                    out[p] = ("file", hashlib.sha256(f.read()).hexdigest(), os.stat(p).st_mode, t)
            else:
                out[p] = ("dir", t)
    return out


def changes(before, after):
    """What differs between two snapshot()s, one line per path ([] when nothing did)."""
    return [f"{'added' if p not in before else 'removed' if p not in after else 'changed'} {p}: "
            f"{before.get(p)} -> {after.get(p)}" for p in sorted(set(before) | set(after)) if before.get(p) != after.get(p)]


def calls(log):
    try:
        with open(log) as f:
            return f.read().splitlines()
    except OSError:
        return []


def written(path, seconds=20):
    """The path, once a background process has put something in it (or the time is up: the caller's read then fails)."""
    end = time.monotonic() + seconds
    while not (os.path.exists(path) and os.path.getsize(path)) and time.monotonic() < end:
        time.sleep(0.05)
    return path
