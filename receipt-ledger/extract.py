"""把 OCR 识别出来的一行行文字，变成可以编辑的小票信息建议。

整体思路很简单：小票上最要紧的是三样东西——花了多少钱、什么时候花的、在哪花的。
所以 extract() 就是依次去找「金额」「日期」「商户」，每样都尽量多试几种写法，
找不到就留空，让用户在界面上自己填。

OCR 识别出来的文字经常带着各种小毛病，比如全角数字、奇怪的空格、
「应收金额」被认成「应收翕额」之类，下面的正则和清洗逻辑都是为了对付这些情况。
"""
import re
import unicodedata
from datetime import date
from decimal import Decimal

from ledger import CURRENCY_MARKERS

CATEGORIES = ("餐饮", "购物", "交通", "其他")

# 日期正则：识别 2024-03-05、2024/3/5、2024.03.05、2024年3月5日 这几种常见写法。
# 拆开看：
#   (20\d{2})  捕获年份，只认 2000~2099 年
#   (\d{1,2})  捕获月份
#   (\d{1,2})  捕获日期
#   中间的 [-/.年] 和 [-/.月] 是分隔符
# 两头的 (?<!\d) 和 (?!\d) 是防止从一串更长的数字里抠出一段当成日期。
DATE = re.compile(r"(?<!\d)(20\d{2})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})(?!\d)")

# 金额正则：识别 64、1,234、64.9、64.90 这类写法。
#   \d{1,3}(?:,\d{3})+  带千分位逗号的整数，例如 1,234
#   |\d+                或者普通的纯数字
#   (?:\.\d{1,2})?      小数部分可有可无，有的话最多两位
# 两头同样加限制，避免从更长的数字（比如日期、电话号码）里截一块出来。
MONEY = re.compile(r"(?<![\d.,-])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?(?![\d.,])")

# 金额标签，按「可信程度」从高到低排列。
# 小票上写「应收金额」的那一行，基本就是整张票的钱；
# 而「合计」可能就是某个商品的小计。所以先按前面的找，找不到再往后试。
LABELS = (
    "应收金额", "应收", "实付金额", "实收金额", "实付", "实收",
    "订单总额", "单据总金额", "实际金额", "自费金额", "匠付金额",
    "立付金额", "立付", "实封金额", "实封", "实收总额",
    "价税合计", "应付金额", "应付", "合计金额", "总金额", "总计", "合计"
)

# 商户名正则，用于「票头没有明确标签」时靠长相猜店名。
# 大意是：一段 2~60 个字的名称，以「店/超市/公司/餐厅/药房…」这类词结尾，
# 后面还可以带一个括号里的分店名，例如「XX便利店（中山路店）」。
MERCHANT_NAME = re.compile(
    r"[\w·（）() &-]{2,60}(?:店|超市|公司|餐厅|便利|商场|咖啡|药房|药店|奶吧)(?:[（(][^()（）]{1,20}[）)])?$"
)


def cents(value):
    """把 "64.90" 这样的金额字符串转成整数分，也就是 6490。

    为什么用「分」而不是小数？因为浮点数算钱会出误差（0.1 + 0.2 不等于 0.3），
    全程用整数分做加减就绝对精确，显示的时候再除以 100 就行。
    """
    if not MONEY.fullmatch(value):
        raise ValueError("请输入有效的金额，例如 25.50")
    # 先去掉千分位逗号，再用 Decimal 解析，避免二进制浮点的精度问题
    amount = Decimal(value.replace(",", ""))
    if amount > Decimal("99999999.99"):
        raise ValueError("金额超出范围")
    return int(amount * 100)


