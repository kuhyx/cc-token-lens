"""cc_strip_proxy as Claude Code's HTTPS_PROXY (cc_strip_connect.py): the way in that Remote Control accepts."""
import base64
import gzip
import http.server
import json
import os
import select
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
import unittest

from helpers import FILES, fake_home, free_port
from test_proxy import ENV_MSG, load

API = "api.anthropic.com"
BODY = {"model": "m", "messages": [ENV_MSG, {"role": "user", "content": "hello"}]}


class Up(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    seen = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        self.seen.append((dict(self.headers.items()), self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Length", "77")
        self.end_headers()

    def do_GET(self):
        if not self.headers.get("Upgrade"):
            self.send_response(204)
            self.end_headers()
            return
        self.close_connection = True
        self.wfile.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
        while data := self.connection.recv(65536):  # an echo
            self.connection.sendall(data)


class Connect(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home, env = fake_home()
        cls.up_cert, key = (os.path.join(cls.home, "upstream", n) for n in ("cert.pem", "key.pem"))
        load("cc_strip_ctl").new_cert(cls.up_cert, key)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cls.up_cert, key)
        cls.up = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Up)
        cls.up.daemon_threads = True
        cls.up.socket = ctx.wrap_socket(cls.up.socket, server_side=True)
        threading.Thread(target=cls.up.serve_forever, daemon=True).start()
        cls.up_port, cls.port = cls.up.server_address[1], free_port()
        cls.log = open(os.path.join(cls.home, "log"), "w+")
        cls.proc = subprocess.Popen(
            [sys.executable, "-I", os.path.join(FILES, "cc_strip_proxy.py")], stdout=cls.log, stderr=cls.log,
            env=dict(env, CC_STRIP_PORT=str(cls.port), CC_STRIP_UPSTREAM=f"127.0.0.1:{cls.up_port}",
                     CC_STRIP_UPSTREAM_CAFILE=cls.up_cert))
        cls.trust = os.path.join(cls.home, ".claude", "cc_strip_proxy", "trust.pem")
        for _ in range(200):
            try:
                socket.create_connection(("127.0.0.1", cls.port)).close()
                return
            except OSError:
                time.sleep(0.1)
        raise AssertionError("proxy never listened")

    @classmethod
    def tearDownClass(cls):
        cls.proc.kill()
        cls.proc.wait()
        cls.log.close()
        cls.up.shutdown()
        cls.up.server_close()
        shutil.rmtree(cls.home, ignore_errors=True)

    def raw(self, line):
        """Send one request head; (status, socket)."""
        s = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        self.addCleanup(s.close)
        s.sendall(line.encode() + b"\r\nHost: x\r\n\r\n")
        head = b""
        while not head.endswith(b"\r\n\r\n"):
            byte = s.recv(1)
            if not byte:
                break
            head += byte
        return int(head.split()[1]), s

    def tls(self, target=f"{API}:443", ca=None, name=API):
        status, s = self.raw(f"CONNECT {target} HTTP/1.1")
        self.assertEqual(status, 200)
        ctx = ssl.create_default_context(cafile=ca or self.trust)
        ctx.check_hostname = name is not None
        t = ctx.wrap_socket(s, server_hostname=name)
        self.addCleanup(t.close)
        return t

    def talk(self, t, data):
        """Send a request that asks to close; everything that comes back."""
        t.sendall(data)
        out = b""
        while chunk := t.recv(65536):
            out += chunk
        return out

    def post(self, t, extra, body):
        got = self.talk(t, f"POST /v1/messages HTTP/1.1\r\nHost: {API}\r\nConnection: close\r\n{extra}\r\n".encode() + body)
        self.assertTrue(got.startswith(b"HTTP/1.1 200"), got[:200])
        headers, sent = Up.seen.pop()
        self.assertNotIn("# Environment", sent.decode())
        self.assertIn("hello", json.dumps(json.loads(sent)["messages"]))
        return {k.lower(): v for k, v in headers.items()}

    def test_api_requests_are_shortened_however_the_body_is_packed(self):
        body = json.dumps(BODY).encode()
        packed = gzip.compress(body)
        self.post(self.tls(), f"Content-Length: {len(body)}\r\n", body)
        headers = self.post(self.tls(), f"Content-Encoding: gzip\r\nContent-Length: {len(packed)}\r\n", packed)
        self.assertNotIn("content-encoding", headers)
        chunks = b"".join(b"%x\r\n%s\r\n" % (len(c), c) for c in (body[:50], body[50:]))
        headers = self.post(self.tls(), "Transfer-Encoding: chunked\r\n", chunks + b"0\r\n\r\n")
        self.assertNotIn("transfer-encoding", headers)

    def test_answers_without_a_body_get_no_chunks(self):
        got = self.talk(self.tls(), f"GET /x HTTP/1.1\r\nHost: {API}\r\nConnection: close\r\n\r\n".encode())
        self.assertTrue(got.startswith(b"HTTP/1.1 204") and got.endswith(b"\r\n\r\n"), got)
        self.assertNotIn(b"chunked", got)
        got = self.talk(self.tls(), f"HEAD /x HTTP/1.1\r\nHost: {API}\r\nConnection: close\r\n\r\n".encode())
        self.assertIn(b"Content-Length: 77", got)
        self.assertTrue(got.endswith(b"\r\n\r\n"), got)

    def test_websocket_bytes_go_both_ways(self):
        t = self.tls()
        key = base64.b64encode(b"0" * 16).decode()
        t.sendall(f"GET /ws HTTP/1.1\r\nHost: {API}\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n"
                  f"Sec-WebSocket-Key: {key}\r\n\r\n".encode())
        got = b""
        while b"\r\n\r\n" not in got:
            got += t.recv(4096)
        self.assertTrue(got.startswith(b"HTTP/1.1 101"), got)
        big = os.urandom(3_000_000)  # more than one pump buffer
        back, left = b"", memoryview(big)
        t.setblocking(False)  # one thread for both ways: an SSLSocket is not safe in two
        end = time.monotonic() + 60
        while len(back) < len(big) and time.monotonic() < end:
            idle = True
            try:
                if left:
                    left, idle = left[t.send(left[:65536]):], False
            except (ssl.SSLWantReadError, ssl.SSLWantWriteError):
                pass
            try:
                back, idle = back + t.recv(1 << 20), False
            except (ssl.SSLWantReadError, ssl.SSLWantWriteError):
                pass
            if idle:
                select.select([t], [t] if left else [], [], 0.05)
        self.assertEqual(back, big)

    def test_other_hosts_are_a_blind_tunnel(self):
        t = self.tls(f"127.0.0.1:{self.up_port}", self.up_cert, None)  # the far side's own cert
        got = self.talk(t, b"GET /x HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        self.assertTrue(got.startswith(b"HTTP/1.1 204"), got)

    def test_a_client_that_does_not_trust_our_cert_gets_through_on_its_next_try(self):
        with self.assertRaises(ssl.SSLError):
            self.tls(ca=self.up_cert, name=None)
        time.sleep(0.3)
        got = self.talk(self.tls(ca=self.up_cert, name=None), b"GET /x HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        self.assertTrue(got.startswith(b"HTTP/1.1 204"), got)
        self.tls()  # used up: the next client is shortened again
        self.log.seek(0)
        self.assertIn("does not trust api-cert.pem", self.log.read())

    def test_claude_code_refuses_the_cert_without_a_tls_alert(self):
        """Seen 2026-12-24 (2.1.358): it reports UNABLE_TO_VERIFY_LEAF_SIGNATURE and just drops the connection."""
        for linger in (struct.pack("ii", 1, 0), struct.pack("ii", 0, 0)):  # a reset, a plain close
            with self.subTest(linger=linger):
                status, s = self.raw(f"CONNECT {API}:443 HTTP/1.1")
                self.assertEqual(status, 200)
                out = ssl.MemoryBIO()
                hello = ssl.create_default_context().wrap_bio(ssl.MemoryBIO(), out, server_hostname=API)
                with self.assertRaises(ssl.SSLWantReadError):
                    hello.do_handshake()
                s.sendall(out.read())
                self.assertTrue(s.recv(65536))  # the certificate, and no answer to it
                s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
                s.close()
                time.sleep(0.3)
                got = self.talk(self.tls(ca=self.up_cert, name=None),
                                b"GET /x HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
                self.assertTrue(got.startswith(b"HTTP/1.1 204"), got)
        self.tls()  # used up

    def test_what_is_no_tunnel_is_refused(self):
        self.assertEqual(self.raw("GET http://example.com/ HTTP/1.1")[0], 405)
        self.assertEqual(self.raw(f"CONNECT 127.0.0.1:{free_port()} HTTP/1.1")[0], 502)

    def test_the_older_way_in_still_works(self):
        ctx = ssl.create_default_context(cafile=self.trust)
        with ctx.wrap_socket(socket.create_connection(("127.0.0.1", self.port)), server_hostname="127.0.0.1") as t:
            body = json.dumps(BODY).encode()
            self.post(t, f"Content-Length: {len(body)}\r\n", body)


if __name__ == "__main__":
    unittest.main()
