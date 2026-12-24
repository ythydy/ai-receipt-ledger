import unittest

from extract import extract


class ExtractRegressions(unittest.TestCase):
    def test_amounts(self):
        cases = [
            (["价税合计", "(小丐)", "堇12.00元"], 1200),
            (["价税合计(大写)伍拾圆(写)*53.58"], 5358),
            (["价税合计", "(小)兰12,00"], 1200),
            (["合计;垩12 . 50圆"], 1250),
            (["合计#0.00", "合计:9.90"], 990),
            (["12.50", "合计", "0.00"], 1250),
            (["数量总计:3", "商品合计:4", "微信支付:9.90"], 990),
            (["支付宝:25.50", "微信支付:23.00"], None),
            (["现金:88.00"], None),
            (["合计:25.50", "获取电子发票"], 2550),
            (["店名:小店", "日期:2026-12-13", "编号:21", "支付方式:现金", "合计:25.50"], 2550),
        ]
        for rows, expected in cases:
            with self.subTest(rows=rows):
                self.assertEqual(extract(rows)["amount_cents"], expected)

    def test_labels(self):
        for label in ("订单总额", "单据总金额", "实际金额", "自费金额", "匠付金额",
                      "立付金额", "立付", "实封金额", "实封"):
            with self.subTest(label=label):
                self.assertEqual(extract([label + ":12.34"])["amount_cents"], 1234)

    def test_dates(self):
        for raw, expected in [
            ("打印时间:20200623162812", "2020-06-23"),
            ("下单时间:26.12.13 15;55;38", "2026-12-13"),
            ("结账时间:2026年12月138", "2026-12-13"),
            ("日期:2026-12-1315:55:38", "2026-12-13"),
        ]:
            with self.subTest(raw=raw):
                self.assertEqual(extract([raw])["receipt_date"], expected)

    def test_merchants(self):
        cases = [
            (["电子发票", "名称:甲公司"], "甲公司"),
            (["电子发票", "购买方", "名称:甲公司"], None),
            (["luckin coffee", "浙江大学紫金港校区店"], "luckin coffee（浙江大学紫金港校区店）"),
            (["门店名称;小店"], "小店"),
            (["餐厅名称；小馆"], "小馆"),
        ]
        for rows, expected in cases:
            with self.subTest(rows=rows):
                self.assertEqual(extract(rows)["merchant"], expected)
