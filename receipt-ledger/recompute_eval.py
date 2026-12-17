"""Recompute field predictions from OCR lines already saved by evaluate.py.

This is useful when only the field-extraction rules change: the expensive OCR
step can be reused and the before/after comparison isolates rule changes.
It does not call EasyOCR and does not modify the input file.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from evaluation import FIELDS
from extract import extract


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path, help="JSONL produced by evaluate.py")
    parser.add_argument("target", type=Path, help="new JSONL; must not exist")
    args = parser.parse_args()
    if args.source.resolve() == args.target.resolve():
        parser.error("输出文件不能与输入文件相同")
    written = 0
    with args.source.open(encoding="utf-8") as source, args.target.open(
        "x", encoding="utf-8"
    ) as target:
        for line in source:
            if not line.strip():
                continue
            record = json.loads(line)
            lines = record.get("ocr_lines") or []
            record["predicted"] = extract(lines) if lines else {}
            reference = record.get("reference") or {}
            judgments = {}
            for field in FIELDS:
                expected = reference.get(field)
                if expected is None or not str(expected).strip():
                    judgments[field] = None
                    continue
                actual = record["predicted"].get(field)
                judgments[field] = actual is not None and str(expected).strip() == str(actual).strip()
            record["judgments"] = judgments
            target.write(json.dumps(record, ensure_ascii=False) + "\n")
            written += 1
    print(f"重新计算了 {written} 条字段结果，OCR 文本未改变")


if __name__ == "__main__":
    main()
