"""cc_strip_proxy when the way to the API dies (a Wi-Fi switch): notice it soon, and never leave the client waiting."""
import http.client
import os
import shutil
import socket
import ssl
import struct
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from helpers import FILES  # noqa: E402

sys.path.insert(0, FILES)
import cc_strip_ctl  # noqa: E402
import cc_strip_server as S  # noqa: E402


class DeadConnection(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.cert, key = os.path.join(self.dir, "cert.pem"), os.path.join(self.dir, "key.pem")
        cc_strip_ctl.new_cert(self.cert, key)
        self.server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.server_ctx.load_cert_chain(self.cert, key)
        self.trust = ssl.create_default_context(cafile=self.cert)
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(self.listener.close)
        self.accepted = []
        self.addCleanup(lambda: [s.close() for s in self.accepted])
        self.log = []
        for name, value in (("UPSTREAM_HOST", "127.0.0.1"), ("UPSTREAM_PORT", self.listener.getsockname()[1]),
                            ("_up_ctx", self.trust), ("_tls", threading.local()), ("_log", self.log.append)):
            p = mock.patch.object(S, name, value)
            p.start()
            self.addCleanup(p.stop)

    def upstream(self, serve):
        """A fake API: serve(raw socket) for each connection."""
        def loop():
            while True:
                try:
                    s = self.listener.accept()[0]
                except OSError:
                    return
                self.accepted.append(s)
                threading.Thread(target=serve, args=(s,), daemon=True).start()
        threading.Thread(target=loop, daemon=True).start()

    def client(self):
        srv = S.TLSServer(("127.0.0.1", 0), S.H, self.server_ctx)
        threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        c = http.client.HTTPSConnection("127.0.0.1", srv.server_address[1], context=self.trust, timeout=10)
        self.addCleanup(c.close)
        return c

    def test_api_connection_notices_a_dead_peer(self):
        self.upstream(lambda s: self.accepted.append(self.server_ctx.wrap_socket(s, server_side=True)))
        c = S._conn()
        c.connect()
        self.addCleanup(c.close)
        self.assertTrue(c.sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE))
        self.assertEqual(c.sock.gettimeout(), 600, "a slow answer on a live connection still gets its 10 minutes")
        if not sys.platform.startswith("linux"):
            return
        idle, every, count, unacked_ms = (c.sock.getsockopt(socket.IPPROTO_TCP, o) for o in (
            socket.TCP_KEEPIDLE, socket.TCP_KEEPINTVL, socket.TCP_KEEPCNT, socket.TCP_USER_TIMEOUT))
        self.assertLessEqual(idle + every * count, 30)
        self.assertEqual(unacked_ms, 30000)

    def test_hanging_handshake_is_given_up(self):
        self.upstream(lambda s: None)  # accepts, then says nothing
        with mock.patch.object(S, "CONNECT_S", 0.3, create=True):
            c = self.client()
            t0 = time.monotonic()
            c.request("GET", "/v1/models")
            self.assertEqual(c.getresponse().status, 502)
        self.assertLess(time.monotonic() - t0, 5)
        self.assertEqual(len(self.accepted), 2, "one reconnect")

    def test_api_gone_mid_answer_ends_the_client_connection(self):
        def serve(raw):
            s = self.server_ctx.wrap_socket(raw, server_side=True)
            self.accepted.append(s)
            s.recv(65536)
            s.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n"
                      b"5\r\nhello\r\n")
            time.sleep(0.3)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))  # close with a reset
            s.close()
        self.upstream(serve)
        c = self.client()
        c.request("GET", "/v1/stream")
        r = c.getresponse()
        self.assertEqual(r.read1(100), b"hello")
        t0 = time.monotonic()
        with self.assertRaises((http.client.IncompleteRead, ConnectionError, ssl.SSLError)):
            r.read()  # TimeoutError here = left waiting
        self.assertLess(time.monotonic() - t0, 5)


if __name__ == "__main__":
    unittest.main()
