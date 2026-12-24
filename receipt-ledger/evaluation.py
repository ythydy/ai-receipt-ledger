"""字段判定和汇总，供首次识别和离线重算共用。"""
from datetime import date
import re
import unicodedata

FIELDS = ("merchant", "receipt_date", "amount_cents")


def normalize(field, value):
    if value is None:
        return ""
    value = unicodedata.normalize("NFKC", str(value)).strip()
    if field == "merchant":
        return re.sub(r"\s+", "", value).casefold()
    if field == "receipt_date":
        match = re.fullmatch(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?", value)
        if match:
            try:
                return date(*map(int, match.groups())).isoformat()
            except ValueError:
                return value
    if field == "amount_cents" and value.isdecimal():
        return str(int(value))
    return value


def judge(reference, predicted):
    results = {}
    for field in FIELDS:
        expected = normalize(field, reference.get(field))
        actual = normalize(field, predicted.get(field))
        results[field] = expected == actual if expected else None
    results["all_correct"] = all(results.values()) if None not in results.values() else None
    def without_branch(value):
        return re.sub(r"\([^()]+(?:店|分店|分公司)\)$", "", value)
    expected = normalize("merchant", reference.get("merchant"))
    actual = normalize("merchant", predicted.get("merchant"))
    results["merchant_relaxed"] = (
        bool(actual) and without_branch(expected) == without_branch(actual)
        if expected else None
    )
    return results


def summarize(records):
    metrics = {}
    for field in (*FIELDS, "all_correct", "merchant_relaxed"):
        values = [row["judgments"].get(field) for row in records]
        valid = sum(value is not None for value in values)
        correct = sum(value is True for value in values)
        metrics[field] = dict(valid=valid, correct=correct, excluded=len(values) - valid,
                              accuracy=correct / valid if valid else None)
    return metrics


def dataset_labels(root):
    """从标准测试集清单生成相对于测试记录目录的标签。"""
    import csv
    from decimal import Decimal

    with (root / "测试集/标准测试集清单.csv").open(encoding="utf-8-sig", newline="") as source:
        for row in csv.DictReader(source):
            amount = row["金额"].strip()
            yield {
                "image": "../不含隐私的示例数据/" + row["数据文件"],
                "merchant": row["商户"],
                "receipt_date": row["日期"],
                "amount_cents": str(int(Decimal(amount) * 100)) if amount else "",
            }
