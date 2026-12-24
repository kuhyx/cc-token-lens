"""cc_strip_proxy as an HTTPS_PROXY: what happens to a connection before (or without) the request handler.

Remote Control refuses any ANTHROPIC_BASE_URL but the API's own, so Claude Code reaches the proxy as its HTTPS_PROXY:
a plain `CONNECT host:port`. For the API the proxy then speaks TLS itself (api-cert.pem) and shortens requests as
ever; every other host is a blind tunnel. A connection that starts with TLS is the older way in (ANTHROPIC_BASE_URL).
"""
import os
import selectors
import socket
import ssl
import threading
import time

from cc_strip_conf import CERT_DIR

API = ("api.anthropic.com", 443)
CREDIT_S = 5
_refused = []  # when a client refused our certificate for the API, newest last
_refused_lock = threading.Lock()


def load_cert(ctx, name=""):
    ctx.load_cert_chain(os.path.join(CERT_DIR, name + "cert.pem"), os.path.join(CERT_DIR, name + "key.pem"))


def context(name=""):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    load_cert(ctx, name)
    return ctx


def api_context(log):
    try:
        return context("api-")
    except OSError as e:  # ANTHROPIC_BASE_URL still works; a CONNECT to the API goes straight through
        log(f"ERROR: cannot load api-cert.pem ({e!r}): sessions that come by HTTPS_PROXY are not shortened")
        return None


def refused():
    """A client does not trust api-cert.pem (it started before the cert was made): let its next try go straight."""
    with _refused_lock:
        _refused.append(time.monotonic())


def _straight():
    """Use up one refusal of the last few seconds."""
    with _refused_lock:
        while _refused and time.monotonic() - _refused[0] > CREDIT_S:
            _refused.pop(0)
        return bool(_refused and _refused.pop())


def _head(sock):
    """The request head, and not one byte of what follows it."""
    end = time.monotonic() + 30
    while time.monotonic() < end:
        seen = sock.recv(16384, socket.MSG_PEEK)
        cut = seen.find(b"\r\n\r\n")
        if cut >= 0:
            return sock.recv(cut + 4)
        if not seen or len(seen) == 16384:
            break
        time.sleep(0.005)
    raise OSError("no complete request head")


def answer(sock, api_ready, upstream, log):
    """Answer one CONNECT. True: the API, the caller goes on with TLS on `sock`. False: all done here."""
    first = _head(sock).split(b"\r\n")[0].decode("latin-1").split()
    host, _, port = first[1].rpartition(":") if len(first) == 3 else ("", "", "")
    if not host or first[0] != "CONNECT" or not port.isdigit():
        sock.sendall(b"HTTP/1.1 405 cc_strip_proxy only speaks CONNECT\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        return False
    target = (host.strip("[]").lower(), int(port))
    if target == API:
        if api_ready and not _straight():
            sock.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            return True
        log("a client does not trust api-cert.pem: its requests go to the API as they are (restart that session)"
            if api_ready else "no api-cert.pem: requests go to the API as they are")
        target = upstream
    try:
        far = socket.create_connection(target, timeout=30)
    except OSError as e:
        log(f"tunnel to {host}:{port} failed: {e}")
        sock.sendall(b"HTTP/1.1 502 cc_strip_proxy: host unreachable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        return False
    sock.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
    pump(sock, far)
    return False


def pump(a, b, limit=1 << 20):
    """Copy both ways until both sides are done; closes b. One thread, as an SSLSocket is not safe in two."""
    other, waiting, reads = {a: b, b: a}, {a: bytearray(), b: bytearray()}, {a, b}
    with selectors.DefaultSelector() as sel, b:
        known = {a: 0, b: 0}
        for s in (a, b):
            s.setblocking(False)
            if s.family in (socket.AF_INET, socket.AF_INET6):
                s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)  # a peer that vanished ends the tunnel
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        while reads or any(waiting.values()):
            for s in (a, b):
                mask = (selectors.EVENT_READ if s in reads and len(waiting[other[s]]) < limit else 0) \
                    | (selectors.EVENT_WRITE if waiting[s] else 0)
                if mask != known[s]:
                    (sel.unregister(s) if not mask else sel.modify(s, mask) if known[s] else sel.register(s, mask))
                    known[s] = mask
            # what an SSLSocket has already decrypted does not wake the selector
            held = [s for s in reads if known[s] & selectors.EVENT_READ and isinstance(s, ssl.SSLSocket) and s.pending()]
            ready = {k.fileobj: m for k, m in sel.select(0 if held else None)}
            for s in held:
                ready[s] = ready.get(s, 0) | selectors.EVENT_READ
            for s, mask in ready.items():
                try:
                    if mask & selectors.EVENT_READ and s in reads:
                        data = s.recv(65536)
                        waiting[other[s]] += data
                        if not data:
                            reads.discard(s)
                    if waiting[s]:
                        del waiting[s][:s.send(waiting[s])]
                except (BlockingIOError, ssl.SSLWantReadError, ssl.SSLWantWriteError):
                    continue
                except OSError:  # one side is gone: so is the tunnel
                    return
            for s in (a, b):
                if other[s] not in reads and not waiting[s]:  # nothing more will come for s
                    if isinstance(s, ssl.SSLSocket):
                        return  # TLS has no half-open state worth keeping
                    try:
                        s.shutdown(socket.SHUT_WR)
                    except OSError:
                        return
