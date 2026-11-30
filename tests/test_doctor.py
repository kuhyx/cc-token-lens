"""`cc_strip_ctl.py doctor` against a fake `systemctl cat`, and the proxy without cc_strip_ctl.

Every test runs in a throw-away HOME; `systemctl` is a fake first on PATH that only prints a
unit, so the real user manager is never asked anything.
"""
import importlib.util
import os
import shutil
import subprocess
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from helpers import FILES, fake_bin, fake_home, free_port, run, write  # noqa: E402

CTL = os.path.join(FILES, "cc_strip_ctl.py")
LINUX = sys.platform.startswith("linux")


UNIT = """# {home}/.config/systemd/user/cc-strip-proxy.service
[Unit]
Description=x

[Service]
Type=notify
ExecStart="{python}" -I "{proxy}"
Restart=always
{extra}
"""


@unittest.skipUnless(LINUX, "doctor reads systemd units on Linux")
class Doctor(unittest.TestCase):
    def setUp(self):
        self.home, self.env = fake_home()
        self.bins = []

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)
        for b in self.bins:
            shutil.rmtree(b, ignore_errors=True)

    def doctor(self, extra="", proxy=None):
        text = UNIT.format(home=self.home, python=sys.executable, proxy=proxy or os.path.join(FILES, "cc_strip_proxy.py"),
                           extra=extra)
        b, _log, env = fake_bin(self.env, text)
        self.bins.append(b)
        return run([CTL, "doctor"], env)

    def test_clean_unit_passes(self):
        r = self.doctor()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("loads cc_strip_ctl when run as", r.stdout)

    def test_flags_a_missing_execstartpre_target(self):
        conf = f"{self.home}/.config/systemd/user/cc-strip-proxy.service.d/cert.conf"
        r = self.doctor(f"\n# {conf}\n[Service]\nExecStartPre=%h/.claude/scripts/cc_strip_cert.sh\n")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn(f"PROBLEM  ExecStartPre= in {conf}: {self.home}/.claude/scripts/cc_strip_cert.sh does not exist",
                      r.stdout)
        self.assertIn("journalctl --user -u cc-strip-proxy.service", r.stdout)

    def test_flags_a_non_executable_target_and_honours_resets(self):
        script = os.path.join(self.home, ".claude", "scripts", "pre.sh")
        write(script, "#!/bin/sh\n", 0o644)
        r = self.doctor("ExecStartPre=-%h/.claude/scripts/gone.sh\nExecStartPre=\nExecStartPre=%h/.claude/scripts/pre.sh\n")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn(f"{script} is not executable", r.stdout)
        self.assertNotIn("gone.sh", r.stdout)  # emptied by `ExecStartPre=`

    def test_flags_a_proxy_that_cannot_load_cc_strip_ctl(self):
        d = os.path.join(self.home, "lonely")
        os.makedirs(d)
        for n in ("cc_strip_proxy", "cc_strip_conf", "cc_strip_rules", "cc_strip_specs", "cc_strip_server"):
            shutil.copy(os.path.join(FILES, n + ".py"), d)
        r = self.doctor(proxy=os.path.join(d, "cc_strip_proxy.py"))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("does not load cc_strip_ctl.py from its folder", r.stdout)


class ProxyWithoutCtl(unittest.TestCase):
    def test_logs_loudly_and_still_serves(self):
        home, env = fake_home()
        try:
            d = os.path.join(home, "scripts")
            os.makedirs(d)
            for n in ("cc_strip_proxy", "cc_strip_conf", "cc_strip_rules", "cc_strip_specs", "cc_strip_server"):
                shutil.copy(os.path.join(FILES, n + ".py"), d)
            cert_dir = os.path.join(home, "certs")
            os.makedirs(cert_dir)
            spec = importlib.util.spec_from_file_location("ctl_for_test", CTL)
            ctl = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(ctl)
            ctl.new_cert(os.path.join(cert_dir, "cert.pem"), os.path.join(cert_dir, "key.pem"))
            env = dict(env, CC_STRIP_PORT=str(free_port()), CC_STRIP_CERT_DIR=cert_dir)
            env.pop("JOURNAL_STREAM", None)
            p = subprocess.Popen([sys.executable, "-I", os.path.join(d, "cc_strip_proxy.py")], env=env,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
            try:
                lines, deadline = [], time.time() + 30
                while time.time() < deadline:
                    line = p.stderr.readline()
                    if not line:
                        break
                    lines.append(line)
                    if "cc_strip_proxy on https://" in line:
                        break
            finally:
                p.kill()
                p.wait()
                p.stderr.close()
            out = "".join(lines)
            self.assertIn(f"ERROR: {os.path.join(d, 'cc_strip_ctl.py')} is missing", out)
            self.assertIn("will NOT be created or renewed", out)
            self.assertIn("cc_strip_proxy on https://", out)  # serves with the cert it has
            self.assertNotIn("<3>", out)  # priority prefix only when stderr is the journal
        finally:
            shutil.rmtree(home, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
