"""The capped session's own agents are refused at the cap, the launcher waits for them (or ends the old claude)
before the new session opens, and the handoff says how each ended."""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
from helpers import FILES, fake_home, run, written  # noqa: E402
from test_continue import TERMINAL_VARS, transcript  # noqa: E402

sys.path.insert(0, FILES)
import cc_continue_agents as ag  # noqa: E402
import cc_continue_settle as st  # noqa: E402
from cc_continue_fit import MAX_BYTES  # noqa: E402

GATE = os.path.join(FILES, "cc_continue_gate.py")
LAUNCH = os.path.join(FILES, "cc_continue_launch.py")


def rec(kind, content, **kw):
    msg = {"role": "assistant" if kind == "assistant" else "user", "content": content, **kw}
    return {"type": kind, "isSidechain": True, "cwd": "/session/cwd", "message": msg}


def ask(text="the agent's task"):
    return rec("user", text)


def call(cmd="ls", tid="t1"):
    return rec("assistant", [{"type": "tool_use", "id": tid, "name": "Bash", "input": {"command": cmd}}],
               stop_reason="tool_use")


def result(tid="t1", text="ok"):
    return rec("user", [{"type": "tool_result", "tool_use_id": tid, "content": text}])


def say(text):
    return rec("assistant", [{"type": "text", "text": text}], stop_reason="end_turn")


def agent(session_dir, aid, records, meta=None, age=0.0):
    path = os.path.join(session_dir, "subagents", f"agent-{aid}.jsonl")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("".join(json.dumps(r) + "\n" for r in records))
    with open(path[:-len(".jsonl")] + ".meta.json", "w", encoding="utf-8") as f:
        json.dump({"description": f"task {aid}", **(meta or {})}, f)
    if age:
        t = time.time() - age
        os.utime(path, (t, t))
    return path


class Isolated(unittest.TestCase):
    """The modules imported here, with their state dir in a throw-away folder."""

    def setUp(self):
        self.home, self.env = fake_home()
        self.state = Path(self.home) / "state"
        self._was = ag.STATE_DIR
        ag.STATE_DIR = self.state
        self.tr = Path(self.home) / "sess-1.jsonl"
        self.tr.write_text("", encoding="utf-8")
        self.sess = str(self.tr.with_suffix(""))

    def tearDown(self):
        ag.STATE_DIR = self._was
        shutil.rmtree(self.home, ignore_errors=True)

    def states(self, pid=None):
        return {a["id"]: a["state"] for a in ag.agents(self.tr, pid)}