def labeled_value(rows, labels, *, allow_time=False):
    """读取行首标签及其后面的值，支持 OCR 把标签和值拆开。

    遍历每一行，尝试用 labels 中的标签去整行匹配：
    - 标签后面同一行就有值（如「支付时间: 2026-11-28」）→ 直接返回；
    - 标签单独成行（如「支付时间:」），值在下一行 → 取下一行作为候选。
      但下一行如果本身是「别的字段: 值」（含冒号），或者看起来像购买方/销售方的
      名称行，就不能当成这个标签的值，避免张冠李戴。
    - allow_time=True 时允许下一行是「2026-...」开头的时间文本
      （它可能含有冒号，比如 14:45，但那是时间而不是新字段）。
    """
    for index, row in enumerate(rows):
        for label in labels:
            match = re.fullmatch(rf"{label}(?:\s*[: ]+\s*(.*))?", row)
            if not match:
                continue
            value = match.group(1)
            if value:
                return value.strip()
            if index + 1 < len(rows):
                candidate = rows[index + 1]
                if (":" not in candidate or (allow_time and re.match(r"^20\d{2}", candidate))) and not any(
                    word in candidate for word in ("购买方", "销售方")
                ):
                    return candidate
    return None


def invoice_merchant(rows):
    """从电子发票文本里找销售方（卖方）名称。

    电子发票上买卖双方都可能叫「名称: XXX」，必须只取卖方，不能取到购买方：
    1. 如果同一行里出现两个「名称:」，按发票固有的「左买右卖」并排排版，取第二个；
    2. 否则先找「销售方信息」标记，看它后面的文本或接下来几行里有没有「名称:」，
       读到「购买方」或「价税合计」就停，防止越界读到别的区域。
    找不到返回 None，交给界面让用户手动填写。
    """
    for row in rows:
        # 同一行存在买方和卖方名称栏时，电子发票按左买右卖排列。
        names = re.findall(r"名称\s*:\s*(.*?)(?=\s*名称\s*:|$)", row)
        if len(names) == 2 and all(name.strip() for name in names):
            return names[1].strip()
    for index, row in enumerate(rows):
        seller = re.search(r"销\s*售\s*方(?:\s*信\s*息)?", row)
        if not seller:
            continue
        tail = row[seller.end():].lstrip(" :")
        if re.fullmatch(r"[\w· &()（）-]{2,80}(?:公司|中心|商行|店|医院)", tail):
            return tail
        section = [tail, *rows[index + 1:index + 5]]
        names = []
        for item in section:
            if "购买方" in item or "价税合计" in item:
                break
            names.append(item)
        value = labeled_value(names, ("名称", "销售方名称","销售门店"))
        if value:
            return value
    if not re.search(r"购\s*买\s*方", "".join(rows)):
        candidates = [match.group(1).strip() for row in rows
                      if (match := re.match(r"^名称\s*[:;]\s*(.+)$", row))]
        if len(candidates) == 1:
            return candidates[0]
    return None


# 匹配字符串开头的货币标识：可以是 CNY、美元、人民币这类币种写法，也可以是 ¥ € £ $
CURRENCY_PREFIX = re.compile(
    r"^(?:(?:" + "|".join(CURRENCY_MARKERS.values()) + r"|[¥€£$])\s*)+", re.I
)


def strip_currency(value):
    """去掉金额字符串开头的货币标识，例如 "¥64.90" → "64.90"、"CNY 64.90" → "64.90"。"""
    return CURRENCY_PREFIX.sub("", value.strip(), count=1)


def payment_fields(rows):
    """读取支付详情页上的支出金额和交易对象。

    支付截图（如微信/支付宝账单详情）与普通小票格式不同，单独处理：
    - 商户：优先从「商户全称/收款方」等标签取，取不到再从「支付成功」下一行猜；
    - 如果页面明确写着退款、支付失败、交易关闭、收入等状态，
      返回金额 None，不预填支出金额，避免把不是支出的钱记进账本；
    - 金额：优先读「支付金额/支出金额」等标签；截图里金额常带负号和货币符号
      （如 "-¥24.50"），带符号的数字才被当作候选，避免误把时间等其他数字当金额。
    """
    merchant = labeled_value(rows, ("商户全称", "商户名称", "收款方", "交易对方", "对方账户"))
    if any(re.match(r"^(?:退款成功|已退款|支付失败|待支付|交易关闭|支付取消|收入)(?:$|[: ])", row)
           for row in rows):
        return None, merchant

    amount = None
    explicit = labeled_value(rows, ("实付金额", "支付金额", "付款金额", "支出金额"))
    for index, value in enumerate([explicit, *rows[:8]]):
        if not value:
            continue
        value = normalized_money(value.replace("−", "-"))
        signed = value.startswith("-")
        value = value.lstrip("- ").strip() if signed else value
        normalized = strip_currency(value)
        had_currency = normalized != value
        if index != 0 and not (signed or had_currency):
            continue
        value = normalized.lstrip("- ").strip() if had_currency else normalized
        try:
            amount = cents(value.strip())
        except ValueError:
            continue
        break

    if merchant is None:
        for index, row in enumerate(rows[:7]):
            if not re.match(r"^(?:支付详情|账单详情|交易详情|付款详情|支付成功|付款成功)$", row):
                continue
            if index + 1 < len(rows) and MERCHANT_NAME.fullmatch(rows[index + 1]):
                merchant = rows[index + 1]
                break
    return amount, merchant


