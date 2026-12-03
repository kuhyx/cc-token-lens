"""What the `continue` handoff carries past the cap: the stopped call from the hook's own event, the prompts in
full beside it, the files the session wrote, and the notes the gate asks for at 80% of the cap."""
import json
import os
import shutil
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from helpers import FILES, fake_home, run  # noqa: E402
from test_continue import TERMINAL_VARS, transcript  # noqa: E402

GATE = os.path.join(FILES, "cc_continue_gate.py")
LONG = "\n".join(f"line {i} " + "x" * 90 for i in range(1200))  # a 120 KB prompt, like a pasted dashboard


class Carry(unittest.TestCase):
    def setUp(self):
        self.home, self.env = fake_home()
        for k in TERMINAL_VARS:
            self.env.pop(k, None)
        self.dir = os.path.join(self.home, "handoff")  # a headless run: the handoff lands here, nothing is launched
        self.env.update(CC_CONTINUE="0", CC_CONTINUE_HANDOFF_DIR=self.dir)
        self.tr = os.path.join(self.home, "sess-1.jsonl")

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def gate(self, event="PreToolUse", tr=None, **extra):
        ev = {"transcript_path": tr or self.tr, "cwd": self.home, "hook_event_name": event, **extra}
        return run([GATE], self.env, input=json.dumps(ev))

    def read(self, name):
        with open(os.path.join(self.dir, name), encoding="utf-8") as f:
            return f.read()

    def test_the_stopped_call_comes_from_the_event(self):
        transcript(self.tr, "do the thing", 160_000)
        self.gate(tool_name="Bash", tool_input={"command": "echo from-the-event", "description": "Say it"})
        handoff = self.read("auto-sess-1.md")
        self.assertIn("## INTERRUPTED", handoff)
        self.assertIn("echo from-the-event", handoff)

    def test_a_long_prompt_is_whole_beside_the_handoff(self):
        transcript(self.tr, LONG, 160_000)
        self.gate()
        handoff = self.read("auto-sess-1.md")
        self.assertLessEqual(len(handoff.encode()), 14_000)
        self.assertRegex(handoff, r"\[the whole prompt: \S*auto-sess-1\.asks\.txt lines 3-1202\]")
        self.assertEqual(self.read("auto-sess-1.asks.txt").split("\n")[1201], LONG.split("\n")[1199])

    def test_a_chained_session_carries_the_prompt_whole(self):
        transcript(self.tr, LONG, 160_000)
        self.gate()
        second = os.path.join(self.home, "sess-2.jsonl")
        transcript(second, f"Implement {os.path.join(self.dir, 'auto-sess-1.md')}", 160_000)
        self.gate(tr=second)
        self.assertIn(LONG.split("\n")[1199], self.read("auto-sess-2.asks.txt"))
        self.assertLessEqual(len(self.read("auto-sess-2.md").encode()), 14_000)

    def test_files_the_session_wrote_are_named_with_their_size(self):
        transcript(self.tr, "do the thing", 160_000)
        target = os.path.join(self.home, "report.md")
        with open(target, "w", encoding="utf-8") as f:
            f.write("12345")
        call = {"type": "tool_use", "id": "w1", "name": "Write", "input": {"file_path": target, "content": "12345"}}
        with open(self.tr, "a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [call]}}) + "\n")
        self.gate()
        self.assertIn(f"- {target} (5 bytes)", self.read("auto-sess-1.md"))

    def test_a_file_an_earlier_session_wrote_is_still_named(self):
        transcript(self.tr, "do the thing", 160_000)
        target = os.path.join(self.home, "findings.md")
        with open(target, "w", encoding="utf-8") as f:
            f.write("1234567")
        script = f"python3 - <<'EOF'\nfrom pathlib import Path\n(Path.home() / 'findings.md').write_text('1234567')\nEOF"
        call = {"type": "tool_use", "id": "w1", "name": "Bash", "input": {"command": script}}
        with open(self.tr, "a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [call]}}) + "\n")
        self.gate()
        self.assertIn(f"- {target} (7 bytes)", self.read("auto-sess-1.md"))  # Path.home() / "x" is read as ~/x
        os.utime(target, (1, 1))  # long before the next session began
        second = os.path.join(self.home, "sess-2.jsonl")
        transcript(second, f"Implement {os.path.join(self.dir, 'auto-sess-1.md')}", 160_000)
        self.gate(tr=second)
        self.assertIn(f"- {target} (7 bytes)", self.read("auto-sess-2.md"))

    def test_a_tilde_that_names_no_home_does_not_break_the_handoff(self):
        transcript(self.tr, "do the thing", 160_000)
        target = os.path.join(self.home, "out.txt")
        with open(target, "w", encoding="utf-8") as f:
            f.write("~3x")
        call = {"type": "tool_use", "id": "w1", "name": "Bash",
                "input": {"command": f"echo '~3x faster, ~nobody-here/x' > {target}"}}
        with open(self.tr, "a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [call]}}) + "\n")
        self.gate()
        self.assertIn(f"- {target} (3 bytes)", self.read("auto-sess-1.md"))

    def test_warns_once_short_of_the_cap_and_lets_the_call_run(self):
        transcript(self.tr, "do the thing", 100_000)
        self.assertEqual(self.gate().stdout, "")
        transcript(self.tr, "do the thing", 130_000)
        out = json.loads(self.gate().stdout)["hookSpecificOutput"]
        self.assertIn(os.path.join(self.dir, "auto-sess-1.notes.md"), out["additionalContext"])
        self.assertNotIn("permissionDecision", out)
        self.assertEqual(self.gate().stdout, "")

    def test_warn_line_zero_never_warns(self):
        transcript(self.tr, "do the thing", 130_000)
        self.env["CC_CONTINUE_WARN"] = "0"
        self.assertEqual(self.gate().stdout, "")

    def test_a_prompt_gets_the_note_as_plain_text(self):
        transcript(self.tr, "do the thing", 130_000)
        r = self.gate("UserPromptSubmit")
        self.assertEqual(r.returncode, 0)
        self.assertIn("auto-sess-1.notes.md", r.stdout)

    def test_the_sessions_notes_lead_the_handoff(self):
        transcript(self.tr, LONG, 160_000)
        os.makedirs(self.dir)
        with open(os.path.join(self.dir, "auto-sess-1.notes.md"), "w", encoding="utf-8") as f:
            f.write("Measured: 46 of 52 lost the call. Left: the tests.")
        self.gate()
        handoff = self.read("auto-sess-1.md")
        self.assertLess(handoff.index("46 of 52 lost the call"), handoff.index("## What the user asked"))
        self.assertLessEqual(len(handoff.encode()), 14_000)


if __name__ == "__main__":
    unittest.main()
