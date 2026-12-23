"""票据账本后端（FastAPI）。

整个系统的「大脑」都在这里：前端 Streamlit 页面（ui.py）只负责展示和收集操作，
所有识别、校验、存取都通过 HTTP 请求交给本文件提供的接口完成。

接口一览（所有票据相关接口都必须带 user_id，用于隔离不同用户的账目）：
- GET    /users                      用户列表
- POST   /users                      创建用户
- PATCH  /users/{user_id}            修改用户名
- POST   /receipts                   上传票据（图片或 PDF），同步执行 OCR 并返回识别建议
- GET    /receipts/{id}              查看单张票据
- GET    /receipts/{id}/image        获取票据原图（PDF 返回首页预览图）
- PATCH  /receipts/{id}              保存用户确认/修改后的账目
- DELETE /receipts/{id}              删除票据
- GET    /receipts                   历史查询（支持日期、类别筛选）
- GET    /stats/monthly              月度统计（只统计已确认账目）

票据的典型生命周期：
    upload 写入 status='running'
    → OCR 完成后变为 'recognized'（或 'failed'）
    → 用户确认保存后变为 'confirmed'
"""
import json
import logging
from sqlite3 import IntegrityError
import unicodedata
from contextlib import asynccontextmanager
from datetime import date
from hashlib import sha256
from io import BytesIO
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import FastAPI, File, HTTPException, Query, Response, UploadFile
from pypdfium2 import PdfiumError
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, Field, StringConstraints, field_validator

from db import connection, initialize
from extract import extract
from ledger import CURRENCIES, suggest_metadata
from ocr import recognize_with_confidence
from pdf_invoice import read_pdf

# 用户编号只允许字母、数字、下划线和连字符，长度 1~32，防止被注入奇怪的值
Owner = Annotated[str, Query(pattern=r"^[a-zA-Z0-9_-]{1,32}$")]
# 合法类别：用 Literal 限定，前端传了别的值 FastAPI 会自动返回 422
Category = Literal["餐饮", "购物", "交通", "其他"]
# 上传文件大小上限：8 MB
MAX_UPLOAD = 8 * 1024 * 1024
# 对外返回给前端的字段白名单。注意不包含原图 BLOB，避免列表接口把图片也一起传出去
PUBLIC = """id, created_at, status, ocr_text, suggestion, error,
            merchant, receipt_date, amount_cents, category, currency, duplicate_of, ocr_confidence"""
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app):
    """应用启动时执行一次：初始化数据库（建表、升级旧库、清理中断任务）。"""
    initialize()
    yield


app = FastAPI(title="票据识别与记账 API", lifespan=lifespan)


class Entry(BaseModel):
    """用户确认保存账目时提交的数据，Pydantic 会自动做校验。

    例如 amount_cents 必须是 0 到 99999999.99 元之间的整数（单位：分），
    strict=True 表示不接受 "25.50" 这样的字符串，前端必须先转成整数分再传。
    """
    merchant: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    receipt_date: date
    amount_cents: int = Field(ge=0, le=9_999_999_999, strict=True)
    category: Category
    currency: str = "CNY"
    # 检测到重复图片时，用户需要明确勾选确认才允许再次入账
    acknowledge_duplicate: bool = False

    @field_validator("currency")
    @classmethod
    def supported_currency(cls, value):
        """币种必须在支持的列表里，否则拒绝保存。"""
        if value not in CURRENCIES:
            raise ValueError("不支持该币种")
        return value


class UserName(BaseModel):
    """创建或修改用户时提交的用户名。"""
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]

    @field_validator("name")
    @classmethod
    def visible_name(cls, value):
        """禁止控制字符（如换行、制表符），避免界面上显示错乱。"""
        if any(unicodedata.category(char).startswith("C") for char in value):
            raise ValueError("用户名不能包含控制字符")
        return value


def name_key(name):
    """把用户名归一化成查重键：NFKC 统一全角/半角，casefold 忽略大小写。

    这样 "张三 " 和 "张三"、"Alice" 和 "alice" 会被视为重名。
    """
    return unicodedata.normalize("NFKC", name).casefold()


