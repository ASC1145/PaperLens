"""HTML 渲染模块：基于 Jinja2 模板生成最终页面。

采用固定模板而非由模型生成 HTML 的原因：
    * 版式只维护一份，调整样式无需重新调用模型（节省约 3.3k 输出 token）。
    * 所有插入内容经 Jinja2 自动转义与 markup 模块的片段回填，
      不存在标签错配问题。
    * 输出结构与模板一一对应，出现问题可精确定位到模板行。
"""
from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional

from jinja2 import Environment, FileSystemLoader, select_autoescape

from .markup import render_paragraph
from .schema import PaperDoc, ParaAnnotation, Paragraph, RunStats, Skeleton

TEMPLATE_DIR = Path(__file__).resolve().parents[2] / "templates"

# 批注维度定义：(维度 key, 中文名称, 样式类名)
DIMS = [
    ("thesis", "核心论点", "thesis"),
    ("concept", "关键概念", "term"),
    ("evidence", "实证证据", "evidence"),
    ("concession", "让步 / 反驳", "concession"),
    ("method", "方法论说明", "method"),
]


def _env() -> Environment:
    """构建 Jinja2 环境：启用自动转义与空白控制。"""
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATE_DIR)),
        autoescape=select_autoescape(["html", "xml"]),
        trim_blocks=True, lstrip_blocks=True,
    )
    env.filters["num2"] = lambda s: f"{int(s):02d}"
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
            "page": p.page,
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
            "hl_count": len(anno.highlights),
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
        sk=sk, stats=stats, course=course,
        total=stats.completion_tokens,
    )