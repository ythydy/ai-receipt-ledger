"""票据账本的通用规则：币种/类别建议、金额显示格式、CSV 导出。

这些函数不碰数据库、不调模型，后端 api.py 和前端 ui.py 都会导入使用。
"""
import csv
from io import StringIO
import re
import unicodedata

# 系统支持的币种代码：人民币、美元、欧元、英镑、港币、日元、澳元、加元、新加坡元
CURRENCIES = ("CNY", "USD", "EUR", "GBP", "HKD", "JPY", "AUD", "CAD", "SGD")
# 每种币种在票面上可能出现的写法（代码、符号或中文名），用于从 OCR 文本里辨认币种。
# 注意 ¥/￥/$ 没有放进这里，因为符号可能对应多种货币，需要单独判断歧义。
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
# 电子发票上「交通运输服务」「客运服务费」等字样
TRANSPORT_SERVICE = r"交通\s*运输\s*服务|客运\s*服务费"
# 各类别的关键词规则：票面或商户名里命中哪些词，就建议归到哪一类
CATEGORY_TERMS = {
    "餐饮": r"餐厅|餐饮|火锅|烧烤|咖啡|奶茶|饭店|面馆|外卖|肯德基|麦当劳|奶茶|面包|蛋糕",
    "交通": TRANSPORT_SERVICE + r"|地铁|公交|铁路|火车|高铁|停车|车费|打车|滴滴|出租车|加油|通行费",
    "购物": r"超市|便利店|商场|商城|药房|药店|百货|购物|淘宝|京东",
}


def suggest_metadata(lines, merchant):
    """根据 OCR 文本和商户名，给出币种、币种是否有歧义、消费类别的建议。

    返回字典：{"currency": 币种或 None, "currency_ambiguous": bool, "category": 类别}
    都只是「建议」，前端默认选中，用户可以修改。
    """
    # NFKC 统一全角/半角字符，方便正则匹配
    text = unicodedata.normalize("NFKC", "\n".join(lines))
    # 找出文本中出现了哪些币种的明确标识（代码/符号/中文名）
    currencies = [
        code for code, pattern in CURRENCY_MARKERS.items()
        if re.search(rf"(?<![A-Z])(?:{pattern})(?![A-Z])", text, re.I)
    ]
    # 恰好只有一种币种标识时才能确定；多种或只出现模糊符号 $/¥ 时留给用户确认。
    currency = currencies[0] if len(currencies) == 1 else None
    ambiguous = len(currencies) > 1 or (not currencies and bool(re.search(r"[$¥]", text)))
    # 国内电子发票（有「电子发票/增值税发票」且含「价税合计」）默认人民币
    domestic_invoice = re.search(r"电子\s*发票|增值税.{0,4}发票", text) and re.search(r"价税\s*合计", text)
    if domestic_invoice and not currencies and "$" not in text:
        currency, ambiguous = "CNY", False

    # 发票项目的交通服务描述比商户名称或其他票面关键词更明确，直接判定为交通
    if re.search(TRANSPORT_SERVICE, text):
        return {"currency": currency, "currency_ambiguous": ambiguous, "category": "交通"}

    # 分类顺序：先看商户名，再看整张票面的文本。
    # 只有恰好命中一个类别才采用，同时命中两类（有歧义）时保守归为「其他」。
    category = "其他"
    for candidate in (merchant or "", text):
        matches = [label for label, rule in CATEGORY_TERMS.items() if re.search(rule, candidate)]
        if len(matches) == 1:
            category = matches[0]
            break
    return {"currency": currency, "currency_ambiguous": ambiguous, "category": category}


def display_amount(minor):
    """把整数「分」格式化成两位小数的「元」字符串，例如 6490 → "64.90"。"""
    return f"{minor // 100}.{minor % 100:02d}"


def export_csv(rows):
    """把票据列表导出成 CSV 字节（UTF-8 带 BOM）。

    - 只导出 status='confirmed' 的已确认账目，待确认/失败的记录跳过；
    - 用 utf-8-sig（带 BOM）编码，Excel 双击打开中文不会乱码；
    - 商户名以 = + - @ 开头时前面加单引号，防止 CSV 公式注入。
    """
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
