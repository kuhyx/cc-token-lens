"""Shared test helpers: an isolated HOME and a free port."""
import os
import shutil
import socket
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = os.path.join(ROOT, "claude_setup", "files")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def fake_home():
    """A temp dir plus the environment that makes every tool treat it as ~."""
    home = tempfile.mkdtemp(prefix="cctl-home-")
    env = dict(os.environ, HOME=home, USERPROFILE=home, XDG_CONFIG_HOME=os.path.join(home, ".config"),
               XDG_CACHE_HOME=os.path.join(home, ".cache"), APPDATA=os.path.join(home, "AppData", "Roaming"),
               SHELL="/bin/bash")
    for k in ("CC_STRIP_PORT", "CC_STRIP_CERT_DIR", "NOTIFY_SOCKET", "WATCHDOG_USEC"):
        env.pop(k, None)
    return home, env


def run(args, env, **kw):
    return subprocess.run([sys.executable, *args], env=env, capture_output=True, text=True, timeout=120, **kw)


def write(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="\n") as f:
        f.write(text)
    if mode:
        os.chmod(path, mode)


def fake_bin(env, systemctl_cat=None):
    """A dir with fake `systemctl` and `crontab` first on PATH. systemctl logs each call."""
    d = tempfile.mkdtemp(prefix="cctl-bin-")
    log = os.path.join(d, "systemctl.log")
    cat = os.path.join(d, "unit.txt")
    if systemctl_cat is not None:
        write(cat, systemctl_cat)
    write(os.path.join(d, "systemctl"), f"""#!/bin/sh
echo "$*" >> '{log}'
case "$*" in
  *show-environment*) exit 0 ;;
  *is-enabled*) echo disabled; exit 1 ;;
  *is-active*) echo inactive; exit 3 ;;
  *" cat "*) [ -f '{cat}' ] && cat '{cat}' && exit 0; echo "No files found" >&2; exit 1 ;;
esac
exit 0
""", 0o755)
    write(os.path.join(d, "crontab"), "#!/bin/sh\nexit 1\n", 0o755)  # no crontab
    env = dict(env, PATH=d + os.pathsep + env.get("PATH", ""))
    assert shutil.which("systemctl", path=env["PATH"]) == os.path.join(d, "systemctl")
    return d, log, env
