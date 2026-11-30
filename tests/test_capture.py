"""Dry-run capture (web/src/lib/capture.mjs) against a fake `claude` binary."""
import os
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from helpers import ROOT, fake_home  # noqa: E402

CAPTURE = os.path.join(ROOT, "web", "src", "lib", "capture.mjs")

# A hook of the probe session spawns its own `claude -p` first (another session id,
# carries the prompt, no tools); the probe's own request with tools comes after it.
FAKE_CLAUDE = r'''#!/usr/bin/env python3
import json, os, sys, time, urllib.request, uuid
args = sys.argv[1:]
sid = args[args.index("--session-id") + 1] if "--session-id" in args else str(uuid.uuid4())
prompt = args[-1]
def send(session, body):
    req = urllib.request.Request(os.environ["ANTHROPIC_BASE_URL"] + "/v1/messages", json.dumps(body).encode(),
                                 {"content-type": "application/json", "x-claude-code-session-id": session})
    urllib.request.urlopen(req).read()
msgs = [{"role": "user", "content": prompt}]
send(str(uuid.uuid4()), {"model": "hook-haiku", "messages": msgs, "tools": []})
time.sleep(1)
send(sid, {"model": "main-opus", "messages": msgs, "tools": [{"name": "Bash"}]})
time.sleep(30)
'''


@unittest.skipUnless(shutil.which("node") and os.name == "posix", "needs node; the fake claude is a POSIX script")
class Capture(unittest.TestCase):
    def test_main_request_is_the_probes_own_not_a_hooks(self):
        home, env = fake_home()
        bin_dir = os.path.join(home, "bin")
        os.makedirs(bin_dir)
        fake = os.path.join(bin_dir, "claude")
        with open(fake, "w") as f:
            f.write(FAKE_CLAUDE)
        os.chmod(fake, 0o755)
        env.update(PATH=bin_dir + os.pathsep + env["PATH"], TMPDIR=home)

        r = subprocess.run(["node", CAPTURE, home, "print", "hello"], env=env, capture_output=True, text=True, timeout=60)

        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("model main-opus", r.stdout)


if __name__ == "__main__":
    unittest.main()
