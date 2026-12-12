"""Auto-continue pop-ups are off unless CC_CONTINUE_NOTIFY=1 (the user, 2026-12-12: only clutter)."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from helpers import FILES  # noqa: E402


class Notify(unittest.TestCase):
    """Auto-continue pop-ups are off unless CC_CONTINUE_NOTIFY=1 (the user, 2026-12-12: only clutter)."""

    def _calls(self, value):
        sys.path.insert(0, FILES)
        import cc_continue_routes as routes
        env = {k: v for k, v in os.environ.items() if k != "CC_CONTINUE_NOTIFY"}
        if value is not None:
            env["CC_CONTINUE_NOTIFY"] = value
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(routes, "MACOS", False), mock.patch.object(routes, "WINDOWS", False), \
                mock.patch.object(routes.shutil, "which", return_value="/usr/bin/notify-send"), \
                mock.patch.object(routes.subprocess, "run") as ran:
            routes._notify("Claude continues in a new session", "Opened: x", {})
        return ran.call_count

    def test_off_by_default(self):
        self.assertEqual(self._calls(None), 0)
        self.assertEqual(self._calls("0"), 0)

    def test_on_with_the_opt_in(self):
        self.assertEqual(self._calls("1"), 1)
