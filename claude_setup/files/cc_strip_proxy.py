#!/usr/bin/env python3
"""cc_strip_proxy: local TLS proxy that deletes context blocks Claude Code has no switch for.

Claude Code -> 127.0.0.1:PORT (its HTTPS_PROXY, or an older session's ANTHROPIC_BASE_URL) -> https://api.anthropic.com
On POST /v1/messages it removes, before forwarding:
  * the "# Environment" / "# Environment update" message (cwd, git, OS, model, date...)
  * the "# userEmail" section of the account-context <system-reminder>
  * the EndConversation tool definition (permissions.deny doesn't remove it), unless ToolSearch loaded it
  * the per-mode wording of the Bash/Monitor tools, so -p and interactive match
  * the -p (Agent SDK) identity line, replaced by the interactive Claude Code one
  * long tool texts (Bash), replaced piece by piece with shorter wording (TOOL_SPECS);
    pieces it doesn't know are sent as they are and listed in pending.json, which a
    UserPromptSubmit hook (~/.claude/hooks/cc_strip_pending.py) puts in front of the model;
    pending.log keeps every such piece ever seen (pending.json only shows the latest request)
Everything else (headers incl. auth, system prompt, tools, other endpoints, the streamed
response) passes through untouched; a body it can't parse is forwarded as-is.

Both hops are TLS. The local hop uses ~/.claude/cc_strip_proxy/{cert,key}.pem, a
self-signed CA:FALSE certificate valid only for 127.0.0.1/localhost. Claude Code
trusts it through ~/.claude/cc_strip_proxy/trust.pem (NODE_EXTRA_CA_CERTS), which
also holds the successor cert during a renewal; see ensure_cert() in cc_strip_ctl.py (next to
this file). Without cc_strip_ctl.py the cert is never created or renewed: the proxy then logs an
error at startup (journal priority err under systemd) and `cc_strip_ctl.py doctor` reports it.

For cc-token-lens: each changed request is a line "<response msg_id> env=N email=N tools=N text=N
identity=N" in ~/.claude/cache/cc_strip_proxy/stripped.log; the lens re-applies strip_messages()/
strip_tools() (cc_strip_rules.py, re-exported here) to those requests, so it shows what was sent.

Runs as a systemd user service on Linux (Type=notify + watchdog, fed across reloads; after a
minute of answering its health ping it sends RESTART_RESET=1: the restart backoff starts again
at 1 s), a launchd agent on macOS, a Startup-folder entry on Windows, or on demand by
`cc_strip_ctl.py ensure` (the `claude` wrapper). It creates/renews its cert through
cc_strip_ctl.py on start and daily (a renewed cert is loaded without a restart).
Code is split into cc_strip_{conf,context,rules,specs,server}.py next to this file.
Reloads itself when any of them changes: the new code must pass a self-test in a separate
interpreter (else the old code keeps running, error logged). Under systemd a new process then takes over
at once, while this one finishes its streams (_hand_over). Elsewhere it re-execs in place once no request
is in flight (Windows: the new process starts after the old one closes the socket).
Env: CC_STRIP_PORT (47823), CC_STRIP_UPSTREAM (api.anthropic.com[:port]), CC_STRIP_UPSTREAM_CAFILE
(extra upstream CA, tests), CC_STRIP_CERT_DIR (~/.claude/cc_strip_proxy), CC_STRIP_KEEP_EMAIL=1,
CC_STRIP_DUMP=<dir> (save bodies), CC_STRIP_HEALTHY_RESET_SECS (60, tests).
Logs: stderr (journald under systemd), else ~/.claude/cache/cc_strip_proxy/proxy.log (pythonw).
"""

import contextlib
import hashlib
import http.client
import os
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time

# modules sit next to this file: here, else where a linked install's symlink points (one added since the last setup install)
sys.path[:0] = dict.fromkeys([os.path.dirname(os.path.abspath(__file__)), os.path.dirname(os.path.realpath(__file__))])

import cc_strip_connect
from cc_strip_conf import CACHE_DIR, CERT_DIR, PORT, UPSTREAM
from cc_strip_rules import defer_tools, strip_messages, strip_system, strip_tools  # noqa: F401
from cc_strip_server import H, TLSServer, _draining, _inflight, _log


def _sd_notify(msg):
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.connect(addr)
            s.sendall(msg.encode())
    except OSError as e:
        _log(f"sd_notify {msg} failed: {e!r}")


HEALTHY_RESET_SECS = float(os.environ.get("CC_STRIP_HEALTHY_RESET_SECS") or 60)  # this long answering = a good start


