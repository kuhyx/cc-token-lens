"""cc_strip_proxy: the TLS server and the request handler that forwards to the API."""

import gzip
import http.client
import json
import os
import re
import socket
import socketserver
import ssl
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cc_strip_connect
from cc_strip_conf import (CACHE_DIR, DUMP, STRIPPED_LOG, UPSTREAM, UPSTREAM_CAFILE, UPSTREAM_HOST,
    UPSTREAM_PORT)
from cc_strip_rules import defer_tools, strip_messages, strip_system, strip_tools
from cc_strip_specs import TOOL_SPECS


HOP = {"host", "content-length", "connection", "keep-alive", "transfer-encoding",
       "proxy-connection", "te", "trailer", "upgrade", "accept-encoding"}


MSG_ID_RE = re.compile(rb'"id"\s*:\s*"(msg_[A-Za-z0-9_-]+)"')


# --------------------------------------------------------------------------
# proxy
# --------------------------------------------------------------------------
_tls = threading.local()


_up_ctx = ssl.create_default_context()


if UPSTREAM_CAFILE:
    _up_ctx.load_verify_locations(UPSTREAM_CAFILE)


_log_lock = threading.Lock()


def _log(line):
    if sys.stderr is not None:
        print(line, file=sys.stderr, flush=True)  # -> journald / terminal / log file of the spawner
        return
    try:  # pythonw: no stderr
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(os.path.join(CACHE_DIR, "proxy.log"), "a") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")
    except OSError:
        pass


def _record(msg_id, st):
    with _log_lock:
        os.makedirs(os.path.dirname(STRIPPED_LOG), exist_ok=True)
        with open(STRIPPED_LOG, "a") as f:
            f.write(f"{msg_id} " + " ".join(f"{k}={v}" for k, v in st.items()) + "\n")


PENDING_FILE = os.path.join(CACHE_DIR, "pending.json")


# Never cleared by the proxy: one JSON line {"first_seen", "tool", "text"} per distinct piece ever
# sent unshortened. pending.json only reflects the latest request, so a piece Claude Code sends in
# some requests only (e.g. a parameter behind a mode or flag) can vanish from it before anyone
# looks; this log keeps it. Delete the file to start over.
PENDING_LOG = os.path.join(CACHE_DIR, "pending.log")


def _append_pending_log(unmatched):
    """Add the (tool, text) pairs not yet in pending.log. Caller holds _log_lock."""
    seen = set()
    try:
        with open(PENDING_LOG) as f:
            for line in f:
                try:
                    e = json.loads(line)
                    seen.add((e.get("tool"), e.get("text")))
                except ValueError:
                    pass
    except OSError:
        pass
    new = sorted(set(unmatched) - seen)
    if not new:
        return
    ts = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    os.makedirs(os.path.dirname(PENDING_LOG), exist_ok=True)
    with open(PENDING_LOG, "a") as f:
        for tool, text in new:
            f.write(json.dumps({"first_seen": ts, "tool": tool, "text": text}, ensure_ascii=False) + "\n")


def _update_pending(present, unmatched):
    """pending.json = {tool: [texts sent unshortened]} for the TOOL_SPECS tools of the latest
    request that carried them. Read by ~/.claude/hooks/cc_strip_pending.py, which tells the
    model (and so the user) about it. Tools fixed in TOOL_SPECS drop out on the next request.
    Every distinct piece is also kept in pending.log (see PENDING_LOG)."""
    by_tool = {t: sorted({x for n, x in unmatched if n == t}) for t in present}
    with _log_lock:
        if unmatched:
            try:
                _append_pending_log(unmatched)
            except OSError as e:
                _log(f"cannot write {PENDING_LOG}: {e}")
        try:
            with open(PENDING_FILE) as f:
                cur = json.load(f)
        except (OSError, ValueError):
            cur = {}
        new = {**cur, **by_tool}
        new = {k: v for k, v in new.items() if v}
        if new == cur:
            return
        os.makedirs(os.path.dirname(PENDING_FILE), exist_ok=True)
        tmp = PENDING_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(new, f, ensure_ascii=False, indent=1)
        os.replace(tmp, PENDING_FILE)
    if new:
        _log(f"tool text sent unshortened: {sum(map(len, new.values()))} piece(s), see {PENDING_FILE} "
             f"(all ever seen: {PENDING_LOG})")


