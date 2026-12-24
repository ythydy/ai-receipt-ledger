import unittest
import csv
from pathlib import Path
from evaluation import dataset_labels

from evaluation import judge, summarize


class EvaluationTests(unittest.TestCase):
    def test_normalization(self):
        result = judge(dict(merchant="Ａ 店", receipt_date="2026年1月2日", amount_cents="0120"),
                       dict(merchant="A店", receipt_date="2026-01-02", amount_cents=120))
        self.assertTrue(result["all_correct"])

    def test_missing_reference(self):
        result = judge({"merchant": "甲店"}, {})
        self.assertIsNone(result["all_correct"])
        self.assertFalse(result["merchant"])
        self.assertEqual(summarize([{"judgments": result}])["amount_cents"]["valid"], 0)

    def test_branch(self):
        result = judge({"merchant": "甲公司（西湖店）"}, {"merchant": "甲公司"})
        self.assertFalse(result["merchant"])
        self.assertTrue(result["merchant_relaxed"])

    def test_dataset_consistency(self):
        root = Path(__file__).resolve().parents[1]
        dataset = root / "不含隐私的示例数据"
        if not dataset.exists():
            self.skipTest("未提供标准票据集")
        labels = list(dataset_labels(dataset))
        with (root / "测试记录/labels.csv").open(encoding="utf-8-sig", newline="") as source:
            self.assertEqual(labels, list(csv.DictReader(source)))
        self.assertEqual(len({row["image"] for row in labels}), 71)
        self.assertEqual(sum(all(row[field] for field in ("merchant", "receipt_date", "amount_cents"))
                             for row in labels), 69)
        for row in labels:
            self.assertTrue((root / "测试记录" / row["image"]).is_file())
