"""票据账本 Streamlit 前端页面。
本文件只负责展示和收集用户操作：
- 识别、校验和存取都通过 HTTP 请求交给后端 API（由 api.py 启动的 FastAPI 服务）完成；
- 左侧边栏切换测试用户和功能页，各用户的账目相互独立。
"""
#收集用户操作
import base64
import os
from datetime import date

import requests
import streamlit as st

from extract import CATEGORIES, cents
from ledger import CURRENCIES, display_amount, export_csv

# 后端地址，可用环境变量 RECEIPT_API 覆盖（见 README）
API = os.getenv("RECEIPT_API", "http://127.0.0.1:8000")
st.set_page_config(page_title="票据账本", layout="wide")
st.sidebar.title("票据账本")
def request(method, path, params=None, *, scoped=True, **kwargs):
    """向后端 API 发送请求，并统一处理错误。

    - 自动把当前测试用户作为 user_id 查询参数带上；
    - 连接超时 5 秒，读取超时 300 秒（首次识别可能需要下载模型）；
    - 后端返回错误时，取出响应里的 detail 字段转成 ValueError，
      由文件末尾的 except 统一显示给用户。
    """
    query = dict(params or {})
    if scoped:
        query["user_id"] = owner
    response = requests.request(
        method, API + path, params=query,
        timeout=(5, 300), **kwargs,
    )
    if not response.ok:
        # FastAPI 的错误信息在 JSON 的 detail 字段里；不是 JSON 时退回状态描述
        try:
            message = response.json().get("detail", response.reason)
        except ValueError:
            message = response.reason
        raise ValueError(f"操作失败（{response.status_code}） {message}")
    return response


def choose_user():
    users = request("GET", "/users", scoped=False).json()
    names = {user["id"]: user["name"] for user in users}
    with st.sidebar.expander("添加用户"):
        with st.form("create-ledger-user", clear_on_submit=True):
            name = st.text_input("新用户名", max_chars=40)
            if st.form_submit_button("创建用户"):
                try:
                    created = request("POST", "/users", scoped=False, json={"name": name}).json()
                except ValueError as exc:
                    st.error(str(exc))
                else:
                    st.session_state["ledger-user"] = created["id"]
                    st.rerun()

    identity = st.sidebar.selectbox("账本用户", list(names), format_func=names.__getitem__, key="ledger-user")
    with st.sidebar.expander("修改用户名"):
        with st.form(f"rename-{identity}"):
            name = st.text_input("显示名称", value=names[identity], max_chars=40)
            if st.form_submit_button("保存用户名"):
                try:
                    request("PATCH", f"/users/{identity}", scoped=False, json={"name": name})
                except ValueError as exc:
                    st.error(str(exc))
                else:
                    st.rerun()
    return identity


def edit(row):
    """显示一张票据的图片、识别结果和可编辑表单。

    row 是后端返回的票据 JSON，上传页面和历史账目页面共用这个组件。
    表单默认值取自 suggestion（OCR 猜测值）；如果用户已确认过（status == confirmed），
    则优先显示已保存的正式数据。
    """
    receipt_id = row["id"]
    path = f"/receipts/{receipt_id}"
    # 票据原图通过后端接口获取（后端会按用户鉴权）
    preview, fields = st.columns([4, 6], gap="large")
    with preview:
        with st.container(border=True):
            st.subheader("票据原图")
            st.image(request("GET", path + "/image").content, width="stretch")

    with fields:
        st.subheader("核对账目")
        edit_fields(row, receipt_id, path)


