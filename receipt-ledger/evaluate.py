"""Run OCR against a manually labeled CSV and write sample-level judgments."""
import argparse
import csv
import json
from pathlib import Path
import sys

from api import validate_image
from extract import extract
from ocr import recognize

FIELDS = ("merchant", "receipt_date", "amount_cents")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("labels", type=Path)
    parser.add_argument("result", type=Path)
    args = parser.parse_args()
    if args.labels.resolve() == args.result.resolve():
        parser.error("结果文件须与标签文件不同")
    with args.labels.open(encoding="utf-8-sig", newline="") as source:
        samples = list(csv.DictReader(source))
    if len(samples) < 20 or len({row["image"] for row in samples}) != len(samples):
        parser.error("需要至少 20 张不同图片，每张图片一行")
    counts = dict.fromkeys(FIELDS, 0)
    correct = dict.fromkeys(FIELDS, 0)
    # 长任务开始前把图片读入内存，避免 OCR 运行很久之后再去读文件时
    # 遇到本机文件提供者的瞬时超时。
    image_data = {
        sample["image"]: (args.labels.parent / sample["image"]).read_bytes()
        for sample in samples
    }
    with args.result.open("x", encoding="utf-8") as output:
        for index, sample in enumerate(samples, 1):
            error = None
            lines = []
            try:
                _, image = validate_image(image_data[sample["image"]])
                lines = recognize(image)
                predicted = extract(lines)
            except Exception as exc:
                predicted, error = {}, str(exc)
            judgments = {}
            for field in FIELDS:
                expected = sample[field].strip()
                if not expected:
                    judgments[field] = None
                    continue
                actual = predicted.get(field)
                matched = expected == str(actual).strip() if actual is not None else False
                judgments[field] = matched
                counts[field] += 1
                correct[field] += matched
            output.write(json.dumps(dict(reference=sample, ocr_lines=lines, predicted=predicted,
                                         judgments=judgments, error=error), ensure_ascii=False) + "\n")
            output.flush()
            print(f"[{index}/{len(samples)}] {sample['image']} "
                  f"{'OK' if error is None else 'ERROR'}", file=sys.stderr, flush=True)
    for field in FIELDS:
        score = f"{correct[field] / counts[field]:.1%}" if counts[field] else "不可计算"
        print(f"{field}: {correct[field]}/{counts[field]} ({score})，不适用 {len(samples) - counts[field]}")


if __name__ == "__main__":
    main()
