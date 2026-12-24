"""cc_asks.py: every prompt of his, typed or sent mid-turn, stays in <repo>/.claude/asks.md until the session marks
it done; the handoff carries a mid-turn message and lists the open asks (a request sent mid-turn fell through two
handoffs, cs2-guard 2026-12-17)."""
import json
import os
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from helpers import FILES, fake_home, run  # noqa: E402

sys.path.insert(0, FILES)
import cc_asks  # noqa: E402
import cc_asks_after  # noqa: E402
import cc_continue_handoff as handoff  # noqa: E402

ASKS = os.path.join(FILES, "cc_asks.py")


def rec(kind, content, **extra):
    return {"type": kind, "message": {"role": kind, "content": content}, **extra}


def queued(text):
    return {"type": "attachment", "attachment": {"type": "queued_command", "prompt": [{"type": "text", "text": text}]}}


def write(path, rows):
    with open(path, "w", encoding="utf-8") as f:
        f.write("".join(json.dumps(r) + "\n" for r in rows))


class Asks(unittest.TestCase):
    def setUp(self):
        self.home, self.env = fake_home()
        self.repo = os.path.join(self.home, "repo")
        os.makedirs(self.repo)
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        self.old = cc_asks.CACHE
        cc_asks.CACHE = type(self.old)(self.home) / "cache"
        self.env.update(CC_ASKS_CACHE=str(cc_asks.CACHE))
        for k in ("TODOIMPL_RUN_DIR", "CC_ASKS", "CLAUDE_CODE_ENTRYPOINT"):
            os.environ.pop(k, None)
            self.env.pop(k, None)
        self.tr = os.path.join(self.home, "aaaa1111-x.jsonl")

    def tearDown(self):
        cc_asks.CACHE = self.old
        shutil.rmtree(self.home, ignore_errors=True)

    def file(self):
        return os.path.join(self.repo, ".claude", "asks.md")

    def test_typed_and_queued_prompts_are_recorded_once_and_kept_out_of_git(self):
        write(self.tr, [rec("user", "build the trade drill"),
                        rec("user", [{"type": "tool_result", "tool_use_id": "t", "content": "x"}]),
                        queued("also dedupe the review ideas"),
                        queued("<task-notification><status>completed</status></task-notification>"),
                        rec("user", "Stop hook feedback:\nAre we done now?")])
        ids = cc_asks.sync("aaaa1111-x", self.tr, self.repo)
        self.assertEqual(len(ids), 2)
        self.assertEqual(cc_asks.sync("aaaa1111-x", self.tr, self.repo), [])  # read on from the offset
        cc_asks.add("aaaa1111-x", self.repo, ["build the trade drill"])  # the prompt hook's copy: no twin
        entries = cc_asks.load(type(self.old)(self.file()))
        self.assertEqual([e["text"] for e in entries], ["build the trade drill", "also dedupe the review ideas"])
        st = subprocess.run(["git", "-C", self.repo, "status", "--porcelain"], capture_output=True, text=True)
        self.assertEqual(st.stdout.strip(), "")

    def test_done_removes_and_a_done_ask_never_comes_back(self):
        write(self.tr, [rec("user", "one"), rec("user", "two")])
        a, b = cc_asks.sync("aaaa1111-x", self.tr, self.repo)
        out = run([ASKS, "done", a, "nope00"], self.env, cwd=self.repo)
        self.assertEqual(out.returncode, 1)
        self.assertIn("not found: nope00", out.stdout)
        with open(self.tr, "a") as f:
            f.write(json.dumps(rec("user", "three")) + "\n")
        state = os.path.join(str(cc_asks.CACHE), "aaaa1111-x.json")
        with open(state) as f:
            st = json.load(f)
        st["offset"] = 0  # the whole transcript read again: "one" is done, so it stays gone
        with open(state, "w") as f:
            json.dump(st, f)
        cc_asks.sync("aaaa1111-x", self.tr, self.repo)
        texts = [e["text"] for e in cc_asks.load(type(self.old)(self.file()))]
        self.assertEqual(texts, ["two", "three"])

    @unittest.skipIf(os.name == "nt", "sh commands")
    def test_after_closes_the_ask_when_the_background_check_passes_and_says_why_when_not(self):
        cc_asks.add("s1", self.repo, ["run the long check", "run the bad check"])
        path = cc_asks.asks_file(self.repo)
        good, bad = [e["id"] for e in cc_asks.load(path)]
        log = os.path.join(self.home, "check.log")
        self.assertEqual(cc_asks_after.finish(good, self.repo, log, ["true"]), 0)
        self.assertEqual(cc_asks_after.finish(bad, self.repo, log, ["false"]), 1)
        left = cc_asks.load(path)
        self.assertEqual([e["id"] for e in left], [bad])
        self.assertIn("exit 1", left[0]["waiting"])
        self.assertEqual(cc_asks_after.after("nosuch", self.repo, log, ["true"]), 1)

    def test_wait_marks_and_the_chain_owns_its_predecessors_asks(self):
        old_tr = os.path.join(self.home, "bbbb2222-y.jsonl")
        write(old_tr, [rec("user", "old ask")])
        cc_asks.sync("bbbb2222-y", old_tr, self.repo)
        hand = os.path.join(self.home, "handoff", "auto-bbbb2222-y.md")
        os.makedirs(os.path.dirname(hand))
        with open(hand, "w") as f:
            f.write(f"# Continue\n\nPrevious transcript (grep it): `{old_tr}`\n")
        write(self.tr, [rec("user", f"Implement {hand}"), rec("user", "new ask")])
        cc_asks.sync("aaaa1111-x", self.tr, self.repo)
        other = os.path.join(self.home, "cccc3333-z.jsonl")
        write(other, [rec("user", "someone else's")])
        cc_asks.sync("cccc3333-z", other, self.repo)
        self.assertEqual(cc_asks.chain(self.tr), ["aaaa1111", "bbbb2222"])
        _p, ours, rest = cc_asks.open_asks(self.tr, self.repo)
        self.assertEqual(sorted(e["text"] for e in ours), ["new ask", "old ask"])
        self.assertEqual([e["text"] for e in rest], ["someone else's"])
        out = run([ASKS, "wait", ours[0]["id"], "his", "login"], self.env, cwd=self.repo)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(cc_asks.open_asks(self.tr, self.repo)[1][0]["waiting"], "his login")

    def test_hook_records_the_prompt_and_is_off_for_board_and_headless_runs(self):
        write(self.tr, [])
        ev = json.dumps({"session_id": "aaaa1111-x", "cwd": self.repo, "transcript_path": self.tr, "prompt": "fix it"})
        for off in ({"TODOIMPL_RUN_DIR": "/x"}, {"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"}, {"CC_ASKS": "0"}):
            subprocess.run([sys.executable, ASKS, "hook"], input=ev, env={**self.env, **off}, text=True, check=True)
            self.assertFalse(os.path.exists(self.file()))
        subprocess.run([sys.executable, ASKS, "hook"], input=ev, env=self.env, text=True, check=True)
        self.assertIn("fix it", open(self.file()).read())

    def test_handoff_carries_a_mid_turn_message_and_lists_the_open_asks(self):
        write(self.tr, [rec("user", "first ask"), rec("assistant", [{"type": "text", "text": "Working."}]),
                        queued("the mid-turn request")])
        text = handoff.build(type(self.old)(self.tr), type(self.old)(self.repo))
        self.assertIn("### Prompt 2\n\nthe mid-turn request", text)
        self.assertIn("sent mid-turn", text)
        self.assertIn("kuhy's prompts still open", text)
        self.assertIn(self.file(), text)

    def test_a_long_prompt_is_clipped_in_the_file(self):
        cc_asks.add("aaaa1111-x", self.repo, ["x" * (cc_asks.MAX_TEXT + 50)])
        self.assertIn("50 chars cut", open(self.file()).read())


if __name__ == "__main__":
    unittest.main()