def edit_fields(row, receipt_id, path):
    if row["error"]:
        st.warning(row["error"])
    # 识别中的票据不能编辑，需要等后端处理结束
    if row["status"] == "running":
        st.info("正在识别，请稍后刷新")
        if st.button("刷新状态", key=f"refresh-{receipt_id}"):
            st.rerun()
        return
    # 折叠展示 OCR 原始文本，方便核对识别结果
    with st.expander("OCR 原文"):
        st.code(row["ocr_text"] or "无识别文本", language=None)
    if row.get("ocr_confidence") is not None:
        score = row["ocr_confidence"]
        st.caption(f"OCR 文本平均置信度 {score:.0%}，请对照原图核对字段。")
        if score < 0.70:
            st.warning("OCR 置信度偏低，请检查是否有模糊、反光或文字漏识。")
    duplicate = row.get("duplicate_of") and row["status"] != "confirmed"
    if duplicate:
        st.warning(f"此用户已提交相同图片，原票据编号 {row['duplicate_of'][:8]}。")
    suggestion = row["suggestion"]
    # 已确认的票据用正式数据回填，否则先用 OCR 猜测值作为默认值
    values = row if row["status"] == "confirmed" else suggestion
    amount = values.get("amount_cents")
    with st.form(f"edit-{receipt_id}"):
        merchant = st.text_input("商户", values.get("merchant") or "", max_chars=120)
        day = st.text_input("票据日期（YYYY-MM-DD）", values.get("receipt_date") or "")
        # 后端按“分”存整数，这里换算成“元”显示；未识别出金额时留空
        price = st.text_input("金额（元）", "" if amount is None else f"{amount // 100}.{amount % 100:02d}")
        # 已保存的类别排在选中位置；没有类别时默认选“其他”
        proposed_category = row["category"] or suggestion.get("category") or "其他"
        category = st.selectbox("类别", CATEGORIES, index=CATEGORIES.index(proposed_category))
        confirmed = row["status"] == "confirmed"
        proposed_currency = row.get("currency", "CNY") if confirmed else suggestion.get("currency")
        if not confirmed and suggestion.get("currency_ambiguous"):
            st.caption("票据币种有歧义，请根据原图选择。")
        choices = [None, *CURRENCIES]
        default_currency = proposed_currency
        if default_currency is None and not suggestion.get("currency_ambiguous"):
            default_currency = "CNY"
        currency = st.selectbox("币种", choices, index=choices.index(default_currency),
                                format_func=lambda value: value or "请选择币种")
        acknowledged = st.checkbox("确认此重复图片仍需单独入账") if duplicate else False
        if st.form_submit_button("确认并保存", type="primary"):
            try:
                # 整理成后端 Entry 模型要求的格式：
                # 日期转为 ISO 字符串，金额由“元”字符串转换回“分”整数
                payload = dict(merchant=merchant.strip(), receipt_date=date.fromisoformat(day).isoformat(),
                               amount_cents=cents(price.strip()), category=category, currency=currency,
                               acknowledge_duplicate=acknowledged)
                request("PATCH", path, json=payload)
            except ValueError as exc:
                # 日期/金额解析失败或后端校验失败，都提示用户重新核对
                st.error(f"请核对日期、金额及商户。{exc}")
            else:
                st.success("已保存，月度统计已更新")


# 自定义 Streamlit 组件：实现「从剪贴板粘贴图片」。
# Streamlit 原生不支持读取剪贴板，这里用 HTML + JS 写了一个文本框，
# 监听 paste 事件，从剪贴板里取出 PNG/JPEG 文件，用 FileReader 读成 base64 DataURL
# （形如 data:image/png;base64,...），再通过 setStateValue 交回 Python 端。
# JS 里的 revision 计数器用来丢弃过期的异步读取：用户连续粘贴时只保留最后一次；
# 组件卸载时返回的清理函数会移除事件监听，并把 active 置为 false 防止回调写状态。
clipboard_box = st.components.v2.component(
    "receipt_clipboard",
    html="""
      <textarea readonly aria-label="粘贴票据图片"
        placeholder="点击这里，按 ⌘V 或 Ctrl+V 粘贴图片"></textarea>
      <div role="status"></div>
      <button type="button" hidden>清除图片</button>
    """,
    css="""
      textarea {
        width: 100%; min-height: 72px; padding: 12px; resize: vertical;
        font: inherit; color: var(--st-text-color);
        background: var(--st-secondary-background-color);
        border: 1px solid var(--st-border-color, #bbb); border-radius: 8px;
      }
      [role="status"] { color: var(--st-text-color); }
      button { font: inherit; cursor: pointer; }
    """,
    js="""
      export default function ({ parentElement, data, setStateValue }) {
        const area = parentElement.querySelector("textarea");
        const status = parentElement.querySelector("[role=status]");
        const clear = parentElement.querySelector("button");
        const limit = 8 * 1024 * 1024;
        clear.hidden = !data?.hasImage;
        let active = true;
        let revision = 0;

        function reset() {
          revision++;
          status.textContent = "";
          setStateValue("image", null);
        }

        function paste(event) {
          event.preventDefault();
          const current = ++revision;
          const image = Array.from(event.clipboardData?.files ?? [])
            .find(file => file.type === "image/png" || file.type === "image/jpeg");
          if (!image || image.size > limit || image.size === 0) {
            status.textContent = "请粘贴 8 MB 以内的 JPG 或 PNG 图片。";
            return;
          }

          const reader = new FileReader();
          reader.onload = () => {
            if (active && current === revision) {
              status.textContent = "";
              setStateValue("image", reader.result);
            }
          };
          reader.onerror = () => {
            if (active && current === revision) status.textContent = "读取失败，请重新复制图片。";
          };
          reader.readAsDataURL(image);
        }

        area.addEventListener("paste", paste);
        clear.addEventListener("click", reset);
        return () => {
          active = false;
          area.removeEventListener("paste", paste);
          clear.removeEventListener("click", reset);
        };
      }
    """,
)


