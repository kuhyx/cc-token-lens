"""lens_budget: the first request must stay within 2300 tokens; over it, tools are deferred, then a task is filed."""
import copy
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from helpers import FILES, ROOT, fake_bin, fake_home, run  # noqa: E402
from test_proxy import load  # noqa: E402

sys.path.insert(0, ROOT)
import lens_budget as lb  # noqa: E402

T0 = 1_800_000_000


def tool(name, text="does things", **kw):
    return {"name": name, "description": text, "input_schema": {"properties": {"a": {"type": "string"}}}, **kw}


def modes(interactive, printed, tools=()):
    body = {"system": [], "tools": [tool("Bash"), *tools],
            "messages": [{"role": "user", "content": [{"type": "text", "text": "Today is 2026-12-23.\nhello"}]}]}
    return {m: {"total": n, "parts": {"Bash": 500}, "body": copy.deepcopy(body), "ranAs": m, "proxy": True}
            for m, n in (("interactive", interactive), ("print", printed))}


class Board(http.server.BaseHTTPRequestHandler):
    """The two calls of the todoImplementer board that filing a task needs."""

    def do_GET(self):
        self.reply(b'<meta name="todoimpl-csrf" content="tok">')

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        ok = self.path == "/api/new-task" and self.headers["X-Todoimpl-Token"] == "tok" and self.headers["Origin"] == self.server.url
        if ok:
            self.server.tasks.append(body)
        self.reply(json.dumps({"note": f"note{len(self.server.tasks)}"}).encode(), 200 if ok else 403)

    def reply(self, data, code=200):
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