def _watchdog():
    """Ping our own health endpoint over TLS; only tell systemd we're alive if it answers.
    Once it has answered for HEALTHY_RESET_SECS, reset the unit's restart counter (systemd >= 258;
    older ones ignore it): a crash weeks later then restarts after RestartSec, not the max delay.
    The first ping is at once: after a reload's drain the next one must not wait a full interval."""
    usec = int(os.environ.get("WATCHDOG_USEC") or 0)
    if not usec:
        return
    ctx = ssl.create_default_context(cafile=os.path.join(CERT_DIR, "cert.pem"))
    started, reset, wait = time.time(), False, min(0.5, usec / 1e6 / 3)
    while True:
        time.sleep(wait)
        if _draining.is_set():
            return  # the new process pings now
        wait = usec / 1e6 / 3
        try:
            c = http.client.HTTPSConnection("127.0.0.1", PORT, context=ctx, timeout=5)
            c.request("GET", "/__cc_strip_health")
            if c.getresponse().read() == b"ok":
                _sd_notify("WATCHDOG=1")
                if not reset and time.time() - started >= HEALTHY_RESET_SECS:
                    _sd_notify("RESTART_RESET=1")
                    reset = True
            c.close()
        except Exception as e:
            _log(f"watchdog ping failed: {e!r}")


SELF = os.path.abspath(__file__)
# The proxy is this file plus these modules beside it; a change to any of them reloads it.
MODULES = ("cc_strip_conf", "cc_strip_connect", "cc_strip_context", "cc_strip_defer", "cc_strip_rules", "cc_strip_specs", "cc_strip_specs_files", "cc_strip_server")


def _parts():
    """SELF and each module where the import finds it: beside SELF, else in the folder SELF's symlink points into.
    Looked up on every check, so a module that `setup install` links later is watched from then on."""
    dirs = list(dict.fromkeys([os.path.dirname(SELF), os.path.dirname(os.path.realpath(SELF))]))
    found = [next((p for p in (os.path.join(d, m + ".py") for d in dirs) if os.path.isfile(p)),
                  os.path.join(dirs[0], m + ".py")) for m in MODULES]
    return [SELF] + found


LISTEN_FD_ENV = "CC_STRIP_LISTEN_FD"
HANDOVER_FD_ENV = "CC_STRIP_HANDOVER_FD"
# Start argv[2:] with the fds argv[1] and exit: the orphan becomes systemd's own child.
SPAWN = ("import subprocess,sys;print(subprocess.Popen(sys.argv[2:],stdin=subprocess.DEVNULL,stdout=sys.stderr,"
         "pass_fds=[int(x) for x in sys.argv[1].split(',')]).pid)")


SELFTEST = ("import importlib.util,sys;s=importlib.util.spec_from_file_location('p',sys.argv[1]);"
            "p=importlib.util.module_from_spec(s);s.loader.exec_module(p);"
            "p.strip_tools([{'name':'Bash','description':'x\\ny','input_schema':{'properties':"
            "{'command':{'type':'string','description':'z'}}}}],[]);"
            "p.strip_messages([{'role':'user','content':'hi'}]);p.strip_system('x')")


def _digest():
    try:
        h = hashlib.sha256()
        for p in _parts():
            with open(p, "rb") as f:
                h.update(f.read())
        return h.hexdigest()
    except OSError:
        return None


def _argv():
    """This interpreter's command line, flags (-I) included: sys.orig_argv is Python 3.10+."""
    return getattr(sys, "orig_argv", None) or [sys.executable, *subprocess._args_from_interpreter_flags(), *sys.argv]


def _hand_over(srv):
    """Let a new process take over at once; finish our streams, then exit. Returns only if it did not come up.
    (Waiting for a moment with no request took up to 30 min with several sessions at work.)"""
    ours, theirs = socket.socketpair()
    fds, pid = (srv.socket.fileno(), theirs.fileno()), None
    try:
        r = subprocess.run([sys.executable, "-I", "-c", SPAWN, "%d,%d" % fds, *_argv()], pass_fds=fds, timeout=30,
                           stdout=subprocess.PIPE, env={**os.environ, LISTEN_FD_ENV: str(fds[0]), HANDOVER_FD_ENV: str(fds[1])})
        pid = int(r.stdout)
        theirs.close()  # so that its death reads as end of file
        ours.settimeout(30)
        if ours.recv(2) != b"up":
            raise OSError("it ended before it was up")
    except Exception as e:
        _log(f"reload failed, old code keeps running: {e!r}")
        if pid:
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)
        return
    _draining.set()
    _sd_notify("WATCHDOG=1")
    _sd_notify(f"MAINPID={pid}")  # before "go": systemd takes messages from the main process only
    ours.sendall(b"go")
    srv.shutdown()
    srv.socket.close()
    _log(f"reloading: cc_strip_*.py changed; process {pid} took over, {_inflight[0]} request(s) finish here")
    t0 = quiet = time.time()
    while time.time() - quiet < 2 and time.time() - t0 < 7200:  # 2 s: a request just accepted is not counted yet
        time.sleep(0.1)
        quiet = time.time() if _inflight[0] else quiet
    os._exit(0)


def _taken_over():
    """In the process _hand_over started: say we are up, wait for the old one's go."""
    fd = os.environ.pop(HANDOVER_FD_ENV, None)
    if fd:
        with socket.socket(fileno=int(fd)) as s:
            s.sendall(b"up")
            if s.recv(2) != b"go":
                sys.exit("the old process went away")