CONNECT_S = 30
# After a Wi-Fi switch the old connection looks open but is dead. The client only sees 127.0.0.1, so notice it here,
# within 30 s: keepalive while waiting for an answer, TCP_USER_TIMEOUT (Linux) while sending.
DEAD_PEER = (("TCP_KEEPIDLE", 15), ("TCP_KEEPINTVL", 5), ("TCP_KEEPCNT", 3), ("TCP_USER_TIMEOUT", 30000))


class _Upstream(http.client.HTTPSConnection):
    def connect(self):
        self.timeout = CONNECT_S  # TCP connect and TLS handshake
        super().connect()
        self.sock.settimeout(600)  # a slow answer is fine
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        for name, value in DEAD_PEER:
            if hasattr(socket, name):
                self.sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, name), value)


def _conn():
    c = getattr(_tls, "c", None)
    if c is None:
        c = _tls.c = _Upstream(UPSTREAM_HOST, UPSTREAM_PORT, context=_up_ctx)
    return c


def _plain(data, encoding):
    """A request body as JSON text; Claude Code packs large ones when it sees no proxy. Raises on an unknown packing."""
    if encoding in ("", "identity"):
        return data
    if encoding == "gzip":
        return gzip.decompress(data)
    raise ValueError(f"request body packed with {encoding}")


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _proxy(self):
        if self.path == "/__cc_strip_health":  # answered locally (wrapper + watchdog)
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")
            return
        if self.headers.get("Upgrade"):
            self._splice()
            return
        data = self._body()
        st, drop = None, HOP
        messages = self.command == "POST" and self.path.split("?")[0].endswith("/v1/messages")
        if messages and data:
            try:
                body = json.loads(_plain(data, (self.headers.get("Content-Encoding") or "").strip().lower()))
                names = {t.get("name") for t in body["tools"] if isinstance(t, dict)} if "tools" in body else None
                body["messages"], st = strip_messages(body.get("messages", []), tool_names=names)
                if "tools" in body:
                    unmatched = []
                    body["tools"], tst = strip_tools(body["tools"], unmatched)
                    st.update(tst)
                    present = {t.get("name") for t in body["tools"] if isinstance(t, dict)} & TOOL_SPECS.keys()
                    _update_pending(present, unmatched)
                if "system" in body:
                    body["system"], sst = strip_system(body["system"])
                    st.update(sst)
                if "tools" in body:  # after strip_system, which says whether the wrapper started the session
                    body["tools"], body["messages"], dst = defer_tools(body["tools"], body["messages"], 1)  # every session as the wrapper's: same request everywhere
                    st.update(dst)
                new = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
                if DUMP:
                    os.makedirs(DUMP, exist_ok=True)
                    ts = time.time_ns()
                    open(f"{DUMP}/{ts}-in.json", "wb").write(data)
                    open(f"{DUMP}/{ts}-out.json", "wb").write(new)
                data, drop = new, HOP | {"content-encoding"}
                if not any(st.values()):
                    st = None
            except Exception as e:  # never block a request
                st = None
                _log(f"passthrough ({type(e).__name__}: {e})")
        hdrs = {k: v for k, v in self.headers.items() if k.lower() not in drop}
        hdrs["Host"] = UPSTREAM if UPSTREAM_PORT != 443 else UPSTREAM_HOST
        if data or self.command in ("POST", "PUT", "PATCH"):
            hdrs["Content-Length"] = str(len(data))
        hdrs["Accept-Encoding"] = "identity" if messages else (  # so the response msg_id can be read
            self.headers.get("Accept-Encoding") or "identity")
        for attempt in (0, 1):
            try:
                c = _conn()
                c.request(self.command, self.path, body=data, headers=hdrs)
                r = c.getresponse()
                break
            except (http.client.HTTPException, OSError) as e:
                _tls.c = None  # stale keep-alive connection: reconnect once
                if attempt:
                    _log(f"upstream error: {type(e).__name__}: {e}")
                    self.send_error(502, "cc_strip_proxy: upstream unreachable")
                    return
        try:
            self.send_response(r.status, r.reason)
            bare = self.command == "HEAD" or r.status in (204, 304)  # by definition without a body
            for k, v in r.getheaders():
                if k.lower() not in HOP or (bare and k.lower() == "content-length"):
                    self.send_header(k, v)
            if bare:
                self.end_headers()
                r.read()
                return
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            head = b""
            while True:
                chunk = r.read1(65536)
                if not chunk:
                    break
                if st is not None and len(head) < 8192:
                    head += chunk
                    m = MSG_ID_RE.search(head)
                    if m:
                        _record(m.group(1).decode(), st)
                        st = None
                self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError, OSError):
            _tls.c = None  # client or API went away mid-stream: drop the half-read upstream conn
            self.close_connection = True  # and the client's, or it waits for the rest forever
            try:
                c.close()
            except Exception:
                pass

    def _body(self):
        if "chunked" not in (self.headers.get("Transfer-Encoding") or "").lower():
            n = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(n) if n else b""
        parts = []
        while size := int(self.rfile.readline(1024).split(b";")[0], 16):
            parts.append(self.rfile.read(size))
            self.rfile.readline(8)
        while self.rfile.readline(65536).strip():  # trailers
            pass
        return b"".join(parts)

    def _splice(self):
        """A websocket (Remote Control): the request as it came, then bytes both ways."""
        self.close_connection = True
        try:
            far = _up_ctx.wrap_socket(socket.create_connection((UPSTREAM_HOST, UPSTREAM_PORT), timeout=30),
                                      server_hostname=UPSTREAM_HOST)
            head = f"{self.command} {self.path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in self.headers.items())
            far.sendall(head.encode("latin-1") + b"\r\n" + self._body())
        except OSError as e:
            _log(f"upstream error: {type(e).__name__}: {e}")
            self.send_error(502, "cc_strip_proxy: upstream unreachable")
            return
        cc_strip_connect.pump(self.connection, far)

    def _counted(self):
        with _inflight_lock:
            _inflight[0] += 1
        try:
            self._proxy()
        finally:
            self.close_connection |= _draining.is_set()  # the client's next request goes to the new process
            with _inflight_lock:
                _inflight[0] -= 1

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = _counted


