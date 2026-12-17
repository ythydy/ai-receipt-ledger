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
# 开头用 (?<!\d) 防止从更长的数字中间抠出日期。OCR 常把“日”识别成 8，
# 或在日期后紧跟时刻；因此允许两位日期后多一个 8，并用前瞻接受紧跟的时刻，
# 而不是用 (?!\d) 把这类日期整行丢掉。
DATE = re.compile(
    r"(?<!\d)(20\d{2})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})(?:8)?"
    r"(?=(?:\s*(?:[01]?\d|2[0-3]):|$|\D))"
)

# 一些热敏小票把日期和时间连成 14 位数字，例如 20200623162812。
# 只接受“8 位日期 + 6 位时间”的完整时间戳，避免把普通长编号当成日期。
COMPACT_TIMESTAMP = re.compile(r"(?<!\d)(20\d{2})(\d{2})(\d{2})\d{6}(?!\d)")

# 少数票据使用两位年份并在同一行紧跟时刻，例如“26.12.13 15;55;38”。
SHORT_DATE = re.compile(
    r"(?<!\d)(\d{2})\s*[-/.]\s*(\d{1,2})\s*[-/.]\s*(\d{1,2})"
    r"(?=\s+\d{1,2}[:;]\d{2}[:;]\d{2})"
)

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
    "价税合计", "应付金额", "应付", "匠付金额", "立付金额", "立付", "实封金额", "实封",
    "订单总额", "单据总金额", "实际金额", "自费金额",
    "合计金额", "总金额", "总计", "合计"
)

# 商户名正则，用于「票头没有明确标签」时靠长相猜店名。
# 大意是：一段 2~60 个字的名称，以「店/超市/公司/餐厅/药房…」这类词结尾，
# 后面还可以带一个括号里的分店名，例如「XX便利店（中山路店）」。
MERCHANT_NAME = re.compile(
    r"[\w·（）() &-]{2,60}(?:店|超市|公司|餐厅|便利|商场|咖啡|药房|药店|奶吧)(?:[（(][^()（）]{1,20}[）)])?$"
)

# 顶部品牌行（英文店铺名）与分店行分行时的组合规则。
LATIN_BRAND = re.compile(r"[A-Za-z][A-Za-z0-9 .&'_-]{2,40}")
BRANCH_NAME = re.compile(r"[\w·（）() &-]{2,60}(?:店|分店|门店)$")
BRAND_STOPWORDS = {
    "receipt", "welcome", "thank", "you", "sales", "sale", "pos",
    "cash", "store", "tel", "no", "invoice", "date", "time",
}

