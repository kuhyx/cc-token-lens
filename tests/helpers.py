"""Shared test helpers: an isolated HOME and a free port."""
import os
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
