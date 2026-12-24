"""字段抽取评估脚本：用人工标注的 CSV 检查 extract() 在真实票据上的准确率。

用法：
    python evaluate.py samples/labels.csv results.jsonl

labels.csv 每行一张票据，列包括 image、merchant、receipt_date、amount_cents。
脚本对每张图片跑完整的「校验图片 → OCR → 字段提取」流程，
逐张把识别原文、预测值、参考值和判定写入结果 JSONL，
最后在终端打印每个字段的「完全匹配数 / 有效样本数」。
"""
import argparse
import csv
import json
import sys
from evaluation import judge, summarize
from pathlib import Path

from api import validate_image
from extract import extract
from ocr import recognize

def preload(samples, base):
    images = []
    for sample in samples:
        try:
            images.append(((base / sample["image"]).read_bytes(), None))
        except OSError as exc:
            images.append((None, str(exc)))
    return images


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("labels", type=Path)   # 人工标注表
    parser.add_argument("result", type=Path)   # 输出结果 JSONL
    args = parser.parse_args()
    if args.labels.resolve() == args.result.resolve():
        parser.error("结果文件须与标签文件不同")
    with args.labels.open(encoding="utf-8-sig", newline="") as source:
        samples = list(csv.DictReader(source))
    # 样本要求：至少 20 张，且图片互不重复
    if len(samples) < 20 or len({row["image"] for row in samples}) != len(samples):
        parser.error("需要至少 20 张不同图片，每张图片一行")
    results = []
    with args.result.open("x", encoding="utf-8") as output:
        images = preload(samples, args.labels.parent)
        for index, (sample, (data, error)) in enumerate(zip(samples, images), 1):
            lines, predicted = [], {}
            if data is not None:
                try:
                    _, image = validate_image(data)
                    lines = recognize(image)
                    predicted = extract(lines)
                except Exception as exc:
                    error = str(exc)
            row = dict(reference=sample, ocr_lines=lines, predicted=predicted,
                       judgments=judge(sample, predicted), error=error)
            results.append(row)
            output.write(json.dumps(row, ensure_ascii=False) + "\n")
            output.flush()
            print(f"[{index}/{len(samples)}] {sample['image']}", file=sys.stderr, flush=True)
    for field, metrics in summarize(results).items():
        score = f"{metrics['accuracy']:.1%}" if metrics["valid"] else "不可计算"
        print(f"{field}: {metrics['correct']}/{metrics['valid']} ({score})，不适用 {metrics['excluded']}")


if __name__ == "__main__":
    main()
