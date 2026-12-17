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

Owner = Annotated[str, Query(pattern=r"^[a-zA-Z0-9_-]{1,32}$")]
Category = Literal["餐饮", "购物", "交通", "其他"]
MAX_UPLOAD = 8 * 1024 * 1024
PUBLIC = """id, created_at, status, ocr_text, suggestion, error,
            merchant, receipt_date, amount_cents, category, currency, duplicate_of, ocr_confidence"""
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app):
    initialize()
    yield


app = FastAPI(title="票据识别与记账 API", lifespan=lifespan)


class Entry(BaseModel):
    merchant: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    receipt_date: date
    amount_cents: int = Field(ge=0, le=9_999_999_999, strict=True)
    category: Category
    currency: str = "CNY"
    acknowledge_duplicate: bool = False

    @field_validator("currency")
    @classmethod
    def supported_currency(cls, value):
        if value not in CURRENCIES:
            raise ValueError("不支持该币种")
        return value


class UserName(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]

    @field_validator("name")
    @classmethod
    def visible_name(cls, value):
        if any(unicodedata.category(char).startswith("C") for char in value):
            raise ValueError("用户名不能包含控制字符")
        return value


def name_key(name):
    return unicodedata.normalize("NFKC", name).casefold()


@app.get("/users")
def list_users():
    with connection() as conn:
        return [dict(row) for row in conn.execute("SELECT id, name FROM ledger_users ORDER BY rowid")]


@app.post("/users", status_code=201)
def create_user(user: UserName):
    identity = uuid4().hex
    try:
        with connection() as conn:
            conn.execute("INSERT INTO ledger_users(id, name, name_key) VALUES (?, ?, ?)",
                         (identity, user.name, name_key(user.name)))
    except IntegrityError as exc:
        raise HTTPException(409, "用户名已存在") from exc
    return {"id": identity, "name": user.name}


@app.patch("/users/{user_id}")
def rename_user(user_id: str, user: UserName):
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
    row = conn.execute(
        f"SELECT {columns} FROM receipts WHERE id=? AND user_id=?",
        (receipt_id, user_id),
    ).fetchone()
    if row is None:
        raise HTTPException(404, "找不到票据")
    return row


def public(row):
    result = dict(row)
    result["suggestion"] = json.loads(result["suggestion"] or "{}")
    return result


def validate_image(data):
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
    data = file.file.read(MAX_UPLOAD + 1)
    if not data or len(data) > MAX_UPLOAD:
        raise HTTPException(422, "文件不能为空且不能超过 8 MB")
    pdf_lines = []
    if data.startswith(b"%PDF-"):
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
    image_hash = sha256(data).hexdigest()
    with connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM ledger_users WHERE id=?", (user_id,)).fetchone() is None:
            raise HTTPException(404, "找不到用户，请先创建用户名")
        duplicate = conn.execute("""
            SELECT id FROM receipts WHERE user_id=? AND image_hash=?
            ORDER BY rowid LIMIT 1
        """, (user_id, image_hash)).fetchone()
        conn.execute("""
            INSERT INTO receipts(id, user_id, image, media_type, status, image_hash, duplicate_of)
            VALUES (?, ?, ?, ?, 'running', ?, ?)
        """, (receipt_id, user_id, data, media_type, image_hash, duplicate["id"] if duplicate else None))

    status, text, suggestion, error = "recognized", None, {}, None
    confidence = None
    try:
        if pdf_lines:
            lines = pdf_lines
        else:
            lines, confidence = recognize_with_confidence(inference_image)
        text = "\n".join(lines)
        if not text.strip():
            status, error = "failed", "未识别到文字，请换一张清晰图片或手动录入"
        else:
            suggestion = extract(lines)
            suggestion.update(suggest_metadata(lines, suggestion.get("merchant")))
    except Exception:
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
    with connection() as conn:
        return public(owned(conn, PUBLIC, receipt_id, user_id))


@app.get("/receipts/{receipt_id}/image")
def image(receipt_id: str, user_id: Owner):
    with connection() as conn:
        row = owned(conn, "image, media_type", receipt_id, user_id)
    if row["media_type"] == "application/pdf":
        _, preview = read_pdf(row["image"], preview_only=True)
        return Response(preview, media_type="image/png")
    return Response(row["image"], media_type=row["media_type"])


@app.patch("/receipts/{receipt_id}")
def save(receipt_id: str, user_id: Owner, entry: Entry):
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
    with connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = owned(conn, "status, image_hash", receipt_id, user_id)
        if row["status"] == "running":
            raise HTTPException(409, "请等待识别结束后再删除")
        conn.execute("DELETE FROM receipts WHERE id=? AND user_id=?", (receipt_id, user_id))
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