class Auto(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp(prefix="cctl-budget-")
        self.fp, self.queue, self.measured, self.log = "a", [], 0, []
        for name, value in (("STATE", os.path.join(d, "budget.json")), ("CONFIG", os.path.join(d, "config.json")),
                            ("AUTO_DEFER", os.path.join(d, "auto_defer.json")), ("fingerprint", lambda: self.fp),
                            ("measure", self.measure)):
            p = mock.patch.object(lb, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.board = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Board)
        self.board.tasks, self.board.url = [], f"http://127.0.0.1:{self.board.server_address[1]}"
        threading.Thread(target=self.board.serve_forever, daemon=True).start()
        self.addCleanup(self.board.server_close)
        self.addCleanup(self.board.shutdown)

    def measure(self, here=False):
        """The next queued result; the last one stays."""
        self.measured += 1
        r = self.queue.pop(0) if len(self.queue) > 1 else self.queue[0]
        if isinstance(r, Exception):
            raise r
        return r

    def auto(self, *results, at=0):
        if results:
            self.queue = list(results)
        code = lb.auto(self.log.append, T0 + at)
        return code, lb.load(lb.STATE, {})

    def use_board(self, url=None):
        lb.save(lb.CONFIG, {"board": url or self.board.url, "repo": "me/lens"})

    def test_measures_only_when_something_changed_or_an_hour_passed(self):
        _, st = self.auto(modes(2287, 2268))
        self.assertEqual((st["totals"], st["over"], st["tell"]), ({"interactive": 2287, "print": 2268}, False, False))
        self.auto(at=300)
        self.assertEqual(self.measured, 1)
        self.fp = "b"
        self.auto(at=600)
        self.assertEqual(self.measured, 2)
        self.auto(at=600 + lb.HOUR)
        self.assertEqual(self.measured, 3)

    def test_limit_is_more_than_2300_in_either_mode(self):
        self.assertEqual(lb.BUDGET, 2300)
        self.assertFalse(lb.over(modes(2300, 2300)))
        self.assertTrue(lb.over(modes(2301, 2200)))
        self.assertTrue(lb.over(modes(2200, 2301)))

    def test_over_files_one_task_with_the_diff(self):
        self.use_board()
        self.auto(modes(2287, 2268))
        grown = modes(2350, 2331)
        for v in grown.values():
            v["body"]["tools"][0]["description"] = "does things\nand a new paragraph"
        self.fp = "b"
        _, st = self.auto(grown, at=300)
        (task,) = self.board.tasks
        self.assertEqual((task["repo"], task["title"]),
                         ("me/lens", "First request is over the 2300-token budget: interactive 2350, print 2331"))
        self.assertIn("+tool Bash: and a new paragraph", task["body"])
        self.assertIn("interactive: 2350 tokens (last within budget: 2287)", task["body"])
        self.assertEqual((st["task"]["note"], st["tell"]), ("note1", False))
        self.auto(at=300 + lb.HOUR)
        self.assertEqual(len(self.board.tasks), 1, "still over, same size: one task")
        for v in grown.values():
            v["total"] += 100
        self.auto(at=300 + 2 * lb.HOUR)
        self.assertEqual(len(self.board.tasks), 2, "it grew")
        self.auto(at=300 + 2 * lb.HOUR + lb.REFILE + 1)
        self.assertEqual(len(self.board.tasks), 3, "left alone for days")

    def test_back_over_soon_after_a_fix_tells_a_session_not_the_board(self):
        self.use_board()
        self.auto(modes(2350, 2331))
        self.auto(modes(2290, 2270), at=lb.HOUR)
        _, st = self.auto(modes(2310, 2270), at=2 * lb.HOUR)
        self.assertEqual((len(self.board.tasks), st["tell"]), (1, True))
        _, st = self.auto(at=lb.REFILE_FIXED + 1)
        self.assertEqual((len(self.board.tasks), st["tell"]), (2, False))

    def test_board_down_tells_the_session_and_files_later_without_measuring_again(self):
        self.use_board("http://127.0.0.1:9")
        _, st = self.auto(modes(2350, 2331))
        self.assertTrue(st["tell"])
        n = self.measured
        self.use_board()
        _, st = self.auto(at=300)
        self.assertEqual((len(self.board.tasks), st["tell"], self.measured), (1, False, n))

    def test_a_new_full_tool_is_deferred_first(self):
        self.use_board()
        big = modes(2900, 2880, [tool("Brandnew"), tool("mcp__x__y"), tool("Later", defer_loading=True)])
        _, st = self.auto(big, big, modes(2295, 2276))
        self.assertEqual((lb.load(lb.AUTO_DEFER, []), st["over"], self.board.tasks), (["Brandnew"], False, []))

    def test_deferring_that_does_not_help_is_undone(self):
        big = modes(2900, 2880, [tool("Brandnew")])
        _, st = self.auto(big)
        self.assertEqual((lb.load(lb.AUTO_DEFER, None), st["over"], st["tell"]), ([], True, True))

    def test_offline_is_quiet_for_a_day_and_keeps_the_last_numbers(self):
        self.auto(modes(2287, 2268))
        code, st = self.auto(RuntimeError("fetch failed"), at=lb.HOUR)
        self.assertEqual((code, st["error"], st["totals"]["print"]), (0, "fetch failed", 2268))
        code, _ = self.auto(at=lb.HOUR + lb.ERROR_AFTER + 1)
        self.assertEqual(code, 2)
        code, st = self.auto(modes(2287, 2268), at=lb.HOUR + lb.ERROR_AFTER + 300)
        self.assertEqual((code, "error" in st, "failing_since" in st), (0, False, False))


class Parts(unittest.TestCase):
    def test_proxy_reads_the_auto_list_but_never_defers_a_core_tool(self):
        p = load("cc_strip_proxy")
        d = sys.modules["cc_strip_defer"]
        self.assertEqual(d.CORE, lb.CORE)
        path = os.path.join(tempfile.mkdtemp(prefix="cctl-budget-"), "auto_defer.json")
        lb.save(path, ["Brandnew", "Bash"])
        text = d.LIST_HEAD + "WebFetch\n"
        msgs = [{"role": "system", "content": [{"type": "text", "text": text}]}]
        tools = [tool("Bash"), tool("ToolSearch"), tool("Brandnew")]
        with mock.patch.object(d, "AUTO_DEFER_FILE", path):
            new, out, _ = p.defer_tools(tools, msgs, 1)
        self.assertEqual([t["name"] for t in new if t.get("defer_loading")], ["Brandnew"])
        self.assertEqual(out[0]["content"][0]["text"], d.LIST_HEAD + "Brandnew WebFetch\n")

    def test_hook_tells_each_session_once(self):
        d = tempfile.mkdtemp(prefix="cctl-budget-")
        env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CODE_ENTRYPOINT", "CC_TOKEN_LENS_PROBE")}
        env["CC_STRIP_PENDING"] = os.path.join(d, "pending.json")

        def hook(sid, **more):
            r = subprocess.run([sys.executable, os.path.join(FILES, "cc_strip_pending.py")], env={**env, **more},
                               input=json.dumps({"session_id": sid}), capture_output=True, text=True, timeout=30)
            return json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"] if r.stdout else ""
        st = {"over": True, "tell": True, "budget": 2300, "totals": {"interactive": 2350, "print": 2331}}
        lb.save(os.path.join(d, "budget.json"), st)
        self.assertEqual(hook("s1", CC_TOKEN_LENS_PROBE="1"), "", "not counted into its own measurement")
        self.assertEqual(hook("s1", CLAUDE_CODE_ENTRYPOINT="sdk-cli"), "")
        self.assertIn("over its budget of 2300 tokens (interactive 2350, print 2331)", hook("s1"))
        self.assertEqual(hook("s1"), "")
        lb.save(os.path.join(d, "pending.json"), {"Bash": ["new text"]})
        both = hook("s2")
        self.assertIn("sent at full length in Bash", both)
        self.assertIn("over its budget", both)
        lb.save(os.path.join(d, "budget.json"), {**st, "tell": False})
        self.assertNotIn("over its budget", hook("s3"))

    @unittest.skipIf(os.name == "nt", "the fake systemctl is an sh script")
    def test_timer_on_and_off(self):
        home, env = fake_home()
        _, log, env = fake_bin(env)
        units = os.path.join(home, ".config", "systemd", "user")
        cli = os.path.join(ROOT, "cc-token-lens")
        r = run([cli, "budget", "--timer", "on"], env)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(os.path.join(units, "cc-token-budget.service")) as f:
            self.assertIn(f'ExecStart="{os.path.abspath(sys.executable)}" "{cli}" budget --auto\n', f.read())
        with open(log) as f:
            self.assertIn("enable --now cc-token-budget.timer", f.read())
        run([cli, "budget", "--timer", "off"], env)
        self.assertEqual(os.listdir(units), [])


if __name__ == "__main__":
    unittest.main()
