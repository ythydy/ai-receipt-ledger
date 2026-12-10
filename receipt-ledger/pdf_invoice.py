"""Render and read single-page PDF invoices."""
from contextlib import closing
from io import BytesIO
from threading import Lock

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_raw

# PDFium requires calls to be serialized, including document cleanup.
_pdf_lock = Lock()


def text_rows(page):
    """Recover visual reading order from PDFs that store labels separately from values."""
    characters = []
    with closing(page.get_textpage()) as text:
        for index in range(text.count_chars()):
            char = chr(pdfium_raw.FPDFText_GetUnicode(text, index))
            if not char.strip():
                continue
            left, bottom, right, top = text.get_charbox(index, loose=True)
            characters.append(((top + bottom) / 2, left, right, char))

    rows = []
    for height, left, right, char in sorted(characters, reverse=True):
        if not rows or rows[-1][0] - height > 3:
            rows.append((height, []))
        rows[-1][1].append((left, right, char))

    lines = []
    for _, row in rows:
        pieces = []
        last_right = None
        for left, right, char in sorted(row):
            if last_right is not None and left - last_right > 2:
                pieces.append(" ")
            pieces.append(char)
            last_right = right
        lines.append("".join(pieces))
    return lines


def read_pdf(data, *, preview_only=False):
    """Return text lines and PNG preview bytes."""
    with _pdf_lock, pdfium.PdfDocument(data) as document:
        if len(document) != 1:
            raise ValueError("请上传单页电子发票 PDF")
        with closing(document[0]) as page:
            width, height = page.get_size()
            if min(width, height) <= 0:
                raise ValueError("PDF 页面尺寸无效")
            scale = min(3, 2200 / max(width, height))
            with closing(page.render(scale=scale)) as bitmap:
                output = BytesIO()
                bitmap.to_pil().save(output, format="PNG")
            return ([] if preview_only else text_rows(page)), output.getvalue()
