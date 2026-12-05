"""The `continue` component: cap gate, zero-token handoff, terminal-agnostic launcher."""
import json
import os
import shutil
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from helpers import FILES, fake_home, run  # noqa: E402

GATE = os.path.join(FILES, "cc_continue_gate.py")
HANDOFF = os.path.join(FILES, "cc_continue_handoff.py")
LAUNCH = os.path.join(FILES, "cc_continue_launch.py")
# Stands in for `claude`: answers --help, otherwise records how it was started.
FAKE_CLAUDE = r'''
import json, os, sys, time
if "--help" in sys.argv:
    print("  --name <name>  --model <m>")
    sys.exit(0)
with open(os.environ["FAKE_CLAUDE_OUT"], "w", encoding="utf-8") as f:
    json.dump({"argv": sys.argv[1:], "cwd": os.getcwd()}, f)
time.sleep(float(os.environ.get("FAKE_CLAUDE_SLEEP", "0")))  # stay up like a real session
'''
TERMINAL_VARS = ("TMUX", "STY", "ZELLIJ", "WEZTERM_PANE", "KITTY_WINDOW_ID", "TERM_PROGRAM", "WT_SESSION",
                 "DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "CC_CONTINUE_TERMINAL",
                 "CC_CONTINUE_ROUTE", "CC_CONTINUE", "CC_CONTINUE_CAP", "CLAUDECODE")


def rec(kind, content, **kw):
    role = "assistant" if kind == "assistant" else "user"
    return {"type": kind, "message": {"role": role, "content": content, **kw}}


def transcript(path, prompt, ctx_tokens, pending_cmd="echo next-step"):
    usage = {"input_tokens": 10, "cache_read_input_tokens": ctx_tokens - 10, "output_tokens": 5}
    lines = [
        rec("user", prompt),
        rec("assistant", [{"type": "text", "text": "Reading the config first."},
                          {"type": "tool_use", "id": "t1", "name": "Bash",
                           "input": {"command": "cat config", "description": "Read config"}}],
            model="claude-test-1", usage=usage),
        rec("user", [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]),
        rec("assistant", [{"type": "text", "text": "Config read; now the next step."},
                          {"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": pending_cmd}}],
            model="claude-test-1", usage=usage),
    ]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(json.dumps(x) for x in lines) + "\n")


