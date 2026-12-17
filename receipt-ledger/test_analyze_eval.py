import unittest

from analyze_eval import group_values, metrics_row, money_values, sample_id


class AnalyzeEvalTest(unittest.TestCase):
    def test_note_amounts_become_integer_cents(self):
        self.assertEqual(
            money_values("票面总金额500.00；已付金额18.00；找零33.00"),
            [50000, 1800, 3300],
        )
        self.assertEqual(money_values(""), [])

    def test_multi_value_special_types_are_split(self):
        self.assertEqual(
            group_values({"特殊类型": "低分辨率；二维码"}, "特殊类型"),
            ["低分辨率", "二维码"],
        )
        self.assertEqual(group_values({"特殊类型": ""}, "特殊类型"), [])
        self.assertEqual(group_values({"清晰度": ""}, "清晰度"), ["（空）"])

    def test_sample_id_uses_the_image_stem(self):
        self.assertEqual(
            sample_id({"reference": {"image": "../不含隐私的示例数据/发票/发票001.jpg"}}),
            "发票001",
        )

    def test_metrics_row_uses_valid_denominators(self):
        record = {
            "reference": {"merchant": "", "receipt_date": "2026-12-08", "amount_cents": "5650"},
            "predicted": {"merchant": None, "receipt_date": "2026-12-08", "amount_cents": 5650},
        }
        row = metrics_row("票据类型", "小票", [record])
        self.assertEqual(row["样本数"], 1)
        self.assertEqual(row["商户有效数"], 0)
        self.assertEqual(row["日期正确"], 1)
        self.assertEqual(row["金额正确"], 1)
        self.assertEqual(row["三字段齐全数"], 0)
        self.assertEqual(row["三字段全对"], 0)
        self.assertIsNone(row["三字段全对率"])


if __name__ == "__main__":
    unittest.main()