class Running(Isolated):
    def test_each_way_an_agent_ends(self):
        agent(self.sess, "run1", [ask(), call()])                              # its call is out
        agent(self.sess, "run2", [ask(), call(), result()])                    # waiting on the model
        agent(self.sess, "fin", [ask(), call(), result(), say("All done: 3 commits.")])
        agent(self.sess, "hand", [ask(), call(), result(), say("HANDOFF (context cap)\n\nGoal: ...")])
        agent(self.sess, "stop", [ask(), call(), result(), rec("user", [{"type": "text", "text": "[Request interrupted by user]"}])])
        agent(self.sess, "meta", [ask(), call()], meta={"finished": True})    # stopped: Claude Code marked it
        agent(self.sess, "stale", [ask(), call()], age=ag.RECENT + 60)        # nothing written for 30 min
        self.assertEqual(self.states(), {"run1": "running", "run2": "running", "fin": "finished", "hand": "handed off",
                                         "stop": "stopped", "meta": "stopped", "stale": "stopped"})

    def test_a_reply_split_over_records_counts_as_one_and_a_thinking_record_before_a_call_does_not_end_it(self):
        thinking = rec("assistant", [{"type": "thinking", "thinking": ""}], stop_reason="tool_use")
        agent(self.sess, "a", [ask(), thinking])
        agent(self.sess, "b", [ask(), rec("assistant", [{"type": "thinking", "thinking": ""}], stop_reason="end_turn"),
                               say("part one"), {"type": "attachment"}, say("part two")])
        got = {a["id"]: a for a in ag.agents(self.tr)}
        self.assertEqual(got["a"]["state"], "running")
        self.assertEqual((got["b"]["state"], got["b"]["reply"]), ("finished", "part one\n\npart two"))

    def test_its_claude_gone_means_not_running(self):
        agent(self.sess, "a", [ask(), call()])
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        self.assertEqual(self.states(p.pid), {"a": "stopped"})

    def test_its_folder_is_the_worktree_else_where_its_calls_cd_else_the_session_cwd(self):
        agent(self.sess, "wt", [ask(), call()], meta={"worktreePath": "/repo/.claude/worktrees/x", "worktreeBranch": "wb"})
        agent(self.sess, "cd", [ask(), call("cd '/repo/other wt' && git status")])
        agent(self.sess, "none", [ask(), call("git status")])
        got = {a["id"]: (a["workdir"], a["branch"]) for a in ag.agents(self.tr)}
        self.assertEqual(got, {"wt": ("/repo/.claude/worktrees/x", "wb"), "cd": ("/repo/other wt", ""),
                               "none": ("/session/cwd", "")})

    def test_a_bash_tasks_command_is_taken_out_of_claudes_wrapper(self):
        args = ("/usr/bin/zsh -c source /snap.sh 2>/dev/null || true && eval 'pytest -k '\"'\"'x'\"'\"' | tail' "
                "< /dev/null && pwd -P >| /tmp/claude-1-cwd")
        self.assertEqual(ag.command_of(args), "pytest -k 'x' | tail")

    @unittest.skipIf(os.name == "nt", "no process tree on Windows")
    def test_the_claude_pid_is_the_nearest_claude_ancestor(self):
        fake = os.path.join(self.home, "claude")  # a script named claude, whose child asks (macOS renames a linked python)
        child = f"import sys; sys.path.insert(0, {FILES!r}); import cc_continue_agents as a; print(a.claude_pid())"
        with open(fake, "w") as f:
            f.write('#!/bin/sh\necho $$\n"$@"\nexit 0\n')
        os.chmod(fake, 0o755)
        mine, found = subprocess.run([fake, sys.executable, "-c", child], capture_output=True, text=True, timeout=30).stdout.split()
        self.assertEqual(mine, found)
        self.assertTrue(ag.is_claude("claude", "claude --model x"))
        self.assertTrue(ag.is_claude("node", "node /usr/lib/node_modules/@anthropic-ai/claude-code/cli.js"))
        self.assertFalse(ag.is_claude("zsh", "zsh -c claude"))