# 普通小票在没有任何总额标签时，可把电子支付明细作为最后的金额回退。
ELECTRONIC_PAYMENT_TERMS = (
    "微信支付", "支付宝", "云闪付", "银行卡", "银联", "Apple Pay",
    "美团支付", "抖音支付",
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
    """读取行首标签及其后面的值，支持 OCR 把标签和值拆开。"""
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
    # OCR 有时丢掉“销售方信息”标题，只留下一个“名称:XXX”行。
    # 只有一个名称候选时，它通常就是销售方；多个候选时交给上面的
    # 购买方/销售方分区规则处理，不在这里猜。
    # 如果整张票明确出现“购买方”，这个回退可能取到购买方名称，宁可留空。
    if any(re.search(r"购买方|购方|购\s*买", row) for row in rows):
        return None
    names = []
    for row in rows:
        if re.search(r"项目|商品|规格|税率", row):
            continue
        match = re.search(r"名\s*称\s*[:：]\s*(.+)", row)
        if match:
            value = match.group(1).strip()
            if value:
                names.append(value)
    if len(names) == 1:
        return names[0]
    return None


CURRENCY_PREFIX = re.compile(
    r"^(?:(?:" + "|".join(CURRENCY_MARKERS.values()) + r"|[¥€£$])\s*)+", re.I
)


def strip_currency(value):
    return CURRENCY_PREFIX.sub("", value.strip(), count=1)


def compact_amount_text(value):
    """去掉 OCR 在数字和千分位/小数点之间插入的空白。"""
    value = re.sub(r"\s*([.,])\s*", r"\1", value)
    # 12,00 多为小数点被识别成逗号；千分位逗号后面正常应有 3 位。
    return re.sub(r"(?<=\d),(?=\d{2}(?!\d))", ".", value)


def parse_amount_line(text):
    """读取一个只放金额的行，允许前面有货币符号、后面有“元”。"""
    cleaned = compact_amount_text(text.strip())
    cleaned = re.sub(r"^[^\d]+", "", cleaned)
    cleaned = re.sub(r"[\s元圆整]+$", "", cleaned)
    match = MONEY.fullmatch(cleaned)
    if not match:
        return None
    try:
        return cents(match.group())
    except ValueError:
        return None


def electronic_payment_amount(rows):
    """没有总额标签时，用唯一的电子支付明细作为金额回退。

    现金可能只是付款方式（还可能找零），因此不在这里使用。多个支付方式
    或多个不同金额时不猜，交给用户补录。
    """
    found = {}
    for index, row in enumerate(rows):
        for term in ELECTRONIC_PAYMENT_TERMS:
            if term not in row:
                continue
            tail = compact_amount_text(row.split(term, 1)[1])
            match = MONEY.search(tail)
            value = None
            if match:
                try:
                    value = cents(match.group())
                except ValueError:
                    value = None
            if value is None:
                for next_row in rows[index + 1:index + 3]:
                    value = parse_amount_line(next_row)
                    if value is not None:
                        break
            if value is not None and value > 0:
                found.setdefault(term, set()).add(value)
    if len(found) == 1:
        values = next(iter(found.values()))
        if len(values) == 1:
            return next(iter(values))
    return None


def combined_branch_brand(rows):
    """把上下相邻的英文品牌行和分店行组合成“品牌（分店）”。"""
    for index in range(min(len(rows) - 1, 4)):
        for branch, brand in ((rows[index], rows[index + 1]), (rows[index + 1], rows[index])):
            if not (BRANCH_NAME.fullmatch(branch) and LATIN_BRAND.fullmatch(brand)):
                continue
            brand = brand.strip()
            words = brand.casefold().split()
            if brand.casefold() in BRAND_STOPWORDS or (words and words[0] in BRAND_STOPWORDS):
                continue
            return f"{brand}（{branch.strip()}）"
    return None


def payment_fields(rows):
    """读取支付详情页上的支出金额和交易对象。"""
    merchant = labeled_value(rows, ("商户全称", "商户名称", "收款方", "交易对方", "对方账户"))
    if any(re.match(r"^(?:退款成功|已退款|支付失败|待支付|交易关闭|支付取消|收入)(?:$|[: ])", row)
           for row in rows):
        return None, merchant

    amount = None
    explicit = labeled_value(rows, ("实付金额", "支付金额", "付款金额", "支出金额"))
    for index, value in enumerate([explicit, *rows[:8]]):
        if not value:
            continue
        value = value.replace("−", "-")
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


def extract(lines):
    """从 OCR 的文本行里提取金额、日期、商户，返回一个字典。

    提取不到的项目会是 None，交给界面让用户补。
    """
    # 第一步：清洗每一行。
    # NFKC 标准化会把全角字符转成半角，比如「６４．９０」→「64.90」，
    # 这对 OCR 结果特别有用；顺便去掉首尾空白、扔掉空行。
    rows = [unicodedata.normalize("NFKC", line).strip() for line in lines if line.strip()]

    # “电子发票/普通发票”字样也可能出现在小票底部的“如需电子发票……”说明里，
    # 因此只在票头几行用这个标题判断；全票范围只认“发票号码/增值税/价税合计”
    # 这类更强的发票标志。
    invoice = any(
        re.search(r"(?:发票号码|增值税(?:专用|普通)?发票|价税合计|价税合[计汁升]|份税合[计汁升])", row)
        for row in rows
    ) or any(
        re.search(r"(?:电子发票|电子发|普.{0,2}发票)", row)
        for row in rows[:4]
    )
    # 支付详情截图通常有明确的页面标题。普通小票也会出现“支付方式/支付时间”
    # 字段，不能只凭这些字段就把整张票当作支付截图。
    payment = not invoice and (
        any(re.match(r"^(?:支付成功|付款成功|支付详情|账单详情|交易详情|付款详情)", row) for row in rows)
        or any(re.match(r"^(?:支付时间|付款时间|支付方式|付款方式)", row) for row in rows[:3])
    )

    # ---------- 找金额 ----------
    amount = None  # 找不到就保持 None，界面上金额栏留空
    zero_amount = None
    # 外层循环标签、内层循环文字行——注意这个顺序：
    # 意思是「先找最可信的标签」，标签的优先级比它在纸上出现的位置更重要。
    for label in (("价税合计",) if invoice else LABELS):
        for index, row in enumerate(rows):  # enumerate 顺便拿到行号，方便看下一行
            # 这一行没有这个标签，或者明显是「小计」「优惠合计」「商品合计」，
            # 跳过；数量总计不是金额，也不采用。
            if label not in row or "小计" in row or "优惠合计" in row:
                continue
            if "数量总计" in row or "数量合计" in row:
                continue
            if label == "合计" and "商品合计" in row:
                continue

            # 只取标签后面的内容，例如「应收金额:64.90」→「:64.90」
            tail = row.split(label, 1)[1]
            # 同一行后面如果还有「现金」「找零」之类别的字段，就在那里截断，
            # 免得把找零的钱也当成总金额
            tail = re.split(r"现金|找零|找赎|实付|实收|应付|应收|优惠", tail, maxsplit=1)[0]
            # 去掉开头的冒号、以及「金额」二字和货币符号
            amount_index = index
            if invoice:
                # 易 OCR 可能把「价税合计」「(小写)」「¥113.00」拆成三个框。
                if (not tail.strip(" :") or "大写" in tail) and "小写" not in tail:
                    for next_index in range(index + 1, min(index + 4, len(rows))):
                        if re.match(r"^(?:\(小写\)|小写)", rows[next_index]):
                            tail, amount_index = rows[next_index], next_index
                            break
                if "大写" in tail and "小写" not in tail:
                    continue
                if "小写" in tail:
                    tail = tail.split("小写", 1)[1].lstrip(" )")
            prefix = r"^[\s:金额翕￥¥半]*" if invoice else r"^[\s:金额翕￥¥]*"
            tail = compact_amount_text(strip_currency(re.sub(prefix, "", tail)))

            match = MONEY.search(tail)
            if invoice:
                # 同一行没有数字时，检查 OCR 拆出的后一行。
                if not match and amount_index + 1 < len(rows):
                    following = compact_amount_text(
                        strip_currency(re.sub(prefix, "", rows[amount_index + 1]))
                    )
                    match = MONEY.fullmatch(following)
                if not match:
                    continue
                try:
                    amount = cents(match.group())
                except ValueError:
                    continue
                break

            # 普通小票：优先取正数；若当前标签下一行是 0.00，而再下一行
            # 有正数（如“应收 0.00”后紧跟“353.00”），继续寻找正数。
            candidate = None
            if match:
                try:
                    candidate = cents(match.group())
                except ValueError:
                    candidate = None
            if candidate is None or candidate == 0:
                for next_row in rows[amount_index + 1:amount_index + 3]:
                    next_value = parse_amount_line(next_row)
                    if next_value is None:
                        # 标签行后面应紧跟金额；遇到商品名/下一个字段时停止，
                        # 不能越过标题继续把商品数量当成金额。
                        break
                    if next_value > 0:
                        candidate = next_value
                        break
                    if candidate is None:
                        candidate = next_value
            if (candidate is None or candidate == 0) and amount_index > 0:
                next_value = (
                    parse_amount_line(rows[amount_index + 1])
                    if amount_index + 1 < len(rows)
                    else None
                )
                if next_value == 0:
                    previous = parse_amount_line(rows[amount_index - 1])
                    if previous is not None and previous > 0:
                        # 右对齐的金额列有时会被 OCR 读成“金额在标签上一行”，
                        # 例如“13.20 / 应收总额: / 0.00”；下一行是 0.00 且上一行
                        # 是正金额时采用上一行。
                        candidate = previous
            if candidate is not None:
                if candidate == 0:
                    if zero_amount is None:
                        zero_amount = 0
                    continue
                amount = candidate
                break
        if amount is not None:
            break  # 标签按优先级排的，找到就收工

    # 电子发票的“价税合计(大写) / (小写) ¥113.00”常被 OCR 拆成多行，
    # 货币符号也经常变成“垩、堇、兰、#”等字符。主循环按“价税合计”标签
    # 找金额时可能完全找不到标签，因此再扫描“小写”标记及其后一行。
    if invoice and amount is None:
        for index, row in enumerate(rows):
            marker = re.search(r"小\s*(?:写|丐|\))", row) or re.match(
                r"^\s*\(?\s*写\s*\)?", row
            )
            if not marker:
                continue
            candidates = [row[marker.end():]]
            candidates.extend(rows[index + 1:index + 3])
            for position, candidate in enumerate(candidates):
                # 后续行必须像金额（含小数点），避免把日期、编号当成金额。
                if position and "." not in candidate:
                    continue
                match = MONEY.search(candidate)
                if not match:
                    continue
                try:
                    amount = cents(match.group())
                except ValueError:
                    continue
                break
            if amount is not None:
                break

    if not invoice and amount is None:
        # 没有可用的总额标签时，用唯一的电子支付明细金额回退；如果所有
        # 标签都只给出 0.00，再保留 0.00，交给用户核对。
        amount = electronic_payment_amount(rows)
        if amount is None and zero_amount is not None:
            amount = zero_amount

    # ---------- 找日期 ----------
    receipt_date = None
    # 先把带「交易日期」「开票日期」这类字样的行排到最前面，
    # 这样优先用明确的日期，而不是随便抓到的第一个日期。
    # 原理：sorted 的 key 为 False 的排前面，所以「含关键字 → False → 排前面」。
    date_labels = ("交易日期", "交易时间", "开票日期", "购买日期",
                   "打印时间", "下单时间", "结账时间")
    if invoice:
        date_labels = ("开票日期",)
    elif payment:
        date_labels = ("支付时间", "付款时间", "交易时间", "交易日期", "支付日期")
    explicit_date = labeled_value(rows, date_labels, allow_time=True)
    if explicit_date:
        # OCR 可能省略日期与时刻之间的空格，例如 2026-11-2814:45。
        explicit_date = re.sub(r"\s*(?:[01]\d|2[0-3]):[0-5]\d(?:[:.][0-5]\d)?$", "", explicit_date)
    ordered_rows = [explicit_date] if explicit_date else []
    ordered_rows += sorted(rows, key=lambda row: not any(label in row for label in date_labels))
    for row in ordered_rows:
        match = DATE.search(row) or COMPACT_TIMESTAMP.search(row)
        parts = tuple(map(int, match.groups())) if match else None
        if parts is None:
            match = SHORT_DATE.search(row)
            if match:
                year, month, day = map(int, match.groups())
                parts = (year + (2000 if year < 70 else 1900), month, day)
        if parts is not None:
            try:
                # groups() 给出 (年, 月, 日) 三个字符串，转成整数后拼成 2024-03-05
                receipt_date = date(*parts).isoformat()
                break
            except ValueError:
                # 例如「2024-13-45」这种不存在的日期，跳过接着找
                continue

    # ---------- 找商户 ----------
    # 小票上的店名有两种常见写法，代码按可信程度先后来判断：
    #   1) 有明确标签的，如「销售方名称：XX超市」
    #   2) 没有标签的，只能看票头上哪一行的「长相」像店名
    merchant = None
    for index, row in enumerate(rows):
        # 写法 1a：标签和店名在同一行
        match = re.search(
            r"(?:销售方名称|销售方|商户名称|商户|店铺名称|店铺|门店名称|餐厅名称|店名)\s*[:：;；]\s*(.+)",
            row,
        )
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

    if merchant is None and not invoice and not payment:
        merchant = combined_branch_brand(rows)

    # 写法 2：票头猜店名。只在前 8 行里找，因为店名一般印在最上面。
    if merchant is None:
        for row in rows[:8]:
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
                break

    if invoice:
        merchant = invoice_merchant(rows) or merchant
    elif payment:
        amount, merchant = payment_fields(rows)
    return {"amount_cents": amount, "receipt_date": receipt_date, "merchant": merchant}
