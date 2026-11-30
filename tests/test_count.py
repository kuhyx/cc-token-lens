"""Request variants web/src/lib/count.mjs builds for the free count_tokens endpoint."""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from helpers import ROOT  # noqa: E402

COUNT = pathlib.Path(ROOT, "web", "src", "lib", "count.mjs").as_uri()

# The deferred-tool overhead is measured by counting the request with and without its
# deferred tools. Claude Code also adds a deferred tool mid-conversation (a tool_addition
# block): count_tokens rejects a body whose blocks reference a tool it doesn't have.
SCRIPT = """
import { deferOverheadPair } from %s;
const body = { tools: [{ name: "Bash" }, { name: "advisor", type: "advisor_20260301", defer_loading: true }],
  messages: [{ role: "user", content: [{ type: "text", text: "hi" },
    { type: "tool_addition", tool: { type: "tool_reference", name: "advisor" } }] }] };
const out = {};
for (const [k, b] of Object.entries(deferOverheadPair(body))) {
  const names = new Set((b.tools || []).map((t) => t.name));
  const refs = b.messages.flatMap((m) => m.content).filter((c) => c.tool).map((c) => c.tool.name);
  out[k] = { tools: [...names], dangling: refs.filter((n) => !names.has(n)), refs };
}
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(shutil.which("node"), "needs node")
class DeferOverheadPair(unittest.TestCase):
    def test_both_bodies_count_without_dangling_tool_references(self):
        r = subprocess.run(["node", "--input-type=module", "-e", SCRIPT % json.dumps(COUNT)],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)

        self.assertEqual(out["noDefer"]["dangling"], [])
        self.assertNotIn("advisor", out["noDefer"]["tools"])
        self.assertIn("advisor", out["withDefer"]["tools"])
        # the block costs tokens of its own: both sides leave it out, so it isn't counted as overhead
        self.assertEqual(out["withDefer"]["refs"], [])


if __name__ == "__main__":
    unittest.main()
