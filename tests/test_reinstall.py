"""A repeated `setup install` with nothing changed writes nothing and restarts nothing.

Throw-away HOME; on the systemd path a fake `systemctl` (helpers.fake_bin) records every call,
so the real user manager is never asked to do anything. A real proxy is started on a free port
(the first install's `ensure`) and stopped again by `setup uninstall` in tearDown.
"""
import json
import os
import shutil
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from helpers import ROOT, calls, changes, fake_bin, fake_home, free_port, run, snapshot, write  # noqa: E402

LENS = os.path.join(ROOT, "cc-token-lens")
READ_ONLY = {"show-environment", "is-enabled", "is-active", "show", "cat"}


class Reinstall(unittest.TestCase):
    maxDiff = None  # name every changed path

    def setUp(self):
        self.home, self.env = fake_home()
        self.port = free_port()
        self.bin = None
        write(os.path.join(self.home, ".claude", "settings.json"), '{"model": "opus"}\n')
        write(os.path.join(self.home, ".bashrc"), "alias ll='ls -l'\n")
        # runtime files the running proxy itself writes (log, pid) are not the install's
        self.skip = {os.path.join(self.home, ".claude", "cache"), os.path.join(self.home, ".cache"),
                     os.path.join(self.home, "AppData", "Local", "Microsoft")}  # PowerShell's start-up cache

    def tearDown(self):
        run([LENS, "setup", "uninstall"], self.env)  # stops the proxy the first install started
        shutil.rmtree(self.home, ignore_errors=True)
        if self.bin:
            shutil.rmtree(self.bin, ignore_errors=True)

    def install(self, *extra):
        r = run([LENS, "setup", "install", "--yes", "--port", str(self.port), *extra], self.env)
        return r, r.stdout + r.stderr

    def test_repeat_install_writes_nothing(self):
        r, out = self.install("--no-service")
        self.assertEqual(r.returncode, 0, out)
        before = snapshot(self.home, self.skip)
        r, out = self.install("--no-service")
        self.assertEqual(r.returncode, 0, out)
        self.assertEqual(changes(before, snapshot(self.home, self.skip)), [])  # no backup, no rewrite, no manifest save

    def test_an_install_of_an_older_version_gets_its_hook_commands_updated_in_place(self):
        """The lean flags came on 2026-12-24: a hook of ours is known by its script, so without this it kept the slow one."""
        self.install("--no-service")
        settings = os.path.join(self.home, ".claude", "settings.json")
        manifest = os.path.join(self.home, ".claude", "cc-token-lens", "install.json")
        now = {}
        for path in (settings, manifest):
            with open(path, encoding="utf-8") as f:
                now[path] = f.read()
            self.assertIn(" -S -s ", now[path])
            write(path, now[path].replace(" -S -s ", " "))
        r, out = self.install("--no-service")
        self.assertEqual(r.returncode, 0, out)
        for path, text in now.items():
            with open(path, encoding="utf-8") as f:
                self.assertEqual(json.loads(f.read()).get("hooks"), json.loads(text).get("hooks"))
                f.seek(0)
                self.assertEqual(f.read().count(" -S -s "), text.count(" -S -s "))

    @unittest.skipUnless(sys.platform.startswith("linux") and os.name != "nt", "systemd path, sh fakes")
    def test_repeat_install_leaves_a_running_unit_alone(self):
        r, out = self.install("--no-service", "--only", "proxy", "--link")  # starts a real proxy
        self.assertEqual(r.returncode, 0, out)
        self.bin, log, self.env = fake_bin(self.env, running=True)
        r, out = self.install("--only", "proxy", "--link")  # writes the unit: prints what to run
        self.assertEqual(r.returncode, 0, out)
        self.assertIn("systemctl --user daemon-reload", out)
        before, n = snapshot(self.home, self.skip), len(calls(log))
        r, out = self.install("--only", "proxy", "--link")
        self.assertEqual(r.returncode, 0, out)
        self.assertNotIn("systemctl --user", out)  # nothing left to run
        self.assertEqual(changes(before, snapshot(self.home, self.skip)), [])
        verbs = {c.split()[1] for c in calls(log)[n:]}
        self.assertEqual(verbs - READ_ONLY, set(), calls(log)[n:])  # no reload/enable/start/restart


if __name__ == "__main__":
    unittest.main()
