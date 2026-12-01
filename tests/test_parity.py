"""With the lean setup, an interactive session and `claude -p` send the same request once
cc_strip_proxy has rewritten it: every later cut then lowers both modes.

Opt-in (CCTL_PARITY=1): runs the real Claude Code twice against capture.mjs's fake API
(no tokens spent), in a copy of your Claude Code config with the setup's profile applied."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
from helpers import FILES, ROOT  # noqa: E402

sys.path.insert(0, ROOT)
sys.path.insert(0, FILES)
from claude_setup import profile  # noqa: E402
from claude_setup.common import CLAUDE, CLAUDE_JSON  # noqa: E402
from cc_strip_rules import defer_tools, strip_messages, strip_system, strip_tools  # noqa: E402

CAPTURE = Path(ROOT, "web", "src", "lib", "capture.mjs").as_uri()
RUN = ("import {capture} from '%s';const [cwd,mode,flags,settings]=process.argv.slice(1);"
       "const r=await capture({cwd,mode,prompt:'hello',flags:JSON.parse(flags),extraSettings:JSON.parse(settings)});"
       "process.stdout.write(JSON.stringify(r.main.body));" % CAPTURE)


def profile_settings():
    env, settings = {}, {}
    for c in ("prompts", "lean"):
        for k, v in profile.COMPONENTS[c].get("env", {}).items():
            env[k] = v.replace("{remove_prompt_strings}", json.dumps(profile.REMOVE_PROMPT_STRINGS))
        settings.update(profile.COMPONENTS[c].get("settings", {}))
    return {**settings, "env": env, "permissions": {"deny": profile.DENY_TOOLS}}


def config_copy(tmp):
    """CLAUDE_CONFIG_DIR: links to everything in ~/.claude, plus a copy of the state file with
    the lean component's keys (Chrome off by default) set in it."""
    cfg = os.path.join(tmp, "cfg")
    os.mkdir(cfg)
    for name in os.listdir(CLAUDE):
        if name not in (".config.json", ".claude.json"):
            os.symlink(os.path.join(CLAUDE, name), os.path.join(cfg, name))
    try:
        with open(CLAUDE_JSON, encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = {}
    state.update(profile.COMPONENTS["lean"]["claude_json"])
    with open(os.path.join(cfg, os.path.basename(CLAUDE_JSON)), "w", encoding="utf-8") as f:
        json.dump(state, f)
    return cfg


INTERACTIVE_ONLY = ("AskUserQuestion", "EnterPlanMode", "ExitPlanMode")


def stripped(body):
    """The proxy's steps, in its order (cc_strip_server)."""
    messages = strip_messages(body["messages"], tool_names={t["name"] for t in body["tools"]})[0]
    tools = strip_tools(body["tools"])[0]
    system, sst = strip_system(body["system"])
    tools, messages, _ = defer_tools(tools, messages, sst["wrapper"])
    return {"system": system, "tools": tools, "messages": messages}


@unittest.skipUnless(os.environ.get("CCTL_PARITY") == "1", "set CCTL_PARITY=1 (runs Claude Code, ~15 s)")
class InteractiveMatchesPrint(unittest.TestCase):
    def test_same_request(self):
        node = shutil.which("node")
        self.assertTrue(node, "node is not on PATH")
        tmp = tempfile.mkdtemp(prefix="cctl-parity-")
        self.addCleanup(shutil.rmtree, tmp, True)
        prompt_file = os.path.join(tmp, "min-system-prompt.txt")
        with open(prompt_file, "w") as f:
            f.write(profile.COMPONENTS["wrapper"]["system_prompt"])
        flags = json.dumps([prompt_file if f == "{min_prompt}" else f for f in profile.COMPONENTS["wrapper"]["flags"]])  # what the wrapper adds
        env = dict(os.environ, CLAUDE_CONFIG_DIR=config_copy(tmp), TMPDIR=tmp)
        got = {}
        for mode in ("interactive", "print"):
            r = subprocess.run([node, "--input-type=module", "-e", RUN, ROOT, mode, flags, json.dumps(profile_settings())],
                               env=env, capture_output=True, text=True, timeout=120)
            self.assertEqual(r.returncode, 0, r.stderr)
            got[mode] = stripped(json.loads(r.stdout))
        i, p = got["interactive"], got["print"]
        # Claude Code offers these only interactively (-p has no one to ask, no plan mode); deferred,
        # each adds only its name to the deferred-tools list (<= 9 tokens).
        i = {**i, "tools": [t for t in i["tools"] if t["name"] not in INTERACTIVE_ONLY],
             "messages": json.loads(re.sub(r"\\n(%s)(?=\\n)" % "|".join(INTERACTIVE_ONLY), "", json.dumps(i["messages"])))}
        ti, tp = {t["name"] for t in i["tools"]}, {t["name"] for t in p["tools"]}
        self.assertEqual(ti, tp, f"tools only interactive: {sorted(ti - tp)}; only -p: {sorted(tp - ti)}")
        self.assertEqual(json.dumps(i["tools"], indent=1), json.dumps(p["tools"], indent=1), "tools")
        self.assertEqual(i["system"], p["system"])
        # Hook output can carry counters that tick between the two runs.
        digits = lambda m: re.sub(r"\d+", "0", json.dumps(m, indent=1))  # noqa: E731
        self.assertEqual(digits(i["messages"]), digits(p["messages"]), "messages")


if __name__ == "__main__":
    unittest.main()
