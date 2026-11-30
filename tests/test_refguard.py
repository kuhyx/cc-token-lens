"""Deploy safety: install/uninstall stop before changing anything when they would break a
reference or a foreign drop-in (doctor and the proxy without cc_strip_ctl: test_doctor.py).

Every test runs in a throw-away HOME. Tests that let install reach systemd put a fake
`systemctl` first on PATH (it only records its arguments), so the real user manager is never
asked to reload, enable, start or restart anything.
"""
import hashlib
import os
import shutil
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from helpers import FILES, ROOT, fake_bin, fake_home, free_port, run, write  # noqa: E402

LENS = os.path.join(ROOT, "cc-token-lens")
CTL = os.path.join(FILES, "cc_strip_ctl.py")
POSIX = os.name != "nt"
LINUX = sys.platform.startswith("linux")


def snapshot(root):
    """Every path under root: kind, link target or content hash, mode."""
    out = {}
    for d, dirs, files in os.walk(root):
        for n in dirs + files:
            p = os.path.join(d, n)
            if os.path.islink(p):
                out[p] = ("link", os.readlink(p))
            elif os.path.isfile(p):
                with open(p, "rb") as f:
                    out[p] = ("file", hashlib.sha256(f.read()).hexdigest(), os.stat(p).st_mode)
            else:
                out[p] = ("dir",)
    return out


def calls(log):
    try:
        with open(log) as f:
            return f.read().splitlines()
    except OSError:
        return []


@unittest.skipUnless(POSIX, "fake systemctl/crontab are sh scripts")
class InstallGuard(unittest.TestCase):
    def setUp(self):
        self.home, env = fake_home()
        self.port = free_port()
        self.bin, self.log, self.env = fake_bin(env)
        self.scripts = os.path.join(self.home, ".claude", "scripts")
        self.unit_dir = os.path.join(self.home, ".config", "systemd", "user")

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)
        shutil.rmtree(self.bin, ignore_errors=True)

    def lens(self, *args):
        return run([LENS, "setup", *args, "--port", str(self.port)] if args[0] == "install" else
                   [LENS, "setup", *args], self.env)

    def test_install_aborts_with_nothing_changed_when_a_replaced_file_is_referenced(self):
        # an earlier copy install left a regular file; --link would turn it into a symlink
        shutil.copyfile(CTL, os.path.join(self.scripts, "cc_strip_ctl.py")) if os.makedirs(self.scripts) is None else None
        zsh = os.path.join(self.home, ".oh-my-zsh", "custom", "mine.zsh")
        write(zsh, "# mine\nalias px='python3 ~/.claude/scripts/cc_strip_ctl.py status'\n")
        write(os.path.join(self.unit_dir, "other.timer.d", "x.conf"), "[Timer]\nOnCalendar=daily\n")
        before = snapshot(self.home)
        r = self.lens("install", "--yes", "--no-service", "--link", "--only", "proxy")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("ABORTED before changing anything", r.stderr)
        self.assertIn(f"{zsh}:2:", r.stderr)
        self.assertIn("cc_strip_ctl.py would be replaced by a symlink", r.stderr)
        self.assertEqual(snapshot(self.home), before)  # nothing written, not even the manifest

    def test_uninstall_aborts_with_nothing_changed_when_a_deleted_file_is_referenced(self):
        r = self.lens("install", "--yes", "--no-service", "--only", "guard")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rc = os.path.join(self.home, ".zshrc")
        write(rc, 'export GUARD="$HOME/.claude/scripts/cc_guard.py"\n')
        before = snapshot(self.home)
        r = self.lens("uninstall")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn(f"{rc}:1:", r.stderr)
        self.assertIn("cc_guard.py would be deleted", r.stderr)
        self.assertNotIn("settings.json", r.stderr)  # the hook install added is its own to remove
        self.assertEqual(snapshot(self.home), before)
        os.remove(rc)
        self.assertEqual(self.lens("uninstall").returncode, 0)
        self.assertFalse(os.path.lexists(os.path.join(self.scripts, "cc_guard.py")))

    @unittest.skipUnless(LINUX, "systemd path")
    def test_install_aborts_on_a_dropin_it_does_not_own(self):
        conf = os.path.join(self.unit_dir, "cc-strip-proxy.service.d", "cert.conf")
        write(conf, "[Service]\nExecStartPre=%h/.claude/scripts/cc_strip_cert.sh\n")
        before = snapshot(self.home)
        r = self.lens("install", "--yes", "--only", "proxy")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("holds drop-ins this setup does not own", r.stderr)
        self.assertIn(f"{conf}:2: ExecStartPre=%h/.claude/scripts/cc_strip_cert.sh", r.stderr)
        self.assertEqual(snapshot(self.home), before)
        # only the read-only probe (plan + install each ask once); no reload/enable/start/restart
        self.assertEqual(set(calls(self.log)), {"--user show-environment"}, calls(self.log))

    @unittest.skipUnless(LINUX, "systemd path")
    def test_changed_unit_is_written_but_never_reloaded_or_restarted(self):
        r = self.lens("install", "--yes", "--only", "proxy")
        unit = os.path.join(self.unit_dir, "cc-strip-proxy.service")
        with open(unit) as f:
            text = f.read()
        for line in ("Restart=always", "RestartSec=1", "RestartSteps=5", "RestartMaxDelaySec=60s",
                     "WatchdogSec=30", "StartLimitIntervalSec=0", f'-I "{self.scripts}/cc_strip_proxy.py"',
                     f"Environment=CC_STRIP_PORT={self.port}"):
            self.assertIn(line, text)
        self.assertIn("NOT loaded yet", r.stdout)
        for cmd in ("systemctl --user daemon-reload", "systemctl --user enable cc-strip-proxy.service",
                    "systemctl --user restart cc-strip-proxy.service"):
            self.assertIn(cmd, r.stdout)
        verbs = {c.split()[1] for c in calls(self.log)}
        self.assertEqual(verbs - {"show-environment", "is-enabled", "is-active"}, set(), calls(self.log))
        self.assertEqual(r.returncode, 1)  # nothing answers until the user runs those commands
        self.assertIn("run the systemctl commands above", r.stdout)


if __name__ == "__main__":
    unittest.main()
