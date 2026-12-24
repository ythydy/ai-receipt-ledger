# 第⑥项交付：测试记录与自动化测试

本目录是《人工智能基础 A》综合大作业题目 D“AI 智能票据识别与记账系统”的测试记录和自动化测试材料，由 C 负责整理。

完整记录见 [测试记录.md](测试记录.md)。快速查看结论：

| 字段 | 修复前 | 修复后 |
| --- | ---: | ---: |
| 商户（严格） | 6/70（8.6%） | 19/70（27.1%） |
| 日期 | 34/71（47.9%） | 49/71（69.0%） |
| 金额 | 13/70（18.6%） | 60/70（85.7%） |
| 三字段全对 | 3/69（4.3%） | 15/69（21.7%） |

- 最终字段结果由修复后的 `extract.py` 对同一批 71 条 OCR 文本重新计算得到，没有重新运行 OCR；OCR 文本和原始运行日志均保留。
- 自动化测试共 55 项，全部通过：`receipt-ledger/test_extract.py`（8）、`test_api.py`（3）、`test_extract_regressions.py`（19）、`test_evaluation.py`（21）、`test_analyze_eval.py`（4）。
- 测试环境：Apple M2 / 8 GB / macOS 15.7.4 / Python 3.12.0 / EasyOCR 1.7.2（CPU）。模型权重来自 EasyOCR 官方发布页，不随仓库提交。

## 复现

```bash
cd receipt-ledger
python -m unittest -v

# 只从已保存的 OCR 文本重算字段（快，不重新下载模型）
python recompute_eval.py ../测试记录/evaluation_results_baseline.jsonl ../测试记录/evaluation_results_recomputed.jsonl

# 生成汇总
python analyze_eval.py ../测试记录/evaluation_results.jsonl \
  --annotations ../不含隐私的示例数据/标注表/票据标注表.csv \
  --out ../测试记录

# 重新跑全部 71 张 OCR（慢，首次会加载 EasyOCR 模型）
python evaluate.py ../测试记录/labels.csv ../测试记录/新一次评估.jsonl
```

`evaluate.py` 要求结果文件不存在，复跑时请使用新的文件名。模型下载与权重路径见项目根目录 README。

## 测试过程中发现的代码问题

C 在测试中定位到并修复了两轮规则问题（金额标签优先级、同义词/OCR 变体、紧凑日期、品牌与分店组合、发票误判、购买方保护、评估预读等）。最终状态和剩余限制见 [修复说明.md](修复说明.md)，逐文件修改记录见 [修改记录.md](修改记录.md) 和 `修改记录/` 下的 unified diff。剩余主要是 OCR 字符/数字误识和仍属选做范围的图像级重复票据检测。

## 文件

- `labels.csv`：由 B 的标注表生成的 71 行评测标签。
- `evaluation_results.jsonl`：最终逐样本结果；`evaluation_results_baseline.jsonl`：修复前结果。
- `summary.json`、`groups.csv`、`samples.csv`、`failures.csv`：总体、分组、逐样本和失败样本结果。
- `baseline/`：修复前的分析结果。
- `figures/`：报告用图。
- `原始运行记录/`：首轮和续跑 OCR 结果与日志。
- `unittest.log`：55 项自动化测试日志。
- `修复说明.md`、`修改记录.md`、`修改记录/`：代码修复说明、逐文件修改记录和源码差异。
- `视频演示脚本_C.md`：C 的演示脚本。
- `测试记录.docx`、`测试结果汇总.xlsx`：便于直接提交的 Word/Excel 版本。
