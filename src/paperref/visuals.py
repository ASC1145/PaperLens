"""从 PDF 页面直接截取图、表和独立公式，保留字体、图层和矢量线条。"""
from __future__ import annotations

import base64
import re
import warnings
from typing import Iterable

import pymupdf as fitz

from .formula import formula_latex, formula_lines
from .schema import Visual


def image_uri(page: fitz.Page, *, clip=None, dpi=120) -> str:
    """将原页或未旋转坐标系中的局部区域渲染为可内嵌的图片。"""
    # get_pixmap 的裁剪坐标随页面旋转，文本、图片和矢量路径的坐标则不旋转。
    area = page.rect if clip is None else (fitz.Rect(clip) * page.rotation_matrix) & page.rect
    if area.is_empty or area.is_infinite:
        raise ValueError("裁剪区域超出页面")
    # 直接限制渲染比例，避免先为超大海报分配原尺寸位图。
    scale = min(dpi / 72, 2400 / max(area.width, area.height))
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=area)
    if clip is not None and pix.width * pix.height < 900_000:
        # 小幅图表与公式保留无损像素，尤其是小数点、细线和上下标。
        fmt, data = "png", pix.tobytes("png")
    else:
        fmt, data = "jpeg", pix.tobytes("jpeg", jpg_quality=88)
        if clip is None:
            # 文字页和单色图有时用无损 PNG 反而更小。不降低原有预览分辨率或 JPEG 品质。
            png = pix.tobytes("png")
            if len(png) <= len(data):
                fmt, data = "png", png
    return f"data:image/{fmt};base64," + base64.b64encode(data).decode("ascii")


def _box(b: dict) -> fitz.Rect:
    return fitz.Rect(b["x0"], b["y0"], b["x1"], b["y1"])


def _aligned_tables(blocks: list[dict], page_width: float) -> Iterable[fitz.Rect]:
    """无竖线的三线表或无框表：找同一栏连续对齐的多单元格行。"""
    # PyMuPDF 常把同一基线、间距较大的单元格切成多行，合在一个矮文本块内。
    rows = []
    for b in blocks:
        rect = _box(b)
        cells = b["text"].splitlines()
        # 横跨两栏且只有两段文字时很可能只是并排的两句正文。
        if (len(cells) >= 2 and rect.height <= b["size"] * 1.8
                and rect.width >= 65 and all(len(c) <= 45 for c in cells)
                and (len(cells) > 2 or rect.width < page_width * 0.6)):
            numeric = any(re.match(r"^[±~<>≤≥+\-]?\s*\d", cell) for cell in cells[1:])
            rows.append((rect, numeric))
    # 分开累积左右栏，避免正文中同高度的两行被当成跨栏表格。
    groups = []
    for rect, numeric in sorted(rows, key=lambda row: row[0].y0):
        for group in reversed(groups):
            prev = group[-1][0]
            if (abs(prev.x0 - rect.x0) < 12 and rect.y0 > prev.y0
                    and rect.y0 - prev.y1 <= 1.5 * prev.height):
                group.append((rect, numeric))
                break
        else:
            groups.append([(rect, numeric)])
    for group in groups:
        if len(group) >= 3 and sum(numeric for _, numeric in group) >= 2:
            area = fitz.Rect()
            for row, _ in group:
                area |= row
            yield area


_OPERATOR = re.compile(r"[=≈≡≠≤≥∑∏∫√∝∂∞±×÷^]|[a-z0-9)]\s*[+<>*/]\s*[\w(]", re.I)
_CAPTION = re.compile(r"^(?:fig(?:ure)?\.?|table)\s*\d", re.I)
_FUNCTION = re.compile(r"\b(?:sin|cos|tan|exp|log|ln|lim|arg|min|max|sum|sqrt|softmax)\b", re.I)
# 叠放分式/求和式的文字层常被拆成落单运算符与分子分母碎片。
_STACK_OP = re.compile(r"^[=≈≡≠≤≥±×÷∑∏∫√∝∂+−\-]$")
_EQ_NUM = re.compile(r"^\(\d{1,3}\)$")


def _text_lines(page: fitz.Page) -> Iterable[tuple[str, fitz.Rect, tuple]]:
    """同一块可能包含左右栏各自的公式，也可能同时包含坐标轴标签和图注。"""
    flags = fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES
    for b in page.get_text("dict", flags=flags)["blocks"]:
        for line in b.get("lines", ()):
            text = "".join(s["text"] for s in line["spans"]).strip()
            if text:
                yield text, fitz.Rect(line["bbox"]), line["dir"]


