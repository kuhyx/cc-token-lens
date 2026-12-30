"""cc_strip_proxy: Write and ToolSearch, as Claude Code 2.1.356 sends them, get their short wording."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from helpers import FILES  # noqa: E402

sys.path.insert(0, FILES)
from cc_strip_rules import strip_tools  # noqa: E402
from cc_strip_specs import TOOL_SPECS  # noqa: E402
from cc_strip_specs_files import GIT_LINES  # noqa: E402

DATA = os.path.join(os.path.dirname(__file__), "data", "tools-2.1.356.json")


class ToolSpecs(unittest.TestCase):
    def setUp(self):
        with open(DATA, encoding="utf-8") as fh:
            self.orig = json.load(fh)
        self.unmatched = []
        out, _stats = strip_tools(list(self.orig.values()), self.unmatched)
        self.out = {t["name"]: t for t in out}

    def test_every_piece_is_known(self):
        self.assertEqual(self.unmatched, [])

    def test_parameters_stay(self):
        for name, t in self.orig.items():
            old, new = t["input_schema"], self.out[name]["input_schema"]
            self.assertEqual(list(old["properties"]), list(new["properties"]))
            self.assertEqual(old["required"], new["required"])
        self.assertEqual(self.out["ToolSearch"]["input_schema"]["properties"]["max_results"]["default"], 5)

    def test_facts_stay(self):
        for fact in ("select:Read,Edit", "max_results", "+slack send", "deferred"):
            self.assertIn(fact, self.out["ToolSearch"]["description"])
        for fact in ("overwriting", "Read an existing file first", "use Edit"):
            self.assertIn(fact, self.out["Write"]["description"])

    def test_shorter(self):
        for name, t in self.orig.items():
            self.assertLess(len(json.dumps(self.out[name])), 0.7 * len(json.dumps(t)), name)

    def test_new_line_is_sent_verbatim(self):
        t = dict(self.orig["Write"], description=self.orig["Write"]["description"] + "\nA new rule.")
        self.assertIn("A new rule.", strip_tools([t])[0][0]["description"])

    def test_git_rules_of_bash_are_short_and_keep_their_facts(self):
        text = "\n".join(GIT_LINES)
        unmatched = []
        out = strip_tools([{"name": "Bash", "description": text, "input_schema": {}}], unmatched)[0][0]["description"]
        self.assertEqual(unmatched, [])
        self.assertLess(len(out), len(text))
        for fact in ("git rebase -i", "`gh` CLI", "only when the user asks", "branch first", "attribution lines",
                     "real login", "`@types/node`"):
            self.assertIn(fact, out)

    def test_bash_description_param_and_cd_are_short_and_keep_their_facts(self):
        spec = TOOL_SPECS["Bash"]
        (orig, new), = [p for p in spec["params"]["description"].items() if p[0].startswith("Required")]
        cd = next(k for k in spec["lines"] if k.startswith("- `cd`") and "aliases" in k)
        unmatched = []
        schema = {"properties": {"description": {"type": "string", "description": orig}}}
        out = strip_tools([{"name": "Bash", "description": cd, "input_schema": schema}], unmatched)[0][0]
        self.assertEqual(unmatched, [])
        self.assertEqual(out["input_schema"]["properties"]["description"]["description"], new)
        self.assertLess(len(new), 0.7 * len(orig))
        for fact in ("changes anything", "writes, moves, renames, edits or deletes files", "git state", "installs",
                     "sends data", "script or build", "even if earlier ones didn't", "pure reads/reports",
                     "ls, grep, cat, git status/diff, test run", "5-10 plain active-voice words",
                     "Delete the build output", "The user reads it", "without the command", "no command text",
                     "flags or paths", '"complex"/"risk"'):
            self.assertIn(fact, new)
        for fact in ("main session only", "succeeds", "working directories", "start folder", "unchanged",
                     "absolute paths", "permission prompt", "don't persist", "profile's aliases"):
            self.assertIn(fact, out["description"])

    def test_end_conversation_kept_once_toolsearch_loaded_it(self):
        """The transcript holds a tool_reference to it: without the definition every later turn is a 400."""
        full = {"name": "EndConversation", "description": "x", "input_schema": {}}
        self.assertEqual(strip_tools([full])[0], [])
        loaded = dict(full, defer_loading=True)
        out, stats = strip_tools([loaded])
        self.assertEqual((out, stats["tools"]), ([loaded], 0))


if __name__ == "__main__":
    unittest.main()
