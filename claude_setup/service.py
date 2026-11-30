"""Autostart for cc_strip_proxy: systemd (Linux), launchd (macOS), Startup folder (Windows).

Every function is best effort: when no service manager is usable the proxy is still started
on demand by the `claude` wrapper (`cc_strip_ctl.py ensure`)."""
import os
import shutil
import subprocess
import sys

UNIT = "cc-strip-proxy.service"
LABEL = "io.github.kuhyx.cc-strip-proxy"
HOME = os.path.expanduser("~")


def kind():
    if sys.platform.startswith("linux"):
        if shutil.which("systemctl") and subprocess.run(["systemctl", "--user", "show-environment"],
                                                        capture_output=True).returncode == 0:
            return "systemd"
        return None
    if sys.platform == "darwin":
        return "launchd"
    if os.name == "nt":
        return "startup"
    return None


def unit_path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(HOME, ".config")
    return os.path.join(base, "systemd", "user", UNIT)


def plist_path():
    return os.path.join(HOME, "Library", "LaunchAgents", LABEL + ".plist")


def startup_path():
    appdata = os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming")
    return os.path.join(appdata, "Microsoft", "Windows", "Start Menu", "Programs", "Startup", "cc-strip-proxy.cmd")


def path_for(k):
    return {"systemd": unit_path, "launchd": plist_path, "startup": startup_path}[k]()


def _xml(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


UNIT_TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "files", UNIT)


def dropin_dir():
    return unit_path() + ".d"


def foreign_dropins(owned):
    """Drop-ins for our unit that the setup didn't write (systemd reads *.conf there)."""
    d = dropin_dir()
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return []
    return [os.path.join(d, n) for n in names if n.endswith(".conf") and os.path.join(d, n) not in owned]


def systemd_state():
    """(enabled, active) of our unit; read-only queries."""
    q = lambda *a: subprocess.run(["systemctl", "--user", *a, UNIT], capture_output=True, text=True).stdout.strip()
    return q("is-enabled") == "enabled", q("is-active") == "active"


def render(k, python, proxy, port, log):
    env_port = "" if port == 47823 else str(port)
    if k == "systemd":
        with open(UNIT_TEMPLATE, encoding="utf-8") as f:
            t = f.read()
        return (t.replace("{python}", python).replace("{proxy}", proxy)
                 .replace("{environment}", f"Environment=CC_STRIP_PORT={env_port}\n" if env_port else ""))
    if k == "launchd":
        envxml = (f"  <key>EnvironmentVariables</key>\n  <dict><key>CC_STRIP_PORT</key><string>{env_port}</string></dict>\n"
                  if env_port else "")
        return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{LABEL}</string>
  <key>ProgramArguments</key>
  <array><string>{_xml(python)}</string><string>-I</string><string>{_xml(proxy)}</string></array>
{envxml}  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>2</integer>
  <key>StandardErrorPath</key><string>{_xml(log)}</string>
  <key>StandardOutPath</key><string>{_xml(log)}</string>
</dict>
</plist>
"""
    if k == "startup":
        pyw = os.path.join(os.path.dirname(python), "pythonw.exe")
        pyw = pyw if os.path.isfile(pyw) else python
        setport = f"set CC_STRIP_PORT={env_port}\r\n" if env_port else ""
        return f'@echo off\r\nrem cc-token-lens: start cc_strip_proxy at logon\r\n{setport}start "" "{pyw}" -I "{proxy}"\r\n'
    raise ValueError(k)


def _run(*cmd):
    r = subprocess.run(list(cmd), capture_output=True, text=True)
    return r.returncode == 0, (r.stderr or r.stdout).strip()


def activate(k):
    """Start the installed service now. Returns (ok, message)."""
    if k == "systemd":
        _run("systemctl", "--user", "daemon-reload")
        return _run("systemctl", "--user", "enable", "--now", UNIT)
    if k == "launchd":
        uid = os.getuid()
        _run("launchctl", "bootout", f"gui/{uid}/{LABEL}")
        ok, msg = _run("launchctl", "bootstrap", f"gui/{uid}", plist_path())
        if not ok:  # older macOS / no GUI session
            ok, msg = _run("launchctl", "load", "-w", plist_path())
        return ok, msg
    if k == "startup":
        return True, "starts at next logon"
    return False, "no service manager"


def restart(k):
    if k == "systemd":
        return _run("systemctl", "--user", "restart", UNIT)
    if k == "launchd":
        return _run("launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{LABEL}")
    return False, ""


def deactivate(k):
    if k == "systemd":
        ok = _run("systemctl", "--user", "disable", "--now", UNIT)
        return ok
    if k == "launchd":
        ok = _run("launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}")
        if not ok[0]:
            ok = _run("launchctl", "unload", "-w", plist_path())
        return ok
    return True, ""


def after_remove(k):
    if k == "systemd":
        _run("systemctl", "--user", "daemon-reload")
