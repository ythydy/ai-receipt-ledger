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
from pathlib import Path

from api import validate_image
from extract import extract
from ocr import recognize

# 评估的三个字段；参考值为空的行视为「不适用」，不计入该字段分母
FIELDS = ("merchant", "receipt_date", "amount_cents")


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
    counts = dict.fromkeys(FIELDS, 0)    # 每个字段的有效样本数
    correct = dict.fromkeys(FIELDS, 0)   # 每个字段的完全匹配数
    # 用 "x" 模式打开，防止误覆盖已有的结果文件
    with args.result.open("x", encoding="utf-8") as output:
        for sample in samples:
            error = None
            lines = []
            try:
                # 走和线上上传接口相同的图片预处理流程
                _, image = validate_image((args.labels.parent / sample["image"]).read_bytes())
                lines = recognize(image)
                predicted = extract(lines)
            except Exception as exc:
                # 单张失败不影响整体评估，错误信息写进 JSONL；预测为空，计入分母
                predicted, error = {}, str(exc)
            judgments = {}
            for field in FIELDS:
                expected = sample[field].strip()
                if not expected:
                    judgments[field] = None   # 参考值缺失 → 不适用
                    continue
                actual = predicted.get(field)
                matched = expected == str(actual).strip() if actual is not None else False
                judgments[field] = matched
                counts[field] += 1
                correct[field] += matched
            output.write(json.dumps(dict(reference=sample, ocr_lines=lines, predicted=predicted,
                                         judgments=judgments, error=error), ensure_ascii=False) + "\n")
    # 打印汇总：例如 merchant: 17/20 (85.0%)，不适用 0
    for field in FIELDS:
        score = f"{correct[field] / counts[field]:.1%}" if counts[field] else "不可计算"
        print(f"{field}: {correct[field]}/{counts[field]} ({score})，不适用 {len(samples) - counts[field]}")


if __name__ == "__main__":
    main()
