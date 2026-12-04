"""PDF 解析模块（Pass 0）：将论文 PDF 转换为结构化段落数据。

本模块为纯确定性实现，不调用任何模型。主要解决三类问题：

1. 双栏阅读顺序还原：PyMuPDF 的文本块按几何位置排布，直接按纵坐标
   排序会导致左右栏交错。此处采用「通栏块分带、带内先左栏后右栏」
   的策略还原正确阅读顺序。
2. 噪声过滤：封面、版权信息、页眉页脚、参考文献等通过正则规则过滤，
   策略上宁可漏留、不可误删正文。
3. 标题识别：综合数字编号、字号偏大、短行三个特征判定章节标题。
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Sequence, Tuple

import fitz  # PyMuPDF

from .schema import PaperDoc, Paragraph, Section

# --------------------------------------------------------------------------- #
# 正则规则
# --------------------------------------------------------------------------- #
CUT_SECTIONS = re.compile(
    r"^\s*(?:\d{1,2}\.?\s*)?(references|bibliography|acknowledg(e)?ments?|"
    r"参考文献|致谢)\s*$", re.I
)
HEADING_WORD = re.compile(
    r"^(abstract|introduction|background|related work|methods?|"
    r"materials and methods|results?|discussion|conclusions?|experiments?|"
    r"limitations?|future work)\b", re.I
)
JUNK_HEADING = re.compile(
    r"(©|copyright|printed in the uk|publishing ltd|all rights reserved|"
    r"open access|to cite this article|view the article|downloaded from|"
    r"terms and conditions|creative commons|content from this work)", re.I
)
COVER_JUNK = re.compile(
    r"^\s*(paper\s*[•·]\s*open access|to cite this article|view the article online|"
    r"for more information|https?://|©|downloaded from|content from this work|"
    r"journal of |this content was downloaded|"
    r"edited by|reviewed by|\*?correspondence|specialty section|"
    r"citation\b|copyright\b)", re.I
)
FOOTER = re.compile(r"^\s*(\d{1,3}|[ivxlcdm]{1,6})\s*$", re.I)
RUNNING_HEAD = re.compile(
    r"(journal of|proceedings|vol\.?\s*\d|doi|issn|©|received|accepted|"
    r"^\S+ \S+ and \S+ \S+$)", re.I)          # 作者行页眉，如 "V Jayaram and A Barachant"
RUNNING_HEAD_URL = re.compile(
    r"(doi\.org|www\.nature\.com|\(\d{4}\)\s*\d+:\d+)", re.I)  # 通栏页眉（含 URL / 卷期页码）
KEYWORDS = re.compile(r"^\s*(keywords?|index terms)\s*[:\-]", re.I)
BACK_MATTER = re.compile(
    r"^(author contributions|funding|conflicts? of interest|competing interests|"
    r"publisher'?s note|supplementary material|data availability|ethics statement|"
    r"additional information)", re.I
)
# 期刊首页的栏目/标识标签（如 Nature 系的 Data Descriptor、OPEN），不是章节标题
CATEGORY_LABEL = re.compile(
    r"^\s*(data descriptor|article|review|perspective|comment|analysis|resource|"
    r"brief communication|matters arising|correspondence|editorial|open)\s*$", re.I
)
LICENSE_JUNK = re.compile(
    r"(original content from this work|creative commons attribution|"
    r"any further distribution|must obtain permission|© \d{4})", re.I)

COL_SPLIT = 0.5          # 栏分界位置（相对版面宽度的比例）
FULLWIDTH = 0.62         # 块宽超过版面该比例时视为通栏块


# --------------------------------------------------------------------------- #
# 版面还原
# --------------------------------------------------------------------------- #
Block = Dict[str, object]


def _line_text(ln: dict) -> str:
    return "".join(sp["text"] for sp in ln["spans"]).strip()


def _mk_block(lines: List[dict], page: "fitz.Page") -> Optional[Block]:
    """由若干文本行构造块；记录最大字号与是否整体加粗。"""
    spans = [sp for ln in lines for sp in ln["spans"] if sp["text"].strip()]
    text = "\n".join(_line_text(ln) for ln in lines).strip()
    if not text or not spans:
        return None
    return {
        "x0": min(ln["bbox"][0] for ln in lines),
        "y0": min(ln["bbox"][1] for ln in lines),
        "x1": max(ln["bbox"][2] for ln in lines),
        "y1": max(ln["bbox"][3] for ln in lines),
        "text": text,
        "size": max(sp["size"] for sp in spans),
        "bold": all((sp["flags"] & 16) or "Bold" in sp["font"] for sp in spans),
        "page": page.number + 1,
    }


def _page_blocks(page: "fitz.Page") -> List[Block]:
    """提取单页的文本块，附带坐标、字号、加粗与页码信息。

    Nature 系等期刊的章节标题与正文同块（标题为首行加粗、字号略大），
    此处将这类首行拆为独立块，否则标题永远无法被识别。
    """
    out = []
    for b in page.get_text("dict")["blocks"]:
        if b.get("type") != 0:
            continue
        lines = b["lines"]
        if len(lines) > 1:
            fl = lines[0]
            fsp = [sp for sp in fl["spans"] if sp["text"].strip()]
            rest = [sp["size"] for ln in lines[1:]
                    for sp in ln["spans"] if sp["text"].strip()]
            ft = _line_text(fl)
            # 首行整体加粗、短行、且字号大于块内其余行 → 标题行
            # （字号大于其余行可排除论文大标题与表格表头这类同字号块）
            if (fsp and rest and ft and len(ft) <= 60 and len(ft.split()) <= 9
                    and all((sp["flags"] & 16) or "Bold" in sp["font"] for sp in fsp)
                    and max(sp["size"] for sp in fsp) > max(rest)):
                hb = _mk_block([fl], page)
                rb = _mk_block(lines[1:], page)
                if hb and rb:
                    # 让标题行在阅读顺序排序中紧贴其正文块，避免被分带/分栏拆散
                    hb["y0"] = float(rb["y0"]) - 0.5
                    hb["y1"] = float(rb["y0"])
                    rb["rem"] = True
                if hb:
                    out.append(hb)
                if rb:
                    out.append(rb)
                continue
        blk = _mk_block(lines, page)
        if blk:
            out.append(blk)
    return out


def _reading_order(blocks: List[Block], page_w: float) -> List[Block]:
    """还原页面阅读顺序：通栏块分带，带内先左栏后右栏。

    单栏页或窄块不足以构成双栏时，退化为按纵坐标排序。
    """
    if not blocks:
        return []
    x0 = min(b["x0"] for b in blocks)
    x1 = max(b["x1"] for b in blocks)
    content_w = max(x1 - x0, 1.0)

    wide = [b for b in blocks if (b["x1"] - b["x0"]) > content_w * FULLWIDTH]
    narrow = [b for b in blocks if b not in wide]

    if len(narrow) < 6:                       # 窄块过少，视为单栏页
        return sorted(blocks, key=lambda b: (round(b["y0"] / 6), b["x0"]))

    # 依据窄块的横向中心分布判断是否确为双栏
    centers = sorted((b["x0"] + b["x1"]) / 2 for b in narrow)
    mid = (x0 + x1) / 2
    left = [b for b in narrow if (b["x0"] + b["x1"]) / 2 < mid]
    right = [b for b in narrow if (b["x0"] + b["x1"]) / 2 >= mid]
    if min(len(left), len(right)) < 3:
        return sorted(blocks, key=lambda b: (round(b["y0"] / 6), b["x0"]))

    # 以通栏块的纵坐标作为横向条带的分界
    cuts = sorted(b["y0"] for b in wide)
    def band_idx(b) -> int:
        return sum(1 for c in cuts if c < b["y0"] - 2)

    ordered: List[Block] = []
    wide_by_band: Dict[int, List[Block]] = {}
    for b in wide:
        wide_by_band.setdefault(band_idx(b), []).append(b)

    n_bands = max(band_idx(b) for b in blocks) + 1
    for bidx in range(n_bands):
        # 先输出本带内的通栏块（如图表标题），再按左右栏顺序输出
        for w in sorted(wide_by_band.get(bidx, []), key=lambda b: b["y0"]):
            ordered.append(w)
        for col in (left, right):
            col_b = [b for b in col if band_idx(b) == bidx]
            ordered.extend(sorted(col_b, key=lambda b: b["y0"]))
    return ordered or sorted(blocks, key=lambda b: b["y0"])


# --------------------------------------------------------------------------- #
# 文本规整
# --------------------------------------------------------------------------- #
def _dehyphenate(text: str) -> str:
    """合并排版换行产生的断词，规整空白，并替换常见连字（ligature）。"""
    text = re.sub(r"(\w)-\s*\n\s*(\w)", r"\1\2", text)
    text = re.sub(r"\s*\n\s*", " ", text)
    text = re.sub(r"\s{2,}", " ", text)
    text = text.replace("ﬁ", "fi").replace("ﬂ", "fl")
    return text.strip()


def _strip_leading_num(text: str) -> str:
    """去除标题前的章节编号（阿拉伯数字或罗马数字）。"""
    t = " ".join(text.split())
    t = re.sub(r"^\d{1,2}(\.\d{1,2}){0,2}\.?\s+", "", t)
    t = re.sub(r"^(I|II|III|IV|V|VI|VII|VIII|IX|X)\.\s+", "", t)
    return t.strip(" .:")


def _looks_like_table_row(text: str) -> bool:
    """判定文本块是否为表格数据行：依据数字密度与短词比例。"""
    toks = text.split()
    if len(toks) < 4:
        return False
    digits = sum(ch.isdigit() for ch in text)
    # 数字密度高且词数少才是表格行；含较多数字的长正文段落不受影响
    if digits / max(len(text), 1) > 0.18 and len(toks) < 25:
        return True
    short = sum(1 for t in toks if len(t) <= 4 and not t.isalpha())
    return short / len(toks) > 0.45


def _looks_like_heading(text: str, size: float, body_size: float,
                        bold: bool = False) -> bool:
    """判定文本块是否为章节标题。

    依据：常见标题词、章节编号、相对正文字号、加粗、行长与词数。
    """
    t = " ".join(text.split())
    if not t or len(t) > 92:
        return False
    if not re.match(r"^[A-Za-z0-9一-鿿(]", t):
        return False                          # 公式碎片（∑ 等符号开头）不是标题
    if re.match(r"^\(?[A-Z]\)?\s+\S", t):
        return False                          # 图注面板标签（如 "(C) Cross-validated ..."）
    if size < body_size:                      # 小于正文字号的块不可能是标题（表格碎片等）
        return False
    if JUNK_HEADING.search(t) or KEYWORDS.match(t):
        return False
    if t.endswith((".", ",", ";", "?")) and not HEADING_WORD.match(t) and not bold:
        return False
    numbered = bool(re.match(r"^(\d{1,2}(\.\d{1,2}){0,2}\.?|(I|II|III|IV|V|VI|VII|VIII|IX|X)\.)\s+\S", t))
    if HEADING_WORD.match(t) and len(t.split()) <= 4:
        return True
    if numbered and (size >= body_size * 1.02 or len(t.split()) <= 9):
        return True
    if size >= body_size * 1.18 and len(t.split()) <= 10:
        return True
    # 加粗短行：Nature 系子标题（如 "Participants and environment."）与正文同字号或略大
    if bold and size >= body_size * 1.02 and len(t.split()) <= 9:
        return True
    return False


# --------------------------------------------------------------------------- #
# 主入口
# --------------------------------------------------------------------------- #
def extract(pdf_path: str, drop_references: bool = True,
            start_at_abstract: bool = True) -> PaperDoc:
    """解析 PDF，返回结构化论文文档。

    Args:
        pdf_path: PDF 文件路径。
        drop_references: 是否截断参考文献及致谢之后的内容。
        start_at_abstract: 是否从 Abstract 开始收录正文。

    Returns:
        PaperDoc: 含元数据、章节与段落的结构化文档。
    """
    doc = fitz.open(pdf_path)

    pages: List[List[Block]] = []
    for pno in range(doc.page_count):
        page = doc[pno]
        pages.append(_reading_order(_page_blocks(page), page.rect.width))
    n_pages = doc.page_count
    doc.close()

    body_size = _body_font_size(pages)

    # 跳过封面页：以正文词量阈值定位首个正文页
    first_body = 0
    for i, blocks in enumerate(pages):
        words = sum(len(str(b["text"]).split()) for b in blocks)
        if words > 250:
            first_body = i
            break

    paragraphs: List[Paragraph] = []
    sections: List[Section] = [Section(slug="front", title="Front Matter")]
    cur = sections[0]
    top = sections[0]          # 当前一级章节，子章节的 parent 指向它
    top_size: Optional[float] = None   # 最近一级标题的字号，用于判定无编号子标题
    back_top: Optional[Section] = None   # 尾部声明类内容统一挂到「附录」章
    cut = False
    # 部分期刊（如 Frontiers）的摘要不带 Abstract 标题。全文找不到该标题时
    # 关闭「从 Abstract 开始收录」门槛，避免整篇正文被过滤为空。
    has_abstract = any(
        re.match(r"^\s*abstract\b", str(b["text"]), re.I)
        for blocks in pages for b in blocks
    )
    started = not start_at_abstract or not has_abstract

    for blocks in pages[first_body:]:
        for blk in blocks:
            text = str(blk["text"]).strip()
            if not text:
                continue
            # 连字规整（ﬁ/ﬂ），避免 "Conﬂict of interest" 等匹配失败
            text = text.replace("ﬁ", "fi").replace("ﬂ", "fl")
            if COVER_JUNK.match(text) or LICENSE_JUNK.search(text[:120]):
                continue
            if CATEGORY_LABEL.match(text):
                continue
            if KEYWORDS.match(text) or re.match(r"^\(?some figures", text, re.I):
                continue

            # 过滤页眉页脚
            w = blk["x1"] - blk["x0"]
            if len(text) < 120 and (FOOTER.match(text) or
                                    RUNNING_HEAD_URL.search(text) or
                                    (w < 260 and RUNNING_HEAD.search(text) and
                                     blk["size"] <= body_size * 1.02 and
                                     not HEADING_WORD.match(text))):
                continue

            if drop_references and CUT_SECTIONS.match(text):
                cut = True
                continue
            if cut:
                continue

            is_abs = bool(re.match(r"^\s*abstract\b", text, re.I))
            if not started and not is_abs:
                continue
            if is_abs:
                started = True

            if _looks_like_heading(text, float(blk["size"]), body_size,
                                   bold=bool(blk.get("bold"))):
                title = _strip_leading_num(text)
                slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or f"s{len(sections)}"
                if any(s.slug == slug for s in sections):
                    slug = f"{slug}-{len(sections)}"
                # 层级：按编号深度判定（1 / 1.1 / 1.1.1）
                level = (3 if re.match(r"^\d+\.\d+\.\d", text)
                         else 2 if re.match(r"^\d+\.\d", text) else 1)
                # 无编号子标题：字号明显小于最近一级标题时归入当前一级章节
                # （如 Nature 系 "Participants and environment." 10pt < 一级 11pt）
                if (level == 1 and top_size is not None
                        and float(blk["size"]) < top_size - 0.05):
                    level = 2
                if level == 1:
                    top_size = float(blk["size"])
                if level == 1 and BACK_MATTER.match(title):
                    # 作者贡献 / 资助 / 利益冲突等尾部声明归入统一的附录章
                    if back_top is None:
                        back_top = Section(slug="back-matter", title="Back Matter")
                        sections.append(back_top)
                    top = back_top
                    level = 2
                cur = Section(slug=slug, title=title, level=level,
                              parent="" if level == 1 else top.slug)
                if level == 1:
                    top = cur
                sections.append(cur)
                continue

            body = _dehyphenate(text)
            if len(body) < 45 or len(body.split()) < 8:
                continue          # 过短块：图注碎片、栏末孤行
            if _looks_like_table_row(body) and blk["size"] <= body_size * 1.02:
                continue          # 表格数据行

            # 短块且无句末标点：判定为表格单元格或图例块，非正文
            is_caption = bool(re.match(r"^(figure|table|fig\.)\s*\d", body, re.I))
            if not is_caption:
                nw = len(body.split())
                if nw < 60 and not re.search(r"[.!?]", body):
                    continue
                # 表格单元格特征：块高较小（无自动换行）且句点极少；
                # 拆标题后的正文残块可能是跨栏段落碎片，豁免此规则
                if (nw < 80 and (blk["y1"] - blk["y0"]) < 70
                        and body.count(".") <= 1 and not blk.get("rem")):
                    continue

            # 跨栏/跨页续接：块以小写字母开头时，视为上一段的后半部分，
            # 合并时跳过中间的图注块，续接到真正的正文段上。
            if body[:1].islower() and paragraphs:
                target = None
                for cand in reversed(paragraphs):
                    if cand.section != cur.slug:
                        break
                    if not cand.text.lower().startswith(("figure", "table", "fig.")):
                        target = cand
                        break
                if target is not None and not target.text.rstrip().endswith((".", "?", "!", ":")):
                    if target.text.rstrip().endswith("-"):
                        target.text = target.text.rstrip()[:-1] + body
                    else:
                        target.text = target.text.rstrip() + " " + body
                    target.text = _dehyphenate(target.text)
                    target.n_words = len(target.text.split())
                    continue

            pid = f"p{len(paragraphs) + 1:02d}"
            paragraphs.append(Paragraph(
                id=pid, section=cur.slug, section_title=cur.title,
                order=len(paragraphs), kind="para",
                page=int(blk["page"]),
                bbox=[blk["x0"], blk["y0"], blk["x1"], blk["y1"]],
                text=body, n_words=len(body.split()),
            ))
            cur.paragraph_ids.append(pid)

    # 保留有正文的章节；一级章节即使段落全在子节中也要保留（导航需要）
    kept = [s for s in sections
            if s.paragraph_ids
            or any(c.parent == s.slug and c.paragraph_ids for c in sections)]

    return PaperDoc(
        title=_guess_title(pages),
        authors=_guess_authors(pages),
        year=_guess_year(pages),
        doi=_guess_doi(paragraphs),
        source_file=pdf_path,
        n_pages=n_pages,
        sections=kept,
        paragraphs=paragraphs,
    )


# --------------------------------------------------------------------------- #
# 元数据推断
# --------------------------------------------------------------------------- #
def _body_font_size(pages: Sequence[Sequence[Block]]) -> float:
    """估计正文字号：取长文本块中累计词数最多的字号。

    按词数加权而非按块数取中位数，避免侧边栏、版权信息等
    小字号长块（如 Frontiers 版式）把基准字号拉低。
    """
    weights: Dict[float, int] = {}
    for blocks in pages:
        for b in blocks:
            n = len(str(b["text"]).split())
            if n > 25:
                s = round(float(b["size"]), 1)
                weights[s] = weights.get(s, 0) + n
    return max(weights, key=weights.get) if weights else 9.0


def _guess_title(pages: Sequence[Sequence[Block]]) -> str:
    """从前两页中选取字号最大的合理文本块作为论文标题。"""
    best, best_size = "", 0.0
    for blocks in pages[:2]:
        for b in blocks:
            t = " ".join(str(b["text"]).split())
            if 20 < len(t) < 200 and float(b["size"]) > best_size:
                if JUNK_HEADING.search(t) or COVER_JUNK.match(t):
                    continue
                best, best_size = t, float(b["size"])
    return best or "Untitled"


def _guess_authors(pages: Sequence[Sequence[Block]]) -> List[str]:
    """从前两页中按姓名格式特征推断作者列表。"""
    for blocks in pages[:2]:
        for b in blocks:
            t = " ".join(str(b["text"]).split())
            if re.search(r"\b(and|,)\b", t) and 10 < len(t) < 160 \
                    and not re.search(r"[@\d]{3,}", t) and not JUNK_HEADING.search(t):
                if re.match(r"^[A-Z][a-zA-Z.\-']+(\s+[A-Z][a-zA-Z.\-']*)?\s+[A-Z]", t):
                    return [a.strip() for a in re.split(r"\s+and\s+|,\s*", t) if a.strip()]
    return []


def _guess_year(pages: Sequence[Sequence[Block]]) -> Optional[str]:
    """从前三页中提取首个四位年份。"""
    for blocks in pages[:3]:
        for b in blocks:
            m = re.search(r"\b(19|20)\d{2}\b", str(b["text"]))
            if m:
                return m.group(0)
    return None


def _guess_doi(paragraphs: List[Paragraph]) -> Optional[str]:
    """从前若干段落中按 DOI 格式提取文献标识。"""
    for p in paragraphs[:8]:
        m = re.search(r"10\.\d{4,9}/[-._;()/:A-Za-z0-9]+", p.text)
        if m:
            return m.group(0).rstrip(".")
    return None