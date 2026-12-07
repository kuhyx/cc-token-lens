"""Breakdown: deferred definitions count 0, the API's flat deferred-loading overhead keeps its number."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from lens_segments import DEFER_OVERHEAD, Segment, attribute  # noqa: E402


class DeferOverhead(unittest.TestCase):
    def test_overhead_is_kept_and_the_rest_shares_the_remainder(self):
        prompt = Segment("System prompt", "block", "text", est=1000)
        tool = Segment("Tool definitions (deferred: sent, not in context)", "Agent", "{}")
        tool.kind = "deferred"
        over = Segment("Deferred-loading overhead (added by the API)", "flat overhead", "")
        over.measured, over.kind = float(DEFER_OVERHEAD), "overhead"
        attribute([prompt, tool, over], 2000)
        self.assertEqual(tool.tokens, 0)
        self.assertEqual(over.tokens, DEFER_OVERHEAD)
        self.assertEqual(prompt.tokens, 2000 - DEFER_OVERHEAD)


if __name__ == "__main__":
    unittest.main()
