"""cc_strip_tls: create and renew cc_strip_proxy's TLS cert (two-stage renewal: see cc_strip_ctl.py).

Loaded by cc_strip_ctl.py from its own folder only when a cert is made, renewed or inspected, so
`cc_strip_ctl.py ensure` (run before every `claude`) works even while this file is missing.
A cert is made with the `cryptography` package if it is installed, else the `openssl` command
(Linux, macOS, Git for Windows all ship one).
"""
import datetime, os, shutil, ssl, subprocess, tempfile, time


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
    if exe or os.name != "nt":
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


def ensure_cert(p, overlap_days, switch_days, log=print):
    """Create or renew the proxy cert (p: cc_strip_ctl.paths()). True if cert.pem changed (the proxy
    must load it)."""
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
