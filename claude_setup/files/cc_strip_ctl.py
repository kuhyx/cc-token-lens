#!/usr/bin/env python3
"""cc_strip_ctl: certificate and process control for cc_strip_proxy (Linux, macOS, Windows).

Installed next to cc_strip_proxy.py in ~/.claude/scripts/. Standard library only.

  python3 cc_strip_ctl.py ensure   start the proxy unless it already answers (used by the
                                   `claude` shell wrapper before every session)
  python3 cc_strip_ctl.py status   is it answering, which cert, when does it expire (+ doctor)
  python3 cc_strip_ctl.py doctor   can the proxy start: every file the systemd unit runs exists,
                                   and the proxy finds this file (read-only; exit 1 on a problem)
  python3 cc_strip_ctl.py stop     stop a proxy this script started (pid file)
  python3 cc_strip_ctl.py cert     create / renew the TLS cert now

Certificates (CERT_DIR = ~/.claude/cc_strip_proxy, override with CC_STRIP_CERT_DIR):
  cert.pem, key.pem            the self-signed CA:FALSE cert the proxy serves, valid only
                               for 127.0.0.1 / localhost, 10 years
  next-cert.pem, next-key.pem  its successor during the overlap window
  api-cert.pem, api-key.pem    the same for api.anthropic.com: served to a client that comes by HTTPS_PROXY
                               (cc_strip_connect.py), with successors api-next-*.pem
  trust.pem                    these certs together; Claude Code trusts this file
                               (NODE_EXTRA_CA_CERTS in ~/.claude/settings.json)
Claude Code reads trust.pem once at startup, so renewal has two stages:
  1. OVERLAP_DAYS (60) before cert.pem expires a successor is created and added to
     trust.pem; every session started from then on trusts both.
  2. SWITCH_DAYS (7) before expiry the successor replaces cert.pem. The running proxy
     checks this daily and loads the new cert without a restart.
The cert code is in cc_strip_tls.py, the doctor in cc_strip_doctor.py (both beside this file).
"""
import json, os, shutil, ssl, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
PROXY = os.path.join(HERE, "cc_strip_proxy.py")
PORT = int(os.environ.get("CC_STRIP_PORT", "47823"))
CERT_DIR = os.environ.get("CC_STRIP_CERT_DIR") or os.path.join(os.path.expanduser("~"), ".claude", "cc_strip_proxy")
CACHE = os.path.join(os.path.expanduser("~"), ".claude", "cache", "cc_strip_proxy")
PID_FILE = os.path.join(CACHE, "proxy.pid")
LOG_FILE = os.path.join(CACHE, "proxy.log")
OVERLAP_DAYS = int(os.environ.get("CC_STRIP_CERT_OVERLAP_DAYS", "60"))
SWITCH_DAYS = int(os.environ.get("CC_STRIP_CERT_SWITCH_DAYS", "7"))
SYSTEMD_UNIT = "cc-strip-proxy.service"
LAUNCHD_LABEL = "io.github.kuhyx.cc-strip-proxy"
WINDOWS = os.name == "nt"
MACOS = sys.platform == "darwin"


def paths(d=None):
    d = d or CERT_DIR
    return {k: os.path.join(d, f) for k, f in (("cert", "cert.pem"), ("key", "key.pem"), ("next", "next-cert.pem"),
                                               ("nextkey", "next-key.pem"), ("trust", "trust.pem"),
                                               ("api", "api-cert.pem"), ("apikey", "api-key.pem"),
                                               ("apinext", "api-next-cert.pem"), ("apinextkey", "api-next-key.pem"))}


# --------------------------------------------------------------------------
# certificates (cc_strip_tls.py) and doctor (cc_strip_doctor.py), loaded on first use
# --------------------------------------------------------------------------
_mods = {}


def _sibling(name):
    """Load name.py from this file's folder, else from the folder its symlink points into (so a
    linked install keeps working before `setup install` adds a new module). Raises ImportError
    naming both places when it is in neither."""
    if name in _mods:
        return _mods[name]
    import importlib.util
    dirs = list(dict.fromkeys([HERE, os.path.dirname(os.path.realpath(__file__))]))
    for d in dirs:
        p = os.path.join(d, name + ".py")
        if os.path.isfile(p):
            spec = importlib.util.spec_from_file_location(name, p)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _mods[name] = mod
            return mod
    raise ImportError(f"{name}.py is missing from {' and '.join(dirs)}: "
                      "reinstall with `cc-token-lens setup install --only proxy`")


def _tls():
    return _sibling("cc_strip_tls")


def not_after(cert):
    return _tls().not_after(cert)


def new_cert(cert, key, api=False):
    return _tls().new_cert(cert, key, api)


