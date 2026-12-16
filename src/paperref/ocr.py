"""仅在缺少可用文字层时，用本机的英文语言数据识别整页。"""
from __future__ import annotations

import os
import re
from pathlib import Path
from statistics import median

import pymupdf as fitz


def needs_ocr(page, blocks) -> bool:
    """识别扫描页，包括额外印有页码、短页眉或损坏文字层的页面。"""
    text = " ".join(b["text"] for b in blocks)
    if text.count("\ufffd") > max(3, len(text) * 0.1):
        return True
    bounds = page.rect * page.derotation_matrix
    # 带原生页眉的扫描页也要识别。不要因小插图或图标把文字页误判为扫描件。
    body = " ".join(b["text"] for b in blocks
                    if 0.08 < (b["y0"] + b["y1"]) / (2 * bounds.height) < 0.92)
    if len(re.findall(r"[A-Za-z]{2,}", body)) >= 8:
        return False
    area = sum((fitz.Rect(i["bbox"]) & bounds).get_area() for i in page.get_image_info())
    return area > bounds.get_area() * (0.3 if not body.strip() else 0.65)


def _language_dir(tessdata):
    if tessdata is not None:
        return Path(tessdata)
    if os.getenv("TESSDATA_PREFIX"):
        return Path(os.environ["TESSDATA_PREFIX"])
    local = Path(__file__).resolve().parents[2] / ".cache" / "tessdata"
    if (local / "eng.traineddata").is_file() or not hasattr(fitz, "get_tessdata"):
        return local
    return Path(fitz.get_tessdata() or local)


def _lines(words, page_number):
    """MuPDF 的 OCR 文本块可能横跨两栏。先按基线聚行，再按大空隙分栏。"""
    # 倾斜页的词框有时会覆盖整行的高度，甚至与下一行重叠。仅在整页
    # 普遍偏高时用字符宽度估算聚行尺度，保留原始坐标供原页定位。
    widths = [(w[2] - w[0]) / len(w[4]) for w in words if len(w[4]) >= 3]
    limit = float("inf")
    if len(widths) >= 6:
        estimate = max(1, 3 * median(widths))
        if median(w[3] - w[1] for w in words) > estimate:
            limit = estimate

    def height(w):
        return min(w[3] - w[1], limit)

    def center(w):
        return w[1] + height(w) / 2

    rows = []
    for word in sorted(words, key=center):
        if not word[4].strip():
            continue
        if rows:
            first = rows[-1][0]
            if abs(center(word) - center(first)) < max(height(first), height(word)) / 2:
                rows[-1].append(word)
                continue
        rows.append([word])

    for row in rows:
        size = max(1, median(height(w) for w in row))
        parts = []
        for word in sorted(row, key=lambda w: w[0]):
            if not parts or word[0] - parts[-1][-1][2] > 1.45 * size:
                parts.append([])
            parts[-1].append(word)
        for part in parts:
            yield dict(x0=part[0][0], y0=min(w[1] for w in part),
                       x1=part[-1][2], y1=max(w[3] for w in part),
                       text=" ".join(w[4] for w in part), page=page_number,
                       size=size, bold=False, ocr=True)


def _read_words(page, directory, dpi):
    tp = page.get_textpage_ocr(language="eng", dpi=dpi, full=True, tessdata=str(directory))
    words = tp.extractWORDS()
    if page.rotation:
        # OCR 按显示方向读图，但返回的是未旋转坐标。恢复显示坐标再分栏。
        matrix = page.rotation_matrix
        words = [(*tuple(fitz.Rect(w[:4]) * matrix), w[4]) for w in words]
    return words


def _word_quality(words):
    # 英文词数和比例仅用于比较候选结果，不代表 OCR 置信度。
    normal = sum(bool(re.fullmatch(r"[('\"“]*[A-Za-z]{3,}[.,:;!?'”)]*", w[4])) for w in words)
    return normal, normal / max(1, len(words))


def _retry_words(page, directory, dpi, max_dpi):
    """只重试一次。优先纠正旋转元数据，否则改用另一种有界的渲染分辨率。"""
    angle = page.rotation
    if angle:
        try:
            page.set_rotation(0)
            return _read_words(page, directory, dpi)
        finally:
            page.set_rotation(angle)
    retry_dpi = min(400, max_dpi)
    if retry_dpi == dpi:
        retry_dpi = max(1, dpi * 3 // 4)
    return _read_words(page, directory, retry_dpi) if retry_dpi != dpi else []


def recognize(page, tessdata=None):
    """返回单行文本块和用户可见的失败原因。原图始终由抽取层保留。"""
    warning = ""
    try:
        directory = _language_dir(tessdata)
        if not (directory / "eng.traineddata").is_file():
            return [], "缺少英文 OCR 数据 eng.traineddata，请查看原页。"
        # 标准 A4 约 8 百万像素。超大页面需在生成 OCR 位图前限制分辨率。
        max_dpi = int(4200 * 72 / max(page.rect.width, page.rect.height))
        dpi = min(250, max_dpi)
        if dpi < 1:
            return [], "页面尺寸过大，已跳过 OCR。"
        words = _read_words(page, directory, dpi)
        count, ratio = _word_quality(words)
        if ratio < 0.45:
            try:
                alternative = _retry_words(page, directory, dpi, max_dpi)
            except (OSError, RuntimeError, ValueError) as exc:
                warning = f"OCR 重试失败（{type(exc).__name__}），请核对原页。"
            else:
                other_count, other_ratio = _word_quality(alternative)
                # 少量单词很容易获得很高的比例，不足以替代首轮正文。
                if (other_count >= max(6, count / 2) and other_ratio >= 0.45
                        and other_count * other_ratio > count * ratio):
                    words, ratio = alternative, other_ratio
        if words and ratio < 0.15:
            return [], warning or "OCR 未得到可靠的英文正文，请检查扫描方向或查看原页。"
        if words and ratio < 0.45 and not warning:
            warning = "OCR 识别的英文比例偏低，请核对原页。"
        lines = list(_lines(words, page.number + 1))
    except (OSError, RuntimeError, ValueError) as exc:
        return [], f"英文 OCR 失败（{type(exc).__name__}），请检查语言包或查看原页。"
    if not lines:
        return [], warning or "OCR 未识别出文字，请查看原页。"
    return lines, warning


def join_lines(lines):
    """按阅读顺序合并 OCR 行，遇到换栏、空行、缩进或标题时另起一段。"""
    result = []
    prev = None
    for line in lines:
        s = line["size"]
        if (prev and 0.7 * s < prev["size"] < 1.4 * s
                and 0.4 * s < line["y0"] - prev["y0"] < 2.1 * s
                and abs(line["x0"] - prev["x0"]) < 1.3 * s
                and len(prev["text"].split()) > 2
                and not (prev["text"].endswith((".", "!", "?"))
                         and (line["x0"] - prev["x0"] > 0.6 * s
                              or result[-1]["x1"] - prev["x1"] > 2 * s))):
            block = result[-1]
            block["text"] += "\n" + line["text"]
            block["x0"] = min(block["x0"], line["x0"])
            block["x1"] = max(block["x1"], line["x1"])
            block["y1"] = line["y1"]
        else:
            result.append(line.copy())
        prev = line
    return result
