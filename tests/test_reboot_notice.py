"""A planned reboot's notice reaches each session once, only while live and only for this boot."""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from helpers import FILES  # noqa: E402

sys.path.insert(0, FILES)
import cc_reboot_notice as rn  # noqa: E402


class RebootNotice(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="cctl-reboot-")
        self.path = os.path.join(self.dir, "reboot-notice.json")
        env = mock.patch.dict(os.environ, {"CC_REBOOT_NOTICE": self.path})
        env.start()
        self.addCleanup(env.stop)

    def _write(self, until, text="PC reboots at 22:00: stop at a safe point"):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"id": "r1", "until": until, "text": text}, f)

    def test_once_per_session(self):
        self._write(time.time() + 600)
        self.assertIn("reboots", rn.reboot_notice({"session_id": "a"}, boot=0))
        self.assertEqual(rn.reboot_notice({"session_id": "a"}, boot=0), "")
        self.assertIn("reboots", rn.reboot_notice({"session_id": "b"}, boot=0))

    def test_expired_or_older_than_this_boot_is_spent(self):
        self._write(time.time() - 1)
        self.assertEqual(rn.reboot_notice({"session_id": "a"}, boot=0), "")
        self._write(time.time() + 600)
        self.assertEqual(rn.reboot_notice({"session_id": "a"}, boot=time.time() + 60), "")

    def test_no_file_no_notice(self):
        self.assertEqual(rn.reboot_notice({"session_id": "a"}), "")
