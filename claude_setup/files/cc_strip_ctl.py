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
  trust.pem                    cert.pem + next-cert.pem; Claude Code trusts this file
                               (NODE_EXTRA_CA_CERTS in ~/.claude/settings.json)
Claude Code reads trust.pem once at startup, so renewal has two stages:
  1. OVERLAP_DAYS (60) before cert.pem expires a successor is created and added to
     trust.pem; every session started from then on trusts both.
  2. SWITCH_DAYS (7) before expiry the successor replaces cert.pem. The running proxy
     checks this daily and loads the new cert without a restart.
A cert is made with the `cryptography` package if it is installed, else the `openssl`
command (Linux, macOS, Git for Windows all ship one).
"""
import datetime, json, os, shlex, shutil, ssl, subprocess, sys, tempfile, time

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
                                               ("nextkey", "next-key.pem"), ("trust", "trust.pem"))}


# --------------------------------------------------------------------------
# certificates
# --------------------------------------------------------------------------
def not_after(cert):
    """Expiry of a PEM cert as a UTC timestamp, or None if unreadable."""
    try:
        info = ssl._ssl._test_decode_cert(cert)  # stdlib, no extra dependency
        return ssl.cert_time_to_seconds(info["notAfter"])
    except Exception:
        pass
    try:
        from cryptography import x509
        with open(cert, "rb") as f:
            c = x509.load_pem_x509_certificate(f.read())
        na = getattr(c, "not_valid_after_utc", None) or c.not_valid_after.replace(tzinfo=datetime.timezone.utc)
        return na.timestamp()
    except Exception:
        return None


def valid_for(cert, key, days):
    """Both files exist and cert is valid for `days` more days."""
    if not (os.path.isfile(cert) and os.path.getsize(cert) and os.path.isfile(key) and os.path.getsize(key)):
        return False
    na = not_after(cert)
    return na is not None and na > time.time() + days * 86400


def _new_cert_cryptography(cert, key):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
    import ipaddress
    k = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "cc_strip_proxy localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    ski = x509.SubjectKeyIdentifier.from_public_key(k.public_key())
    c = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(k.public_key())
         .serial_number(x509.random_serial_number())
         .not_valid_before(now - datetime.timedelta(minutes=5)).not_valid_after(now + datetime.timedelta(days=3650))
         .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                                                     x509.DNSName("localhost")]), critical=False)
         .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
         .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False,
                                      data_encipherment=False, key_agreement=False, key_cert_sign=False,
                                      crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
         .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
         .add_extension(ski, critical=False)
         .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ski), critical=False)
         .sign(k, hashes.SHA256()))
    with open(key, "wb") as f:
        f.write(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                serialization.NoEncryption()))
    with open(cert, "wb") as f:
        f.write(c.public_bytes(serialization.Encoding.PEM))


OPENSSL_CNF = """[req]
distinguished_name = dn
prompt = no
x509_extensions = v3
[dn]
CN = cc_strip_proxy localhost
[v3]
subjectAltName = IP:127.0.0.1,DNS:localhost
basicConstraints = critical,CA:FALSE
keyUsage = critical,digitalSignature,keyEncipherment
extendedKeyUsage = serverAuth
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid:always
"""


def _find_openssl():
    exe = shutil.which("openssl")
    if exe or not WINDOWS:
        return exe
    for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", "")):
        p = os.path.join(base, "Git", "usr", "bin", "openssl.exe")
        if base and os.path.isfile(p):
            return p
    return None


def _new_cert_openssl(cert, key):
    exe = _find_openssl()
    if not exe:
        raise RuntimeError("no certificate generator: install the Python package `cryptography` "
                           "(pip install cryptography) or the `openssl` command")
    with tempfile.TemporaryDirectory() as td:
        cnf = os.path.join(td, "req.cnf")
        with open(cnf, "w") as f:
            f.write(OPENSSL_CNF)
        # RSA 2048 + an explicit config: works with OpenSSL 1.1/3.x and macOS LibreSSL alike
        r = subprocess.run([exe, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "3650", "-sha256",
                            "-config", cnf, "-keyout", key, "-out", cert],
                           capture_output=True, text=True, env={**os.environ, "OPENSSL_CONF": cnf})
        if r.returncode:
            raise RuntimeError(f"openssl failed: {r.stderr.strip()[-400:]}")


def new_cert(cert, key):
    """Write a fresh 10-year localhost cert + key (atomically: .tmp files then rename)."""
    os.makedirs(os.path.dirname(cert), exist_ok=True)
    ct, kt = cert + ".tmp", key + ".tmp"
    old = os.umask(0o077)
    try:
        try:
            _new_cert_cryptography(ct, kt)
        except ImportError:
            _new_cert_openssl(ct, kt)
    finally:
        os.umask(old)
    os.chmod(ct, 0o644)
    os.chmod(kt, 0o600)
    os.replace(kt, key)
    os.replace(ct, cert)


def ensure_cert(d=None, overlap_days=None, switch_days=None, log=print):
    """Create or renew the proxy cert. Returns True if cert.pem changed (the proxy must load it)."""
    overlap_days = OVERLAP_DAYS if overlap_days is None else overlap_days
    switch_days = SWITCH_DAYS if switch_days is None else switch_days
    p = paths(d)
    os.makedirs(os.path.dirname(p["cert"]), exist_ok=True)
    try:
        os.chmod(os.path.dirname(p["cert"]), 0o700)
    except OSError:
        pass
    switched = False
    if not valid_for(p["cert"], p["key"], switch_days):
        if valid_for(p["next"], p["nextkey"], 1):
            os.replace(p["nextkey"], p["key"])
            os.replace(p["next"], p["cert"])
            log("cc_strip_cert: switched to the successor cert")
        else:
            for f in (p["next"], p["nextkey"]):
                if os.path.exists(f):
                    os.remove(f)
            had = os.path.exists(p["cert"])
            new_cert(p["cert"], p["key"])
            if had:
                log("cc_strip_cert: no successor ready, new cert in use now; "
                    "Claude Code sessions started before this must be restarted")
        switched = True
    elif not valid_for(p["cert"], p["key"], overlap_days) and not valid_for(p["next"], p["nextkey"], 1):
        new_cert(p["next"], p["nextkey"])
        log("cc_strip_cert: overlap started, successor cert added to trust.pem")
    # trust.pem = cert.pem (+ next-cert.pem); rewritten only when its content changes
    data = b""
    for f in (p["cert"], p["next"]):
        if os.path.isfile(f) and os.path.getsize(f):
            with open(f, "rb") as fh:
                data += fh.read()
    try:
        with open(p["trust"], "rb") as fh:
            same = fh.read() == data
    except OSError:
        same = False
    if not same:
        with open(p["trust"] + ".tmp", "wb") as fh:
            fh.write(data)
        os.chmod(p["trust"] + ".tmp", 0o644)
        os.replace(p["trust"] + ".tmp", p["trust"])
    return switched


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


# --------------------------------------------------------------------------
# doctor: would the proxy start? (read-only)
# --------------------------------------------------------------------------
EXEC_KEYS = ("ExecCondition", "ExecStartPre", "ExecStart", "ExecStartPost", "ExecReload", "ExecStop", "ExecStopPost")


def _unit_exec_lines(text):
    """[(key, value, file)] for the Exec*= lines of `systemctl cat` output, drop-ins applied in order."""
    out, src, section, buf = [], "?", None, ""
    for raw in text.splitlines():
        if raw.startswith("# /"):
            src = raw[2:].strip()
            continue
        line = (buf + raw.strip()) if buf else raw.strip()
        if line.endswith("\\"):
            buf = line[:-1] + " "
            continue
        buf = ""
        if not line or line[0] in "#;":
            continue
        if line.startswith("["):
            section = line
            continue
        key, eq, val = line.partition("=")
        key, val = key.strip(), val.strip()
        if section != "[Service]" or not eq or key not in EXEC_KEYS:
            continue
        if not val:  # `ExecStartPre=` empties the list
            out = [e for e in out if e[0] != key]
            continue
        out.append((key, val, src))
    return out


def _specifiers(s, home):
    return s.replace("%%", "\0").replace("%h", home).replace("\0", "%")


def _check_exec(key, val, src, home):
    """Problems with one Exec line: its program and every absolute-path argument must exist."""
    where = f"{key}= in {src}"
    cmd = val.lstrip("@-:+!")
    try:
        argv = [_specifiers(a, home) for a in shlex.split(cmd)]
    except ValueError as e:
        return [f"{where}: can't parse {val!r}: {e}"], None
    if not argv:
        return [f"{where}: empty command"], None
    if val.lstrip("-:+!").startswith("@"):
        argv = argv[:1] + argv[2:]  # @: the second word is argv[0], not a file
    probs = []
    exe = argv[0] if os.path.isabs(argv[0]) else shutil.which(argv[0])
    if not exe:
        probs.append(f"{where}: {argv[0]} is not on PATH")
    elif not os.path.exists(exe):
        probs.append(f"{where}: {exe} does not exist" + (" (dangling symlink)" if os.path.islink(exe) else ""))
    elif not os.access(exe, os.X_OK):
        probs.append(f"{where}: {exe} is not executable")
    for a in argv[1:]:
        if "%" in a and "/" in a:
            probs.append(f"{where}: unresolved specifier in {a}")
        elif os.path.isabs(a):
            if not os.path.exists(a):
                probs.append(f"{where}: {a} does not exist" + (" (dangling symlink)" if os.path.islink(a) else ""))
            elif not os.access(a, os.R_OK):
                probs.append(f"{where}: {a} is not readable")
    return probs, argv


CTL_PROBE = ("import importlib.util,sys;s=importlib.util.spec_from_file_location('p',sys.argv[1]);"
             "p=importlib.util.module_from_spec(s);s.loader.exec_module(p);c=p._ctl();"
             "print('ok' if c is not None and hasattr(c,'ensure_cert') else 'none')")


def _ctl_loads(python, proxy):
    """Does `python -I proxy` find cc_strip_ctl (its cert handling)? None if yes, else the problem."""
    try:
        r = subprocess.run([python, "-I", "-c", CTL_PROBE, proxy], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"could not run {python} -I {proxy}: {e!r}"
    if r.returncode or r.stdout.strip() != "ok":
        err = (r.stderr.strip().splitlines() or [r.stdout.strip() or f"exit {r.returncode}"])[-1]
        return (f"{proxy} run as `{python} -I` does not load cc_strip_ctl.py from its folder ({err}): "
                f"the TLS cert would never be created or renewed")
    return None


def doctor():
    """(problems, notes). Linux: checks `systemctl --user cat` of the unit; elsewhere just the ctl load."""
    home, probs, notes = os.path.expanduser("~"), [], []
    python, proxy = sys.executable, PROXY
    text = None
    if sys.platform.startswith("linux") and shutil.which("systemctl"):
        try:
            r = subprocess.run(["systemctl", "--user", "cat", SYSTEMD_UNIT], capture_output=True, text=True, timeout=10)
            text = r.stdout if r.returncode == 0 else None
            if text is None:
                notes.append(f"systemd: {SYSTEMD_UNIT} not installed ({(r.stderr or '').strip()[:120]})")
        except (OSError, subprocess.TimeoutExpired) as e:
            probs.append(f"systemctl --user cat {SYSTEMD_UNIT} failed: {e!r}")
    if text is not None:
        lines = _unit_exec_lines(text)
        files = [x[2:].strip() for x in text.splitlines() if x.startswith("# /")]
        notes.append("unit files: " + ", ".join(files))
        if not any(k == "ExecStart" for k, _v, _s in lines):
            probs.append(f"{SYSTEMD_UNIT} has no ExecStart=")
        for key, val, src in lines:
            p, argv = _check_exec(key, val, src, home)
            probs += p
            if key == "ExecStart" and argv:
                hit = [a for a in argv[1:] if a.endswith("cc_strip_proxy.py")]
                if hit:
                    python, proxy = argv[0] if os.path.isabs(argv[0]) else (shutil.which(argv[0]) or argv[0]), hit[0]
    if os.path.exists(python) and os.path.exists(proxy):
        p = _ctl_loads(python, proxy)
        probs += [p] if p else []
        if not p:
            notes.append(f"{proxy} loads cc_strip_ctl when run as {python} -I")
    return probs, notes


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
            print(f"cc_strip_proxy may not start. Logs: journalctl --user -u {SYSTEMD_UNIT} -p err -n 20")
        return 1 if probs else 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
