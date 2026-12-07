"""The `continue` component tells you when and where the new session opens (2026-12-07: it opened ~3 min late on
another workspace, the stop note did not say so, and kuhy started the same work by hand in a second session)."""
import json
import os
import shutil
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from helpers import FILES, fake_home, run  # noqa: E402
from test_continue import TERMINAL_VARS, transcript  # noqa: E402
from test_continue_agents import agent, ask, call  # noqa: E402

GATE = os.path.join(FILES, "cc_continue_gate.py")
sys.path.insert(0, FILES)
import cc_continue_linux as linux  # noqa: E402


class StopNote(unittest.TestCase):
    """The note the cap ends the turn with: when the new session opens, and that a pop-up says where."""

    def setUp(self):
        self.home, self.env = fake_home()
        for k in TERMINAL_VARS:
            self.env.pop(k, None)
        # headless: no terminal opens; /bin/true stands in for claude
        self.env.update(CC_CONTINUE="1", CC_CONTINUE_CLAUDE="/bin/true", CC_CONTINUE_ROUTE="headless",
                        CC_CONTINUE_SUBAGENT_WAIT="0.2")
        self.tr = os.path.join(self.home, "sess-1.jsonl")
        transcript(self.tr, "do the thing", 160_000)

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def reason(self):
        ev = {"transcript_path": self.tr, "cwd": self.home, "hook_event_name": "PreToolUse", "tool_name": "Bash",
              "tool_input": {"command": "make"}}
        return json.loads(run([GATE], self.env, input=json.dumps(ev)).stdout)["stopReason"]

    @unittest.skipIf(os.name == "nt", "/bin/true stands in for claude")
    def test_no_agents_opens_within_seconds(self):
        reason = self.reason()
        self.assertIn("160k >= 150k cap: continuing automatically", reason)  # the prefix the handoff keys on
        self.assertIn("within seconds", reason)
        self.assertIn("desktop notification says where", reason)

    @unittest.skipIf(os.name == "nt", "/bin/true stands in for claude")
    def test_running_agents_are_named_as_the_wait(self):
        agent(os.path.join(self.home, "sess-1"), "a1", [ask(), call()])
        reason = self.reason()
        self.assertIn("once the 1 background agent of this session hand off", reason)
        self.assertIn("desktop notification says where", reason)


class Placement(unittest.TestCase):
    """Terminator under i3: the new session shows where the user is, never on a workspace out of sight."""

    def test_a_tab_only_beside_the_user(self):
        self.assertEqual(linux.place("tab", "2", "2"), ("tab", "2"))
        self.assertEqual(linux.place("tab", "2", "5"), ("window", "5"))  # a tab on workspace 2 would go unseen
        self.assertEqual(linux.place("tab", None, "5"), ("tab", None))  # caller's workspace unknown: keep the tab

    def test_a_window_goes_to_the_focused_workspace(self):
        self.assertEqual(linux.place("window", "2", "5"), ("window", "5"))
        self.assertEqual(linux.place("window", "2", None), ("window", "2"))  # no focused workspace known
        self.assertEqual(linux.place("window", None, None), ("window", None))


if __name__ == "__main__":
    unittest.main()
