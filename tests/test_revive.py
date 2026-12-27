"""cc_revive.py: his manual sessions come back after a reboot (kuhy, 2026-12-19)."""
import json
import os
import shutil
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from helpers import FILES, fake_home  # noqa: E402

sys.path.insert(0, FILES)
import cc_revive as rv  # noqa: E402


class Revive(unittest.TestCase):
    def setUp(self):
        self.home, _env = fake_home()
        self.state = Path(self.home, "state")
        self.work = Path(self.home, "proj")
        self.work.mkdir()
        self.p = [mock.patch.object(rv, "STATE", self.state), mock.patch.object(rv, "HOME", Path(self.home)),
                  mock.patch.object(rv, "BOARD_ROOT", Path(self.home, ".cache", "todoImplementer")),
                  mock.patch.object(rv, "_cmdline", lambda pid: ["claude"]),
                  mock.patch.object(rv, "going_down", lambda: False),
                  mock.patch.object(rv, "newest", lambda rec: (rec["session_id"], rec["cwd"])),
                  mock.patch.dict(os.environ, {"CC_REVIVE_TERMINAL": "xterm"})]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in self.p:
            p.stop()
        shutil.rmtree(self.home, ignore_errors=True)

    def start(self, sid="s1", cwd=None, env=None):
        rv.on_start({"session_id": sid, "cwd": str(cwd or self.work)}, {"CLAUDE_PID": "42", **(env or {})})

    def test_a_session_of_an_earlier_boot_is_resumed_once(self):
        self.start()
        with mock.patch.object(rv, "boot_id", lambda: "next-boot"):
            cmds = rv.boot(dry_run=True)
        self.assertEqual(len(cmds), 1)
        self.assertIn("claude --resume s1", cmds[0][-1])
        self.assertIn(str(self.work), cmds[0][-1])
        with mock.patch.object(rv, "boot_id", lambda: "next-boot"), mock.patch.object(rv.subprocess, "Popen"):
            rv.boot()
            self.assertEqual(rv.boot(), [])  # taken: never twice

    def test_this_boots_sessions_are_left_alone(self):
        self.start()
        self.assertEqual(rv.boot(dry_run=True), [])

    def test_a_session_he_closed_is_forgotten_but_a_shutdown_keeps_it(self):
        self.start("a")
        self.start("b")
        rv.on_end({"session_id": "a", "reason": "prompt_input_exit"}, {})
        with mock.patch.object(rv, "going_down", lambda: True):
            rv.on_end({"session_id": "b", "reason": "other"}, {})
        self.assertEqual(sorted(p.stem for p in self.state.glob("*.json")), ["b"])

    def test_a_planned_reboot_keeps_the_sessions_in_the_boards_tmux(self):
        pending = Path(self.home, "reboot-pending")
        tmux = {"TMUX": "/tmp/tmux-1000/todoimpl,1189,67"}
        with mock.patch.object(rv, "PENDING", pending):
            for sid in ("a", "b", "c"):
                self.start(sid)
            rv.on_end({"session_id": "a", "reason": "other"}, tmux)
            pending.touch()
            rv.on_end({"session_id": "b", "reason": "other"}, tmux)
            rv.on_end({"session_id": "c", "reason": "other"}, {})  # a plain terminal: session-resume reopens it
        self.assertEqual([p.stem for p in self.state.glob("*.json")], ["b"])

    def test_board_and_headless_sessions_are_never_recorded(self):
        self.start("t", env={"TODOIMPL_RUN_DIR": "/x"})
        self.start("c", cwd=Path(self.home, ".cache", "todoImplementer", "card"))
        self.start("e", env={"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"})
        with mock.patch.object(rv, "_cmdline", lambda pid: ["claude", "-p", "x"]):
            self.start("p")
        self.assertEqual(list(self.state.glob("*.json")) if self.state.exists() else [], [])

    def test_a_session_mid_turn_gets_the_carry_on_note(self):
        self.start()
        sess = Path(self.home, ".claude", "sessions")
        sess.mkdir(parents=True)
        (sess / "42.json").write_text(json.dumps({"sessionId": "s1", "status": "busy"}))
        with mock.patch.object(rv, "boot_id", lambda: "next-boot"):
            cmd = rv.boot(dry_run=True)[0]
        self.assertIn("restarted", cmd[-1])
        self.assertIn("background is gone", cmd[-1])


    def test_a_session_in_the_boards_tmux_is_recorded_and_comes_back_there(self):
        tmux = "/tmp/tmux-1000/todoimpl,123,4"
        self.start("hostedsession", env={"TMUX": tmux})  # the board resumed it: ti-s-<id8>
        self.start("wrapped", env={"TMUX": tmux, "CC_TMUX_WRAPPED": "1"})  # his wrapper: a window detached
        with mock.patch.object(rv, "boot_id", lambda: "next-boot"):
            cmds = {c[0]: c for c in rv.boot(dry_run=True)}
        self.assertEqual(cmds["tmux"][:7], ["tmux", "-L", "todoimpl", "new-session", "-d", "-s", "ti-s-hostedse"])
        self.assertIn(str(self.work), cmds["tmux"])
        self.assertIn("claude --resume hostedsession", cmds["tmux"][-1])
        self.assertIn("claude --resume wrapped", cmds["xterm"][-1])  # a window again; the wrapper puts it in tmux

    def test_a_session_he_marked_done_on_the_board_stays_closed(self):
        self.start("a")
        self.start("b")
        Path(self.home, ".claude").mkdir(exist_ok=True)
        Path(self.home, ".claude", "session-status.json").write_text(json.dumps({"a": {"mark": "done", "at": 1}}))
        with mock.patch.object(rv, "boot_id", lambda: "next-boot"):
            cmds = rv.boot(dry_run=True)
        self.assertEqual(len(cmds), 1)
        self.assertIn("--resume b", cmds[0][-1])

    def test_a_session_whose_folder_is_gone_is_skipped(self):
        self.start("a", cwd=Path(self.home, "gone"))
        with mock.patch.object(rv, "boot_id", lambda: "next-boot"):
            self.assertEqual(rv.boot(dry_run=True), [])


if __name__ == "__main__":
    unittest.main()
