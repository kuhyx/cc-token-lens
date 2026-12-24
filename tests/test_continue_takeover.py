"""Route takeover: the capped session's own terminal when its shell gives no request file (a shell opened before
the wrapper learned route inplace). The launcher stops the shell, ends the old claude, runs the new session on
that terminal, and resumes the shell when it exits."""
import json
import os
import select
import shutil
import subprocess
import sys
import time
import unittest

if sys.platform.startswith("linux"):
    import pty  # does not import on Windows

sys.path.insert(0, os.path.dirname(__file__))
import test_continue as tc  # noqa: E402
from helpers import fake_home, write  # noqa: E402

# The first start (prompt "first") is the capped session: it stays up. The next one reads a line typed into the
# terminal, notes its terminal and the shell's state (T: stopped), and exits.
FAKE_CLAUDE = r'''
import json, os, sys, time
if "--help" in sys.argv:
    print("  --name <name>  --model <m>")
    sys.exit(0)
rec = {"argv": sys.argv[1:], "cwd": os.getcwd(), "pid": os.getpid(), "tty": os.isatty(0),
       "inplace": os.environ.get("CC_CONTINUE_INPLACE", ""), "marker": os.environ.get("USER_MARKER", "")}
def log(r):
    with open(os.environ["FAKE_CLAUDE_OUT"], "a", encoding="utf-8") as f:
        f.write(json.dumps(r) + "\n")
if sys.argv[-1] == "first":
    log(rec)
    time.sleep(60)
else:
    log(rec)
    rec["typed"] = sys.stdin.readline().strip()
    rec["shell_state"] = open("/proc/%s/stat" % os.environ["SHELL_PID"]).read().rsplit(")", 1)[1].split()[0]
    log(rec)
'''


