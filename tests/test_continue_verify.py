"""The launcher's one-shot ticket: a route counts only once its terminal took the ticket, and a
terminal that opens after the launcher gave its route up starts nothing (never two sessions)."""
import json
import os
import shlex
import shutil
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import test_continue as tc  # noqa: E402 (module import: its test classes are not collected twice)
from helpers import fake_home, run  # noqa: E402

# Stands in for `claude`: one line per start, so a second session would show.
FAKE_CLAUDE = r'''
import json, os, sys
if "--help" in sys.argv:
    print("  --name <name>  --model <m>")
    sys.exit(0)
with open(os.environ["FAKE_CLAUDE_OUT"], "a", encoding="utf-8") as f:
    f.write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd()}) + "\n")
'''


@unittest.skipIf(os.name == "nt", "the routes under test run sh scripts")
class Ticket(unittest.TestCase):
    def setUp(self):
        self.home, self.env = fake_home()
        for k in tc.TERMINAL_VARS:
            self.env.pop(k, None)
        claude = os.path.join(self.home, "fake_claude.py")
        with open(claude, "w") as f:
            f.write(FAKE_CLAUDE)
        self.out = os.path.join(self.home, "claude-starts.jsonl")
        self.work = os.path.join(self.home, "my project")
        os.makedirs(self.work)
        self.handoff = os.path.join(self.home, "h.md")
        self.env.update(CC_CONTINUE_CLAUDE=json.dumps([sys.executable, claude]), FAKE_CLAUDE_OUT=self.out,
                        CC_CONTINUE_ROUTE="custom", SHELL="/bin/sh")

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def launch(self, terminal, verify):
        self.env.update(CC_CONTINUE_TERMINAL=terminal, CC_CONTINUE_VERIFY=str(verify))
        return json.loads(run([tc.LAUNCH, self.handoff, self.work], self.env).stdout)

    @staticmethod
    def read(path):
        if not os.path.exists(path):
            return ""
        with open(path, encoding="utf-8") as f:
            return f.read()

    def starts(self, n, wait=5.0):
        """The claude starts once `n` are in, or whatever there is after `wait` s."""
        deadline = time.monotonic() + wait
        while True:
            lines = self.read(self.out).splitlines()
            if len(lines) >= n or time.monotonic() > deadline:
                return [json.loads(x) for x in lines]
            time.sleep(0.05)

    def test_route_that_starts_nothing_falls_through(self):
        # like `terminator --new-tab` on 2026-12-05: exit 0, no tab, no session
        d = self.launch("true", 1)
        self.assertEqual(d["route"], "headless")
        self.assertIn("custom: reported", d["skipped_errors"][0])
        self.assertIn("-p", self.starts(1)[0]["argv"])
        self.assertFalse(os.path.exists(self.home + "/h.ticket-custom"))

    def test_route_whose_session_runs_is_kept(self):
        d = self.launch("sh -c {script}", 10)
        self.assertEqual((d["route"], d["skipped_errors"]), ("custom", []))
        s = self.starts(1)
        self.assertEqual((len(s), s[0]["cwd"]), (1, self.work))
        self.assertNotIn("-p", s[0]["argv"])

    def test_tab_opening_after_give_up_starts_nothing(self):
        late = os.path.join(self.home, "late-tab.txt")
        d = self.launch(f"(sleep 2; sh -c {{script}}) >{shlex.quote(late)} 2>&1 &", 0.5)
        self.assertEqual(d["route"], "headless")
        for _ in range(100):  # the late tab runs about 2 s in
            if "already started" in self.read(late):
                break
            time.sleep(0.05)
        else:
            self.fail("the late tab never ran")
        s = self.starts(2, wait=1.0)
        self.assertEqual(len(s), 1, s)  # only the headless session
        self.assertIn("-p", s[0]["argv"])

    def test_route_that_says_no_but_opened_is_not_doubled(self):
        d = self.launch("sh -c {script}; exit 1", 10)
        self.assertEqual(d["route"], "custom")
        self.assertIn("reported failure", d["detail"])
        self.assertEqual(len(self.starts(2, wait=1.5)), 1)

    def test_verify_0_trusts_the_route(self):
        self.assertEqual(self.launch("true", 0)["route"], "custom")


if __name__ == "__main__":
    unittest.main()
