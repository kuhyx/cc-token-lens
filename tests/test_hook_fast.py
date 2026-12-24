"""A hook with nothing to say answers without the slow imports (kuhy, 2026-12-24: at most 100 ms a hook)."""
import json
import os
import shutil
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from helpers import FILES, fake_home, run  # noqa: E402

sys.path.insert(0, FILES)
import cc_hook_fast as fast  # noqa: E402

SLOW = {"json", "re", "pathlib", "subprocess", "hashlib", "tempfile", "typing"}


def call(tokens, **extra):
    usage = {"input_tokens": 1, "cache_read_input_tokens": tokens - 1}
    return {"type": "assistant", "message": {"role": "assistant", "model": "m", "usage": usage}, **extra}


class Fast(unittest.TestCase):
    def setUp(self):
        self.home, self.env = fake_home()
        self.transcript = os.path.join(self.home, "t.jsonl")
        self.write([call(1000)])

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def write(self, rows):
        with open(self.transcript, "w", encoding="utf-8", newline="\n") as f:
            f.write("".join(json.dumps(r) + "\n" for r in rows))

    def test_loads_reads_what_json_reads(self):
        for value in ({"a": [1, 2.5, -3e9, True, None, "zażółć \n \" \\ \u2028"], "b": {"c": {}}}, [], "x", 7):
            for text in (json.dumps(value), json.dumps(value, ensure_ascii=False, indent=2) + "\n"):
                self.assertEqual(fast.loads(text), value)
                self.assertEqual(fast.loads(text.encode()), value)

    def test_loads_refuses_what_is_not_json(self):
        for text in ("", "{", "{} x", "nope", '{"a": }'):
            with self.assertRaises(ValueError):
                fast.loads(text)

    def test_last_call_is_found_behind_a_long_tool_result_and_a_subagents_calls(self):
        self.write([call(5000), {"type": "user", "message": {"role": "user", "content": "x" * 200_000}},
                    call(9000, isSidechain=True)])
        self.assertEqual(fast.last_call(self.transcript), (5000, "m"))
        self.assertEqual(fast.last_call(self.transcript, sidechain=True), (9000, "m"))

    def quiet(self, script, event):
        """Run the hook with -v: no output, and none of the slow modules loaded."""
        base = {"session_id": "s", "transcript_path": self.transcript, "cwd": self.home}
        r = run(["-S", "-s", "-v", os.path.join(FILES, script)], self.env, input=json.dumps({**base, **event}))
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr[-500:])
        loaded = {ln.split("'")[1] for ln in r.stderr.splitlines() if ln.startswith("import '")}
        self.assertIn("cc_hook_fast", loaded)
        self.assertEqual(loaded & SLOW, set())

    def test_quiet_calls_load_nothing_slow(self):
        bash = {"tool_name": "Bash", "tool_input": {"command": "ls -la"}}
        read = {"tool_name": "Read", "tool_input": {"file_path": self.transcript}}
        for script in ("cc_guard.py", "cc_continue_gate.py"):
            for call_ in (bash, read):
                self.quiet(script, {"hook_event_name": "PreToolUse", **call_})
        photo = os.path.join(self.home, "Photo.JPG")  # far over the size limit, but no rule reads an image
        with open(photo, "wb") as f:
            f.write(b"\xff\xd8" + b"x" * 100_000)
        self.quiet("cc_guard.py", {"hook_event_name": "PreToolUse", "tool_name": "Read", "tool_input": {"file_path": photo}})
        self.quiet("cc_guard.py", {"hook_event_name": "PostToolUse", **bash})
        self.quiet("cc_continue_gate.py", {"hook_event_name": "UserPromptSubmit", "prompt": "hi"})
        self.quiet("cc_strip_pending.py", {"hook_event_name": "UserPromptSubmit", "prompt": "hi"})


if __name__ == "__main__":
    unittest.main()
