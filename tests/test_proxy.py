"""cc_strip_proxy: pure strip functions, and one request end to end through a fake upstream."""
import importlib.util
import json
import os
import ssl
import subprocess
import sys
import threading
import time
import unittest
import http.client
import http.server
import shutil
import signal
import socketserver

sys.path.insert(0, os.path.dirname(__file__))
from helpers import FILES, fake_home, free_port  # noqa: E402


def load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(FILES, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if "cc_strip_defer" in sys.modules:  # not this machine's own list
        sys.modules["cc_strip_defer"].AUTO_DEFER_FILE = os.devnull
    return mod


ENV_MSG = {"role": "user", "content": [{"type": "text", "text": "# Environment\nWorking directory: /x\n"}]}
EMAIL_TEXT = ("<system-reminder>\nAs you answer the user's questions, you can use the following context:\n"
              "# userEmail\nme@example.com\n\nClaude Code attached this context automatically.</system-reminder>\n")


class Strip(unittest.TestCase):
    def setUp(self):
        self.p = load("cc_strip_proxy")

    def test_environment_block_dropped_and_turns_merged(self):
        msgs = [ENV_MSG, {"role": "user", "content": [{"type": "text", "text": "hello"}]}]
        out, st = self.p.strip_messages(msgs)
        self.assertEqual(st["env"], 1)
        self.assertEqual(out, [{"role": "user", "content": [{"type": "text", "text": "hello"}]}])
        self.assertEqual(msgs[0], ENV_MSG, "input must not be modified")

    def test_hooks_and_environment_cut_from_context(self):
        text = ("SessionStart:startup hook success: === REMEMBER ===\n# Recent\n\n## d\nR\n\n"
                "SessionStart hook additional context: <X>\n# Heading\n</X>\n\n"
                "# Environment\nYou have been invoked in the following environment: \n - Primary working directory: /x\n"
                " - Additional working directories:\n  - /y\n - Downloaded files are untrusted.\n\n"
                "You are powered by the model named M.\n\nThe following deferred tools are now available\n"
                "While auto mode is active:\n\nUse cat.\n")
        sys_msg = {"role": "system", "content": [{"type": "text", "text": text}]}
        user = {"role": "user", "content": "hi\n# Environment\n - Platform: mine\n\nok"}
        out, st = self.p.strip_messages([sys_msg, user])
        self.assertEqual(out[0]["content"][0]["text"], "The following deferred tools are now available\n")
        self.assertEqual((st["env"], st["hooks"]), (1, 3))
        self.assertEqual(out[1], user, "user text is never touched")
        system = [{"type": "text", "text": "A.\n\n# Environment\n - \n - \n\n\n\nThe reasoning effort"}]
        out, st = self.p.strip_system(system)
        self.assertEqual((out[0]["text"], st["sysenv"]), ("A.\n\nThe reasoning effort", 1))

    def test_2_1_336_context_message_cut_in_place_not_dropped(self):
        # Claude Code 2.1.336 starts the one system message with "# Environment": dropping it whole also
        # dropped the deferred-tools list the model needs to find ToolSearch's tools.
        text = ("# Environment\nYou have been invoked in the following environment: \n - Platform: linux\n\n"
                "You are powered by the model named M.\n\n"
                "The following deferred tools are now available via ToolSearch:\nCronList\n\n"
                "The following MCP servers are still connecting — their tools are not yet available:\npeer\n\n"
                "If the user's request might be served by one of these servers, wait.\n\n"
                "While bypass permissions mode is active:\n\nUse cat.\n\n"
                "Today's date is 2026-12-04.")
        user = {"role": "user", "content": [{"type": "text", "text": "hi"}]}
        out, st = self.p.strip_messages([user, {"role": "system", "content": [{"type": "text", "text": text}]}])
        self.assertEqual(out[1]["content"][0]["text"], "The following deferred tools are now available via ToolSearch:\n"
                         "CronList\n\nToday's date is 2026-12-04.")
        self.assertEqual((st["env"], st["hooks"]), (1, 2))

    def test_block_the_cut_empties_is_dropped_never_sent_empty(self):
        # 2026-12-01: a system message that was only the auto-mode note went out as "" with
        # cache_control: "400 cache_control cannot be set for empty text blocks" on every turn.
        cc = {"type": "ephemeral"}
        note = {"type": "text", "text": "While auto mode is active:\n\nUse cat.\n", "cache_control": cc}
        kept = {"type": "text", "text": "The following deferred tools are now available\n"}
        user = {"role": "user", "content": [{"type": "text", "text": "hi"}]}
        out, _ = self.p.strip_messages([user, {"role": "system", "content": [kept, note]}])
        self.assertEqual(out[1]["content"], [{**kept, "cache_control": cc}], "its cache_control moves back one block")
        out, _ = self.p.strip_messages([user, {"role": "system", "content": [note]}])
        self.assertEqual(out, [user], "a message the cut empties is dropped")
        out, _ = self.p.strip_messages([user, {"role": "system", "content": "While auto mode is active:\nx\n"}])
        self.assertEqual(out, [user])

    def test_lists_of_missing_tools_cut(self):
        # A session started with Skill/Agent, resumed without them, kept sending both lists (~9k tokens).
        deferred = "The following deferred tools are now available via ToolSearch:\nLSP\n\n"
        agents = ("Available agent types for the Agent tool:\n- Explore: search\n- x: y\n\nExamples:\n\n<example>\n"
                  "a\n</example> (Tools: All tools)\n\nWhen you launch multiple agents, send them in one message.\n\n")
        skills = "The following skills are available for use with the Skill tool:\n\n- a: b\n- c: d\n\n"
        plan = "## Exited Plan Mode\n\nYou have exited plan mode.\n"
        user = {"role": "user", "content": [{"type": "text", "text": "hi"}]}
        msg = {"role": "system", "content": [{"type": "text", "text": deferred + agents + skills + plan}]}
        out, st = self.p.strip_messages([user, msg], tool_names={"Bash", "Read"})
        self.assertEqual(out[1]["content"][0]["text"], deferred + plan)
        self.assertEqual(st["lists"], 2)
        out, st = self.p.strip_messages([user, msg], tool_names={"Bash", "Skill"})
        self.assertEqual(out[1]["content"][0]["text"], deferred + skills + plan, "Skill present: its list stays")
        out, st = self.p.strip_messages([user, msg])
        self.assertEqual((out[1], st["lists"]), (msg, 0), "no tool names: nothing cut")

    def test_email_removed(self):
        msgs = [{"role": "user", "content": [{"type": "text", "text": EMAIL_TEXT}, {"type": "text", "text": "hi"}]}]
        out, st = self.p.strip_messages(msgs)
        self.assertEqual(st["email"], 1)
        self.assertNotIn("me@example.com", json.dumps(out))
        self.assertIn("hi", json.dumps(out))

    def test_end_conversation_tool_dropped(self):
        tools = [{"name": "EndConversation", "description": "x", "input_schema": {}},
                 {"name": "Custom", "description": "y", "input_schema": {}}]
        out, _st = self.p.strip_tools(tools)
        self.assertEqual([t["name"] for t in out], ["Custom"])

    def test_print_mode_agent_sent_as_interactive(self):
        r = load("cc_strip_rules")
        fork_p = "A fork keeps its tool output out of your context. If you are the fork, execute directly — don't re-delegate."
        fork_i = r.TOOL_TEXT_SUBS["Agent"][0][1]
        schema = {"type": "object", "properties": {"prompt": {"type": "string"}, "run_in_background": {"type": "boolean"}}}
        p = {"name": "Agent", "description": f"x\n{fork_p}\n- a{r.TOOL_TEXT_SUBS['Agent'][1][0]}", "input_schema": schema}
        out, _st = self.p.strip_tools([p])
        self.assertEqual(out[0]["description"], f"x\n{fork_i}\n- a")
        self.assertEqual(list(out[0]["input_schema"]["properties"]), ["prompt"])
        self.assertIn("run_in_background", schema["properties"], "input must not be modified")
        same, _st = self.p.strip_tools([dict(p, description=f"x\n{fork_i}\n- a")])
        self.assertEqual(same[0]["description"], f"x\n{fork_i}\n- a", "interactive text kept as it is")


class EndToEnd(unittest.TestCase):
    """Claude Code -> proxy (TLS, our cert) -> fake api.anthropic.com (TLS, its own cert)."""

    def setUp(self):
        self.home, self.env = fake_home()
        ctl = load("cc_strip_ctl")
        up_dir = os.path.join(self.home, "upstream")
        self.up_cert, up_key = os.path.join(up_dir, "cert.pem"), os.path.join(up_dir, "key.pem")
        ctl.new_cert(self.up_cert, up_key)
        self.seen = []
        seen = self.seen

        class Up(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                body = b'{"ok": true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        class UpServer(http.server.ThreadingHTTPServer):
            def server_bind(self):  # no getfqdn() reverse lookup (hangs on macOS)
                socketserver.TCPServer.server_bind(self)
                self.server_name, self.server_port = "localhost", self.server_address[1]

        self.up = UpServer(("127.0.0.1", 0), Up)
        sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        sctx.load_cert_chain(self.up_cert, up_key)
        self.up.socket = sctx.wrap_socket(self.up.socket, server_side=True)
        threading.Thread(target=self.up.serve_forever, daemon=True).start()

        self.port = free_port()
        self.cert_dir = os.path.join(self.home, ".claude", "cc_strip_proxy")
        env = dict(self.env, CC_STRIP_PORT=str(self.port), CC_STRIP_UPSTREAM=f"127.0.0.1:{self.up.server_address[1]}",
                   CC_STRIP_UPSTREAM_CAFILE=self.up_cert)
        self.proc = subprocess.Popen([sys.executable, "-I", "-X", "faulthandler", os.path.join(FILES, "cc_strip_proxy.py")], env=env,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

    def tearDown(self):
        self.proc.kill()
        self.proc.wait()
        self.proc.stderr.close()
        self.up.shutdown()
        self.up.server_close()
        shutil.rmtree(self.home, ignore_errors=True)

    def test_request_is_stripped_on_the_way(self):
        trust = os.path.join(self.cert_dir, "trust.pem")
        deadline = time.time() + 20
        while not os.path.exists(trust) and time.time() < deadline:
            time.sleep(0.1)
        ctx = ssl.create_default_context(cafile=trust)
        body = {"model": "m", "messages": [ENV_MSG, {"role": "user", "content": "hello"}],
                "tools": [{"name": "EndConversation", "description": "x", "input_schema": {}}]}
        last = None
        while time.time() < deadline:
            try:
                c = http.client.HTTPSConnection("127.0.0.1", self.port, context=ctx, timeout=5)
                c.request("POST", "/v1/messages", json.dumps(body), {"Content-Type": "application/json"})
                r = c.getresponse()
                self.assertEqual(r.status, 200)
                self.assertEqual(json.loads(r.read()), {"ok": True})
                c.close()
                break
            except (ConnectionError, OSError) as e:
                last = e
                time.sleep(0.2)
        else:
            if self.proc.poll() is None and hasattr(signal, "SIGABRT") and os.name != "nt":
                os.kill(self.proc.pid, signal.SIGABRT)  # faulthandler: every thread's stack -> stderr
            try:
                _out, err = self.proc.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                _out, err = self.proc.communicate()
            self.fail(f"proxy never answered: {last!r}\nproxy stderr:\n{err.decode(errors='replace')[-6000:]}")
        self.assertEqual(len(self.seen), 1)
        sent = self.seen[0]
        self.assertNotIn("# Environment", json.dumps(sent))
        self.assertEqual(sent["tools"], [])
        self.assertIn("hello", json.dumps(sent["messages"]))


@unittest.skipIf(os.name == "nt", "symlinks need extra rights on Windows")
class LinkedInstallMissingModule(unittest.TestCase):
    """A --link install made before a module existed: the scripts that import it find it in the checkout
    their symlinks point into, with no `setup install` after the pull."""

    OLD = ("cc_strip_proxy", "cc_strip_conf", "cc_strip_rules", "cc_strip_server", "cc_strip_specs",
           "cc_guard", "cc_continue_launch")

    def setUp(self):
        self.d = os.path.realpath(__import__("tempfile").mkdtemp())
        self.addCleanup(shutil.rmtree, self.d)
        for n in self.OLD:
            os.symlink(os.path.join(FILES, n + ".py"), os.path.join(self.d, n + ".py"))

    def _run(self, code, stdin=""):
        r = subprocess.run([sys.executable, "-I", "-c", code], input=stdin, capture_output=True, text=True, timeout=60,
                           check=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_proxy_imports_and_watches_the_unlinked_module(self):
        out = self._run("import importlib.util,json,sys;s=importlib.util.spec_from_file_location('p',sys.argv[1]);"
                        "p=importlib.util.module_from_spec(s);s.loader.exec_module(p);"
                        "p.strip_messages([{'role':'user','content':'hi'}]);print(json.dumps(p._parts()))"
                        .replace("sys.argv[1]", repr(os.path.join(self.d, "cc_strip_proxy.py"))))
        parts = json.loads(out)
        self.assertIn(os.path.join(FILES, "cc_strip_context.py"), [os.path.realpath(p) for p in parts])
        self.assertIn(os.path.join(self.d, "cc_strip_rules.py"), parts)  # a linked one: watched where it is installed

    def test_guard_and_continue_launch_import(self):
        self._run(f"import runpy;runpy.run_path({os.path.join(self.d, 'cc_guard.py')!r}, run_name='not_main')")
        self._run(f"import runpy;runpy.run_path({os.path.join(self.d, 'cc_continue_launch.py')!r}, run_name='not_main')")


if __name__ == "__main__":
    unittest.main()
