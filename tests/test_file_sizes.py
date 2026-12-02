"""Every tracked file, code and prose, stays at most 15000 bytes: the guard's cap, so any file
can be Read whole. Same exemptions as the guard (lock files, build output, binaries)."""
import os
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
from helpers import FILES  # noqa: E402

sys.path.insert(0, FILES)
import cc_guard_common  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CAP = 15000


class FileSizes(unittest.TestCase):
    def test_no_tracked_file_over_cap(self):
        names = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True).stdout
        over = []
        for n in filter(None, names.split("\0")):
            p = ROOT / n
            if not cc_guard_common.text_stats(p) or cc_guard_common.size_exempt(p):
                continue
            size = len(p.read_bytes().replace(b"\r\n", b"\n"))  # a Windows checkout's CRLF doesn't count
            if size > CAP:
                over.append(f"{n} ({size} bytes)")
        self.assertEqual(over, [], f"split these below {CAP} bytes")


if __name__ == "__main__":
    unittest.main()