SMALL = re.compile(r"\(?\s*(?:小\s*(?:写|丐)?|写)\s*\)")
ELECTRONIC = re.compile(r"^(?:微信支付|微信|支付宝|银联|银行卡|云闪付|电子支付|刷卡)\s*[:;]?\s*(.*)$")


def normalized_money(value):
    value = re.sub(r"(?<=\d)\s*\.\s*(?=\d)", ".", value)
    return re.sub(r"(?<=\d),(?=\d{2}(?!\d))", ".", value)


def money_value(value, *, standalone=False):
    value = normalized_money(value)
    if standalone:
        value = re.sub(r"^[\s:;*#垩堇兰半]+|[元圆整\s]+$", "", value)
        value = strip_currency(value)
    match = MONEY.fullmatch(value) if standalone else MONEY.search(value)
    if not match:
        return None
    try:
        return cents(match.group())
    except ValueError:
        return None


def invoice_tail(rows, index, tail):
    for position in range(index, min(index + 4, len(rows))):
        value = tail if position == index else rows[position]
        marker = SMALL.search(value) or re.search(r"小写|小丐", value)
        if marker:
            return position, value[marker.end():]
        if position == index and "大写" not in value and MONEY.search(normalized_money(value)):
            return position, value
    return index, "" if "大写" in tail else tail


def total_amount(rows, invoice):
    zero = None
    for label in (("价税合计",) if invoice else LABELS):
        for index, row in enumerate(rows):
            if label not in row or re.search(r"小计|优惠合计|数量\s*总计|数量\s*合计|商品\s*合计", row):
                continue
            tail = row.split(label, 1)[1]
            tail = re.split(r"现金|找零|找赎|实付|实收|应付|应收|优惠", tail, maxsplit=1)[0]
            position = index
            if invoice:
                position, tail = invoice_tail(rows, index, tail)
            amount = money_value(tail)
            if amount is None and position + 1 < len(rows):
                following = rows[position + 1]
                amount = money_value(following, standalone=True)
                if amount == 0 and index and not invoice:
                    previous = money_value(rows[index - 1], standalone=True)
                    if previous:
                        amount = previous
            if amount:
                return amount
            if amount == 0:
                zero = 0
    if not invoice:
        payments = [match.group(1) for row in rows if (match := ELECTRONIC.match(row))]
        if len(payments) == 1:
            return money_value(payments[0], standalone=True) or zero
    return zero


def extract_date(rows, invoice, payment):
    labels = ("交易日期", "交易时间", "开票日期", "购买日期", "打印时间", "下单时间", "结账时间")
    if invoice:
        labels = ("开票日期",)
    elif payment:
        labels = ("支付时间", "付款时间", "交易时间", "交易日期", "支付日期")
    explicit = labeled_value(rows, labels, allow_time=True)
    ordered = ([explicit] if explicit else []) + sorted(
        rows, key=lambda row: not any(label in row for label in labels)
    )
    for value in ordered:
        value = re.sub(r"(月\s*\d{1,2})8(?!\d)", r"\1日", value)
        value = re.sub(r"(?<=\d)(?=\d{2}[:;]\d{2}(?:[:;. ]\d{2})?$)", " ", value)
        compact = re.search(r"(?<!\d)(20\d{2})(\d{2})(\d{2})(?:[01]\d|2[0-3])[0-5]\d[0-5]\d(?!\d)", value)
        short = re.search(r"(?<!\d)(\d{2})[./-](\d{1,2})[./-](\d{1,2})\s+\d{1,2}[:;]\d{2}", value)
        match = DATE.search(value) or compact or short
        if match:
            year, month, day = map(int, match.groups())
            try:
                return date(year + 2000 if year < 100 else year, month, day).isoformat()
            except ValueError:
                continue
    return None


