"""读取单页电子发票 PDF：提取文字层（不经过 OCR），并渲染首页预览图。

电子发票 PDF 里通常自带文字层，直接读比 OCR 更准更快。
使用 pypdfium2（Google PDFium 的 Python 绑定）打开文档。
"""
from contextlib import closing
from io import BytesIO
from threading import Lock

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_raw

# PDFium 底层库不是线程安全的，FastAPI 会在多线程里调用接口，所以用锁串行化
_pdf_lock = Lock()


def text_rows(page):
    """从 PDF 页面文字层还原按行排列的文本。

    难点：PDF 只记录每个字符的坐标，不记录「行」。有些发票把「标签」和「值」
    存在不同的文本对象里，直接按对象读取会顺序错乱。这里按坐标自己重组：
    1. 取出每个非空白字符及其中心纵坐标、左右横坐标；
    2. 纵坐标相近（相差不超过 3）的字符归为同一行，行按从上到下排序；
    3. 行内字符按横坐标从左到右排序，间隙大于 2 时补一个空格，
       让「应收金额」和「64.90」之间保持分隔，方便后续提取规则识别。
    """
    characters = []
    with closing(page.get_textpage()) as text:
        for index in range(text.count_chars()):
            char = chr(pdfium_raw.FPDFText_GetUnicode(text, index))
            if not char.strip():
                continue
            left, bottom, right, top = text.get_charbox(index, loose=True)
            # PDF 坐标系原点在左下角，纵坐标越大越靠上，所以取 top/bottom 的平均作为行中心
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
    """读取 PDF，返回 (文字行列表, 首页 PNG 字节)。

    - 只支持单页 PDF，页数不对或尺寸非法时抛出 ValueError；
    - preview_only=True 时只渲染预览图、不解析文字（用于展示已保存的 PDF 票据）；
    - 渲染倍率最大 3 倍，同时限制长边不超过 2200 像素，兼顾清晰度和内存占用。
    """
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
