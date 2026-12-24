"""The `guard` component: silent unless a rule fires; denies wasteful Reads, notes wasteful writes."""
import json
import os
import shutil
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from helpers import FILES, fake_home, run  # noqa: E402

GUARD = os.path.join(FILES, "cc_guard.py")


class Guard(unittest.TestCase):
    def setUp(self):
        self.home, self.env = fake_home()
        self.work = os.path.join(self.home, "proj")  # under ~, so the size note's temp-dir skip doesn't apply
        os.makedirs(self.work)

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def hook(self, event, tool, inp, **extra):
        ev = {"hook_event_name": event, "tool_name": tool, "tool_input": inp, "session_id": "s1",
              "cwd": self.work, **extra}
        r = run([GUARD], self.env, input=json.dumps(ev))
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)["hookSpecificOutput"] if r.stdout.strip() else None

    def write(self, name, lines, width=20):
        p = os.path.join(self.work, name)
        with open(p, "w", newline="\n") as f:  # byte counts below assume LF, on Windows too
            f.writelines(f"line {i:<{width}}\n" for i in range(lines))
        return p

    def test_small_read_is_silent(self):
        self.assertIsNone(self.hook("PreToolUse", "Read", {"file_path": self.write("a.py", 50)}))

    def test_big_read_denied_unless_limit(self):
        p = self.write("big.py", 600)  # 26 bytes a line: 15600 bytes
        out = self.hook("PreToolUse", "Read", {"file_path": p})
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("15600 bytes, 600 lines", out["permissionDecisionReason"])
        self.assertIn("Optimize big.py below", out["permissionDecisionReason"])
        self.assertIsNone(self.hook("PreToolUse", "Read", {"file_path": p, "offset": 10, "limit": 50}))

    def test_big_read_of_a_size_exempt_file_does_not_ask_to_optimize(self):
        self.env["CC_GUARD_SIZE"] = "0"
        out = self.hook("PreToolUse", "Read", {"file_path": self.write("big.py", 600)})
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertNotIn("optimize", out["permissionDecisionReason"])

    def test_many_short_lines_under_the_byte_cap_read(self):
        self.assertIsNone(self.hook("PreToolUse", "Read", {"file_path": self.write("long.py", 500)}))  # 13000 bytes

    def test_few_long_lines_over_the_byte_cap_are_denied(self):
        out = self.hook("PreToolUse", "Read", {"file_path": self.write("wide.md", 100, width=200)})
        self.assertIn("100 lines", out["permissionDecisionReason"])

    def tool_result(self, lines, width):
        os.makedirs(os.path.join(self.work, "tool-results"), exist_ok=True)
        return self.write(os.path.join("tool-results", "b1.txt"), lines, width=width)

    def test_long_tool_output_read_is_shortened_not_denied(self):
        """A refusal cost a call each time (33 on 2026-12-24): the lines that fit are shown, with where to go on."""
        p = self.tool_result(100, 194)  # 200 bytes a line: 40 fit in 8000
        out = self.hook("PreToolUse", "Read", {"file_path": p})
        self.assertNotIn("permissionDecision", out)
        self.assertEqual(out["updatedInput"], {"file_path": p, "limit": 40})
        self.assertIn("lines 1-40 of 100", out["additionalContext"])
        self.assertIn("offset=41", out["additionalContext"])
        out = self.hook("PreToolUse", "Read", {"file_path": p, "offset": 41})
        self.assertEqual(out["updatedInput"], {"file_path": p, "offset": 41, "limit": 40})
        self.assertIn("lines 41-80 of 100", out["additionalContext"])

    def test_tail_of_a_long_tool_output_that_fits_reads_as_asked(self):
        p = self.tool_result(100, 194)
        self.assertIsNone(self.hook("PreToolUse", "Read", {"file_path": p, "offset": 90}))

    def test_long_tool_output_of_one_giant_line_is_denied(self):
        out = self.hook("PreToolUse", "Read", {"file_path": self.tool_result(1, 9000)})
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("persisted tool output", out["permissionDecisionReason"])

    def test_transcript_read_denied(self):
        p = self.write("t.jsonl", 100, width=100)
        out = self.hook("PreToolUse", "Read", {"file_path": p})
        self.assertIn("transcript", out["permissionDecisionReason"])

    def test_off_switch(self):
        self.env["CC_GUARD"] = "0"
        self.assertIsNone(self.hook("PreToolUse", "Read", {"file_path": self.write("big.py", 600)}))

    def test_heredoc_rewrite_of_existing_file_is_noted_once(self):
        p = self.write("m.py", 100)
        cmd = f"cd {self.work} && cat > m.py <<'EOF'\nbody > not_a_target.py\nEOF"
        for attempt in range(2):
            self.assertIsNone(self.hook("PreToolUse", "Bash", {"command": cmd}, tool_use_id=f"t{attempt}"))
            with open(p) as f:
                text = f.read().replace("line 5 ", "line five ")
            with open(p, "w", newline="\n") as f:
                f.write(text)
            out = self.hook("PostToolUse", "Bash", {"command": cmd}, tool_use_id=f"t{attempt}")
            if attempt == 0:
                self.assertIn("Edit sends only the changed lines", out["additionalContext"])
            else:
                self.assertIsNone(out)  # once per file per session
        self.assertFalse(os.path.exists(os.path.join(self.work, "not_a_target.py")))

    def test_growing_past_limit_is_noted_shrinking_is_not(self):
        self.assertIsNone(self.hook("PostToolUse", "Edit", {"file_path": self.write("ok.py", 500),
                                                             "old_string": "a", "new_string": "abc"}))  # 13000 bytes
        p = self.write("g.py", 600)
        self.assertIsNone(self.hook("PostToolUse", "Edit", {"file_path": p, "old_string": "abc", "new_string": "a"}))
        out = self.hook("PostToolUse", "Edit", {"file_path": p, "old_string": "a", "new_string": "abc"})
        self.assertIn("15600 bytes", out["additionalContext"])
        self.env["CC_GUARD_SIZE"] = "0"
        q = self.write("h.py", 600)
        self.assertIsNone(self.hook("PostToolUse", "Edit", {"file_path": q, "old_string": "a", "new_string": "abc"}))

    def test_orphaned_snapshots_are_swept(self):
        state = os.path.join(self.home, ".claude", "cache", "cc-guard")
        old = time.time() - 3 * 3600
        files = {"denied/pre-t1.json": old, "idle/noted.json": time.time() - 8 * 86400,
                 "live/pre-t2.json": time.time(), "live/noted.json": old}
        for rel, mtime in files.items():
            os.makedirs(os.path.dirname(os.path.join(state, rel)), exist_ok=True)
            with open(os.path.join(state, rel), "w") as f:
                f.write("{}")
            os.utime(os.path.join(state, rel), (mtime, mtime))
        self.write("m.py", 40)
        self.hook("PreToolUse", "Bash", {"command": f"cat > {self.work}/m.py <<'EOF'\nx\nEOF"}, tool_use_id="t3")
        self.assertFalse(os.path.exists(os.path.join(state, "denied")))  # snapshot and its empty dir
        self.assertFalse(os.path.exists(os.path.join(state, "idle")))
        self.assertEqual(sorted(os.listdir(os.path.join(state, "live"))), ["noted.json", "pre-t2.json"])
        self.assertTrue(os.path.exists(os.path.join(state, "s1", "pre-t3.json")))

    def test_heredoc_targets(self):
        sys.path.insert(0, FILES)
        import cc_guard_writes
        got = cc_guard_writes.heredoc_targets("cd /x && cat > a.py <<'EOF'\ncat > no.py\nEOF\ntee -a b <<E\nE\n"
                                              "python3 - <<'EOF' 2>&1 >/dev/null\nEOF\ncat <<EOF >c.txt\nEOF", "/w")
        self.assertEqual([p.as_posix() for p in got], ["/x/a.py", "/x/c.txt"])


if __name__ == "__main__":
    unittest.main()
