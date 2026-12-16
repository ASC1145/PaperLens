"""HTML 渲染模块：基于 Jinja2 模板生成最终页面。

采用固定模板而非由模型生成 HTML 的原因：
    * 版式只维护一份，调整样式无需重新调用模型（节省约 3.3k 输出 token）。
    * 所有插入内容经 Jinja2 自动转义与 markup 模块的片段回填，
      不存在标签错配问题。
    * 输出结构与模板一一对应，出现问题可精确定位到模板行。
"""
from __future__ import annotations

import base64
import csv
import io
import re
from collections import defaultdict
from pathlib import Path
from typing import Dict, List

from jinja2 import Environment, FileSystemLoader, select_autoescape

from .markup import render_paragraph
from .schema import PaperDoc, ParaAnnotation, Paragraph, RunStats, Skeleton

TEMPLATE_DIR = Path(__file__).resolve().parents[2] / "templates"
RASTER_DATA = re.compile(r"data:image/(?:jpeg|png);base64,[A-Za-z0-9+/]+={0,2}")
VISUAL_LABELS = {"figure": "插图", "table": "表格", "formula": "公式"}
FORMULA_PREFIX = re.compile(r"^[\s\x00-\x1f\ufeff\u200b]*[=+\-@＝＋－＠]")
SIGNED_NUMBER = re.compile(r"[+-](?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?%?")

# 批注维度定义：(维度 key, 中文名称, 样式类名)
DIMS = [
    ("thesis", "核心论点", "thesis"),
    ("concept", "关键概念", "term"),
    ("evidence", "实证证据", "evidence"),
    ("concession", "让步 / 反驳", "concession"),
    ("method", "方法论说明", "method"),
]


def _spreadsheet_cell(value: str) -> str:
    """导出时将可能被电子表格执行的内容标为文本，保留带符号的数值。"""
    if FORMULA_PREFIX.match(value) and not SIGNED_NUMBER.fullmatch(value.strip()):
        return "'" + value
    return value


def _table_export(cells: List[List[str]]) -> dict:
    """在本地生成可直接粘贴的 TSV 和带 UTF-8 BOM 的 CSV 下载内容。"""
    rows = [[_spreadsheet_cell(cell) for cell in row] for row in cells]
    # HTML 文件在 Windows 写出时会自动转换换行，文本域中只保留 LF。
    tsv = io.StringIO(newline=None)
    csv_file = io.StringIO(newline="")
    csv.writer(tsv, delimiter="\t").writerows(rows)
    csv.writer(csv_file).writerows(rows)
    return {
        "tsv": tsv.getvalue().removesuffix("\n"),
        "csv": base64.b64encode(csv_file.getvalue().encode("utf-8-sig")).decode("ascii"),
    }


def _env() -> Environment:
    """构建 Jinja2 环境：启用自动转义与空白控制。"""
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATE_DIR)),
        autoescape=select_autoescape(["html", "xml", "html.j2"]),
        trim_blocks=True, lstrip_blocks=True,
    )
    env.filters["num2"] = lambda s: f"{int(s):02d}"
    env.filters["table_export"] = _table_export
    env.tests["raster_data"] = RASTER_DATA.fullmatch
    return env


def render_html(doc: PaperDoc, paras: List[Paragraph], sk: Skeleton,
                annos: Dict[str, ParaAnnotation], stats: RunStats,
                course: str = "") -> str:
    """渲染完整的批注页面。

    Args:
        doc: 结构化论文文档。
        paras: 参与渲染的段落列表。
        sk: 全局论证骨架。
        annos: {段落 id: 批注} 映射；缺失批注的段落按空批注渲染。
        stats: 运行统计，展示于页脚。
        course: 课程信息，展示于页头。

    Returns:
        完整的单文件 HTML 字符串。
    """
    # 全文模式保留没有正文的页面。截取部分段落时只嵌入相关页，包括跨页续段。
    pages_by_id = {p.id: range(p.page, max(p.page, p.end_page) + 1) for p in paras}
    text_pages = {n for pages in pages_by_id.values() for n in pages}
    limited = len(paras) < len(doc.paragraphs)
    previews = {v.page: v for v in doc.previews if not limited or v.page in text_pages}
    ocr_pages = {n for n, v in previews.items() if v.ocr}
    visuals = defaultdict(list)
    page_data = defaultdict(list)
    sequence = defaultdict(int)
    for v in doc.visuals:
        if limited and (v.page not in text_pages or (v.anchor_id and v.anchor_id not in pages_by_id)):
            continue
        sequence[v.page, v.kind] += 1
        item = (v, sequence[v.page, v.kind])
        if v.anchor_id in pages_by_id:
            visuals[v.anchor_id, v.before].append(item)
        elif v.page in previews and (v.cells or v.latex):
            # 纯图页没有段落锚点，直接在原页下展示可复用内容。
            page_data[v.page].append(item)

    units = []
    # 记录各章节首段，用于插入章节导语
    first_of_section = {}
    for p in paras:
        first_of_section.setdefault(p.section, p.id)

    # 子章节归并到一级章节：导航只展示一级章节，正文内以子标题区分
    top_of = {sec.slug: (sec.slug if sec.level == 1 else (sec.parent or sec.slug))
              for sec in doc.sections}

    for i, p in enumerate(paras):
        anno = annos.get(p.id) or ParaAnnotation(id=p.id)
        body_html, _ = render_paragraph(p.text, anno.highlights)
        ch_slug = top_of.get(p.section, p.section)
        sub_start = (first_of_section.get(p.section) == p.id and p.section != ch_slug)
        units.append({
            "id": p.id,
            "pages": pages_by_id[p.id],
            "ocr": any(n in ocr_pages for n in pages_by_id[p.id]),
            "before": visuals.get((p.id, True), []),
            "after": visuals.get((p.id, False), []),
            "section": p.section,
            "section_title": p.section_title,
            "chapter": ch_slug,
            "subhead": (sk.sections_zh.get(p.section) or p.section_title) if sub_start else "",
            "subhead_en": p.section_title if sub_start else "",
            "is_section_start": first_of_section.get(p.section) == p.id,
            "order": i + 1,
            "en_html": body_html,
            "zh": anno.zh,
            "lede": anno.section_lede or "",
            "note": anno.note,
            "supports": anno.supports,
            "highlights": anno.highlights,
        })

    chapters = []
    for sec in doc.sections:
        if sec.level != 1:
            continue
        ids = [u["id"] for u in units if u["chapter"] == sec.slug]
        if not ids:
            continue
        fallback = {"front": "摘要", "back-matter": "附录"}.get(sec.slug, sec.title)
        chapters.append({
            "slug": sec.slug, "title": sec.title,
            "title_zh": sk.sections_zh.get(sec.slug) or fallback,
            "num": len(chapters), "count": len(ids),
            "lede": next((u["lede"] for u in units
                          if u["id"] == ids[0] and u["lede"]), ""),
        })

    tpl = _env().get_template("page.html.j2")
    return tpl.render(
        doc=doc, chapters=chapters, units=units, dims=DIMS,
        previews=previews, text_pages=text_pages, ocr_pages=ocr_pages,
        visual_labels=VISUAL_LABELS, page_data=page_data,
        sk=sk, stats=stats, course=course,
        total=stats.completion_tokens,
    )
