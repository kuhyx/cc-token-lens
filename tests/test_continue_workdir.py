"""The next session starts where the work was, not in ~/.claude/handoff (2026-12-18: a session cd'd there to write
its notes just before the cap; the next two sessions of the chain started in the handoff dir)."""
import json
import os
import shutil
import sys
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
from helpers import FILES, fake_home  # noqa: E402

sys.path.insert(0, FILES)
import cc_continue_transcript as tr  # noqa: E402


class WorkDir(unittest.TestCase):
    def setUp(self):
        self.home, _env = fake_home()
        self.old_home, os.environ["HOME"] = os.environ.get("HOME", ""), self.home  # Path.home() is the fake one
        self.handoffs = os.path.join(self.home, ".claude", "handoff")
        self.work = os.path.join(self.home, "src", "proj")
        for d in (self.handoffs, self.work):
            os.makedirs(d)
        self.tr = Path(self.home, "sess.jsonl")

    def tearDown(self):
        os.environ["HOME"] = self.old_home
        shutil.rmtree(self.home, ignore_errors=True)

    def write(self, *cwds, sidechain_last=None):
        with self.tr.open("w", encoding="utf-8") as f:
            for d in cwds:
                f.write(json.dumps({"type": "user", "cwd": d, "message": {"role": "user", "content": "x"}}) + "\n")
            if sidechain_last:
                f.write(json.dumps({"type": "user", "isSidechain": True, "cwd": sidechain_last}) + "\n")

    def test_a_normal_cwd_is_kept(self):
        self.write(self.home)
        self.assertEqual(tr.work_dir(self.tr, self.work), Path(self.work))

    def test_the_handoff_dir_gives_way_to_the_last_real_one(self):
        other = os.path.join(self.home, "src", "elsewhere")
        os.makedirs(other)
        self.write(self.home, self.work, self.handoffs, sidechain_last=other)
        self.assertEqual(tr.work_dir(self.tr, self.handoffs), Path(self.work))

    def test_only_handoff_dirs_known_keeps_it(self):
        self.write(self.handoffs)
        self.assertEqual(tr.work_dir(self.tr, self.handoffs), Path(self.handoffs))

    def test_a_session_that_never_left_the_handoff_dir_takes_its_predecessors(self):
        old = Path(self.home, "old.jsonl")
        with old.open("w", encoding="utf-8") as f:  # the work dir, then (after its handoff) a later resume elsewhere
            f.write(json.dumps({"type": "user", "cwd": self.work, "timestamp": "2026-12-18T10:00:00.000Z"}) + "\n")
            f.write(json.dumps({"type": "user", "cwd": self.home, "timestamp": "2099-01-01T00:00:00.000Z"}) + "\n")
        handoff = Path(self.handoffs, "auto-old.md")
        handoff.write_text(f"Previous transcript (grep it): `{old}`\n", encoding="utf-8")
        os.utime(handoff, (1797588000, 1797588000))  # 2026-12-18T10:40Z
        with self.tr.open("w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "user", "cwd": self.handoffs,
                                "message": {"role": "user", "content": f"Implement {handoff}"}}) + "\n")
        self.assertEqual(tr.work_dir(self.tr, self.handoffs), Path(self.work))

    def test_no_transcript_and_no_cwd_is_home(self):
        self.assertEqual(tr.work_dir(Path(self.home, "missing.jsonl"), ""), Path.home())


if __name__ == "__main__":
    unittest.main()
