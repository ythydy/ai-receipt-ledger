"""输出总体指标、分组指标、逐票结果和失败样本。"""
import argparse
import csv
import json
from pathlib import Path

from evaluation import FIELDS, judge, summarize


def write_csv(path, columns, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def analyze(source, directory, annotations=None):
    with source.open(encoding="utf-8-sig") as stream:
        records = [json.loads(line) for line in stream if line.strip()]
    if annotations:
        with annotations.open(encoding="utf-8-sig", newline="") as stream:
            metadata = {Path(row["数据文件"]).name: row for row in csv.DictReader(stream)}
        for row in records:
            name = Path(row["reference"]["image"]).name
            if name not in metadata:
                raise ValueError(f"标注表缺少样本 {name}")
            for key in ("票据类型", "清晰度", "特殊样本", "特殊类型"):
                row["reference"][key] = metadata[name].get(key)
    for row in records:
        row["judgments"] = judge(row["reference"], row["predicted"])
    directory.mkdir(parents=True, exist_ok=True)
    summary = {"samples": len(records), "metrics": summarize(records)}
    (directory / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    groups = []
    for key in ("type", "receipt_type", "clarity", "quality", "special", "special_type", "票据类型", "清晰度", "特殊样本", "特殊类型"):
        values = {row["reference"].get(key) for row in records} - {None, ""}
        for value in sorted(values, key=str):
            subset = [row for row in records if row["reference"].get(key) == value]
            for field, metrics in summarize(subset).items():
                groups.append(dict(group=key, value=value, samples=len(subset), field=field, **metrics))
    write_csv(directory / "groups.csv", ["group", "value", "samples", "field", "valid", "correct", "excluded", "accuracy"], groups)
    samples = []
    for row in records:
        sample = {"image": row["reference"].get("image"), "error": row.get("error")}
        for field in FIELDS:
            sample["expected_" + field] = row["reference"].get(field)
            sample["predicted_" + field] = row["predicted"].get(field)
        sample.update(row["judgments"])
        samples.append(sample)
    columns = ["image", "error", *("expected_" + field for field in FIELDS),
               *("predicted_" + field for field in FIELDS), *FIELDS, "all_correct", "merchant_relaxed"]
    write_csv(directory / "samples.csv", columns, samples)
    write_csv(directory / "failures.csv", columns, [row for row in samples if any(row[key] is False for key in FIELDS)])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("directory", nargs="?", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--annotations", type=Path)
    args = parser.parse_args()
    if bool(args.out) == bool(args.directory):
        parser.error("请指定一个输出目录，可用 --out 或位置参数")
    analyze(args.source, args.out or args.directory, args.annotations)
