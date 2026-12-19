"""A prompt typed into a capped session whose work already went on elsewhere names that session (2026-12-19: kuhy
resumed the capped session after a reboot; its note still said "waiting for 8 background agents", though the
in-place session had run and handed off again, so the handoff looked stuck)."""
import json
import os
import shutil
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from helpers import FILES, fake_home  # noqa: E402

sys.path.insert(0, FILES)
import cc_continue_status as status  # noqa: E402


def session(path, prompt, cwd):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(json.dumps({"type": "custom-title", "customTitle": "cont"}) + "\n")
        f.write(json.dumps({"type": "user", "cwd": cwd, "message": {"role": "user", "content": prompt}}) + "\n")


class Successor(unittest.TestCase):
    def setUp(self):
        self.home, _env = fake_home()
        self.projects = os.path.join(self.home, "projects")
        self.hdir = os.path.join(self.home, "handoff")
        os.makedirs(self.hdir)
        self.first = os.path.join(self.hdir, "auto-old.md")
        open(self.first, "w").close()

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def find(self):
        return status.successor(status.Path(self.first), status.Path(self.projects))

    def test_none_before_the_new_session_starts(self):
        session(os.path.join(self.projects, "p", "other.jsonl"), "Implement /elsewhere/handoff/auto-x.md", "/w")
        self.assertIsNone(self.find())

    def test_follows_the_chain_to_its_newest_session(self):
        session(os.path.join(self.projects, "a", "s1.jsonl"), f"Implement {self.first}", "/work")
        second = os.path.join(self.hdir, "auto-s1.md")
        open(second, "w").close()
        session(os.path.join(self.projects, "b", "s2.jsonl"), [{"type": "text", "text": f"Implement {second}"}], "/w2")
        self.assertEqual(self.find(), ("s2", "/w2"))

    def test_an_older_transcript_with_the_same_prompt_is_not_it(self):
        old = os.path.join(self.projects, "a", "s0.jsonl")
        session(old, f"Implement {self.first}", "/work")
        past = time.time() - 3600
        os.utime(old, (past, past))
        self.assertIsNone(self.find())

    def test_note_names_the_session_or_falls_back(self):
        self.assertIn("already continuing in a new session (route x)", status.already_note(status.Path(self.first), "route x"))
        os.environ["HOME"], home = self.home, os.environ.get("HOME", "")
        try:
            session(os.path.join(self.home, ".claude", "projects", "a", "s1.jsonl"), f"Implement {self.first}", "/work")
            note = status.already_note(status.Path(self.first), "waiting for 8 background agents")
        finally:
            os.environ["HOME"] = home
        self.assertIn("claude --resume s1", note)
        self.assertIn("cd /work", note)
        self.assertNotIn("waiting", note)


if __name__ == "__main__":
    unittest.main()