@unittest.skipUnless(sys.platform.startswith("linux"), "route takeover reads /proc")
class TakeOver(unittest.TestCase):
    def setUp(self):
        self.home, self.env = fake_home()
        for k in tc.TERMINAL_VARS:
            self.env.pop(k, None)
        self.out = os.path.join(self.home, "claude-starts.jsonl")
        py = os.path.join(self.home, "fake_claude.py")
        write(py, FAKE_CLAUDE)
        self.claude = os.path.join(self.home, "claude")
        write(self.claude, f'#!/bin/sh\nexec "{sys.executable}" "{py}" "$@"\n', 0o755)
        self.work = os.path.join(self.home, "my project")
        os.makedirs(self.work)
        self.handoff = os.path.join(self.home, "h.md")
        write(self.handoff, "# handoff\n")
        self.env.update(FAKE_CLAUDE_OUT=self.out, CC_CONTINUE_CLAUDE=self.claude, CC_CONTINUE_INPLACE_GRACE="0",
                        CC_CONTINUE_ROUTE="takeover")  # else headless: no real window

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def lines(self, n, wait=10.0):
        deadline = time.monotonic() + wait
        while True:
            got = open(self.out).read().splitlines() if os.path.exists(self.out) else []
            if len(got) >= n or time.monotonic() > deadline:
                return [json.loads(x) for x in got]
            time.sleep(0.05)

    def shell(self):
        """A terminal whose shell (an old one: no request file) runs a capped session with a --debug-file."""
        self.logs = os.path.join(self.home, "logs")
        os.makedirs(self.logs)
        pid, fd = pty.fork()
        if pid == 0:
            os.environ.update(self.env, USER_MARKER="from-the-shell", SHELL_PID=str(os.getpid()))
            os.execv("/bin/sh", ["sh", "-c", f"'{self.claude}' --debug-file '{self.logs}/old.log' first; "
                                             "echo SHELL-RESUMED; sleep 1"])
        return pid, fd

    def test_launcher_killed_hard_still_gives_the_terminal_back(self):
        pid, fd = self.shell()
        try:
            first = self.lines(1)[0]
            launcher = subprocess.Popen([sys.executable, tc.LAUNCH, self.handoff, self.work, "--claude-pid",
                                         str(first["pid"])], env=self.env, stdout=subprocess.PIPE, text=True)
            self.assertEqual(json.loads(launcher.stdout.readline())["route"], "takeover")
            second = self.lines(2)[1]
            launcher.kill()
            launcher.wait()
            screen, deadline = b"", time.monotonic() + 10
            while b"SHELL-RESUMED" not in screen and time.monotonic() < deadline:
                if select.select([fd], [], [], 0.05)[0]:
                    try:
                        screen += os.read(fd, 65536)
                    except OSError:
                        break
            self.assertIn(b"SHELL-RESUMED", screen)  # the watchdog resumed the shell
            for _ in range(50):  # and ended the orphaned session
                if not os.path.exists(f"/proc/{second['pid']}") or \
                        open(f"/proc/{second['pid']}/stat").read().rsplit(")", 1)[1].split()[0] == "Z":
                    break
                time.sleep(0.1)
            else:
                self.fail("the orphaned session still runs")
        finally:
            try:
                os.kill(pid, 9)
            except OSError:
                pass
            os.waitpid(pid, 0)

    def test_new_session_runs_on_the_old_terminal_while_its_shell_waits(self):
        pid, fd = self.shell()
        screen = b""

        def pump(secs):
            nonlocal screen
            end = time.monotonic() + secs
            while time.monotonic() < end:
                if select.select([fd], [], [], 0.05)[0]:
                    try:
                        screen += os.read(fd, 65536)
                    except OSError:
                        return
        try:
            first = self.lines(1)[0]
            launcher = subprocess.Popen([sys.executable, tc.LAUNCH, self.handoff, self.work, "--claude-pid",
                                         str(first["pid"])], env=self.env, stdout=subprocess.PIPE, text=True)
            self.assertEqual(json.loads(launcher.stdout.readline())["route"], "takeover")
            second = self.lines(2)[1]
            self.assertTrue(second["tty"])
            self.assertEqual(second["cwd"], self.work)
            self.assertEqual(second["argv"][-1], f"Implement {self.handoff}")
            self.assertEqual(second["marker"], "from-the-shell")  # the old session's environment
            self.assertTrue(second["inplace"])  # its own cap continues in place too
            i = second["argv"].index("--debug-file")  # a fresh log beside the old one, as the wrapper names them
            self.assertRegex(second["argv"][i + 1], rf"^{self.logs}/claude-\d{{8}}-\d{{6}}-{pid}\.log$")
            os.write(fd, b"typed-into-the-terminal\n")
            done = self.lines(3)[2]
            self.assertEqual(done["typed"], "typed-into-the-terminal")  # the new session, not the shell, read it
            self.assertEqual(done["shell_state"], "T")
            self.assertEqual(launcher.wait(timeout=20), 0)
            pump(3)
            self.assertIn(b"SHELL-RESUMED", screen)
        finally:
            try:
                os.kill(pid, 9)
            except OSError:
                pass
            os.waitpid(pid, 0)

    @unittest.skipUnless(shutil.which("tmux"), "needs tmux")
    def test_a_tmux_panes_own_shell_is_not_taken_over(self):
        """tmux resumes a pane process that stops, so the shell would eat the new session's keys."""
        tmux = ["tmux", "-L", f"cc-test-{os.getpid()}", "-f", "/dev/null"]
        cmd = f"'{self.claude}' first; echo SHELL-RESUMED; sleep 30"
        subprocess.run([*tmux, "new-session", "-d", cmd], env=self.env, check=True, timeout=20)
        try:
            first = self.lines(1)[0]
            r = subprocess.run([sys.executable, tc.LAUNCH, self.handoff, self.work, "--claude-pid",
                                str(first["pid"])], env=self.env, capture_output=True, text=True, timeout=60)
            self.assertEqual(json.loads(r.stdout.strip().splitlines()[-1])["route"], "headless")
            os.kill(first["pid"], 0)  # the capped session was left alone
        finally:
            subprocess.run([*tmux, "kill-server"], env=self.env, check=False, timeout=20)

    def test_a_process_with_no_terminal_is_not_taken_over(self):
        other = subprocess.Popen(["sleep", "30"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        try:
            r = subprocess.run([sys.executable, tc.LAUNCH, self.handoff, self.work, "--claude-pid", str(other.pid)],
                               env=self.env, capture_output=True, text=True, timeout=60)
            self.assertEqual(json.loads(r.stdout.strip().splitlines()[-1])["route"], "headless")
            self.assertIsNone(other.poll())
        finally:
            other.kill()


if __name__ == "__main__":
    unittest.main()
