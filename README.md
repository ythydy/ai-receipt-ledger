# D 题：AI 智能票据识别与记账系统

本项目支持本地上传中文 JPG/PNG 票据、OCR、提取商户/日期/人民币金额、人工确认和修正、日期和类别筛选、月度汇总及三个测试用户的独立账目。建议使用 Python 3.11。

## 启动

进入本目录，创建虚拟环境并安装依赖。

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn api:app --host 127.0.0.1 --port 8000
```

另开一个终端，进入同一目录。

```bash
source .venv/bin/activate
python -m streamlit run ui.py --server.address 127.0.0.1
```

打开 http://127.0.0.1:8501 。API 文档位于 http://127.0.0.1:8000/docs 。
Windows 虚拟环境激活命令为 `.venv\Scripts\activate`。如遇 PyTorch 安装问题，请按 PyTorch 官网说明先安装适配当前系统的 torch 和 torchvision，再安装依赖。

上传 `samples/demo.png`。这是一张合成票据，参考值为星河便利店、2026-11-28、25.50 元。核对识别结果，将金额改为 24.50 元、类别选为购物并保存，在月度统计选择 2026 年 11 月。切换测试用户，验证账目独立。

## 模型及配置

使用 [EasyOCR 1.7.2](https://github.com/JaidedAI/EasyOCR) 的默认 CRAFT 检测器和简体中文、英文识别模型（PyTorch，CPU 推理）。首次识别从上游下载预训练权重，可先运行 `python ocr.py samples/demo.png` 验证下载和识别。EasyOCR 项目采用 Apache-2.0，模型和依赖以各自上游条款为准。项目通过公开接口调用 EasyOCR，字段规则、界面、API、存储和评估脚本在本项目实现。

- `RECEIPT_MODELS` 指定权重目录，默认为 `models/`。
- `RECEIPT_DB` 指定数据库路径，默认为 `data/receipts.sqlite3`，启动时自动建表。
- `RECEIPT_API` 指定 UI 请求的后端地址，默认为 `http://127.0.0.1:8000`。