class Continue(unittest.TestCase):
    def setUp(self):
        self.home, self.env = fake_home()
        for k in TERMINAL_VARS:
            self.env.pop(k, None)
        self.claude = os.path.join(self.home, "fake_claude.py")
        with open(self.claude, "w") as f:
            f.write(FAKE_CLAUDE)
        self.out = os.path.join(self.home, "claude-started.json")
        self.env.update(CC_CONTINUE_CLAUDE=json.dumps([sys.executable, self.claude]),
                        FAKE_CLAUDE_OUT=self.out, CC_CONTINUE_ROUTE="headless")
        self.work = os.path.join(self.home, "my project")  # a space on purpose
        os.makedirs(os.path.join(self.work))
        self.tr = os.path.join(self.home, "sess-1.jsonl")

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def gate(self, event, tr=None):
        ev = {"transcript_path": tr or self.tr, "cwd": self.work, "hook_event_name": event,
              "prompt": "also add docs" if event == "UserPromptSubmit" else None}
        return run([GATE], self.env, input=json.dumps(ev))

    def wait_started(self):
        for _ in range(200):
            if os.path.exists(self.out):
                with open(self.out, encoding="utf-8") as f:
                    return json.load(f)
            time.sleep(0.05)
        memo = os.path.join(self.home, ".claude", "cache", "cc-continue")
        logs = [open(os.path.join(r, n)).read() for r, _d, ns in os.walk(memo) for n in ns]
        self.fail(f"the fake claude was never started; launcher output: {logs}")

    def test_under_cap_is_silent(self):
        transcript(self.tr, "do the thing", 20_000)
        r = self.gate("PreToolUse")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))

    def test_cap_stops_turn_writes_handoff_and_launches_once(self):
        transcript(self.tr, "do the thing", 160_000)
        r = self.gate("PreToolUse")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertFalse(out["continue"])
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("160k >= 150k cap", out["stopReason"])
        handoff = os.path.join(self.home, ".claude", "handoff", "auto-sess-1.md")
        with open(handoff, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("do the thing", text)
        self.assertIn("Config read; now the next step.", text)
        self.assertIn("INTERRUPTED", text)
        self.assertIn("echo next-step", text)

        started = self.wait_started()
        self.assertEqual(started["argv"][-1], f"Implement {handoff}")  # one argv item despite spaces
        self.assertIn("-p", started["argv"])
        self.assertEqual(started["argv"][started["argv"].index("--model") + 1], "claude-test-1")
        self.assertEqual(os.path.realpath(started["cwd"]), os.path.realpath(self.work))

        # a prompt typed into the capped session: blocked, told where work goes on, no second launch
        os.remove(self.out)
        r = self.gate("UserPromptSubmit")
        self.assertEqual(r.returncode, 2)
        self.assertIn("already continuing", r.stderr)
        time.sleep(1)
        self.assertFalse(os.path.exists(self.out))

    def test_opt_out_keeps_cap_but_never_launches(self):
        transcript(self.tr, "do the thing", 160_000)
        self.env["CC_CONTINUE"] = "0"
        r = self.gate("UserPromptSubmit")
        self.assertEqual(r.returncode, 2)
        self.assertIn("/clear", r.stderr)
        time.sleep(1)
        self.assertFalse(os.path.exists(self.out))

    def test_headless_run_gets_handoff_in_its_dir_and_no_launch(self):
        transcript(self.tr, "do the thing", 160_000)
        state = os.path.join(self.home, "ticket")
        self.env.update(CC_CONTINUE="0", CC_CONTINUE_HANDOFF_DIR=state)
        r = self.gate("PreToolUse")
        out = json.loads(r.stdout)
        self.assertFalse(out["continue"])
        handoff = os.path.join(state, "auto-sess-1.md")
        self.assertIn(handoff, out["stopReason"])
        with open(handoff, encoding="utf-8") as f:
            self.assertIn("do the thing", f.read())
        time.sleep(1)
        self.assertFalse(os.path.exists(self.out))
        self.assertFalse(os.path.exists(os.path.join(self.home, ".claude", "handoff", "auto-sess-1.md")))

    def test_chained_handoff_carries_the_original_ask(self):
        transcript(self.tr, "the original ask", 160_000)
        r = run([HANDOFF, self.tr, self.work], self.env)
        first = r.stdout.strip()
        tr2 = os.path.join(self.home, "sess-2.jsonl")
        transcript(tr2, f"Implement {first}", 160_000)
        r = run([HANDOFF, tr2, self.work, "--stdout"], self.env)
        self.assertIn("the original ask", r.stdout)
        code = ("import sys;from pathlib import Path;sys.path.insert(0,sys.argv[1]);import cc_continue_handoff as h;"
                "print(h.chain_depth(Path(sys.argv[2])))")
        self.assertEqual(run(["-c", code, FILES, tr2], self.env).stdout.strip(), "1")

    def test_launcher_dry_run_adds_wrapper_flags(self):
        wf = os.path.join(self.home, ".claude", "wrapper-flags")
        os.makedirs(os.path.dirname(wf), exist_ok=True)
        with open(wf, "w") as f:
            f.write("--system-prompt-file\n/p/min prompt.txt\n--strict-mcp-config\n\n--disallowedTools=Skill\n")
        self.env.pop("CC_CONTINUE_ROUTE")
        r = run([LAUNCH, os.path.join(self.home, "h.md"), self.work, "--dry-run"], self.env)
        d = json.loads(r.stdout)
        i = d["argv"].index("--system-prompt-file")
        self.assertEqual(d["argv"][i:i + 4], ["--system-prompt-file", "/p/min prompt.txt", "--strict-mcp-config",
                                              "--disallowedTools=Skill"])
        self.assertIn("--name", d["argv"])
        self.assertEqual(d["detail"][-1], "headless")

    def test_launch_failure_is_reported(self):
        self.env["CC_CONTINUE_CLAUDE"] = ""
        self.env["PATH"] = self.home  # no claude anywhere
        r = run([LAUNCH, os.path.join(self.home, "h.md"), self.work], self.env)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(json.loads(r.stdout)["route"], "failed")


class HandoffSize(unittest.TestCase):
    """The handoff stays under cc_guard's 15 KB Read cap, so the fresh session reads it in one call."""

    def setUp(self):
        self.home, self.env = fake_home()
        self.work = os.path.join(self.home, "w")
        os.makedirs(self.work)

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def big_transcript(self, path, first):
        paste = "Claude Code v2\n" + "\n" * 40 + "MCP servers ✔ slack " + "ł" * 3000
        lines = [rec("user", first)]
        for i in range(12):
            lines.append(rec("user", f"ask {i} " + "żółw " * 1500 + paste))
            lines.append(rec("assistant", [{"type": "text", "text": f"step {i} " + "x" * 2000},
                                           {"type": "tool_use", "id": f"t{i}", "name": "Bash",
                                            "input": {"command": "echo " + "y" * 9000, "description": f"d{i}"}}]))
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(json.dumps(x) for x in lines) + "\n")

    def test_a_long_chain_of_big_prompts_stays_under_the_cap(self):
        size = None
        prev = "the original ask"
        for n in range(4):  # each session carries the one before's prompts on
            tr = os.path.join(self.home, f"sess-{n}.jsonl")
            self.big_transcript(tr, prev)
            out = run([HANDOFF, tr, self.work], self.env).stdout.strip()
            with open(out, "rb") as f:
                data = f.read()
            size = len(data)
            self.assertLessEqual(size, 14_000, f"hop {n}")
            text = data.decode("utf-8")
            self.assertIn("## Your job", text)
            self.assertIn("ask 11", text)
            self.assertNotIn("\n\n\n", text.split("## Progress log")[0])  # a pasted screen's blank lines collapse
            prev = f"Implement {out}"
        self.assertIn("the original ask", text)
        self.assertGreater(size, 8_000)  # it shrinks to fit, not to nothing

    def test_a_small_handoff_is_untouched(self):
        tr = os.path.join(self.home, "small.jsonl")
        transcript(tr, "do the thing", 160_000)
        out = run([HANDOFF, tr, self.work, "--stdout"], self.env).stdout
        self.assertIn("### Prompt 1\n\ndo the thing\n", out)
        self.assertIn("Config read; now the next step.", out)
        self.assertIn('"command": "echo next-step"', out)

    def test_squeeze_keeps_head_and_tail_under_the_cap(self):
        sys.path.insert(0, FILES)
        import cc_continue_handoff as h
        text = "# head\n" + "ż" * 20_000 + "\n## Repo state at handoff\n\nrepo\n## Your job\nfinish\n"
        out = h.squeeze(text)
        self.assertLessEqual(len(out.encode("utf-8")), h.MAX_BYTES)
        self.assertTrue(out.startswith("# head\n"))
        self.assertTrue(out.endswith("## Your job\nfinish\n"))