_inflight = [0]  # requests being handled; the reloader waits for 0


_inflight_lock = threading.Lock()


_draining = threading.Event()  # another process took over: finish what runs here, take nothing new


class TLSServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, handler, ctx, listen_fd=None, api_ctx=None):
        self._ctx, self._api_ctx = ctx, api_ctx
        if listen_fd is None:
            super().__init__(addr, handler)
        else:  # socket handed over by the previous process (reload)
            super().__init__(addr, handler, bind_and_activate=False)
            self.socket.close()
            self.socket = socket.socket(fileno=listen_fd)
            os.set_inheritable(listen_fd, False)
            self.server_address = self.socket.getsockname()

    def server_bind(self):
        # HTTPServer.server_bind resolves socket.getfqdn(host): a reverse DNS lookup of
        # 127.0.0.1 that hangs for a long time on macOS. The name is never used here.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "localhost", self.server_address[1]

    def finish_request(self, sock, addr):
        """In the connection's own thread: which way in (cc_strip_connect.py), TLS, then the handler."""
        sock.settimeout(30)
        first = sock.recv(1, socket.MSG_PEEK)
        if not first:
            return
        by_connect = first != b"\x16"  # not a TLS hello
        if by_connect:
            with _inflight_lock:
                _inflight[0] += 1  # a tunnel counts as a request: a reload lets it finish
            try:
                if not cc_strip_connect.answer(sock, self._api_ctx is not None, (UPSTREAM_HOST, UPSTREAM_PORT), _log):
                    return
            finally:
                with _inflight_lock:
                    _inflight[0] -= 1
        try:
            s = (self._api_ctx if by_connect else self._ctx).wrap_socket(sock, server_side=True)
        except OSError:
            # Claude Code sends no TLS alert when it does not trust our certificate, it just drops the connection
            if by_connect:
                cc_strip_connect.refused()
            raise
        s.settimeout(None)
        try:
            self.RequestHandlerClass(s, addr, self)
        finally:
            self.shutdown_request(s)

    def handle_error(self, request, client_address):  # bad handshakes etc.: log one line, keep serving
        _log(f"client error from {client_address}: {sys.exc_info()[1]!r}")