@app.get("/users")
def list_users():
    """返回所有账本用户（按创建顺序），供前端侧边栏的用户选择器使用。"""
    with connection() as conn:
        return [dict(row) for row in conn.execute("SELECT id, name FROM ledger_users ORDER BY rowid")]


@app.post("/users", status_code=201)
def create_user(user: UserName):
    """创建新用户。内部 id 用随机 UUID，显示名称和查重键分开存。"""
    identity = uuid4().hex
    try:
        with connection() as conn:
            conn.execute("INSERT INTO ledger_users(id, name, name_key) VALUES (?, ?, ?)",
                         (identity, user.name, name_key(user.name)))
    except IntegrityError as exc:
        # name_key 上有 UNIQUE 约束，重名时 SQLite 抛 IntegrityError
        raise HTTPException(409, "用户名已存在") from exc
    return {"id": identity, "name": user.name}


@app.patch("/users/{user_id}")
def rename_user(user_id: str, user: UserName):
    """修改显示名称。只改 name/name_key，id 不变，所以原有票据归属自动保留。"""
    try:
        with connection() as conn:
            result = conn.execute("UPDATE ledger_users SET name=?, name_key=? WHERE id=?",
                                  (user.name, name_key(user.name), user_id))
            if not result.rowcount:
                raise HTTPException(404, "找不到用户")
    except IntegrityError as exc:
        raise HTTPException(409, "用户名已存在") from exc
    return {"id": user_id, "name": user.name}


def owned(conn, columns, receipt_id, user_id):
    """按「票据 id + 用户 id」查询一行，查不到就返回 404。

    所有针对单张票据的操作都先过这一关，保证用户 A 无法读取、修改或删除用户 B 的票据。
    """
    row = conn.execute(
        f"SELECT {columns} FROM receipts WHERE id=? AND user_id=?",
        (receipt_id, user_id),
    ).fetchone()
    if row is None:
        raise HTTPException(404, "找不到票据")
    return row


def public(row):
    """把数据库行转成对外返回的字典。

    suggestion 在库里是 JSON 字符串，这里解析回字典；其余字段原样返回。
    """
    result = dict(row)
    result["suggestion"] = json.loads(result["suggestion"] or "{}")
    return result


def validate_image(data):
    """校验上传的图片并统一转换成 JPEG。

    返回 (原始 MIME 类型, 供 OCR 使用的 JPEG 字节)。处理内容：
    - 只接受单张 JPG/PNG（拒绝 GIF、多帧图等）；
    - 限制像素总数，防止解压炸弹；
    - 按 EXIF 方向信息把拍歪的照片转正；
    - 统一转成 RGB 再按 quality=94 保存为 JPEG，兼容各种手机拍摄格式（如 RGBA、CMYK）。
    """
    try:
        with Image.open(BytesIO(data)) as image:
            if image.format not in ("JPEG", "PNG") or getattr(image, "is_animated", False):
                raise HTTPException(422, "请选择单张 JPG 或 PNG 图片")
            if image.width * image.height > 20_000_000:
                raise HTTPException(422, "图片不能超过 2000 万像素")
            media_type = Image.MIME[image.format]
            corrected = ImageOps.exif_transpose(image).convert("RGB")
            output = BytesIO()
            corrected.save(output, format="JPEG", quality=94)
            return media_type, output.getvalue()
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise HTTPException(422, "无法读取图片") from exc


