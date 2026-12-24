"""`cc-token-lens setup install` then `uninstall` in a throw-away HOME puts everything back."""
import json
import os
import shutil
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from helpers import ROOT, fake_home, free_port, run  # noqa: E402

LENS = os.path.join(ROOT, "cc-token-lens")
USER_SETTINGS = {"model": "opus", "env": {"FOO": "1"}, "permissions": {"deny": ["Write"]},
                 "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo mine"}]}]}}
USER_RC = "alias ll='ls -l'\n"


class SetupRoundTrip(unittest.TestCase):
    def setUp(self):
        self.home, self.env = fake_home()
        self.port = free_port()
        os.makedirs(os.path.join(self.home, ".claude"))
        self.settings = os.path.join(self.home, ".claude", "settings.json")
        with open(self.settings, "w") as f:
            json.dump(USER_SETTINGS, f, indent=2)
        self.rc = os.path.join(self.home, ".bashrc")
        with open(self.rc, "w", newline="") as f:
            f.write(USER_RC)
        with open(os.path.join(self.home, ".claude.json"), "w") as f:
            json.dump({"numStartups": 3}, f)

    def tearDown(self):
        run([LENS, "setup", "uninstall"], self.env)  # never leave a proxy running
        shutil.rmtree(self.home, ignore_errors=True)

    def proxy_log(self):
        try:
            with open(os.path.join(self.home, ".claude", "cache", "cc_strip_proxy", "proxy.log"), errors="replace") as f:
                return f.read()[-6000:]
        except OSError as e:
            return repr(e)

    def health(self):
        code = ("import importlib.util,sys;s=importlib.util.spec_from_file_location('c',sys.argv[1]);"
                "m=importlib.util.module_from_spec(s);s.loader.exec_module(m);sys.exit(0 if m.health(int(sys.argv[2])) else 1)")
        ctl = os.path.join(self.home, ".claude", "scripts", "cc_strip_ctl.py")
        return run(["-c", code, ctl, str(self.port)], self.env).returncode == 0

    def test_plan_changes_nothing(self):
        r = run([LENS, "setup", "plan", "--port", str(self.port)], self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("CLAUDE_CODE_REMOVE_PROMPT_STRINGS", r.stdout)
        with open(self.settings) as f:
            self.assertEqual(json.load(f), USER_SETTINGS)

    def test_install_then_uninstall(self):
        r = run([LENS, "setup", "install", "--yes", "--no-service", "--port", str(self.port)], self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr + "\nproxy.log:\n" + self.proxy_log())
        with open(self.settings) as f:
            s = json.load(f)
        self.assertEqual(s["model"], "opus")
        self.assertEqual(s["env"]["FOO"], "1")
        self.assertEqual(s["env"]["HTTPS_PROXY"], f"http://127.0.0.1:{self.port}")
        self.assertNotIn("ANTHROPIC_BASE_URL", s["env"])  # Remote Control refuses to start with one
        self.assertTrue(os.path.isfile(s["env"]["NODE_EXTRA_CA_CERTS"]))
        sys.path.insert(0, ROOT)
        from claude_setup import profile
        self.assertEqual(json.loads(s["env"]["CLAUDE_CODE_REMOVE_PROMPT_STRINGS"]), profile.REMOVE_PROMPT_STRINGS)
        self.assertIn("WaitForMcpServers", s["permissions"]["deny"])  # sent in full, not deferred
        # the release pipeline's, and every tool in the deferred-tools list (cc_strip_defer.UNDENIED)
        for tool in ("Skill", "ToolSearch", "TaskStop", "Agent", "Monitor", "Workflow", "AskUserQuestion",
                     "EndConversation", "FetchInboxMessage", "SendUserFile", "SendToProject", "ListMcpResourcesTool"):
            self.assertNotIn(tool, s["permissions"]["deny"])
        self.assertEqual(s["permissions"]["deny"].count("Write"), 1)
        self.assertTrue(any("cc_strip_pending.py" in h["command"] for g in s["hooks"]["UserPromptSubmit"] for h in g["hooks"]))
        for ev in ("UserPromptSubmit", "PreToolUse"):
            self.assertTrue(any("cc_continue_gate.py" in h["command"] for g in s["hooks"][ev] for h in g["hooks"]), ev)
        for ev in ("PreToolUse", "PostToolUse"):
            self.assertTrue(any("cc_guard.py" in h["command"] for g in s["hooks"][ev] for h in g["hooks"]), ev)
        self.assertEqual(s["bashOutputMaxChars"], 8000)
        with open(os.path.join(self.home, ".claude.json")) as f:
            self.assertEqual(json.load(f), {"numStartups": 3, "claudeInChromeDefaultEnabled": False})
        with open(self.rc) as f:
            rc = f.read()
        self.assertTrue(rc.startswith(USER_RC))
        self.assertIn(".claude/wrapper-flags", rc)
        self.assertTrue(os.path.isfile(os.path.join(self.home, ".claude", "min-system-prompt.txt")))
        with open(os.path.join(self.home, ".claude", "wrapper-flags")) as f:
            flags = f.read().splitlines()
        self.assertEqual(flags[2:], ["--strict-mcp-config"])
        with open(os.path.join(self.home, ".claude", "min-system-prompt.txt")) as f:
            self.assertEqual(f.read(), profile.WRAPPER_MARK)
        self.assertTrue(self.health(), "proxy not answering after install")

        st = run([LENS, "setup", "status", "--port", str(self.port)], self.env)
        self.assertIn("answering", st.stdout)

        r = run([LENS, "setup", "uninstall"], self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(self.settings) as f:
            self.assertEqual(json.load(f), USER_SETTINGS)
        with open(self.rc, newline="") as f:
            self.assertEqual(f.read(), USER_RC)
        with open(os.path.join(self.home, ".claude.json")) as f:
            self.assertEqual(json.load(f), {"numStartups": 3})
        for p in ("scripts/cc_strip_proxy.py", "scripts/cc_strip_ctl.py", "hooks/cc_strip_pending.py",
                  "scripts/cc_strip_connect.py", "scripts/cc_strip_context.py", "scripts/cc_strip_defer.py", "scripts/cc_strip_rules.py", "scripts/cc_strip_specs.py", "scripts/cc_strip_specs_files.py", "scripts/cc_strip_tls.py",
                  "scripts/cc_strip_doctor.py",
                  "min-system-prompt.txt", "wrapper-flags", "scripts/cc_continue_gate.py", "scripts/cc_continue_handoff.py",
                  "scripts/cc_continue_launch.py", "scripts/cc_continue_linux.py", "scripts/cc_guard.py",
                  "scripts/cc_continue_transcript.py", "scripts/cc_continue_routes.py", "scripts/cc_guard_common.py",
                  "scripts/cc_guard_read.py", "scripts/cc_guard_git.py", "scripts/cc_guard_writes.py"):
            self.assertFalse(os.path.exists(os.path.join(self.home, ".claude", p)), p)
        for _ in range(50):
            if not self.health():
                break
            time.sleep(0.1)
        self.assertFalse(self.health(), "proxy still answering after uninstall")

    def install_proxy(self):
        r = run([LENS, "setup", "install", "--yes", "--no-service", "--only", "proxy", "--port", str(self.port)], self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr + "\nproxy.log:\n" + self.proxy_log())

    def test_uninstall_points_running_sessions_past_the_proxy_first(self):
        self.install_proxy()
        seen = []
        stop = threading.Event()

        def watch():
            while not stop.is_set():
                try:
                    with open(self.settings) as f:
                        e = json.load(f).get("env", {})
                        seen.append((e.get("HTTPS_PROXY"), e.get("ANTHROPIC_BASE_URL")))
                except (OSError, ValueError):
                    pass
                time.sleep(0.02)

        t = threading.Thread(target=watch)
        t.start()
        env = dict(self.env, ANTHROPIC_BASE_URL="https://gateway.example", CC_STRIP_HANDOFF_WAIT="1")
        r = run([LENS, "setup", "uninstall"], env)
        stop.set()
        t.join()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(("", "https://gateway.example"), seen)  # an empty HTTPS_PROXY: no proxy
        with open(self.settings) as f:
            self.assertEqual(json.load(f), USER_SETTINGS)

    def test_handoff_defaults_to_straight_to_anthropic(self):
        sys.path.insert(0, ROOT)
        from claude_setup.uninstall import handoff
        go = lambda **env: [v for _path, v in handoff(env, 47000)]  # noqa: E731
        straight = ["", "https://api.anthropic.com"]
        self.assertEqual(go(), straight)
        self.assertEqual(go(HTTPS_PROXY="http://127.0.0.1:47000", ANTHROPIC_BASE_URL="https://127.0.0.1:47000"), straight)
        self.assertEqual(go(HTTPS_PROXY="http://corp:3128", ANTHROPIC_BASE_URL="https://gw"), ["http://corp:3128", "https://gw"])

    def test_reinstall_moves_an_older_install_off_the_base_url(self):
        self.install_proxy()
        manifest = os.path.join(self.home, ".claude", "cc-token-lens", "install.json")
        old = f"https://127.0.0.1:{self.port}"
        for before, after in ((None, None), (old, None), ("https://gw", "https://gw")):
            with self.subTest(before=before):
                with open(self.settings) as f:
                    s = json.load(f)
                with open(manifest) as f:
                    m = json.load(f)
                del s["env"]["HTTPS_PROXY"]
                s["env"]["ANTHROPIC_BASE_URL"] = old
                m["keys"] = [e for e in m["keys"] if e["path"] != ["env", "HTTPS_PROXY"]] + [
                    {"file": "settings", "path": ["env", "ANTHROPIC_BASE_URL"], "set": old,
                     "prev": before or {"__cc_token_lens_absent__": True}}]
                for path, data in ((self.settings, s), (manifest, m)):
                    with open(path, "w") as f:
                        json.dump(data, f)
                self.install_proxy()
                with open(self.settings) as f:
                    env = json.load(f)["env"]
                self.assertEqual(env.get("ANTHROPIC_BASE_URL"), after)
                self.assertEqual(env["HTTPS_PROXY"], f"http://127.0.0.1:{self.port}")
                with open(manifest) as f:
                    self.assertNotIn(["env", "ANTHROPIC_BASE_URL"], [e["path"] for e in json.load(f)["keys"]])

    def test_uninstall_refuses_inside_claude_code(self):
        self.install_proxy()
        r = run([LENS, "setup", "uninstall"], dict(self.env, CLAUDECODE="1"))
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("plain terminal", r.stderr)
        with open(self.settings) as f:
            self.assertEqual(json.load(f)["env"]["HTTPS_PROXY"], f"http://127.0.0.1:{self.port}")
        self.assertTrue(self.health(), "proxy stopped by a refused uninstall")

    def test_lean_writes_the_config_file_claude_code_reads(self):
        os.remove(os.path.join(self.home, ".claude.json"))
        cfg = os.path.join(self.home, ".claude", ".config.json")
        with open(cfg, "w") as f:
            json.dump({"numStartups": 3, "claudeInChromeDefaultEnabled": True}, f)
        os.chmod(cfg, 0o444)
        r = run([LENS, "setup", "install", "--yes", "--only", "lean"], self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(cfg) as f:
            self.assertEqual(json.load(f), {"numStartups": 3, "claudeInChromeDefaultEnabled": False})
        self.assertEqual(os.stat(cfg).st_mode & 0o777, 0o444)
        self.assertFalse(os.path.exists(os.path.join(self.home, ".claude.json")))
        r = run([LENS, "setup", "uninstall"], self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(cfg) as f:
            self.assertEqual(json.load(f), {"numStartups": 3, "claudeInChromeDefaultEnabled": True})

    def test_user_edit_survives_uninstall(self):
        run([LENS, "setup", "install", "--yes", "--no-service", "--only", "lean", "--port", str(self.port)], self.env)
        with open(self.settings) as f:
            s = json.load(f)
        s["autoMemoryEnabled"] = True  # the user changed a value we wrote
        with open(self.settings, "w") as f:
            json.dump(s, f)
        r = run([LENS, "setup", "uninstall"], self.env)
        self.assertIn("autoMemoryEnabled", r.stdout)
        with open(self.settings) as f:
            s = json.load(f)
        self.assertTrue(s["autoMemoryEnabled"])
        self.assertNotIn("disableBundledSkills", s)

    def test_existing_claude_function_is_not_overwritten(self):
        with open(self.rc, "a") as f:
            f.write("claude() { command claude \"$@\"; }\n")
        r = run([LENS, "setup", "install", "--yes", "--no-service", "--only", "wrapper", "--port", str(self.port)], self.env)
        self.assertEqual(r.returncode, 1)
        self.assertIn("already defines its own `claude`", r.stdout)


if __name__ == "__main__":
    unittest.main()