def picture_input():
    """收集用户要识别的票据，统一返回 (文件名, 文件字节) 或 None。

    三种来源：上传文件（JPG/PNG/PDF）、上传发票 PDF、粘贴图片。
    粘贴来源返回的是浏览器传来的 base64 DataURL，这里要解码并再次校验：
    - 前缀必须是 image/png 或 image/jpeg；
    - base64 字符串长度不能超过 8 MB 对应的理论上限；
    - 解码后的字节非空且不超过 8 MB。
    """
    source = st.radio("图片来源", ["上传文件", "上传发票 PDF", "粘贴图片"], horizontal=True, key=f"source-{owner}")
    if source == "上传发票 PDF":
        file = st.file_uploader("选择单页发票 PDF", type=["pdf"], key=f"pdf-{owner}")
        return (file.name, file.getvalue()) if file is not None else None
    if source == "上传文件":
        file = st.file_uploader("上传 JPG、PNG 或单页发票 PDF", type=["jpg", "jpeg", "png", "pdf"], key=f"file-{owner}")
        return (file.name, file.getvalue()) if file is not None else None

    # 组件状态按用户隔离（key 里带 owner），切换用户不会看到别人的待识别图片
    key = f"clipboard-{owner}"
    state = st.session_state.get(key)
    result = clipboard_box(
        key=key, default={"image": None},
        data={"hasImage": bool(state and state.get("image"))},
        on_image_change=lambda: None,
    )
    if not result.image:
        return None
    prefix, separator, encoded = result.image.partition(",")
    extensions = {"data:image/png;base64": "png", "data:image/jpeg;base64": "jpg"}
    if not separator or prefix not in extensions or len(encoded) > 4 * ((8 * 1024 * 1024 + 2) // 3):
        st.error("请粘贴 8 MB 以内的 JPG 或 PNG 图片。")
        return None
    try:
        content = base64.b64decode(encoded, validate=True)
    except ValueError:
        st.error("读取失败，请重新复制图片。")
        return None
    if not content or len(content) > 8 * 1024 * 1024:
        st.error("请粘贴 8 MB 以内的 JPG 或 PNG 图片。")
        return None
    st.image(content, caption="待识别的剪贴板图片", width=320)
    return f"clipboard.{extensions[prefix]}", content


# ---------------- 页面主体 ----------------
# Streamlit 每次用户操作都会从头重新执行整个脚本，所以这里按 side bar 选择渲染对应页面；
# 需要跨页面保留的状态（当前用户、最近上传的票据、筛选条件）都放在 st.session_state 中。
# 最外层统一捕获网络异常和业务异常，避免页面出现原始 traceback。
try:
    # 第一步：在侧边栏选择当前用户（所有接口请求都会带上这个 user_id）
    owner = choose_user()
    page = st.sidebar.radio("功能", ["上传票据", "历史账目", "月度统计"])
    st.title(page)
    if page == "上传票据":
        # 页面 1：选择/粘贴图片 → 点击「识别票据」提交后台 → 下方展示可编辑的识别结果
        picture = picture_input()
        if st.button("识别票据", type="primary", disabled=picture is None):
            with st.spinner("正在识别，首次运行可能需要下载模型"):
                # 以 multipart 表单提交图片，后端同步识别后返回新票据
                row = request("POST", "/receipts", files={"file": picture}).json()
                # 记住本次上传的票据编号，页面重跑后继续显示编辑区
                st.session_state[f"latest-{owner}"] = row["id"]
        # 按编号重新拉取最新状态再展示（识别可能仍在后台进行）
        if receipt_id := st.session_state.get(f"latest-{owner}"):
            edit(request("GET", f"/receipts/{receipt_id}").json())
    elif page == "历史账目":
        # 页面 2：按日期、类别筛选 → 表格展示 → 选择一张查看详情/编辑/删除 → 可导出 CSV
        if st.session_state.pop(f"deleted-{owner}", False):
            st.success("票据已删除")
        # 筛选条件：开始日期、结束日期、类别（“全部”表示不筛选）
        start_key, end_key = f"start-{owner}", f"end-{owner}"
        if st.button("清空日期", key=f"clear-dates-{owner}"):
            st.session_state[start_key] = None
            st.session_state[end_key] = None
        left, right, third = st.columns(3)
        filters = {
            "start": left.date_input("开始日期", value=None, key=start_key, help="留空表示不限开始日期"),
            "end": right.date_input("结束日期", value=None, key=end_key, help="留空表示不限结束日期"),
            "category": third.selectbox("类别", [None, *CATEGORIES], format_func=lambda x: x or "全部"),
        }
        # 只把有值的筛选条件发给后端，空条件不参与查询
        rows = request("GET", "/receipts", {k: v for k, v in filters.items() if v is not None}).json()
        date_filter = filters["start"] is not None or filters["end"] is not None
        st.caption(f"共 {len(rows)} 张票据" + ("" if date_filter else " · 不限日期"))
        if not rows:
            st.info("没有符合条件的记录")
        else:
            # 把后端字段转换成表格使用的中文列名和可读格式
            statuses = {"confirmed": "已入账", "recognized": "待确认", "failed": "识别失败", "running": "识别中"}
            summaries = [
                {
                    "日期": row["receipt_date"] or "—",
                    # 商户优先用确认值，其次用 OCR 猜测值，都没有时显示“待录入”
                    "商户": row["merchant"] or row["suggestion"].get("merchant") or "待录入",
                    "金额": "—" if row["amount_cents"] is None else f'{row["amount_cents"] / 100:.2f}',
                    "类别": row["category"] or "—",
                    "币种": row.get("currency", "CNY") if row["status"] == "confirmed" else "—",
                    "状态": statuses[row["status"]],
                    "编号": row["id"][:8],
                }
                for row in rows
            ]
            st.dataframe(summaries, hide_index=True)
            if any(row["status"] == "confirmed" for row in rows):
                st.download_button("导出筛选后的账目 CSV", export_csv(rows),
                                   file_name="receipts.csv", mime="text/csv")
            # 下拉框显示“商户 · 状态 · 编号”，选项值仍是完整的票据 id
            labels = {
                row["id"]: f'{summary["商户"]} · {summary["状态"]} · {summary["编号"]}'
                for row, summary in zip(rows, summaries)
            }
            selected = st.selectbox("选择票据", list(labels), format_func=labels.__getitem__, key=f"history-{owner}")
            # 在下方展示所选票据的详情和编辑表单
            edit(next(row for row in rows if row["id"] == selected))
            with st.expander("删除这张票据"):
                st.caption("删除后，原图和账目会一并移除，消费统计会重新计算。")
                checked = st.checkbox("确认删除，删除后无法恢复", key=f"delete-confirm-{selected}")
                if st.button("删除票据", disabled=not checked, key=f"delete-{selected}"):
                    request("DELETE", f"/receipts/{selected}")
                    if st.session_state.get(f"latest-{owner}") == selected:
                        st.session_state.pop(f"latest-{owner}")
                    st.session_state[f"deleted-{owner}"] = True
                    st.rerun()
    else:
        # 月度统计：任选一天，取该月“已确认”账目按类别汇总（金额单位：分 → 元）
        today = date.today()
        years = range(2010, 2028)
        year_column, month_column = st.columns(2)
        year = year_column.selectbox(
            "年份", years, index=min(max(today.year, 2010), 2027) - 2010,
            format_func=lambda value: f"{value}年", key=f"stats-year-{owner}",
        )
        selected_month = month_column.selectbox(
            "月份", range(1, 13), index=today.month - 1,
            format_func=lambda value: f"{value}月", key=f"stats-month-{owner}",
        )
        month = f"{year:04d}-{selected_month:02d}"
        stats = request("GET", "/stats/monthly", {"month": month}).json()
        if stats["categories"]:
            st.subheader(f"{month} 消费总额")
            codes = [code for code in CURRENCIES if code in stats["totals"]]
            for offset in range(0, len(codes), 3):
                group = codes[offset:offset + 3]
                for column, code in zip(st.columns(len(group)), group):
                    label = "CHN" if code == "CNY" else code
                    column.metric(f"{label} 消费总额", display_amount(stats["totals"][code]), border=True)
            # 后端返回的 categories 同时包含多个币种，图表一次只画一种币种
            chart_currency = st.selectbox("分类图表币种", codes, key=f"chart-currency-{owner}")
            chart_rows = [
                {"类别": row["category"], "金额": row["amount_cents"] / 100}
                for row in stats["categories"] if row["currency"] == chart_currency
            ]
            st.bar_chart(chart_rows, x="类别", y="金额", horizontal=True, height=250,
                         y_label=f"金额（{chart_currency}）")
            st.subheader("分类明细")
            st.table([
                {"币种": row["currency"], "类别": row["category"], "笔数": row["count"],
                 "金额": display_amount(row["amount_cents"])}
                for row in stats["categories"]
            ])
        else:
            st.info("该月没有已确认账目")
except (requests.RequestException, ValueError) as exc:
    # 网络错误（后端未启动、超时等）或 request() 抛出的业务错误，统一在页面上提示
    st.error(f"请求未完成。{exc}")