首次下载失败时，可从官方发布页手动下载并解压 [CRAFT 检测权重](https://github.com/JaidedAI/EasyOCR/releases/download/pre-v1.1.6/craft_mlt_25k.zip) 和 [简体中文识别权重](https://github.com/JaidedAI/EasyOCR/releases/download/v1.3/zh_sim_g2.zip)，将 `craft_mlt_25k.pth` 和 `zh_sim_g2.pth` 放在上述权重目录的根目录。

原图存为 SQLite BLOB，识别值和人工确认值分开。后端按用户过滤所有记录及图片访问。用户选择器用于本机课程演示，属于测试身份。单 API 进程内的 OCR 串行执行，请求由服务并发接收；推理期间没有打开的数据库事务。启动时将上次中断的任务标记失败。使用单个 Uvicorn worker。

## 测试与评估

[测试记录](测试记录/测试记录.md)记载了 71 张票据的评估结果。修复后的严格商户匹配为 19/70，日期为 49/71，金额为 60/70，三字段全对为 15/69。上述数字来自原测试记录。复算时使用新的输出文件名。

```bash
cd receipt-ledger
python -m unittest -v
python evaluate.py ../测试记录/labels.csv ../测试记录/新一次评估.jsonl
python analyze_eval.py ../测试记录/新一次评估.jsonl --annotations ../不含隐私的示例数据/标注表/票据标注表.csv --out ../测试记录/新一次分析
python recompute_eval.py ../测试记录/新一次评估.jsonl ../测试记录/复算.jsonl
```

分析目录包含 summary.json、groups.csv、samples.csv 和 failures.csv。复算脚本使用原始 OCR 文本，无需重新加载识别模型。


```bash
python -m unittest -v
```

接口测试使用固定 OCR 返回值，覆盖三个用户同时提交、结果归属、越用户查询/预览/编辑、筛选、异常提示和重启后保存。真实演示时，再用三个浏览器会话分别选择不同用户，同时上传三张不同的脱敏票据，记录编号、耗时、识别结果及失败状态。重启后端后再检查历史及统计。

复制 `samples/labels.example.csv` 为自己的标签表，录入至少 20 张不同票据的参考值。图片路径相对标签表，金额用整数分，日期用 YYYY-MM-DD，无法可靠标注的字段留空。测试图片应与调试样例分开。运行：

```bash
python evaluate.py samples/labels.csv results.jsonl
```

输出按字段给出完全匹配数、有效样本数和不适用数。JSONL 保留原始识别文本、参考值、提取值及判定；用它定位至少三个实际错误。失败的识别仍计入有参考值字段的分母。随提交保留不含隐私的测试证据，排除 `.venv/`、数据库、权重和实际票据原图。

### 本次验证记录

在 Apple Silicon macOS、Python 3.11 环境中，接口自动化测试通过。一张合成小票通过真实 EasyOCR 得到「星河便利店、2026-11-28、25.50 元」。在 Streamlit 历史页改为 24.50 元后，2026 年 11 月汇总显示 ¥24.50。标准测试集包含 71 张脱敏票据，详见测试记录。

## 电子发票与支付详情截图

沿用上传入口，支持 JPG/PNG。电子发票会优先读取销售方、开票日期和价税合计的小写金额。支付截图支持单笔交易详情，读取商户名称或收款方、支付时间以及支付金额或支出金额。明确失败、退款、关闭等状态不会预填支出金额。字段不足时请对照 OCR 原文补录。复杂的买卖双方并排版式可能需要人工确认。

可上传合成电子发票 `samples/invoice-demo.png` 和合成支付详情 `samples/payment-demo.png` 试跑。两个示例都已使用真实 EasyOCR 验证。

## 从剪贴板粘贴图片

选择「上传票据 → 粘贴图片」，点击粘贴框，再按 macOS 的 ⌘V 或 Windows/Linux 的 Ctrl+V。确认预览后点击「识别票据」。可用「清除图片」移除待识别图片。支持 8 MB 以内的 JPG/PNG。macOS 可用 Control + Shift + Command + 4 将选区截图直接复制到剪贴板。

## 分类、查重、外币与导出

- 根据商户及 OCR 文本建议餐饮、购物、交通或其他，用户可以修改。
- 相同用户重复提交字节完全相同的图片时提示原记录。再次入账须勾选确认。同一张票重新拍照、裁剪或压缩后可能成为不同文件。
- 支持人民币、美元、欧元、英镑、港币、日元、澳元、加元和新加坡元。根据代码及币种文字提出建议，含歧义的单独符号或多个币种需要手选。金额字段沿用十进制小数点格式，按币种汇总，无汇率换算。
- 历史账目支持按日期和类别查询，CSV 下载包含当前测试用户筛选后的已确认账目。CSV 带 UTF-8 BOM，可用 Excel 打开。
- 置信度为 EasyOCR 非空文字框的置信度均值，低于 70% 时提示核对。它不等同于金额、商户或日期的准确率。旧记录可能没有该数值。
- 启动后端会自动升级已有 SQLite 库。旧账目沿用人民币，原图会补算 SHA-256。项目以单后端进程部署。

在「历史账目」选中票据，展开「删除这张票据」并勾选确认后即可删除。原图和账目会一起移除，月统计随之更新。此操作无法通过界面恢复。

## 自定义用户与月度查看

在侧边栏展开「添加用户」输入用户名，或用「修改用户名」修改当前用户的显示名称。用户和名称保存在 SQLite，改名保留票据归属。原有 user1、user2 和 user3 可直接使用。选择器用于本地测试身份。

「历史账目」可以只填一个日期。两个日期都留空且类别选「全部」时，显示当前用户的全部票据，包括待确认记录。点「清空日期」可移除日期筛选。「月度统计」提供各币种的独立总额。界面按展示习惯显示 CHN 消费总额，人民币的存储和导出代码仍为 CNY。
