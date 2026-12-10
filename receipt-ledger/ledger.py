"""Rules and CSV formatting shared by the API and the interface."""
import csv
from io import StringIO
import re
import unicodedata

CURRENCIES = ("CNY", "USD", "EUR", "GBP", "HKD", "JPY", "AUD", "CAD", "SGD")
CURRENCY_MARKERS = {
    "CNY": r"CNY|RMB|人民币",
    "USD": r"USD|US\s*\$|美元",
    "EUR": r"EUR|€|欧元",
    "GBP": r"GBP|£|英镑",
    "HKD": r"HKD|HK\s*\$|港币|港元",
    "JPY": r"JPY|日元|円",
    "AUD": r"AUD|澳元",
    "CAD": r"CAD|加元",
    "SGD": r"SGD|新加坡元",
}
TRANSPORT_SERVICE = r"交通\s*运输\s*服务|客运\s*服务费"
CATEGORY_TERMS = {
    "餐饮": r"餐厅|餐饮|火锅|烧烤|咖啡|奶茶|饭店|面馆|外卖|肯德基|麦当劳|奶茶|面包|蛋糕",
    "交通": TRANSPORT_SERVICE + r"|地铁|公交|铁路|火车|高铁|停车|车费|打车|滴滴|出租车|加油|通行费",
    "购物": r"超市|便利店|商场|商城|药房|药店|百货|购物|淘宝|京东",
}


def suggest_metadata(lines, merchant):
    text = unicodedata.normalize("NFKC", "\n".join(lines))
    currencies = [
        code for code, pattern in CURRENCY_MARKERS.items()
        if re.search(rf"(?<![A-Z])(?:{pattern})(?![A-Z])", text, re.I)
    ]
    # 单独的 $ 或 ¥ 可能对应多种货币，留给用户确认。
    currency = currencies[0] if len(currencies) == 1 else None
    ambiguous = len(currencies) > 1 or (not currencies and bool(re.search(r"[$¥]", text)))
    domestic_invoice = re.search(r"电子\s*发票|增值税.{0,4}发票", text) and re.search(r"价税\s*合计", text)
    if domestic_invoice and not currencies and "$" not in text:
        currency, ambiguous = "CNY", False

    # 发票项目的交通服务描述比商户名称或其他票面关键词更明确。
    if re.search(TRANSPORT_SERVICE, text):
        return {"currency": currency, "currency_ambiguous": ambiguous, "category": "交通"}

    category = "其他"
    for candidate in (merchant or "", text):
        matches = [label for label, rule in CATEGORY_TERMS.items() if re.search(rule, candidate)]
        if len(matches) == 1:
            category = matches[0]
            break
    return {"currency": currency, "currency_ambiguous": ambiguous, "category": category}


def display_amount(minor):
    return f"{minor // 100}.{minor % 100:02d}"


def export_csv(rows):
    stream = StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(["日期", "商户", "类别", "币种", "金额", "票据编号"])
    for row in rows:
        if row["status"] != "confirmed":
            continue
        merchant = row["merchant"]
        if merchant.lstrip().startswith(("=", "+", "-", "@")):
            merchant = "'" + merchant
        writer.writerow([row["receipt_date"], merchant, row["category"], row["currency"],
                         display_amount(row["amount_cents"]), row["id"]])
    return stream.getvalue().encode("utf-8-sig")
