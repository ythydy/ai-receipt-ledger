"""复用 JSONL 中的 OCR 原文，重新计算字段及判定。"""
import argparse
import json
from pathlib import Path

from evaluation import judge
from extract import extract


def recompute(source, target):
    with source.open(encoding="utf-8-sig") as stream, target.open("x", encoding="utf-8") as output:
        for line in stream:
            if not line.strip():
                continue
            row = json.loads(line)
            row["predicted"] = extract(row["ocr_lines"])
            row["judgments"] = judge(row["reference"], row["predicted"])
            output.write(json.dumps(row, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    args = parser.parse_args()
    recompute(args.source, args.target)