def ensure_cert(d=None, overlap_days=None, switch_days=None, log=print):
    """Create or renew the proxy cert. Returns True if cert.pem changed (the proxy must load it)."""
    return _tls().ensure_cert(paths(d), OVERLAP_DAYS if overlap_days is None else overlap_days,
                              SWITCH_DAYS if switch_days is None else switch_days, log=log)


def doctor():
    """(problems, notes): would the proxy start; does a related unit run a missing file (read-only)."""
    try:
        return _sibling("cc_strip_doctor").doctor(PROXY, SYSTEMD_UNIT)
    except ImportError as e:
        return [str(e)], []


# --------------------------------------------------------------------------
# process control
# --------------------------------------------------------------------------
def health(port=None, timeout=0.5):
    """True if a cc_strip_proxy answers on 127.0.0.1:port with a cert from trust.pem."""
    import http.client
    port = port or PORT
    try:
        ctx = ssl.create_default_context(cafile=paths()["trust"])
        c = http.client.HTTPSConnection("127.0.0.1", port, context=ctx, timeout=timeout)
        c.request("GET", "/__cc_strip_health")
        ok = c.getresponse().read() == b"ok"
        c.close()
        return ok
    except Exception:
        return False


def _systemd_unit_path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "systemd", "user", SYSTEMD_UNIT)


def _launchd_plist_path():
    return os.path.join(os.path.expanduser("~"), "Library", "LaunchAgents", LAUNCHD_LABEL + ".plist")


def _pythonw():
    exe = sys.executable
    if WINDOWS:
        w = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.isfile(w):
            return w
    return exe


def spawn_detached():
    """Start the proxy as a background process of its own (no service manager)."""
    os.makedirs(CACHE, exist_ok=True)
    log = open(LOG_FILE, "ab")
    kw = {"stdin": subprocess.DEVNULL, "stdout": log, "stderr": log, "close_fds": True}
    if WINDOWS:
        kw["creationflags"] = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
                               | getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        kw["start_new_session"] = True
    p = subprocess.Popen([_pythonw(), "-I", PROXY], **kw)
    log.close()
    return p.pid


def start():
    """Start (or restart) the proxy through whatever runs it on this machine."""
    if sys.platform.startswith("linux") and os.path.isfile(_systemd_unit_path()) and shutil.which("systemctl"):
        if subprocess.run(["systemctl", "--user", "restart", SYSTEMD_UNIT], capture_output=True).returncode == 0:
            return "systemd"
    if MACOS and os.path.isfile(_launchd_plist_path()):
        if subprocess.run(["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{LAUNCHD_LABEL}"],
                          capture_output=True).returncode == 0:
            return "launchd"
    spawn_detached()
    return "process"


def ensure(wait=5.0):
    if health():
        return 0
    how = start()
    t = time.time()
    while time.time() - t < wait:
        if health():
            return 0
        time.sleep(0.1)
    print(f"cc_strip_proxy is not answering on https://127.0.0.1:{PORT} (started via {how}); "
          f"log: {'journalctl --user -u ' + SYSTEMD_UNIT if how == 'systemd' else LOG_FILE}", file=sys.stderr)
    return 1


def _read_pid():
    try:
        with open(PID_FILE) as f:
            return int(f.read().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def stop():
    pid = _read_pid()
    if not pid:
        return False
    try:
        if WINDOWS:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        else:
            import signal
            os.kill(pid, signal.SIGTERM)
    except OSError:
        pass
    try:
        os.remove(PID_FILE)
    except OSError:
        pass
    return True




def status():
    p = paths()
    na = not_after(p["cert"]) if os.path.exists(p["cert"]) else None
    return {
        "answering": health(),
        "url": f"https://127.0.0.1:{PORT}",
        "cert": p["cert"] if os.path.exists(p["cert"]) else None,
        "cert_expires": time.strftime("%Y-%m-%d", time.gmtime(na)) if na else None,
        "successor_cert": os.path.exists(p["next"]),
        "trust": p["trust"],
        "pid": _read_pid(),
        "problems": doctor()[0],
    }


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "status"
    if cmd == "ensure":
        return ensure()
    if cmd == "cert":
        ensure_cert()
        return 0
    if cmd == "stop":
        return 0 if stop() else 1
    if cmd == "status":
        print(json.dumps(status(), indent=1))
        return 0
    if cmd == "doctor":
        probs, notes = doctor()
        for n in notes:
            print("ok       " + n)
        for pr in probs:
            print("PROBLEM  " + pr)
        if probs:
            print(f"{len(probs)} problem(s) above. Proxy errors: journalctl --user -u {SYSTEMD_UNIT} -p err -n 20")
        return 1 if probs else 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