@app.post("/receipts", status_code=201)
def upload(user_id: Owner, file: Annotated[UploadFile, File()]):
    """上传票据并执行识别。整个流程分三步：

    1. 校验文件：PDF 用 pdf_invoice.py 提取文字并渲染首页；图片用 validate_image 统一处理。
    2. 在同一个写事务里：确认用户存在 → 查重 → 插入一条 status='running' 的记录。
    3. 事务提交后再执行 OCR（耗时操作不占着数据库锁），最后把识别结果写回记录。
    """
    data = file.file.read(MAX_UPLOAD + 1)
    if not data or len(data) > MAX_UPLOAD:
        raise HTTPException(422, "文件不能为空且不能超过 8 MB")
    pdf_lines = []
    if data.startswith(b"%PDF-"):
        # PDF 电子发票：优先直接读 PDF 里的文字层，同时渲染首页作为预览图
        try:
            pdf_lines, inference_image = read_pdf(data)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except PdfiumError as exc:
            raise HTTPException(422, "无法打开 PDF，请检查文件是否损坏或加密") from exc
        media_type = "application/pdf"
    else:
        media_type, inference_image = validate_image(data)
    receipt_id = uuid4().hex
    # 用原始文件字节算 SHA-256，作为判断「重复上传同一张图」的依据
    image_hash = sha256(data).hexdigest()
    with connection() as conn:
        # BEGIN IMMEDIATE 立即获取写锁，防止并发上传在查重和插入之间互相插队
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM ledger_users WHERE id=?", (user_id,)).fetchone() is None:
            raise HTTPException(404, "找不到用户，请先创建用户名")
        # 只和当前用户自己的历史记录比较（不同用户上传同一张图互不影响）
        duplicate = conn.execute("""
            SELECT id FROM receipts WHERE user_id=? AND image_hash=?
            ORDER BY rowid LIMIT 1
        """, (user_id, image_hash)).fetchone()
        conn.execute("""
            INSERT INTO receipts(id, user_id, image, media_type, status, image_hash, duplicate_of)
            VALUES (?, ?, ?, ?, 'running', ?, ?)
        """, (receipt_id, user_id, data, media_type, image_hash, duplicate["id"] if duplicate else None))

    # 到这里写事务已经提交，数据库连接已关闭；下面漫长的 OCR 不会锁住数据库
    status, text, suggestion, error = "recognized", None, {}, None
    confidence = None
    try:
        if pdf_lines:
            # PDF 文字层直接用，不需要 OCR，也就没有置信度
            lines = pdf_lines
        else:
            lines, confidence = recognize_with_confidence(inference_image)
        text = "\n".join(lines)
        if not text.strip():
            status, error = "failed", "未识别到文字，请换一张清晰图片或手动录入"
        else:
            # 两步提取：extract 找金额/日期/商户，suggest_metadata 建议类别和币种
            suggestion = extract(lines)
            suggestion.update(suggest_metadata(lines, suggestion.get("merchant")))
    except Exception:
        # 模型出错等异常不能把 500 直接甩给前端，记录日志并标记为识别失败
        logger.exception("OCR failed for %s", receipt_id)
        status, error = "failed", "OCR 运行失败，请检查模型配置或手动录入"
    with connection() as conn:
        conn.execute("""
            UPDATE receipts SET status=?, ocr_text=?, suggestion=?, error=?, ocr_confidence=?
            WHERE id=? AND user_id=?
        """, (status, text, json.dumps(suggestion, ensure_ascii=False), error, confidence, receipt_id, user_id))
        return public(owned(conn, PUBLIC, receipt_id, user_id))


@app.get("/receipts/{receipt_id}")
def detail(receipt_id: str, user_id: Owner):
    """查看单张票据的公开字段（不含原图）。"""
    with connection() as conn:
        return public(owned(conn, PUBLIC, receipt_id, user_id))


@app.get("/receipts/{receipt_id}/image")
def image(receipt_id: str, user_id: Owner):
    """返回票据原图。PDF 不直接下发，而是渲染首页成 PNG 返回，方便浏览器 <img> 展示。"""
    with connection() as conn:
        row = owned(conn, "image, media_type", receipt_id, user_id)
    if row["media_type"] == "application/pdf":
        _, preview = read_pdf(row["image"], preview_only=True)
        return Response(preview, media_type="image/png")
    return Response(row["image"], media_type=row["media_type"])


