"""The browser version: its invented sample, and the glue that draws the desktop views as data."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "web" / "site"))
import lens_site  # noqa: E402
import lens_util  # noqa: E402


def number(cell):
    return int(cell.replace(",", ""))


class SiteApp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.strip = lens_util.STRIP_SYSTEM
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = Path(cls.tmp.name) / "sample"
        subprocess.run([sys.executable, str(ROOT / "web" / "site" / "sample.py"), str(cls.out)], check=True)
        cls.names = json.loads((cls.out / "index.json").read_text(encoding="utf-8"))

    @classmethod
    def tearDownClass(cls):
        lens_util.STRIP_SYSTEM = cls.strip
        cls.tmp.cleanup()

    def test_sample_opens_and_splits(self):
        for name in self.names:
            path = str(self.out / name)
            self.assertNotEqual(lens_site.title(path), "")
            self.assertEqual(json.loads(lens_site.open_log(path)), [])
            total, *rows = json.loads(lens_site.requests())
            self.assertEqual(total["id"], "__ALL__")
            self.assertGreater(len(rows), 1)
            self.assertEqual(number(total["values"][3]), sum(number(r["values"][3]) for r in rows))
            d = json.loads(lens_site.breakdown(rows[-1]["id"], True))
            groups = [r for r in d["rows"] if not r["parent"]]
            self.assertGreater(len(groups), 3)
            self.assertGreater(len(d["summary"]), 0)
            split = sum(number(g["values"][0]) for g in groups)
            sent = number(rows[-1]["values"][3])
            self.assertLess(abs(split - sent), sent * 0.05)
            self.assertNotEqual(lens_site.part_text(len(d["parts"]) - 1), "")

    def test_forget_empties_the_folder(self):
        d = Path(self.tmp.name) / "logs"
        (d / "a" / "b").mkdir(parents=True)
        (d / "a" / "b" / "x.jsonl").write_text("{}", encoding="utf-8")
        lens_site.forget(str(d))
        self.assertEqual(list(d.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