def _aligned_cells(lines) -> list[list[str]]:
    """无框表格以实际基线和水平位置排序，不猜测缺失单元格的位置。"""
    rows = []
    for text, box in sorted(lines, key=lambda item: item[1].y0):
        if not rows or box.y0 - rows[-1][0][1].y0 > box.height * 0.4:
            rows.append([])
        rows[-1].append((text, box))
    if len(rows) < 3 or len(rows[0]) < 2 or any(len(r) != len(rows[0]) for r in rows):
        return []
    for row in rows:
        row.sort(key=lambda item: item[1].x0)
        if any(a[1].x1 >= b[1].x0 for a, b in zip(row, row[1:])):
            return []
    # 每列至少有一条对齐线，允许数值右对齐或表头居中。
    for col in zip(*rows):
        boxes = [box for _, box in col]
        if max(box.x0 for box in boxes) > min(box.x1 for box in boxes):
            return []
    return [[text for text, _ in row] for row in rows]


def _table_cells(area, lines, grid, rotation) -> list[list[str]]:
    """只导出结构明确的文字表格。合并格、方向混杂或缺字时保留截图。"""
    inside = [(text, box, direction) for text, box, direction in lines
              if fitz.Point((box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2) in area]
    directions = {direction for _, _, direction in inside}
    if len(directions) != 1:
        return []
    angles = {(1, 0): 0, (0, -1): 90, (-1, 0): 180, (0, 1): 270}
    angle = angles.get(directions.pop())
    if angle is None:
        return []
    if grid is None:
        if angle != 0:
            return []
        rows = _aligned_cells([(text, box) for text, box, _ in inside])
    else:
        # 网格按显示方向返回，文字方向相对未旋转的页面。将矩阵转回文字的阅读方向。
        rows = grid.extract()
        if len(rows) != grid.row_count or any(len(r) != grid.col_count for r in rows):
            return []
        for _ in range((rotation - angle) % 360 // 90):
            rows = [list(col) for col in zip(*rows)][::-1]
    if any(cell is None or "\ufffd" in cell for row in rows for cell in row):
        return []
    if not rows or any(not any(cell.strip() for cell in row) for row in rows):
        return []
    return rows


def _formulas(lines: list[tuple[str, fitz.Rect]]) -> Iterable[fitz.Rect]:
    """只识别独立的数学行。保留邻近的上下标，拒绝含行内公式的普通句子。"""
    fragments = []
    equations = []
    seeds = []
    for text, rect in lines:
        if _STACK_OP.match(text):
            seeds.append(rect)
        # 多个普通单词通常说明这是正文或页眉，例如 "We set x = 0."。
        words = re.findall(r"[A-Za-z]{2,}", _FUNCTION.sub("", text))
        # PDF 文字层可能将两个带下标的变量连成 xi = a+bj。
        paired = (len(words) == 2 and all(len(w) == 2 for w in words)
                  and re.match(r"[A-Za-z]{2}\s*[=≈≡≠≤≥]", text))
        if (len(text) > 150 or re.search(r"(?i)https?://|@|\b(?:doi|vol)\b|10\.\d{4,}/", text)
                or (len(words) > 1 and not paired) or (words and len(words[0]) >= 6)):
            continue
        if _OPERATOR.search(text) and len(text) >= 3:
            # 左式与右侧的分式有时被拆成几个独立的行框。
            for other in equations:
                if rect.intersects(other + (-6, 0, 6, 0)):
                    other.include_rect(rect)
                    break
            else:
                equations.append(rect)
        elif len(text) <= 12:
            fragments.append(rect)
    for rect in equations:
        vicinity = rect + (-6, -5, 6, 5)
        for piece in fragments:
            if piece.intersects(vicinity):
                rect |= piece
        yield rect
    # 叠放分式/求和式：以落单运算符为种子，聚合邻近的分子分母碎片与编号。
    clusters = []
    for rect in sorted(seeds, key=lambda r: (r.x0, r.y0)):
        for other in clusters:
            if rect.intersects(other + (-30, -12, 30, 12)):
                other.include_rect(rect)
                break
        else:
            clusters.append(fitz.Rect(rect))
    for cluster in clusters:
        top, bot = cluster.y0 - 10, cluster.y1 + 10
        horiz = cluster + (-35, 0, 35, 0)
        region = fitz.Rect(cluster)
        pieces = 0
        for text, rect in lines:
            if rect.y1 < top or rect.y0 > bot:
                continue
            is_num = bool(_EQ_NUM.match(text))
            if not (is_num or len(text) <= 12):
                continue
            # 编号右对齐远离公式主体，只按垂直带收纳；其余碎片须水平邻近。
            if not (is_num or rect.intersects(horiz)):
                continue
            region |= rect
            if not _STACK_OP.match(text):
                pieces += 1
        # 至少两个非运算符碎片（分子/分母/编号）才确认是分式，避免落单符号误报。
        if pieces >= 2:
            yield region


def _figure_box(area: fitz.Rect, bounds: fitz.Rect,
                lines: list[tuple[str, fitz.Rect]]) -> fitz.Rect | None:
    """排除页眉徽标、整页扫描图、装饰边框，纳入紧邻图形的轴标。"""
    area = area & bounds
    if (area.width < 50 or area.height < 32 or abs(area) < 2800
            or abs(area) > 0.75 * abs(bounds)
            or area.y1 < 0.09 * bounds.height or area.y0 > 0.91 * bounds.height):
        return None
    vicinity = area + (-15, -8, 12, 12)
    words = 0
    for text, box in lines:
        if not box.intersects(vicinity):
            continue
        # 带底色或边框的摘要、重点段落不应被截图替换。
        if box in area and len(text.split()) >= 6 and re.search(r"[.!?](?:\s|$)", text):
            return None
        if box in area and len(text) > 30:
            words += len(text.split())
            if words > 20:
                return None
        if len(text) <= 30 and box.width <= area.width and box.height <= 24:
            area |= box
    return area


def detect_visuals(page: fitz.Page, blocks: list[dict]) -> list[Visual]:
    """先定位表格，再找图和独立公式。重叠的表格线、图中公式只呈现一次。"""
    bounds = page.rect * page.derotation_matrix
    drawings = page.get_drawings()
    candidates = []
    # 路径聚类和表格网格求交可能随路径数呈平方增长。极密集矢量页保留原页。
    segments = sum(len(path["items"]) for path in drawings)
    if 0 < len(drawings) <= 2000:
        if blocks and 3 <= segments <= 4000:
            found = page.find_tables()
            # find_tables 使用旋转后的页面坐标，与普通文本块统一。
            if found is None:
                warnings.warn(f"第 {page.number + 1} 页表格检测失败，请查看原页。",
                              RuntimeWarning, stacklevel=2)
            else:
                for table in found.tables:
                    if table.row_count >= 2 and table.col_count >= 2:
                        area = fitz.Rect(table.bbox) * page.derotation_matrix
                        candidates.append(("table", area, table))
        vectors = page.cluster_drawings(clip=bounds, drawings=drawings,
                                        x_tolerance=15, y_tolerance=8)
    else:
        vectors = []
    candidates.extend(("table", box, None) for box in _aligned_tables(blocks, bounds.width))
    images = [fitz.Rect(info["bbox"]) for info in page.get_image_info()]
    native_lines = (list(_text_lines(page)) if images or vectors or candidates
                    or any(_OPERATOR.search(b["text"]) for b in blocks) else [])
    lines = [(text, box) for text, box, _ in native_lines if not _CAPTION.match(text)]
    # 面积统一用内置 abs(rect)：PyMuPDF 1.25 起移除了 Rect.get_area()，
    # abs() 在新旧版本中均可用，无需按版本分支。
    for box in sorted(images + vectors, key=lambda r: -abs(r)):
        area = _figure_box(box, bounds, lines)
        if area is not None:
            candidates.append(("figure", area, None))
    candidates.extend(("formula", box, None) for box in _formulas(lines))

    kept = []
    for kind, area, grid in candidates:
        area = area & bounds
        if area.is_empty or any(abs(area & other) >= 0.65 * min(
                abs(area), abs(other)) for _, other, _ in kept):
            continue
        kept.append((kind, area, grid))

    result = []
    math_lines = None
    for kind, area, grid in sorted(kept, key=lambda item: (item[1].y0, item[1].x0)):
        # 仅为截图添加留白，原始位置仍用于段落匹配和正文去重。
        margin = 6 if kind == "formula" else 3
        clip = (area + (-margin, -3, margin, 3)) & bounds
        src = image_uri(page, clip=clip, dpi=240 if kind == "formula" else 180)
        visual = Visual(page=page.number + 1, kind=kind, bbox=list(area), src=src)
        try:
            if kind == "table":
                visual.cells = _table_cells(area, native_lines, grid, page.rotation)
            elif kind == "formula":
                if math_lines is None:
                    math_lines = formula_lines(page)
                visual.latex = formula_latex(area, drawings, math_lines)
        except (ValueError, RuntimeError, OSError) as exc:
            warnings.warn(f"第 {visual.page} 页{kind} 提取失败（{type(exc).__name__}），已保留截图。",
                          RuntimeWarning, stacklevel=2)
        result.append(visual)
    return result
