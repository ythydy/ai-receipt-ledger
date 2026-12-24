# 源码差异说明

本目录保存相对基线提交 `3d1adb94a37cd02a4c95743b09c16878773e0eab` 的 unified diff：

- `extract_from_baseline.diff`：`receipt-ledger/extract.py` 两轮字段规则修复。
- `evaluate_from_baseline.diff`：`receipt-ledger/evaluate.py` 的图片预读、刷新和进度输出。
- `report_from_baseline.diff`：`receipt-report/report.typ` 的章节合入、编号调整和附录代码行号调整。

新增文件（如 `evaluation.py`、`analyze_eval.py`、`recompute_eval.py`、`test_*.py`、`测试章节.typ`、`测试记录/`）在 `修改记录.md` 中列出。差异中不含模型权重、`.venv/`、数据集图片和任何密钥。

生成方式：

```bash
git diff 3d1adb94a37cd02a4c95743b09c16878773e0eab -- receipt-ledger/extract.py
git diff 3d1adb94a37cd02a4c95743b09c16878773e0eab -- receipt-ledger/evaluate.py
git diff 3d1adb94a37cd02a4c95743b09c16878773e0eab -- receipt-report/report.typ
```