def _reloader(srv, cur):
    """Re-exec this process when _parts() change and the new file passes SELFTEST."""
    bad = None
    while True:
        time.sleep(2)
        d = _digest()
        if d in (None, cur, bad):
            continue
        time.sleep(1)
        if _digest() != d:
            continue  # still being written
        try:
            r = subprocess.run([sys.executable, "-I", "-c", SELFTEST, SELF],
                               capture_output=True, text=True, timeout=60)
            err = None if r.returncode == 0 else (r.stderr.strip().splitlines() or ["exit %d" % r.returncode])[-1]
        except Exception as e:
            err = repr(e)
        if err:
            bad = d
            _log(f"reload skipped, new file fails self-test (old code keeps running): {err}")
            continue
        if sys.platform.startswith("linux") and os.environ.get("NOTIFY_SOCKET"):
            _hand_over(srv)
            bad = d
            continue
        t0 = time.time()
        while _inflight[0] and time.time() - t0 < 1800:  # still serving: wait for a gap
            time.sleep(0.2)
        srv.shutdown()  # stop accepting; new connections wait in the listen backlog
        _sd_notify("WATCHDOG=1")  # health pings can't answer during this (bounded) drain
        t1 = time.time()
        while _inflight[0] and time.time() - t1 < 10:
            time.sleep(0.05)
        _sd_notify("WATCHDOG=1")  # and for the exec; the new process pings at once
        _log(f"reloading: {os.path.dirname(SELF)}/cc_strip_*.py changed")
        if os.name == "nt":  # no socket hand-over across processes here: close, then start the new one
            srv.server_close()
            subprocess.Popen([sys.executable] + _argv()[1:], close_fds=True,
                             creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
            os._exit(0)
        fd = srv.socket.fileno()
        os.set_inheritable(fd, True)
        os.environ[LISTEN_FD_ENV] = str(fd)
        os.execv(sys.executable, _argv())


CTL_PATH = os.path.join(os.path.dirname(SELF), "cc_strip_ctl.py")


def _ctl():
    """cc_strip_ctl.py from the same folder (cert handling), or None if it isn't there."""
    p = CTL_PATH
    if not os.path.isfile(p):
        return None
    import importlib.util
    spec = importlib.util.spec_from_file_location("cc_strip_ctl", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _no_ctl_error(why=None):
    """Loud: without cc_strip_ctl the cert is neither created nor renewed, and nothing else says so."""
    why = why or ("is a dangling symlink" if os.path.islink(CTL_PATH) else "is missing")
    try:  # stderr is the journal itself, not a log file a spawner opened (systemd.exec: $JOURNAL_STREAM)
        st = os.fstat(sys.stderr.fileno())
        journal = os.environ.get("JOURNAL_STREAM") == f"{st.st_dev}:{st.st_ino}"
    except (AttributeError, OSError, ValueError):
        journal = False
    # "<3>" = priority err for journald (SyslogLevelPrefix), so `journalctl -p err` shows it
    _log(("<3>" if journal else "")
         + f"ERROR: {CTL_PATH} {why}: the TLS cert in {CERT_DIR} will NOT be created or renewed "
         "(it is only loaded if it already exists). Reinstall: cc-token-lens setup install --only proxy; "
         "check: cc_strip_ctl.py doctor")


def _cert_renewer(ctl, srv):
    """Daily: renew the cert if due; a switched cert is loaded for new connections at once."""
    while True:
        time.sleep(86400)
        try:
            if ctl.ensure_cert(CERT_DIR, log=_log):
                cc_strip_connect.load_cert(srv._ctx)
                srv._api_ctx = cc_strip_connect.api_context(_log)
                _log("cert renewed and loaded")
        except Exception as e:
            _log(f"cert renewal failed: {e!r}")


def _write_pid():
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(os.path.join(CACHE_DIR, "proxy.pid"), "w") as f:
            f.write(f"{os.getpid()} {PORT}\n")
    except OSError:
        pass


if __name__ == "__main__":
    started_from = _digest()
    ctl = None
    try:  # a failure must not crash the start (that only loops restarts): serve the cert on disk
        ctl = _ctl()
        ctl.ensure_cert(CERT_DIR, log=_log) if ctl else _no_ctl_error()
    except Exception as e:  # a ctl that loaded stays: the daily renewer retries (and logs)
        _no_ctl_error(f"failed: {e!r}")
    fd = os.environ.pop(LISTEN_FD_ENV, None)
    srv = TLSServer(("127.0.0.1", PORT), H, cc_strip_connect.context(), listen_fd=int(fd) if fd else None, api_ctx=cc_strip_connect.api_context(_log))
    _taken_over()
    _write_pid()
    threading.Thread(target=_watchdog, daemon=True).start()
    threading.Thread(target=_reloader, args=(srv, started_from), daemon=True).start()
    if ctl:
        threading.Thread(target=_cert_renewer, args=(ctl, srv), daemon=True).start()
    _log(f"cc_strip_proxy on https://127.0.0.1:{PORT} -> https://{UPSTREAM}" + (" (reloaded)" if fd else ""))
    _sd_notify("READY=1")
    srv.serve_forever()
    while True:  # serve_forever only returns for a reload; the reloader execs us
        time.sleep(60)
