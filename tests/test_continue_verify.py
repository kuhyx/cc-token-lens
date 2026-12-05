"""The launcher checks that a route really started the session before it reports success."""
import json
import os
import shutil
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import test_continue as tc  # noqa: E402 (module import: its test classes are not collected twice)
from helpers import fake_home, run  # noqa: E402


class Verify(unittest.TestCase):
    def setUp(self):
        self.home, self.env = fake_home()
        for k in tc.TERMINAL_VARS:
            self.env.pop(k, None)
        claude = os.path.join(self.home, "fake_claude.py")
        with open(claude, "w") as f:
            f.write(tc.FAKE_CLAUDE)
        self.out = os.path.join(self.home, "claude-started.json")
        self.work = os.path.join(self.home, "my project")
        os.makedirs(self.work)
        self.env.update(CC_CONTINUE_CLAUDE=json.dumps([sys.executable, claude]), FAKE_CLAUDE_OUT=self.out,
                        CC_CONTINUE_ROUTE="custom")

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def launch(self):
        r = run([tc.LAUNCH, os.path.join(self.home, "h.md"), self.work], self.env)
        return json.loads(r.stdout)

    def wait_started(self):
        for _ in range(200):
            if os.path.exists(self.out):
                with open(self.out, encoding="utf-8") as f:
                    return json.load(f)
            time.sleep(0.05)
        self.fail("the fake claude was never started")

    def test_route_that_starts_nothing_falls_through(self):
        # like `terminator --new-tab` on 2026-12-05: exit 0, no tab, no session
        self.env.update(CC_CONTINUE_TERMINAL="true", CC_CONTINUE_VERIFY="1")
        d = self.launch()
        self.assertEqual(d["route"], "headless")
        self.assertIn("custom: reported", d["skipped_errors"][0])
        self.wait_started()

    @unittest.skipUnless(os.path.isdir("/proc"), "the process check needs /proc")
    def test_route_whose_session_runs_is_kept(self):
        self.env.update(CC_CONTINUE_TERMINAL="sh -c {script}", CC_CONTINUE_VERIFY="10", FAKE_CLAUDE_SLEEP="3")
        d = self.launch()
        self.assertEqual((d["route"], d["skipped_errors"]), ("custom", []))
        self.assertEqual(self.wait_started()["cwd"], self.work)

    def test_verify_0_trusts_the_route(self):
        self.env.update(CC_CONTINUE_TERMINAL="true", CC_CONTINUE_VERIFY="0")
        self.assertEqual(self.launch()["route"], "custom")


if __name__ == "__main__":
    unittest.main()
