"""The web UI picks an nvm node new enough for astro when the one on PATH is too old."""
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import lens_web  # noqa: E402


def _fake_node(bindir, version):
    os.makedirs(bindir)
    path = os.path.join(bindir, "node")
    with open(path, "w") as f:
        f.write(f"#!/bin/sh\necho v{version}\n")
    os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
    return path


@unittest.skipIf(os.name == "nt", "nvm layout and sh scripts are POSIX only")
class NodePick(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="cctl-node-")
        self.old_bin = os.path.join(self.root, "path-bin")
        _fake_node(self.old_bin, "22.20.0")
        self.nvm = os.path.join(self.root, "nvm")
        self.env = {"PATH": self.old_bin, "NVM_DIR": self.nvm}

    def _nvm_node(self, version):
        return _fake_node(os.path.join(self.nvm, "versions", "node", f"v{version}", "bin"), version)

    def test_old_path_node_falls_back_to_newest_nvm_node(self):
        self._nvm_node("22.13.0")
        self._nvm_node("22.23.5")
        self._nvm_node("22.9.0")
        with mock.patch.dict(os.environ, self.env, clear=True):
            node = lens_web._node()
            self.assertEqual(node, os.path.join(self.nvm, "versions", "node", "v22.23.5", "bin", "node"))
            self.assertTrue(os.environ["PATH"].startswith(os.path.dirname(node) + os.pathsep))

    def test_new_enough_path_node_is_kept(self):
        new_bin = os.path.join(self.root, "new-bin")
        _fake_node(new_bin, "24.1.0")
        self._nvm_node("22.23.5")
        with mock.patch.dict(os.environ, {"PATH": new_bin, "NVM_DIR": self.nvm}, clear=True):
            self.assertEqual(lens_web._node(), os.path.join(new_bin, "node"))

    def test_no_new_enough_node_anywhere_exits(self):
        self._nvm_node("22.13.0")
        with mock.patch.dict(os.environ, self.env, clear=True):
            with self.assertRaises(SystemExit) as e:
                lens_web._node()
        self.assertIn("too old", str(e.exception))


class PnpmPick(unittest.TestCase):
    def _which(self, *found):
        return mock.patch.object(lens_web.shutil, "which", lambda n: f"/bin/{n}" if n in found else None)

    def test_pnpm_on_path_is_used(self):
        with self._which("pnpm", "npm"):
            self.assertEqual(lens_web._pnpm(), ["/bin/pnpm"])

    def test_without_pnpm_npm_fetches_the_pinned_one(self):
        with self._which("npm"):
            cmd = lens_web._pnpm()
        self.assertEqual(cmd[:3] + cmd[4:], ["/bin/npm", "exec", "--yes", "--"])
        self.assertRegex(cmd[3], r"^pnpm@\d+\.\d+\.\d+$")

    def test_neither_exits(self):
        with self._which(), self.assertRaises(SystemExit):
            lens_web._pnpm()


if __name__ == "__main__":
    unittest.main()