def extract(lines):
    """从 OCR 的文本行里提取金额、日期、商户，返回一个字典。

    提取不到的项目会是 None，交给界面让用户补。
    """
    # 第一步：清洗每一行。
    # NFKC 标准化会把全角字符转成半角，比如「６４．９０」→「64.90」，
    # 这对 OCR 结果特别有用；顺便去掉首尾空白、扔掉空行。
    rows = [unicodedata.normalize("NFKC", line).strip() for line in lines if line.strip()]

    invoice = any(re.search(r"(?:发票号码|电子发票|增值税(?:专用|普通)?发票|价税合计)", row.replace("获取电子发票", "")) for row in rows)
    payment = not invoice and (
        any(re.fullmatch(r"支付成功|付款成功|支付详情|账单详情|交易详情|付款详情", row)
            for row in rows)
        or any(re.match(r"^(?:支付时间|付款时间|支付方式|付款方式)", row) for row in rows[:3])
    )
    amount = total_amount(rows, invoice)
    receipt_date = extract_date(rows, invoice, payment)

    # ---------- 找商户 ----------
    # 小票上的店名有两种常见写法，代码按可信程度先后来判断：
    #   1) 有明确标签的，如「销售方名称：XX超市」
    #   2) 没有标签的，只能看票头上哪一行的「长相」像店名
    merchant = None
    for index, row in enumerate(rows):
        # 写法 1a：标签和店名在同一行
        match = re.search(r"(?:销售方名称|销售方|商户名称|商户|店铺名称|店铺|门店名称|餐厅名称|店名)\s*[:;]\s*(.+)", row)
        if match:
            merchant = match.group(1).strip()
            break
        # 写法 1b：只写了「销售方」，店名在下面几行里，形如「名称：XX超市」
        if "销售方" in row:
            for candidate in rows[index + 1:index + 4]:
                match = re.match(r"名称\s*[:：]?\s*(.+)", candidate)
                if match:
                    merchant = match.group(1).strip()
                    break
        if merchant:
            break

    # 写法 2：票头猜店名。只在前 8 行里找，因为店名一般印在最上面。
    if merchant is None:
        for index, row in enumerate(rows[:8]):
            # 遇到「品名/条码/数量/单价」说明已经进到商品明细了，票头结束
            if re.search(r"品名|条码|数量|单价", row):
                break
            # 去掉行尾的「销售小票」「购物小票」这类抬头后缀
            candidate = re.sub(r"\s*(?:销售|购物|收银)\s*小票$", "", row).strip()
            # OCR 常把「超市」认成「超趄」「超市」之类，这里顺手纠正一下
            candidate = re.sub(r"[超趄][市币]$", "超市", candidate)
            # 长得像店名，而且不是店号、地址、感谢语这类干扰行，才采用
            if MERCHANT_NAME.fullmatch(candidate) and not re.search(
                r"店号|店址|店员|商户编号|欢迎|谢谢|小票", candidate
            ):
                merchant = candidate
                if index and candidate.endswith("店") and re.fullmatch(
                    r"[A-Za-z][A-Za-z &.'-]{1,60}", rows[index - 1]
                ):
                    merchant = f"{rows[index - 1]}（{candidate}）"
                break

    if invoice:
        merchant = invoice_merchant(rows)
    elif payment:
        amount, merchant = payment_fields(rows)
    return {"amount_cents": amount, "receipt_date": receipt_date, "merchant": merchant}
