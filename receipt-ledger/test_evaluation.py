import csv
from datetime import date
from decimal import Decimal
from pathlib import Path
import unittest

from evaluation import (
    FIELDS,
    as_cents,
    load_results,
    loose_match,
    normalize_merchant,
    sample_judgments,
    strict_match,
    summarize,
)


class FieldComparisonTest(unittest.TestCase):
    def test_merchant_normalizes_space_and_width(self):
        self.assertEqual(normalize_merchant(" 乐购 生活超市（幸福店） "), "乐购生活超市(幸福店)")
        self.assertTrue(strict_match("merchant", "乐购生活超市（幸福店）", "乐购 生活超市(幸福店)"))

    def test_missing_branch_is_not_a_strict_match_but_is_loose(self):
        self.assertFalse(strict_match("merchant", "乐购生活超市（幸福店）", "乐购生活超市"))
        self.assertTrue(loose_match("merchant", "乐购生活超市（幸福店）", "乐购生活超市"))

    def test_loose_prefix_accepts_branch_name_without_parentheses(self):
        self.assertFalse(strict_match("merchant", "杭州盒马鲜生滨江天街店", "杭州盒马鲜生"))
        self.assertTrue(loose_match("merchant", "杭州盒马鲜生滨江天街店", "杭州盒马鲜生"))

    def test_loose_does_not_drop_company_suffix(self):
        self.assertFalse(strict_match("merchant", "南京忠羽体育有限公司", "南京忠羽体育"))
        self.assertFalse(loose_match("merchant", "南京忠羽体育有限公司", "南京忠羽体育"))

    def test_amount_matches_to_one_cent(self):
        self.assertTrue(strict_match("amount_cents", "9500", 9500))
        self.assertTrue(strict_match("amount_cents", 9500, "9500.00"))
        self.assertFalse(strict_match("amount_cents", 9500, 9501))

    def test_invalid_and_fractional_cent_amounts_do_not_match(self):
        self.assertIsNone(as_cents("9500.5"))
        self.assertIsNone(as_cents("不是金额"))
        self.assertFalse(strict_match("amount_cents", "9500", "9500.5"))

    def test_date_must_match_exactly_by_day(self):
        self.assertTrue(strict_match("receipt_date", "2026-11-28", "2026-11-28"))
        self.assertFalse(strict_match("receipt_date", "2026-11-28", "2026-11-29"))

    def test_missing_label_is_not_applicable(self):
        self.assertIsNone(strict_match("merchant", "", "乐购生活超市"))
        self.assertIsNone(strict_match("amount_cents", "", 0))
        self.assertIsNone(sample_judgments({"reference": {}, "predicted": {}})["strict"]["merchant"])


