"""Setup fingerprint (web/src/lib/setup.mjs) the web UI polls to know when to re-capture."""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from helpers import ROOT, fake_home  # noqa: E402

SETUP = pathlib.Path(ROOT, "web", "src", "lib", "setup.mjs").as_uri()

# Claude Code rewrites remote-settings.json on every start with the same content, and
# bumps lastUpdated in known_marketplaces.json: neither changes what it sends.
SCRIPT = """
import fs from "node:fs";
import { setupFingerprint } from %s;
const [cwd, remote, markets] = process.argv.slice(1);
const hash = () => setupFingerprint(cwd).hash;
const touch = (p, text) => { fs.writeFileSync(p, text); const t = new Date(Date.now() + 60000); fs.utimesSync(p, t, t); };
const before = hash();
touch(remote, "{}");
touch(markets, JSON.stringify({ m: { lastUpdated: "later" } }));
const rewritten = hash();
touch(remote, JSON.stringify({ permissions: { deny: ["Bash"] } }));
console.log(JSON.stringify({ before, rewritten, edited: hash() }));
"""


@unittest.skipUnless(shutil.which("node"), "needs node")
class SetupFingerprint(unittest.TestCase):
    def test_rewrite_with_same_content_is_not_a_change(self):
        home, env = fake_home()
        claude = os.path.join(home, ".claude")
        os.makedirs(os.path.join(claude, "plugins"))
        remote = os.path.join(claude, "remote-settings.json")
        markets = os.path.join(claude, "plugins", "known_marketplaces.json")
        with open(remote, "w") as f:
            f.write("{}")
        with open(markets, "w") as f:
            f.write(json.dumps({"m": {"lastUpdated": "now"}}))

        r = subprocess.run(["node", "--input-type=module", "-e", SCRIPT % json.dumps(SETUP), home, remote, markets],
                           env=env, capture_output=True, text=True, timeout=60)

        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["before"], out["rewritten"])
        self.assertNotEqual(out["rewritten"], out["edited"])


if __name__ == "__main__":
    unittest.main()
