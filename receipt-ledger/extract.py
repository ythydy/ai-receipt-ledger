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
    "价税合计", "应付金额", "应付", "合计金额", "总金额", "总计", "合计", "实收总额"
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

    invoice = any(re.search(r"(?:发票号码|电子发票|增值税(?:专用|普通)?发票|价税合计)", row) for row in rows)
    payment = not invoice and any(
        re.match(r"^(?:支付成功|付款成功|支付详情|账单详情|交易详情|付款详情|支付时间|付款时间|支付方式|付款方式)", row)
        for row in rows
    )

    # ---------- 找金额 ----------
    amount = None  # 找不到就保持 None，界面上金额栏留空
    # 外层循环标签、内层循环文字行——注意这个顺序：
    # 意思是「先找最可信的标签」，标签的优先级比它在纸上出现的位置更重要。
    for label in (("价税合计",) if invoice else LABELS):
        for index, row in enumerate(rows):  # enumerate 顺便拿到行号，方便看下一行
            # 这一行没有这个标签，或者明显是「小计」「优惠合计」，跳过
            if label not in row or "小计" in row or "优惠合计" in row:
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
            tail = strip_currency(re.sub(prefix, "", tail))

            match = MONEY.match(tail)
            # 同一行没有数字时，检查 OCR 拆出的后一行。
            if not match and amount_index + 1 < len(rows):
                following = strip_currency(re.sub(prefix, "", rows[amount_index + 1]))
                match = MONEY.fullmatch(following)

            if match:
                try:
                    amount = cents(match.group())
                except ValueError:
                    # 转不成合法金额就换下一种情况继续找
                    continue
                break  # 这个标签下已经找到了，不用再看后面的行
        if amount is not None:
            break  # 标签按优先级排的，找到就收工

    # ---------- 找日期 ----------
    receipt_date = None
    # 先把带「交易日期」「开票日期」这类字样的行排到最前面，
    # 这样优先用明确的日期，而不是随便抓到的第一个日期。
    # 原理：sorted 的 key 为 False 的排前面，所以「含关键字 → False → 排前面」。
    date_labels = ("交易日期", "交易时间", "开票日期", "购买日期")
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
        match = DATE.search(row)
        if match:
            try:
                # groups() 给出 (年, 月, 日) 三个字符串，转成整数后拼成 2024-03-05
                receipt_date = date(*map(int, match.groups())).isoformat()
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
        match = re.search(r"(?:销售方名称|销售方|商户名称|商户|店名)\s*[:：]\s*(.+)", row)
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
        merchant = invoice_merchant(rows)
    elif payment:
        amount, merchant = payment_fields(rows)
    return {"amount_cents": amount, "receipt_date": receipt_date, "merchant": merchant}