class SummaryTest(unittest.TestCase):
    def record(self, reference, predicted, **extra):
        return {"reference": reference, "predicted": predicted, **extra}

    def test_summary_uses_valid_denominators_and_all_three(self):
        records = [
            self.record(
                {"merchant": "乐购生活超市（幸福店）", "receipt_date": "2026-11-28", "amount_cents": "2550"},
                {"merchant": "乐购生活超市（幸福店）", "receipt_date": "2026-11-28", "amount_cents": 2550},
            ),
            self.record(
                {"merchant": "南京忠羽体育有限公司", "receipt_date": "2026-04-21", "amount_cents": "9500"},
                {"merchant": "南京忠羽体育", "receipt_date": "2026-04-20", "amount_cents": 9501},
            ),
            self.record(
                {"merchant": "", "receipt_date": "2026-12-08", "amount_cents": ""},
                {"merchant": None, "receipt_date": "2026-12-08", "amount_cents": None},
            ),
        ]
        metrics = summarize(records)
        self.assertEqual(metrics["samples"], 3)
        self.assertEqual(metrics["fields"]["merchant"]["total"], 2)
        self.assertEqual(metrics["fields"]["merchant"]["strict_correct"], 1)
        self.assertEqual(metrics["fields"]["receipt_date"]["total"], 3)
        self.assertEqual(metrics["fields"]["receipt_date"]["strict_correct"], 2)
        self.assertEqual(metrics["fields"]["amount_cents"]["total"], 2)
        self.assertEqual(metrics["fields"]["amount_cents"]["strict_correct"], 1)
        self.assertEqual(metrics["all_three"]["total"], 2)
        self.assertEqual(metrics["all_three"]["correct"], 1)
        self.assertEqual(metrics["all_three"]["accuracy"], 0.5)

    def test_raw_strict_and_loose_are_distinct(self):
        records = [
            self.record(
                {"merchant": "乐购生活超市（幸福店）", "receipt_date": "2026-11-28", "amount_cents": "2550"},
                {"merchant": "乐购生活超市", "receipt_date": "2026-11-28", "amount_cents": 2550},
            ),
            self.record(
                {"merchant": "乐购生活超市（幸福店）", "receipt_date": "2026-11-28", "amount_cents": "2550"},
                {"merchant": "乐购 生活超市(幸福店)", "receipt_date": "2026-11-28", "amount_cents": 2550},
            ),
        ]
        metrics = summarize(records)
        merchant = metrics["fields"]["merchant"]
        self.assertEqual(merchant["raw_correct"], 0)
        self.assertEqual(merchant["strict_correct"], 1)
        self.assertEqual(merchant["loose_correct"], 2)

    def test_ocr_error_counts_as_a_failed_field(self):
        records = [
            self.record(
                {"merchant": "乐购生活超市", "receipt_date": "2026-11-28", "amount_cents": "2550"},
                {},
                error="OCR 运行失败",
            )
        ]
        metrics = summarize(records)
        self.assertEqual(metrics["errors"], 1)
        self.assertEqual(metrics["fields"]["merchant"]["total"], 1)
        self.assertEqual(metrics["fields"]["merchant"]["strict_correct"], 0)
        self.assertEqual(metrics["errors"], sum(1 for record in records if record.get("error")))


DATASET = Path(__file__).resolve().parent.parent / "不含隐私的示例数据"
ANNOTATIONS = DATASET / "标注表" / "票据标注表.csv"
STANDARD = DATASET / "测试集" / "标准测试集清单.csv"
SPECIAL = DATASET / "测试集" / "特殊样本清单.csv"
TEST_RECORDS = Path(__file__).resolve().parent.parent / "测试记录"
LABELS = TEST_RECORDS / "labels.csv"


@unittest.skipUnless(ANNOTATIONS.exists(), "未包含 B 的测试数据集")
class DatasetIntegrityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with ANNOTATIONS.open(encoding="utf-8-sig", newline="") as source:
            cls.rows = list(csv.DictReader(source))

    def test_scale_and_missing_field_counts(self):
        self.assertEqual(len(self.rows), 71)
        self.assertEqual(sum(row["票据类型"] == "发票" for row in self.rows), 44)
        self.assertEqual(sum(row["票据类型"] == "小票" for row in self.rows), 27)
        self.assertEqual(sum(row["特殊样本"] == "是" for row in self.rows), 29)
        self.assertEqual(sum(row["三字段齐全"] == "是" for row in self.rows), 69)
        self.assertEqual(sum(not row["商户"].strip() for row in self.rows), 1)
        self.assertEqual(sum(not row["日期"].strip() for row in self.rows), 0)
        self.assertEqual(sum(not row["金额"].strip() for row in self.rows), 1)
        self.assertEqual({row["票据编号"] for row in self.rows if not row["商户"].strip()}, {"小票025"})
        self.assertEqual({row["票据编号"] for row in self.rows if not row["金额"].strip()}, {"小票009"})

    def test_unique_ticket_ids_and_image_paths(self):
        self.assertEqual(len({row["票据编号"] for row in self.rows}), 71)
        self.assertEqual(len({row["数据文件"] for row in self.rows}), 71)
        for row in self.rows:
            self.assertTrue((DATASET / row["数据文件"]).is_file(), row["数据文件"])
            self.assertTrue(row["数据文件"].endswith(".jpg"), row["数据文件"])

    def test_dates_and_amounts_are_valid(self):
        for row in self.rows:
            date.fromisoformat(row["日期"])
            if row["金额"].strip():
                amount = Decimal(row["金额"])
                self.assertGreaterEqual(amount, 0)
                self.assertEqual(amount, amount.quantize(Decimal("0.01")))
                self.assertIsInstance(as_cents(str(int(amount * 100))), int)

    def test_standard_list_agrees_with_the_annotation_table(self):
        with STANDARD.open(encoding="utf-8-sig", newline="") as source:
            standard = list(csv.DictReader(source))
        self.assertEqual(len(standard), 71)
        by_id = {row["票据编号"]: row for row in self.rows}
        for row in standard:
            reference = by_id[row["票据编号"]]
            self.assertEqual(row["数据文件"], reference["数据文件"])
            self.assertEqual(row["商户"], reference["商户"])
            self.assertEqual(row["日期"], reference["日期"])
            self.assertEqual(row["金额"], reference["金额"])

    def test_special_sample_list_matches_the_table(self):
        with SPECIAL.open(encoding="utf-8-sig", newline="") as source:
            special = list(csv.DictReader(source))
        expected = {row["票据编号"] for row in self.rows if row["特殊样本"] == "是"}
        self.assertEqual(len(special), 29)
        self.assertEqual({row["票据编号"] for row in special}, expected)

    def test_labels_contain_the_expected_columns(self):
        self.assertTrue({"票据编号", "商户", "日期", "金额", "清晰度",
                         "特殊样本", "特殊类型", "金额口径"}.issubset(self.rows[0]))


