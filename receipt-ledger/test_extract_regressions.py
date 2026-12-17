"""Regression tests for OCR variants found by the C field-evaluation run."""
import unittest

from extract import extract


class OcrVariantRegressionTest(unittest.TestCase):
    def test_invoice_single_name_line_and_ocr_currency_glyph(self):
        result = extract([
            "电子发", "普邋发票)", "开票日期: 2026年08月028",
            "名称:南京忠羽体育有限公司",
            "价税合计 (大写)", "玖拾伍圆整", "(小写)垩95.00",
        ])
        self.assertEqual(result, {
            "merchant": "南京忠羽体育有限公司",
            "receipt_date": "2026-08-02",
            "amount_cents": 9500,
        })

    def test_invoice_amount_on_the_line_after_small_case_marker(self):
        result = extract([
            "电子发票(普通发票)", "开票日期:2026年12月03日",
            "销售方信息", "名称:乙商贸公司",
            "价税合计 (大写)", "叁仟壹佰壹拾壹圆整", "(小写)", "[3111.00",
        ])
        self.assertEqual(result["amount_cents"], 311100)
        self.assertEqual(result["merchant"], "乙商贸公司")

    def test_invoice_small_case_marker_missing_small_character(self):
        result = extract([
            "电子发票(普通发票)", "开票日期:2026年07月31日",
            "名称:某公司", "价税合计(大写)", "伍拾参圆", "(写)*53.58",
        ])
        self.assertEqual(result["amount_cents"], 5358)

    def test_ocr_day_with_trailing_eight(self):
        result = extract([
            "电子发票", "开票日期:2026年05月058",
            "销售方名称:甲公司", "价税合计(小写)¥9.00",
        ])
        self.assertEqual(result["receipt_date"], "2026-05-05")

    def test_date_concatenated_with_time(self):
        result = extract([
            "小票", "打印时间:", "2026-11-2710:22:29", "应收金额:19.00",
        ])
        self.assertEqual(result["receipt_date"], "2026-11-27")
        self.assertEqual(result["amount_cents"], 1900)

    def test_payment_method_label_does_not_hide_a_normal_receipt(self):
        result = extract([
            "乐购生活超市", "店铺: 乐购生活超市 (幸福店)", "商品名称",
            "应付金额:", "166.77", "支付方式: 微信支付", "日期: 2024-05-25",
        ])
        self.assertEqual(result["merchant"], "乐购生活超市 (幸福店)")
        self.assertEqual(result["receipt_date"], "2024-05-25")
        self.assertEqual(result["amount_cents"], 16677)

    def test_amount_label_followed_by_semicolon(self):
        result = extract([
            "福满家生活超市", "应收金额;37.90", "日期:2023-01-01",
        ])
        self.assertEqual(result["merchant"], "福满家生活超市")
        self.assertEqual(result["amount_cents"], 3790)
        self.assertEqual(result["receipt_date"], "2023-01-01")

    def test_restaurant_name_label_uses_semicolon(self):
        result = extract([
            "餐厅名称; 麦当劳杭州宝港生活广场餐厅", "日期:2026-12-04",
        ])
        self.assertEqual(result["merchant"], "麦当劳杭州宝港生活广场餐厅")

    def test_positive_receipt_amount_does_not_lose_to_a_zero_label(self):
        result = extract([
            "九月生活三坝地铁店", "商品名称", "销量", "单价", "小计",
            "数量总计:", "13.20", "应收总额:", "0.00", "抹零金额:", "0.00",
            "实收总额:", "13.20", "开票时间:2026-12-06",
        ])
        self.assertEqual(result["amount_cents"], 1320)

    def test_quantity_total_is_not_used_as_money(self):
        result = extract([
            "某小店", "数量总计:", "2.00", "合计:", "37.90",
        ])
        self.assertEqual(result["amount_cents"], 3790)

    def test_positive_amount_after_zero_in_the_next_lines(self):
        result = extract([
            "甬府Bistro", "优惠信息", "金额", "券可用金额",
            "353.00", "应收:", "0.00", "353.00", "实收:", "353.00",
        ])
        self.assertEqual(result["amount_cents"], 35300)

    def test_amount_label_synonyms_and_ocr_variants(self):
        self.assertEqual(extract([
            "杭州盒马鲜生滨江天街店", "商品合计", "25.80",
            "优惠总额", "-3.10", "订单总额", "22.70",
        ])["amount_cents"], 2270)
        self.assertEqual(extract([
            "某餐厅", "总计:", "6.3", "实封:", "30.3",
        ])["amount_cents"], 3030)
        self.assertEqual(extract([
            "某店", "总金额", "500.00", "已付金额", "18.00", "匠付金额", "482.00",
        ])["amount_cents"], 48200)
        self.assertEqual(extract([
            "某店", "合计", "6件", "56.50", "优惠合计", "0.00",
            "立付", "56.50", "找零", "0.00",
        ])["amount_cents"], 5650)

    def test_receipt_with_invoice_footer_and_amount_with_yuan(self):
        result = extract([
            "浙江大学医学院附属第二医院", "缴费凭条(浙大院区)",
            "单据总金额:", "19.00元", "医保报销:", "0.00元",
            "自费金额:", "19.00元", "如需报销请到门诊一楼",
            "获取电子发票", "打印时间:", "2026-11-2710:22:29",
        ])
        self.assertEqual(result["amount_cents"], 1900)
        self.assertEqual(result["receipt_date"], "2026-11-27")

    def test_electronic_payment_detail_fills_missing_receipt_total(self):
        result = extract([
            "杭州盒马鲜生滨江天街店", "销售单", "打印时间:2026-12-06",
            "商品合计", "25.80", "优惠总额", "-3.10",
            "支付明细", "微信支付", "22.70",
        ])
        self.assertEqual(result["amount_cents"], 2270)

    def test_decimal_comma_amount(self):
        result = extract([
            "龙场万家生活超市", "应收金额:12,00",
        ])
        self.assertEqual(result["amount_cents"], 1200)

    def test_compact_date_timestamp(self):
        result = extract([
            "某超市", "少SI 川;20200623162812^", "应收:83.76",
        ])
        self.assertEqual(result["receipt_date"], "2020-06-23")
        self.assertEqual(result["amount_cents"], 8376)

    def test_short_year_date_with_time(self):
        result = extract([
            "某咖啡店", ")26.12.13 15;55;38", "应收:26.00",
        ])
        self.assertEqual(result["receipt_date"], "2026-12-13")

    def test_english_brand_and_branch_lines_are_combined(self):
        result = extract([
            "浙江大学紫金港校区店", "luckin coffee", "商品:", "日期:2026-12-13",
        ])
        self.assertEqual(result["merchant"], "luckin coffee（浙江大学紫金港校区店）")

    def test_buyer_marker_prevents_single_name_fallback(self):
        result = extract([
            "电子发票(普通发票)", "购买方信息", "名称:甲公司",
            "开票日期:2026年12月03日", "价税合计(小写)¥100.00",
        ])
        self.assertIsNone(result["merchant"])
        self.assertEqual(result["amount_cents"], 10000)


if __name__ == "__main__":
    unittest.main()
