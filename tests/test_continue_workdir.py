"""The next session starts where the work was, not in ~/.claude/handoff (2026-12-18: a session cd'd there to write
its notes just before the cap; the next two sessions of the chain started in the handoff dir)."""
import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
from helpers import FILES, fake_home, run  # noqa: E402
from test_continue import FAKE_CLAUDE, GATE, TERMINAL_VARS, transcript  # noqa: E402

sys.path.insert(0, FILES)
import cc_continue_transcript as tr  # noqa: E402


class Folders(unittest.TestCase):
    def setUp(self):
        self.home, self.env = fake_home()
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


class WorkDir(Folders):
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


class StartDir(Folders):
    """No start at "Trust this repository?" (2026-12-24: a session had cd'd into another repository's worktree)."""

    def setUp(self):
        super().setUp()
        self.old_config = os.environ.get("CLAUDE_CONFIG_DIR")
        os.environ["CLAUDE_CONFIG_DIR"] = self.home
        self.other = os.path.join(self.home, "src", "other")
        os.makedirs(self.other)

    def tearDown(self):
        os.environ.pop("CLAUDE_CONFIG_DIR")
        if self.old_config is not None:
            os.environ["CLAUDE_CONFIG_DIR"] = self.old_config
        super().tearDown()

    def trust(self, *folders):
        config = {"projects": {Path(d).as_posix(): {"hasTrustDialogAccepted": True} for d in folders}}
        Path(self.home, ".claude.json").write_text(json.dumps(config), encoding="utf-8")

    def test_a_trusted_folder_is_kept(self):
        self.write(self.work, self.other)
        self.trust(self.work, self.other)
        self.assertEqual(tr.start_dir(self.tr, self.other), self.other)

    def test_an_untrusted_folder_gives_way_to_the_sessions_own_and_no_trust_is_written(self):
        self.write(self.work, self.other)
        self.trust(self.work)
        before = Path(self.home, ".claude.json").read_bytes()
        self.assertEqual(tr.start_dir(self.tr, self.other), self.work)
        self.assertEqual(Path(self.home, ".claude.json").read_bytes(), before)

    def test_a_worktree_goes_by_its_main_checkout(self):
        def git(*args):
            subprocess.run(["git", "-C", self.other, "-c", "user.name=t", "-c", "user.email=t@t", *args],
                           check=True, capture_output=True)
        git("init", "-q")
        git("commit", "-q", "--allow-empty", "-m", "x")
        tree = os.path.join(self.home, "tree")
        git("worktree", "add", "-q", tree)
        self.write(self.work, tree)
        self.trust(self.work)
        self.assertEqual(tr.start_dir(self.tr, tree), self.work)
        self.trust(self.work, os.path.realpath(self.other))
        self.assertEqual(tr.start_dir(self.tr, tree), tree)

    def test_no_config_or_no_transcript_keeps_the_folder(self):
        self.write(self.work, self.other)
        self.assertEqual(tr.start_dir(self.tr, self.other), self.other)
        self.trust(self.work)
        self.assertEqual(tr.start_dir(Path(self.home, "missing.jsonl"), self.other), self.other)

    def test_the_continuation_starts_there_and_its_handoff_names_the_work(self):
        transcript(self.tr, "do it", 260_000)
        first, *rest = [json.loads(line) for line in self.tr.read_text(encoding="utf-8").splitlines()]
        recs = [{**first, "cwd": self.work}, *({**r, "cwd": self.other} for r in rest)]
        self.tr.write_text("".join(json.dumps(r) + "\n" for r in recs), encoding="utf-8")
        self.trust(self.work)
        claude, out = Path(self.home, "fake_claude.py"), Path(self.home, "started.json")
        claude.write_text(FAKE_CLAUDE, encoding="utf-8")
        env = {k: v for k, v in self.env.items() if k not in TERMINAL_VARS}
        env.update(CLAUDE_CONFIG_DIR=self.home, CC_CONTINUE_CLAUDE=json.dumps([sys.executable, str(claude)]),
                   FAKE_CLAUDE_OUT=str(out), CC_CONTINUE_ROUTE="headless")
        run([GATE], env, input=json.dumps({"transcript_path": str(self.tr), "cwd": self.other,
                                           "hook_event_name": "PreToolUse"}))
        for _ in range(200):
            if out.exists() and out.read_text(encoding="utf-8").endswith("}"):
                break
            time.sleep(0.05)
        started = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(os.path.realpath(started["cwd"]), os.path.realpath(self.work))
        handoff = Path(started["argv"][-1].removeprefix("Implement ")).read_text(encoding="utf-8")
        self.assertIn(f"Working directory: `{self.other}`", handoff)


if __name__ == "__main__":
    unittest.main()