class Wait(Isolated):
    HANDOFF = "# Continue\n\nlog\n\n## Repo state at handoff\n\n```\n(clean)\n```\n\n## Your job\nContinue it.\n"

    def setUp(self):
        super().setUp()
        self.handoff = Path(self.home) / "auto-sess-1.md"
        self.handoff.write_text(self.HANDOFF, encoding="utf-8")

    def mark(self, pid=None, at=None):
        self.state.mkdir(parents=True, exist_ok=True)
        ag.marker("sess-1").write_text(json.dumps({"pid": pid, "time": at or time.time()}), encoding="utf-8")

    def test_it_waits_till_a_running_agent_replies(self):
        path = agent(self.sess, "a", [ask(), call()], meta={"worktreePath": "/wt/a"})
        self.mark()

        def reply():
            time.sleep(0.5)
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(result()) + "\n" + json.dumps(say("HANDOFF (parent session moved)\n\nnext: X")) + "\n")
        threading.Thread(target=reply).start()
        t = time.monotonic()
        r = st.settle(self.tr, self.handoff, wait=10)
        self.assertLess(time.monotonic() - t, 5)
        self.assertEqual((r["waited_for"], r["killed"]), (["a"], []))
        text = self.handoff.read_text(encoding="utf-8")
        self.assertIn("### task a: handed off", text)
        self.assertIn("`/wt/a`", text)
        self.assertIn("> next: X", text)
        self.assertLess(text.index(st.SECTION), text.index(st.JOB + "\n" + st.JOB_LINE))
        whole = (Path(self.home) / "auto-sess-1.agent-a.md").read_text(encoding="utf-8")
        self.assertIn("HANDOFF (parent session moved)\n\nnext: X", whole)

    def test_agents_done_before_the_cap_are_left_out_and_those_done_after_it_are_in(self):
        agent(self.sess, "old", [ask(), say("old result")], age=600)
        agent(self.sess, "new", [ask(), say("a result the old session never saw")])
        self.mark(at=time.time() - 60)
        r = st.settle(self.tr, self.handoff, wait=1)
        self.assertEqual((r["agents"], r["waited_for"]), (1, []))
        text = self.handoff.read_text(encoding="utf-8")
        self.assertIn("### task new: finished", text)
        self.assertNotIn("task old", text)

    def test_no_agents_leaves_the_handoff_as_it_was(self):
        st.settle(self.tr, self.handoff, wait=1)
        self.assertEqual(self.handoff.read_text(encoding="utf-8"), self.HANDOFF)

    @unittest.skipIf(os.name == "nt", "signals")
    def test_at_the_timeout_the_old_claude_is_ended_and_the_handoff_says_so(self):
        agent(self.sess, "a", [ask(), call("sleep 999")])
        old = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            self.mark(pid=old.pid)
            t = time.monotonic()
            r = st.settle(self.tr, self.handoff, wait=0.5)
            self.assertLess(time.monotonic() - t, 8)
            self.assertIn(old.pid, r["killed"])
            self.assertIsNotNone(old.wait(timeout=5))
        finally:
            old.kill()
        text = self.handoff.read_text(encoding="utf-8")
        self.assertIn("### task a: killed at timeout", text)
        self.assertIn("git status", text)

    def test_without_a_pid_an_agent_still_running_is_flagged(self):
        agent(self.sess, "a", [ask(), call()])
        r = st.settle(self.tr, self.handoff, wait=0.3)
        self.assertEqual(r["killed"], [])
        self.assertIn("task a: still running: could not stop it", self.handoff.read_text(encoding="utf-8"))

    def test_the_section_is_written_once_and_the_handoff_stays_under_its_cap(self):
        big = "# Continue\n\n" + "- a long progress line\n" * 560 + self.HANDOFF.split("\n", 2)[2]
        self.handoff.write_text(big, encoding="utf-8")
        for i in range(6):
            agent(self.sess, f"a{i}", [ask(), say("HANDOFF (context cap)\n\n" + "fact. " * 1500)])
        self.mark(at=time.time() - 60)
        st.settle(self.tr, self.handoff, wait=1)
        st.settle(self.tr, self.handoff, wait=1)  # a retried launch
        text = self.handoff.read_text(encoding="utf-8")
        self.assertLessEqual(len(text.encode("utf-8")), MAX_BYTES)
        self.assertEqual(text.count(st.SECTION), 1)
        self.assertEqual(text.count(st.JOB_LINE), 1)
        self.assertIn("### task a5: handed off", text)
        self.assertTrue(text.startswith("# Continue"))
        self.assertLessEqual(len((Path(self.home) / "auto-sess-1.agent-a0.md").read_bytes()), st.MAX_REPLY)


