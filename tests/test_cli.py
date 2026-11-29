"""Launcher basics that need neither Node nor a display."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from helpers import ROOT, fake_home, run  # noqa: E402

LENS = os.path.join(ROOT, "cc-token-lens")


class Cli(unittest.TestCase):
    def test_help(self):
        _home, env = fake_home()
        r = run([LENS, "--help"], env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("setup", r.stdout)

    def test_unknown_component(self):
        _home, env = fake_home()
        r = run([LENS, "setup", "plan", "--only", "nope"], env)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("unknown component", r.stdout + r.stderr)

    def test_status_on_clean_home(self):
        _home, env = fake_home()
        r = run([LENS, "setup", "status", "--port", "1"], env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("NOT answering", r.stdout)

    def test_classic_module_imports(self):
        _home, env = fake_home()
        r = run(["-c", "import sys;sys.path.insert(0,sys.argv[1]);import cc_token_lens", ROOT], env)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
