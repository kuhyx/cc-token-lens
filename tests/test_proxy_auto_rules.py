"""cc_strip_proxy: the `## Auto mode rules` text cut from user turns."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from test_proxy import load  # noqa: E402


class AutoRules(unittest.TestCase):
    def setUp(self):
        self.p = load("cc_strip_proxy")

    def test_auto_mode_rules_reminder_cut(self):
        rules = {"type": "text", "text": "<system-reminder>\n## Auto mode rules\nIn auto mode a check runs.\n"
                                         "- SendToProject\n- Agent(x)\n</system-reminder>", "cache_control": {"type": "ephemeral"}}
        prompt = {"type": "text", "text": "get rid of it"}
        out, st = self.p.strip_messages([{"role": "user", "content": [prompt, rules]}])
        self.assertEqual(out, [{"role": "user", "content": [{**prompt, "cache_control": {"type": "ephemeral"}}]}])
        self.assertEqual(st["auto_rules"], 1)
        out, st = self.p.strip_messages([{"role": "user", "content": [rules]}, {"role": "user", "content": [prompt]}])
        self.assertEqual(out, [{"role": "user", "content": [prompt]}], "a turn the cut empties is dropped")
        typed = {"role": "user", "content": "## Auto mode rules\nmine"}
        self.assertEqual(self.p.strip_messages([typed])[0], [typed], "user text is never touched")


if __name__ == "__main__":
    unittest.main()
