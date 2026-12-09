import unittest

from extract import extract


class ReceiptExtractionTest(unittest.TestCase):
    def test_receivable_and_header_ocr_typos(self):
        result = extract([
            "龙场万家生活趄币", "时间:2024-07-13 |7;31", "序 品名1条码",
            "17.50", "*重打小票*", "应收翕额:64.90", "现金:70.00",
            "找零:5,10", "vivo Y77e", "龙场万家超市",
        ])
        self.assertEqual(result, {
            "merchant": "龙场万家生活超市",
            "receipt_date": "2024-07-13",
            "amount_cents": 6490,
        })

    def test_merchant_before_receipt_title(self):
        result = extract(["摩码大药房销售小票", "日期:2015-12-22", "合计:30.0"])
        self.assertEqual(result["merchant"], "摩码大药房")
        self.assertEqual(result["amount_cents"], 3000)

    def test_receivable_without_value_does_not_use_cash(self):
        self.assertIsNone(extract(["应收金额: 现金:70.00"])["amount_cents"])


class InvoiceAndPaymentTest(unittest.TestCase):
    def test_invoice_uses_seller_gross_and_issue_date(self):
        result = extract([
            "电子发票(普通发票)", "购买方信息", "名称:甲科技公司", "销售方信息", "名称:乙商贸公司",
            "开票日期:2026年12月3日", "合计 ¥100.00", "价税合计(大写)壹佰壹拾叁元整 (小写) ¥113.00",
        ])
        self.assertEqual(result, dict(merchant="乙商贸公司", receipt_date="2026-12-03", amount_cents=11300))

    def test_payment_uses_debit_and_payment_time(self):
        result = extract(["账单详情", "-¥24.50", "支付成功", "商户全称:星河便利店",
                          "截图日期:2026-12-03", "支付时间:", "2026-11-2814:45.50"])
        self.assertEqual(result, dict(merchant="星河便利店", receipt_date="2026-11-28", amount_cents=2450))

    def test_payment_explicit_amount_without_currency(self):
        result = extract(["支付详情", "收款方:星河", "支付金额", "24.50"])
        self.assertEqual(result["amount_cents"], 2450)

    def test_failed_or_refunded_payment_does_not_prefill_amount(self):
        for status in ("支付失败", "退款成功", "交易关闭"):
            self.assertIsNone(extract(["账单详情", "-￥24.50", status])["amount_cents"])

    def test_missing_seller_or_gross_does_not_use_buyer_or_subtotal(self):
        result = extract(["电子发票", "购买方:甲公司", "合计:100.00"])
        self.assertIsNone(result["merchant"])
        self.assertIsNone(result["amount_cents"])


if __name__ == "__main__":
    unittest.main()
