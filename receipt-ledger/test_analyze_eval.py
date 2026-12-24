import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from analyze_eval import analyze
from recompute_eval import recompute


class AnalysisTests(unittest.TestCase):
    def test_recompute_and_group(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            row = dict(reference={"image": "a.jpg", "type": "小票", "amount_cents": "500"},
                       ocr_lines=["合计:5.00"], predicted={})
            source = base / "source.jsonl"
            source.write_text(json.dumps(row), encoding="utf-8")
            target = base / "new.jsonl"
            recompute(source, target)
            analyze(target, base / "stats")
            summary = json.loads((base / "stats/summary.json").read_text())
            self.assertEqual(summary["metrics"]["amount_cents"]["correct"], 1)
            self.assertIn("小票", (base / "stats/groups.csv").read_text())
            self.assertEqual(len((base / "stats/failures.csv").read_text().splitlines()), 1)