class Gate(unittest.TestCase):
    """The gate's side: the marker at the main thread's cap, and the refusal every agent of that session gets."""

    def setUp(self):
        self.home, self.env = fake_home()
        for k in TERMINAL_VARS:
            self.env.pop(k, None)
        self.env.update(CC_CONTINUE="0", CC_CONTINUE_HANDOFF_DIR=os.path.join(self.home, "handoff"))
        self.tr = os.path.join(self.home, "sess-1.jsonl")
        self.marker = os.path.join(self.home, ".claude", "cache", "cc-continue", "capped-sess-1")
        transcript(self.tr, "do the thing", 160_000)

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def gate(self, **extra):
        ev = {"transcript_path": self.tr, "cwd": self.home, "hook_event_name": "PreToolUse", "tool_name": "Bash",
              "tool_input": {"command": "make"}, **extra}
        return run([GATE], self.env, input=json.dumps(ev))

    def test_the_cap_marks_the_session_and_its_agents_are_then_refused_but_not_ended(self):
        agent(os.path.join(self.home, "sess-1"), "a1", [ask(), call()])
        self.assertEqual(self.gate(agent_id="a1").stdout, "")  # before the cap: it goes on
        self.gate()
        with open(self.marker, encoding="utf-8") as f:
            self.assertLessEqual(json.load(f)["time"], time.time())
        out = json.loads(self.gate(agent_id="a1").stdout)
        self.assertNotIn("continue", out)
        deny = out["hookSpecificOutput"]
        self.assertEqual(deny["permissionDecision"], "deny")
        self.assertIn("HANDOFF (parent session moved)", deny["permissionDecisionReason"])

    def test_the_refusal_holds_with_subagents_uncapped_too(self):
        self.gate()
        self.env["CC_CONTINUE_SUBAGENTS"] = "0"
        self.assertIn("parent session moved", self.gate(agent_id="a1").stdout)

    def test_a_session_under_the_cap_again_lets_its_agents_work(self):
        self.gate()
        transcript(self.tr, "do the thing", 20_000)  # /compact
        self.gate()
        self.assertFalse(os.path.exists(self.marker))
        self.assertEqual(self.gate(agent_id="a1").stdout, "")


FAKE_CLAUDE = r'''
import json, os, sys
if "--help" in sys.argv:
    sys.exit(0)
handoff = sys.argv[-1].split(" ", 1)[1]
with open(os.environ["FAKE_CLAUDE_OUT"], "a", encoding="utf-8") as f:
    f.write(json.dumps({"saw": open(handoff, encoding="utf-8").read()}) + "\n")
'''


@unittest.skipIf(os.name == "nt", "the custom route runs an sh script")
class Launcher(unittest.TestCase):
    def test_the_new_session_starts_only_after_the_section_is_written(self):
        home, env = fake_home()
        try:
            for k in TERMINAL_VARS:
                env.pop(k, None)
            claude, out = os.path.join(home, "fake_claude.py"), os.path.join(home, "starts.jsonl")
            with open(claude, "w") as f:
                f.write(FAKE_CLAUDE)
            tr = os.path.join(home, "sess-1.jsonl")
            transcript(tr, "do the thing", 160_000)
            agent(os.path.join(home, "sess-1"), "a1", [ask(), call()])
            handoff = os.path.join(home, "auto-sess-1.md")
            with open(handoff, "w", encoding="utf-8") as f:
                f.write(Wait.HANDOFF)
            env.update(CC_CONTINUE_CLAUDE=json.dumps([sys.executable, claude]), FAKE_CLAUDE_OUT=out,
                       CC_CONTINUE_ROUTE="custom", CC_CONTINUE_TERMINAL="sh -c {script} </dev/null >/dev/null 2>&1 &",
                       CC_CONTINUE_VERIFY="10", CC_CONTINUE_SUBAGENT_WAIT="0.5", SHELL="/bin/true")
            r = run([LAUNCH, handoff, home, "--transcript", tr], env)
            lines = [json.loads(x) for x in r.stdout.splitlines()]
            self.assertEqual(lines[0], {"waiting": ["a1"]})
            self.assertEqual(lines[-1]["route"], "custom")
            with open(written(out), encoding="utf-8") as f:
                self.assertIn("### task a1: still running", json.loads(f.readline())["saw"])
        finally:
            shutil.rmtree(home, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
