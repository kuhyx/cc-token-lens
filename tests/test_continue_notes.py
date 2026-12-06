"""The session's notes at the cap: an update to them that the cap stops is made by the gate itself, a parallel
call's handoff gets it too, and the note that asks for them goes only to a main thread that will be handed off."""
import json
import os
import shutil
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from helpers import FILES, fake_home, run  # noqa: E402
from test_continue import FAKE_CLAUDE, TERMINAL_VARS, transcript  # noqa: E402

GATE = os.path.join(FILES, "cc_continue_gate.py")


class NotesAtTheCap(unittest.TestCase):
    def setUp(self):
        self.home, self.env = fake_home()
        for k in TERMINAL_VARS:
            self.env.pop(k, None)
        self.dir = os.path.join(self.home, "handoff")  # a headless run: the handoff lands here, nothing is launched
        self.env.update(CC_CONTINUE="0", CC_CONTINUE_HANDOFF_DIR=self.dir)
        self.tr = os.path.join(self.home, "sess-1.jsonl")
        self.notes = os.path.join(self.dir, "auto-sess-1.notes.md")
        transcript(self.tr, "do the thing", 160_000)

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def gate(self, event="PreToolUse", **extra):
        ev = {"transcript_path": self.tr, "cwd": self.home, "hook_event_name": event, **extra}
        return run([GATE], self.env, input=json.dumps(ev))

    def read(self, path=None):
        with open(path or os.path.join(self.dir, "auto-sess-1.md"), encoding="utf-8") as f:
            return f.read()

    def keep(self, text):
        os.makedirs(os.path.dirname(self.notes), exist_ok=True)
        with open(self.notes, "w", encoding="utf-8") as f:
            f.write(text)

    def test_a_stopped_write_of_the_notes_is_made_and_leads_the_handoff(self):
        self.keep("old facts")
        self.gate(tool_name="Write", tool_input={"file_path": self.notes, "content": "new facts: 3 of 4 done"})
        self.assertEqual(self.read(self.notes), "new facts: 3 of 4 done")
        handoff = self.read()
        self.assertEqual(handoff.count("new facts: 3 of 4 done"), 1)  # as the notes, not again as a call to redo
        self.assertNotIn("old facts", handoff)
        self.assertNotIn(f"- {self.notes} (", handoff)  # nor as a file the work wrote
        self.assertLess(handoff.index("new facts"), handoff.index("## What the user asked"))

    def test_a_notes_write_the_transcript_holds_too_is_not_shown_for_redoing(self):
        call = {"file_path": self.notes, "content": "new facts"}
        with open(self.tr, "a", encoding="utf-8") as f:
            block = {"type": "tool_use", "id": "n1", "name": "Write", "input": call}
            f.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [block]}}) + "\n")
        self.gate(tool_name="Write", tool_input=call)
        handoff = self.read()
        self.assertNotIn("## INTERRUPTED", handoff)
        self.assertEqual(handoff.count("new facts"), 1)

    def test_a_stopped_edit_of_the_notes_is_made(self):
        self.keep("left: steps 3, 4")
        self.gate(tool_name="Edit", tool_input={"file_path": self.notes, "old_string": "steps 3, 4", "new_string": "step 4"})
        self.assertEqual(self.read(self.notes), "left: step 4")
        self.assertIn("left: step 4", self.read())

    def test_an_edit_that_does_not_apply_is_shown_for_redoing(self):
        self.keep("left: steps 3, 4")
        self.gate(tool_name="Edit", tool_input={"file_path": self.notes, "old_string": "no such text", "new_string": "step 9"})
        self.assertEqual(self.read(self.notes), "left: steps 3, 4")
        handoff = self.read()
        self.assertIn("## INTERRUPTED", handoff)
        self.assertIn("step 9", handoff)

    def test_a_parallel_calls_handoff_gets_the_notes_update(self):
        self.keep("old facts")
        self.gate(tool_name="Bash", tool_input={"command": "echo sibling-call"})
        self.assertIn("old facts", self.read())
        self.gate(tool_name="Write", tool_input={"file_path": self.notes, "content": "new facts"})
        handoff = self.read()
        self.assertIn("echo sibling-call", handoff[handoff.index("## INTERRUPTED"):])
        self.assertIn("new facts", handoff)
        self.assertNotIn("old facts", handoff)
        self.assertLessEqual(len(handoff.encode()), 14_000)

    def test_a_subagents_call_is_not_the_stopped_one(self):
        # a subagent has its own context: the parent's cap lets it go on (2026-12-05: two agents were killed mid-commit)
        r = self.gate(agent_id="a1", tool_name="Bash", tool_input={"command": "echo from-a-subagent"})
        self.assertEqual((r.returncode, r.stdout), (0, ""))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "auto-sess-1.md")))
        self.gate(tool_name="Bash", tool_input={"command": "echo next-step"})
        handoff = self.read()
        self.assertNotIn("echo from-a-subagent", handoff)
        self.assertIn("echo next-step", handoff[handoff.index("## INTERRUPTED"):])  # the main thread's, from the transcript

    def test_a_subagent_does_not_take_the_note(self):
        transcript(self.tr, "do the thing", 130_000)
        self.assertEqual(self.gate(agent_id="a1", tool_name="Bash").stdout, "")
        self.assertIn("auto-sess-1.notes.md", self.gate(tool_name="Bash").stdout)

    def sub(self, ctx_tokens):
        """The subagent a1's own transcript, beside the parent's: every record isSidechain, as Claude Code writes it."""
        path = os.path.join(self.home, "sess-1", "subagents", "agent-a1.jsonl")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        transcript(path, "the agent's task", ctx_tokens)
        with open(path, encoding="utf-8") as f:
            lines = [dict(json.loads(x), isSidechain=True, agentId="a1") for x in f]
        with open(path, "w", encoding="utf-8") as f:
            f.write("".join(json.dumps(x) + "\n" for x in lines))
        return path

    def test_a_subagent_over_its_own_cap_is_denied_but_not_ended(self):
        transcript(self.tr, "do the thing", 20_000)  # the parent is far under the cap
        self.sub(160_000)
        r = self.gate(agent_id="a1", tool_name="Bash", tool_input={"command": "git commit"})
        out = json.loads(r.stdout)
        self.assertNotIn("continue", out)  # continue:false would end the agent with no report
        deny = out["hookSpecificOutput"]
        self.assertEqual(deny["permissionDecision"], "deny")
        self.assertIn("160k >= 150k cap", deny["permissionDecisionReason"])
        self.assertIn("HANDOFF (context cap)", deny["permissionDecisionReason"])
        self.assertFalse(os.path.exists(os.path.join(self.dir, "auto-sess-1.md")))  # the parent goes on

    def test_a_subagent_under_its_cap_goes_on_while_the_parent_is_over(self):
        self.sub(40_000)  # the parent's transcript is at 160k (setUp)
        r = self.gate(agent_id="a1", tool_name="Bash", tool_input={"command": "echo from-a-subagent"})
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_a_subagent_named_transcript_path_wins(self):
        path = self.sub(160_000)
        moved = os.path.join(self.home, "elsewhere.jsonl")
        os.rename(path, moved)
        self.assertEqual(self.gate(agent_id="a1", tool_name="Bash").stdout, "")  # the derived path is gone
        r = self.gate(agent_id="a1", tool_name="Bash", agent_transcript_path=moved)
        self.assertIn('"deny"', r.stdout)

    def test_a_subagent_gets_its_own_note_once(self):
        transcript(self.tr, "do the thing", 20_000)
        self.sub(130_000)
        first = json.loads(self.gate(agent_id="a1", tool_name="Bash").stdout)
        self.assertIn("130k of the 150k cap", first["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.gate(agent_id="a1", tool_name="Bash").stdout, "")

    def test_subagents_can_be_left_uncapped(self):
        self.sub(160_000)
        self.env["CC_CONTINUE_SUBAGENTS"] = "0"
        self.assertEqual(self.gate(agent_id="a1", tool_name="Bash").stdout, "")

    def test_a_subagent_event_other_than_a_tool_call_passes(self):
        self.sub(160_000)
        self.assertEqual(self.gate("SubagentStart", agent_id="a1").stdout, "")

    def test_no_note_when_nothing_will_be_handed_off(self):
        transcript(self.tr, "do the thing", 130_000)
        del self.env["CC_CONTINUE_HANDOFF_DIR"]  # CC_CONTINUE=0 alone: the cap stops the session and writes no handoff
        self.assertEqual(self.gate(tool_name="Bash").stdout, "")

    def test_a_launched_handoff_gets_a_parallel_notes_update(self):
        claude = os.path.join(self.home, "fake_claude.py")
        with open(claude, "w") as f:
            f.write(FAKE_CLAUDE)
        del self.env["CC_CONTINUE"], self.env["CC_CONTINUE_HANDOFF_DIR"]
        self.env.update(CC_CONTINUE_CLAUDE=json.dumps([sys.executable, claude]), CC_CONTINUE_ROUTE="headless",
                        FAKE_CLAUDE_OUT=os.path.join(self.home, "claude-started.json"))
        self.dir = os.path.join(self.home, ".claude", "handoff")
        self.notes = os.path.join(self.dir, "auto-sess-1.notes.md")
        self.keep("old facts")
        self.gate(tool_name="Bash", tool_input={"command": "echo sibling-call"})
        r = self.gate(tool_name="Write", tool_input={"file_path": self.notes, "content": "new facts"})
        self.assertIn("already continuing", r.stdout)
        handoff = self.read()
        self.assertIn("echo sibling-call", handoff[handoff.index("## INTERRUPTED"):])
        self.assertIn("new facts", handoff)
        self.assertNotIn("old facts", handoff)

    def test_a_lock_a_dead_writer_left_is_passed_and_removed(self):
        sys.path.insert(0, FILES)
        import cc_continue_notes
        from pathlib import Path
        target = Path(self.home) / "auto-x.md"
        target.with_suffix(".lock").mkdir()
        with cc_continue_notes.locked(target, wait=0.1):
            ran = True
        self.assertTrue(ran)
        self.assertFalse(target.with_suffix(".lock").exists())


if __name__ == "__main__":
    unittest.main()
