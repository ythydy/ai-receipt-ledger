"""Turn evaluate.py output into the test records used in the report.

Usage (from the receipt-ledger directory):

    python analyze_eval.py ../测试记录/evaluation_results.jsonl \
        --annotations ../不含隐私的示例数据/票据标注表.csv \
        --out ../测试记录

The optional annotations file is B's manually checked label table.  It adds
the ticket type, clarity, special-sample and amount-basis columns used for
the grouped analysis.  Only aggregate metrics and per-sample judgments are
written; no original (unmasked) receipt image is included.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import csv
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re

from evaluation import FIELDS, load_results, sample_judgments, summarize


def money_values(text):
    """Return every yuan amount in a note as integer cents."""
    values = []
    for match in re.findall(r"(?<!\d)(\d+(?:\.\d{1,2})?)(?!\d)", text or ""):
        try:
            values.append(int(Decimal(match) * 100))
        except InvalidOperation:
            continue
    return values


def load_annotations(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as source:
        rows = list(csv.DictReader(source))
    return {row["票据编号"]: row for row in rows}


def sample_id(record):
    return Path(record["reference"]["image"]).stem


def group_values(row, dimension):
    if dimension == "特殊类型":
        return [part.strip() for part in (row.get("特殊类型") or "").split("；") if part.strip()]
    value = (row.get(dimension) or "").strip()
    return [value or "（空）"]


def metrics_row(label, value, records):
    metrics = summarize(records)
    fields = metrics["fields"]
    return {
        "分组维度": label,
        "分组": value,
        "样本数": metrics["samples"],
        "商户有效数": fields["merchant"]["total"],
        "商户严格正确": fields["merchant"]["strict_correct"],
        "商户严格准确率": fields["merchant"]["strict_accuracy"],
        "商户宽松正确": fields["merchant"]["loose_correct"],
        "日期有效数": fields["receipt_date"]["total"],
        "日期正确": fields["receipt_date"]["strict_correct"],
        "日期准确率": fields["receipt_date"]["strict_accuracy"],
        "金额有效数": fields["amount_cents"]["total"],
        "金额正确": fields["amount_cents"]["strict_correct"],
        "金额准确率": fields["amount_cents"]["strict_accuracy"],
        "三字段齐全数": metrics["all_three"]["total"],
        "三字段全对": metrics["all_three"]["correct"],
        "三字段全对率": metrics["all_three"]["accuracy"],
    }


def group_metrics(records, annotations):
    records_by_id = {sample_id(record): record for record in records}
    dimensions = ("票据类型", "清晰度", "特殊样本", "原始格式", "特殊类型")
    grouped = defaultdict(list)
    for ticket_id, record in records_by_id.items():
        annotation = annotations.get(ticket_id, {})
        for dimension in dimensions:
            for value in group_values(annotation, dimension):
                grouped[(dimension, value)].append(record)
    rows = []
    for (dimension, value), members in sorted(grouped.items()):
        rows.append(metrics_row(dimension, value, members))
    return rows


def failure_rows(records, annotations):
    rows = []
    for record in records:
        judgments = sample_judgments(record)
        strict = judgments["strict"]
        failed = [field for field in FIELDS if strict.get(field) is False]
        if not failed:
            continue
        reference = record.get("reference") or {}
        predicted = record.get("predicted") or {}
        annotation = annotations.get(sample_id(record), {})
        expected_amount = reference.get("amount_cents")
        predicted_amount = predicted.get("amount_cents")
        other_amounts = money_values(
            " ".join((annotation.get("金额口径") or "", annotation.get("其他金额说明") or ""))
        )
        rows.append({
            "票据编号": sample_id(record),
            "票据类型": annotation.get("票据类型", ""),
            "清晰度": annotation.get("清晰度", ""),
            "特殊样本": annotation.get("特殊样本", ""),
            "特殊类型": annotation.get("特殊类型", ""),
            "失败字段": "、".join(failed),
            "参考商户": reference.get("merchant", ""),
            "识别商户": predicted.get("merchant") or "",
            "商户宽松匹配": bool(judgments["loose"]["merchant"]) if reference.get("merchant") else "",
            "参考日期": reference.get("receipt_date", ""),
            "识别日期": predicted.get("receipt_date") or "",
            "参考金额(分)": expected_amount if expected_amount is not None else "",
            "识别金额(分)": predicted_amount if predicted_amount is not None else "",
            "金额口径": annotation.get("金额口径", ""),
            "其他金额说明": annotation.get("其他金额说明", ""),
            "金额命中其他口径": predicted_amount in other_amounts if predicted_amount is not None else "",
            "OCR错误": record.get("error") or "",
            "OCR原文": " | ".join(record.get("ocr_lines") or [])[:1200],
        })
    return rows


def sample_rows(records, annotations):
    rows = []
    for record in records:
        judgments = sample_judgments(record)
        reference = record.get("reference") or {}
        predicted = record.get("predicted") or {}
        annotation = annotations.get(sample_id(record), {})
        rows.append({
            "票据编号": sample_id(record),
            "票据类型": annotation.get("票据类型", ""),
            "清晰度": annotation.get("清晰度", ""),
            "特殊样本": annotation.get("特殊样本", ""),
            "特殊类型": annotation.get("特殊类型", ""),
            "参考商户": reference.get("merchant", ""),
            "识别商户": predicted.get("merchant") or "",
            "商户严格": judgments["strict"]["merchant"],
            "商户宽松": judgments["loose"]["merchant"],
            "参考日期": reference.get("receipt_date", ""),
            "识别日期": predicted.get("receipt_date") or "",
            "日期正确": judgments["strict"]["receipt_date"],
            "参考金额(分)": reference.get("amount_cents", ""),
            "识别金额(分)": predicted.get("amount_cents", ""),
            "金额正确": judgments["strict"]["amount_cents"],
            "三字段全对": (
                all(judgments["strict"][field] is True for field in FIELDS)
                if all(judgments["strict"][field] is not None for field in FIELDS)
                else ""
            ),
            "OCR错误": record.get("error") or "",
        })
    return rows


def write_csv(path, rows, fieldnames):
    with Path(path).open("w", encoding="utf-8-sig", newline="") as target:
        writer = csv.DictWriter(target, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("results", type=Path, help="JSONL written by evaluate.py")
    parser.add_argument("--annotations", type=Path, required=True,
                        help="B's 票据标注表.csv")
    parser.add_argument("--out", type=Path, default=Path("."))
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    records = load_results(args.results)
    annotations = load_annotations(args.annotations)
    metrics = summarize(records)
    groups = group_metrics(records, annotations)
    failures = failure_rows(records, annotations)
    samples = sample_rows(records, annotations)

    (args.out / "summary.json").write_text(
        json.dumps({"metrics": metrics, "groups": groups}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    write_csv(
        args.out / "groups.csv",
        groups,
        ["分组维度", "分组", "样本数", "商户有效数", "商户严格正确", "商户严格准确率",
         "商户宽松正确", "日期有效数", "日期正确", "日期准确率", "金额有效数",
         "金额正确", "金额准确率", "三字段齐全数", "三字段全对", "三字段全对率"],
    )
    write_csv(
        args.out / "samples.csv",
        samples,
        ["票据编号", "票据类型", "清晰度", "特殊样本", "特殊类型", "参考商户", "识别商户",
         "商户严格", "商户宽松", "参考日期", "识别日期", "日期正确", "参考金额(分)",
         "识别金额(分)", "金额正确", "三字段全对", "OCR错误"],
    )
    if failures:
        write_csv(args.out / "failures.csv", failures, list(failures[0]))

    print(f"样本数 {metrics['samples']}，OCR 运行错误 {metrics['errors']}")
    for field in FIELDS:
        counts = metrics["fields"][field]
        print(
            f"{field}: {counts['strict_correct']}/{counts['total']} "
            f"({counts['strict_accuracy']:.1%})，原始字符串匹配 "
            f"{counts['raw_correct']}/{counts['total']}，宽松匹配 "
            f"{counts['loose_correct']}/{counts['total']}"
        )
    print(
        f"三字段全对: {metrics['all_three']['correct']}/{metrics['all_three']['total']} "
        f"({metrics['all_three']['accuracy']:.1%})"
    )
    print(f"失败样本 {len(failures)} 张，结果写入 {args.out}")


if __name__ == "__main__":
    main()
