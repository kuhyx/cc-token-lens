"""Route inplace: the capped session's own terminal. The `claude` shell wrapper gives each session a request
file ($CC_CONTINUE_INPLACE); the launcher writes the next session there and ends the old one, and the wrapper
starts the new one in its place, as if the user had typed /clear and the prompt."""
import json
import os
import shutil
import subprocess
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import test_continue as tc  # noqa: E402
from helpers import fake_home, run, write  # noqa: E402

# Stands in for `claude` on PATH: logs each start; the first one (prompt "first") is a live session until killed.
FAKE_CLAUDE = r'''
import json, os, sys, time
if "--help" in sys.argv:
    print("  --name <name>  --model <m>")
    sys.exit(0)
with open(os.environ["FAKE_CLAUDE_OUT"], "a", encoding="utf-8") as f:
    f.write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd(), "pid": os.getpid(),
                        "inplace": os.environ.get("CC_CONTINUE_INPLACE", "")}) + "\n")
if sys.argv[-1] == "first":
    time.sleep(60)
'''


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("bash"), "route inplace reads /proc")
class InPlace(unittest.TestCase):
    def setUp(self):
        from claude_setup import shellrc
        self.home, self.env = fake_home()
        for k in tc.TERMINAL_VARS:
            self.env.pop(k, None)
        self.out = os.path.join(self.home, "claude-starts.jsonl")
        bindir = os.path.join(self.home, "bin")
        py = os.path.join(self.home, "fake_claude.py")
        write(py, FAKE_CLAUDE)
        write(os.path.join(bindir, "claude"), f'#!/bin/sh\nexec "{sys.executable}" "{py}" "$@"\n', 0o755)
        self.work = os.path.join(self.home, "my project")
        os.makedirs(self.work)
        self.handoff = os.path.join(self.home, "h.md")
        write(self.handoff, "# handoff\n")
        self.env.update(PATH=bindir + os.pathsep + self.env["PATH"], FAKE_CLAUDE_OUT=self.out,
                        CC_CONTINUE_CLAUDE=os.path.join(bindir, "claude"), CC_CONTINUE_INPLACE_GRACE="0",
                        CC_CONTINUE_VERIFY="10", CC_CONTINUE_ROUTE="inplace")  # else headless: no real window
        self.block = shellrc.posix_block(False, 47823)  # paths come from the real HOME at import: rebase them
        self.block = self.block.replace(os.path.expanduser("~"), self.home)

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def starts(self, n, wait=10.0):
        deadline = time.monotonic() + wait
        while True:
            lines = open(self.out).read().splitlines() if os.path.exists(self.out) else []
            if len(lines) >= n or time.monotonic() > deadline:
                return [json.loads(x) for x in lines]
            time.sleep(0.05)

    def shell(self):
        """bash with the wrapper, running a first session that stays up."""
        return subprocess.Popen(["bash", "-c", self.block + "\nclaude first\necho \"wrapper rc=$?\"\n"],
                                env=self.env, cwd=self.home, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True)

    def launch(self, first, *extra):
        env = dict(self.env, CC_CONTINUE_INPLACE=first["inplace"])
        return json.loads(run([tc.LAUNCH, self.handoff, self.work, "--claude-pid", str(first["pid"]), *extra],
                              env).stdout.strip().splitlines()[-1])

    def test_new_session_replaces_the_old_one_in_its_terminal(self):
        sh = self.shell()
        first = self.starts(1)[0]
        self.assertTrue(first["inplace"].startswith(os.path.join(self.home, ".claude", "cache")))
        d = self.launch(first, "--model", "opus")
        self.assertEqual(d["route"], "inplace", d)
        out, _ = sh.communicate(timeout=30)
        s = self.starts(2)
        self.assertEqual(len(s), 2, s)
        self.assertEqual(s[1]["argv"], ["--model", "opus", "--name", "cont-h", f"Implement {self.handoff}"])
        self.assertEqual(s[1]["cwd"], self.work)
        self.assertTrue(s[1]["inplace"] and s[1]["inplace"] != first["inplace"])  # a fresh one: it can chain
        self.assertIn("continuing in place", out)
        self.assertIn("wrapper rc=0", out)  # the continuation's exit, not the killed session's
        self.assertEqual(os.listdir(os.path.dirname(first["inplace"])), [])  # requests consumed

    def test_no_live_session_falls_through(self):
        sh = self.shell()
        first = self.starts(1)[0]
        os.kill(first["pid"], 9)
        sh.communicate(timeout=30)
        d = self.launch(first)
        self.assertEqual(d["route"], "headless", d)
        self.assertFalse(os.path.exists(first["inplace"]))

    def test_pid_of_another_process_is_never_signalled(self):
        other = subprocess.Popen(["sleep", "30"])
        try:
            d = self.launch({"inplace": os.path.join(self.home, ".claude", "x"), "pid": other.pid})
            self.assertNotEqual(d["route"], "inplace")
            self.assertIsNone(other.poll())
        finally:
            other.kill()

    def test_gate_finds_the_session_above_its_hook_shell(self):
        # claude (has the variable) -> sh -c (hook command; inherits it) -> the gate: the topmost one is claude
        probe = ("import os, sys; sys.path.insert(0, sys.argv[1]); import cc_continue_routes as r; "
                 "print(r.session_pid())")
        outer = ("import subprocess, sys, os; print(os.getpid()); sys.stdout.flush(); "
                 f"subprocess.run(['sh', '-c', {sys.executable!r} + ' -c ' + {repr(probe)!r} + ' ' + sys.argv[1]])")
        env = dict(self.env, CC_CONTINUE_INPLACE=os.path.join(self.home, "req"))
        r = subprocess.run([sys.executable, "-c", outer, tc.FILES], env=env, capture_output=True, text=True, timeout=30)
        session, found = r.stdout.split()
        self.assertEqual(found, session, r.stderr)


if __name__ == "__main__":
    unittest.main()