class EmulatorArgs(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, FILES)
        import cc_continue_routes
        self.m = cc_continue_routes

    def test_argv_forms(self):
        self.assertEqual(self.m.emulator_argv("/usr/bin/konsole", "/w", "x"), ["/usr/bin/konsole", "--workdir", "/w", "-e", "sh", "-c", "x"])
        self.assertEqual(self.m.emulator_argv("/usr/bin/tilix", "/w", "a b"), ["/usr/bin/tilix", "-w", "/w", "-e", "sh -c 'a b'"])
        self.assertEqual(self.m.emulator_argv("/opt/unknown-term", "/w", "x"), ["/opt/unknown-term", "-e", "sh", "-c", "x"])

    def test_current_emulator_first(self):
        env = {"KONSOLE_VERSION": "1", "PATH": os.environ.get("PATH", "")}
        old = self.m.shutil.which
        self.m.shutil.which = lambda n, path=None: "/bin/" + n
        try:
            self.assertEqual(self.m.emulator_candidates(env)[0], "/bin/konsole")
        finally:
            self.m.shutil.which = old


class TerminatorRoute(unittest.TestCase):
    """Inside Terminator: a tab only when --new-tab lands in the caller's window."""

    def setUp(self):
        sys.path.insert(0, FILES)
        import cc_continue_linux
        self.m = cc_continue_linux

    def test_choose_route(self):
        self.assertEqual(self.m.choose_route("a", ["a", "b"], {"a": "w1"}), "tab")
        self.assertEqual(self.m.choose_route("b", ["a", "b"], {"a": "w1", "b": "w1"}), "tab")
        self.assertEqual(self.m.choose_route("b", ["a", "b"], {"a": "w1", "b": "w2"}), "window")
        self.assertEqual(self.m.choose_route("", ["a"], {"a": "w1"}), "window")

    def test_workspace_of_title(self):
        win = lambda i, t: {"window": i, "name": t, "window_properties": {"class": "Terminator"}}
        tree = {"nodes": [{"type": "workspace", "name": "2", "nodes": [win(7, "* claude"), win(8, "other")]},
                          {"type": "workspace", "name": "5", "nodes": [win(9, "other")]}]}
        self.assertEqual(self.m.workspace_of_title(tree, "! claude"), "2")  # leading glyph ignored
        self.assertIsNone(self.m.workspace_of_title(tree, "other"))  # ambiguous

    def test_script_exports_path(self):
        import cc_continue_launch
        self.assertIn("export PATH=", cc_continue_launch.posix_script(["claude"], "/w"))


class HandoffActions(unittest.TestCase):
    """Tool one-liners stay short: a read-only Bash call keeps only its description."""

    def setUp(self):
        sys.path.insert(0, FILES)
        import cc_continue_handoff
        self.h = cc_continue_handoff

    def line(self, cmd, desc="Do it"):
        return self.h.action_line({"name": "Bash", "input": {"command": cmd, "description": desc}})

    def test_read_only_keeps_description_only(self):
        self.assertEqual(self.line("cat a.py 2>&1 | head; ls >/dev/null"), "Bash: Do it")

    def test_writes_keep_clipped_command(self):
        for cmd in ("cat > a.py <<'EOF'\nx\nEOF", "sed -i s/a/b/ f", "git commit -m x", "python3 -c \"open('f','w')\""):
            self.assertIn("`", self.line(cmd), cmd)
        self.assertLessEqual(len(self.line("rm " + "x" * 500)), len("Bash: Do it -- ``") + self.h.MAX_CMD)


if __name__ == "__main__":
    unittest.main()