@app.patch("/receipts/{receipt_id}")
def save(receipt_id: str, user_id: Owner, entry: Entry):
    """保存用户确认后的账目，状态置为 confirmed。

    两个前置检查：
    - 识别中的票据不能保存（避免刚保存就被 OCR 结果覆盖）；
    - 若上传时被标记为重复图片且尚未确认过，必须带上 acknowledge_duplicate=True。
    """
    with connection() as conn:
        row = owned(conn, "status, duplicate_of", receipt_id, user_id)
        if row["status"] == "running":
            raise HTTPException(409, "请等待识别结束")
        if row["duplicate_of"] and row["status"] != "confirmed" and not entry.acknowledge_duplicate:
            raise HTTPException(409, "检测到相同图片，请确认仍需入账")
        conn.execute("""
            UPDATE receipts SET status='confirmed', merchant=?, receipt_date=?,
                amount_cents=?, category=?, currency=? WHERE id=? AND user_id=?
        """, (entry.merchant, entry.receipt_date.isoformat(), entry.amount_cents,
              entry.category, entry.currency, receipt_id, user_id))
        return public(owned(conn, PUBLIC, receipt_id, user_id))


@app.delete("/receipts/{receipt_id}", status_code=204)
def delete(receipt_id: str, user_id: Owner):
    """删除票据。除了删掉记录，还要维护其他重复票据的 duplicate_of 指针。"""
    with connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = owned(conn, "status, image_hash", receipt_id, user_id)
        if row["status"] == "running":
            raise HTTPException(409, "请等待识别结束后再删除")
        conn.execute("DELETE FROM receipts WHERE id=? AND user_id=?", (receipt_id, user_id))
        # 如果还有其他票据指向被删的这条，把其中最早的一张「扶正」为新的原记录
        replacement = conn.execute("""
            SELECT id FROM receipts WHERE user_id=? AND image_hash=? ORDER BY rowid LIMIT 1
        """, (user_id, row["image_hash"])).fetchone()
        if replacement:
            conn.execute("""
                UPDATE receipts SET duplicate_of=CASE WHEN id=? THEN NULL ELSE ? END
                WHERE user_id=? AND duplicate_of=?
            """, (replacement["id"], replacement["id"], user_id, receipt_id))
    return Response(status_code=204)


@app.get("/receipts")
def history(user_id: Owner, start: date | None = None, end: date | None = None,
            category: Category | None = None):
    """历史查询：按当前用户返回票据列表，可选按起止日期和类别筛选。

    筛选条件动态拼接：只把用户实际填了值的条件加进 WHERE 子句，
    值本身用参数占位符传入，防止 SQL 注入。
    """
    if start and end and end < start:
        raise HTTPException(422, "结束日期须晚于或等于开始日期")
    conditions = ["user_id=?"]
    params = [user_id]
    for clause, value in (("receipt_date>=?", start), ("receipt_date<=?", end), ("category=?", category)):
        if value is not None:
            conditions.append(clause)
            params.append(str(value))
    with connection() as conn:
        rows = conn.execute(
            f"SELECT {PUBLIC} FROM receipts WHERE {' AND '.join(conditions)} ORDER BY created_at DESC, id",
            params,
        )
        return [public(row) for row in rows]


@app.get("/stats/monthly")
def stats(user_id: Owner, month: Annotated[str, Query(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")]):
    """月度统计：只统计 status='confirmed' 的记录，按币种和类别汇总。

    - 日期以 'YYYY-MM-DD' 文本存储，substr(receipt_date, 1, 7) 取前 7 位即年月；
    - 不同币种不能直接相加，所以 totals 按币种分开给出；
    - total_cents 只在只有一种币种时才返回总额，多币种时为 None，由前端分币种展示。
    """
    with connection() as conn:
        rows = [dict(row) for row in conn.execute("""
            SELECT currency, category, count(*) AS count, sum(amount_cents) AS amount_cents
            FROM receipts WHERE user_id=? AND status='confirmed'
                AND substr(receipt_date, 1, 7)=? GROUP BY currency, category ORDER BY currency, category
        """, (user_id, month))]
    totals = {}
    for row in rows:
        currency = row["currency"]
        totals[currency] = totals.get(currency, 0) + row["amount_cents"]
    return {"month": month, "totals": totals,
            "total_cents": next(iter(totals.values()), 0) if len(totals) <= 1 else None,
            "categories": rows}
