"""The proxy's systemd notifications, against a fake NOTIFY_SOCKET (no systemd involved).

* READY=1, then WATCHDOG=1 at once and while its own health endpoint answers; once it has
  answered for HEALTHY_RESET_SECS (shortened through CC_STRIP_HEALTHY_RESET_SECS), exactly
  one RESTART_RESET=1, so the unit's restart backoff starts again at RestartSec.
* A hot reload must not starve the watchdog (2026-11-30: five quick reloads left 30 s
  without a ping; systemd killed the proxy mid-request): the old process notifies while it
  hands over, the new one pings at once instead of after a full interval.
"""
import glob
import http.client
import http.server
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from helpers import FILES, fake_home, free_port  # noqa: E402

RESET_AFTER = 1.5


@unittest.skipUnless(sys.platform.startswith("linux"), "sd_notify is systemd (Linux) only")
class Watchdog(unittest.TestCase):
    def start(self, **env_extra):
        """Start a copy of the proxy (all cc_strip_*.py) with NOTIFY_SOCKET; (its folder, recv())."""
        home, env = fake_home()
        self.addCleanup(shutil.rmtree, home, True)
        d = os.path.join(home, "scripts")
        os.makedirs(d)
        for f in glob.glob(os.path.join(FILES, "cc_strip_*.py")):
            shutil.copy(f, d)
        sock_dir = tempfile.mkdtemp(prefix="sdn", dir="/tmp")  # short: AF_UNIX paths max ~107 bytes
        self.addCleanup(shutil.rmtree, sock_dir, True)
        addr = os.path.join(sock_dir, "notify")
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.addCleanup(sock.close)
        sock.bind(addr)
        sock.settimeout(0.1)
        env = dict(env, NOTIFY_SOCKET=addr, CC_STRIP_PORT=str(free_port()),
                   CC_STRIP_CERT_DIR=os.path.join(home, "certs"), **env_extra)
        env.pop("JOURNAL_STREAM", None)
        if "WATCHDOG_USEC" not in env_extra:
            env.pop("WATCHDOG_USEC", None)
        t0 = time.time()
        self.log = os.path.join(home, "proxy.log")  # its stderr: shown when a test fails
        with open(self.log, "wb") as err:
            p = subprocess.Popen([sys.executable, "-I", os.path.join(d, "cc_strip_proxy.py")], env=env,
                                 stdout=subprocess.DEVNULL, stderr=err)
        self.proc, self.port = p, int(env["CC_STRIP_PORT"])
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        self.addCleanup(subprocess.run, ["pkill", "-9", "-f", os.path.join(d, "cc_strip_proxy.py")])  # after a reload: a new pid

        def recv(msgs, until, deadline=30):
            """Append (seconds since start, message) to msgs until until(msgs) or deadline."""
            end = time.time() + deadline
            while time.time() < end and not until(msgs):
                try:
                    msgs.append((time.time() - t0, sock.recv(256).decode()))
                except socket.timeout:
                    pass
            return msgs
        return d, recv

    def test_ready_watchdog_then_one_restart_reset_after_a_healthy_spell(self):
        _d, recv = self.start(WATCHDOG_USEC="300000", CC_STRIP_HEALTHY_RESET_SECS=str(RESET_AFTER))
        resets = lambda m: [t for t, x in m if x == "RESTART_RESET=1"]  # noqa: E731
        msgs = recv([], lambda m: bool(resets(m)) and m[-1][0] > resets(m)[0] + 1.5)  # room for a 2nd
        kinds = [m for _t, m in msgs]
        self.assertEqual(kinds[:1], ["READY=1"])
        self.assertGreaterEqual(kinds.count("WATCHDOG=1"), 3)
        self.assertEqual(kinds.count("RESTART_RESET=1"), 1, kinds)
        i = kinds.index("RESTART_RESET=1")
        self.assertEqual(kinds[i - 1], "WATCHDOG=1")  # only right after a health ping that answered
        self.assertGreaterEqual(msgs[i][0], RESET_AFTER)
        self.assertIn("WATCHDOG=1", kinds[i + 1:])  # pings go on after the reset

    def test_no_watchdog_usec_sends_no_pings(self):
        # outside systemd's watchdog (WatchdogSec unset) the thread must stay quiet
        _d, recv = self.start(CC_STRIP_HEALTHY_RESET_SECS="0")
        msgs = recv([], lambda m: bool(m))
        recv(msgs, lambda m: False, deadline=1.5)
        self.assertEqual([x for _t, x in msgs], ["READY=1"])

    def test_a_reload_keeps_the_watchdog_fed(self):
        interval = 10  # WatchdogSec=30 as in the unit: a ping every 10 s
        d, recv = self.start(WATCHDOG_USEC=str(interval * 3 * 10**6))
        ready = lambda m: [t for t, x in m if x == "READY=1"]  # noqa: E731
        msgs = recv([], lambda m: len(ready(m)) == 1 and m[-1][1] == "WATCHDOG=1")
        self.assertEqual([x for _t, x in msgs][:2], ["READY=1", "WATCHDOG=1"], msgs)
        self.assertLess(msgs[1][0] - msgs[0][0], 2, "first ping must not wait a full interval")
        touched = msgs[-1][0]
        with open(os.path.join(d, "cc_strip_conf.py"), "a") as f:
            f.write("\n# touched: reload\n")
        recv(msgs, lambda m: len(ready(m)) == 2 and m[-1][0] > ready(m)[1] + 2)
        r2 = ready(msgs)
        if len(r2) != 2:
            with open(self.log, errors="replace") as f:
                self.fail(f"no reload seen: {msgs}\nproxy stderr:\n{f.read()[-3000:]}")
        between = [t for t, x in msgs if x == "WATCHDOG=1" and touched < t < r2[1]]
        after = [t for t, x in msgs if x == "WATCHDOG=1" and t > r2[1]]
        self.assertTrue(between, f"old process sent no WATCHDOG=1 while reloading: {msgs}")
        self.assertTrue(after and after[0] - r2[1] < 2, f"new process did not ping at once: {msgs}")
        pings = [t for t, x in msgs if x == "WATCHDOG=1"]
        self.assertLess(max(b - a for a, b in zip(pings, pings[1:])), interval + 1, msgs)

    def test_a_reload_takes_over_at_once_and_an_open_stream_goes_on(self):
        """kuhy's sessions stream all the time: a reload must neither wait for them nor cut them."""
        release = threading.Event()

        class Slow(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "10")
                self.end_headers()
                self.wfile.write(b"first")
                self.wfile.flush()
                release.wait(60)
                self.wfile.write(b" last")

            def log_message(self, *a):
                pass
        certs = tempfile.mkdtemp(prefix="cctl-up-")
        self.addCleanup(shutil.rmtree, certs, True)
        subprocess.run([sys.executable, os.path.join(FILES, "cc_strip_ctl.py"), "cert"], check=False, capture_output=True,
                       env=dict(os.environ, CC_STRIP_CERT_DIR=certs))
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(os.path.join(certs, "cert.pem"), os.path.join(certs, "key.pem"))
        up = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Slow)
        up.socket = ctx.wrap_socket(up.socket, server_side=True)
        self.addCleanup(up.server_close)
        self.addCleanup(up.shutdown)
        self.addCleanup(release.set)
        threading.Thread(target=up.serve_forever, daemon=True).start()
        d, recv = self.start(CC_STRIP_UPSTREAM=f"127.0.0.1:{up.server_address[1]}",
                             CC_STRIP_UPSTREAM_CAFILE=os.path.join(certs, "cert.pem"))
        msgs = recv([], lambda m: "READY=1" in [x for _t, x in m])

        def get(path):
            c = http.client.HTTPSConnection("127.0.0.1", self.port, context=ssl._create_unverified_context(), timeout=30)
            c.request("GET", path)
            return c.getresponse()
        stream = get("/slow")
        self.assertEqual(stream.read(5), b"first")
        with open(os.path.join(d, "cc_strip_conf.py"), "a") as f:
            f.write("\n# touched: reload\n")
        recv(msgs, lambda m: len([1 for _t, x in m if x == "READY=1"]) == 2, 20)
        new = [int(x[8:]) for _t, x in msgs if x.startswith("MAINPID=")]
        self.assertEqual([x for _t, x in msgs][-2:], [f"MAINPID={new[0]}" if new else "", "READY=1"], msgs)
        self.assertEqual(get("/__cc_strip_health").read(), b"ok", "the new process answers")
        self.assertIsNone(self.proc.poll(), "the old one still has a stream")
        release.set()
        self.assertEqual(stream.read(), b" last", "the stream was not cut")
        self.assertEqual(self.proc.wait(15), 0, "then the old one ends")
        self.assertEqual(get("/__cc_strip_health").read(), b"ok")


if __name__ == "__main__":
    unittest.main()