class LoadResultsTest(unittest.TestCase):
    def test_load_results_ignores_blank_lines(self):
        from tempfile import TemporaryDirectory
        import json

        with TemporaryDirectory() as directory:
            path = Path(directory) / "results.jsonl"
            rows = [
                {"reference": {"merchant": "甲店", "receipt_date": "2026-01-02", "amount_cents": "100"},
                 "predicted": {"merchant": "甲店", "receipt_date": "2026-01-02", "amount_cents": 100}},
            ]
            path.write_text(json.dumps(rows[0], ensure_ascii=False) + "\n\n", encoding="utf-8")
            loaded = load_results(path)
        self.assertEqual(loaded, rows)
        self.assertEqual(summarize(loaded)["all_three"]["correct"], 1)


@unittest.skipUnless(LABELS.exists() and ANNOTATIONS.exists(), "未包含 C 的评测标签表")
class EvaluationLabelsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with LABELS.open(encoding="utf-8-sig", newline="") as source:
            cls.labels = list(csv.DictReader(source))
        with ANNOTATIONS.open(encoding="utf-8-sig", newline="") as source:
            cls.annotations = {row["票据编号"]: row for row in csv.DictReader(source)}

    def test_one_row_per_ticket_with_the_documented_columns(self):
        self.assertEqual(len(self.labels), 71)
        self.assertEqual(len({row["image"] for row in self.labels}), 71)
        self.assertEqual(set(self.labels[0]), {"image", "merchant", "receipt_date", "amount_cents"})
        self.assertEqual({Path(row["image"]).stem for row in self.labels}, set(self.annotations))

    def test_labels_are_derived_from_the_annotation_table(self):
        for row in self.labels:
            reference = self.annotations[Path(row["image"]).stem]
            self.assertEqual(row["merchant"], reference["商户"])
            self.assertEqual(row["receipt_date"], reference["日期"])
            expected = "" if not reference["金额"].strip() else str(
                int(Decimal(reference["金额"]) * 100)
            )
            self.assertEqual(row["amount_cents"], expected)

    def test_missing_fields_stay_blank_and_amounts_are_integer_cents(self):
        by_id = {Path(row["image"]).stem: row for row in self.labels}
        self.assertEqual(by_id["小票009"]["amount_cents"], "")
        self.assertEqual(by_id["小票025"]["merchant"], "")
        for row in self.labels:
            if row["amount_cents"]:
                self.assertIsInstance(as_cents(row["amount_cents"]), int)
                self.assertEqual(str(as_cents(row["amount_cents"])), row["amount_cents"])


if __name__ == "__main__":
    unittest.main()
