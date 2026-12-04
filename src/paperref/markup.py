"""高亮回填模块：将 LLM 返回的 highlight.quote 定位到英文原文并生成 HTML。

设计要点：模型仅提供原文引用片段，不输出 HTML。片段定位、HTML 转义、
重叠处理均由本模块的确定性代码完成，从而避免标签错配、原文被改写
及注入类问题。
"""
from __future__ import annotations

import difflib
import html
import re
from typing import List, Sequence, Tuple

from .schema import Highlight

# 标点归一化映射：模型输出中常见的弯引号、破折号等替换为等价 ASCII 字符
_PUNCT_MAP = {
    "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
    "\u2013": "-", "\u2014": "-", "\u2212": "-", "\u00a0": " ",
}


def _norm(s: str) -> str:
    """归一化文本：统一标点、压缩空白、转小写。"""
    for a, b in _PUNCT_MAP.items():
        s = s.replace(a, b)
    return re.sub(r"\s+", " ", s).strip().lower()


def _find_span(text: str, quote: str) -> Tuple[int, int] | None:
    """在原文中定位引用片段，返回字符区间 [start, end)。

    三级匹配策略，容忍模型输出的轻微偏差：
        1. 精确子串匹配。
        2. 归一化匹配：忽略大小写、标点变体与空白差异，
           通过下标映射还原到原文位置。
        3. 模糊匹配：片段被轻微改写时，取最长公共块，
           且要求块长不低于片段长度的 60%（最少 12 字符）。

    Returns:
        匹配到的 (start, end) 区间；无法定位时返回 None。
    """
    # 1) 精确匹配
    i = text.find(quote)
    if i >= 0:
        return i, i + len(quote)

    # 2) 归一化匹配（构造 归一化文本 -> 原文下标 的映射）
    norm_chars, index_map = [], []
    prev_space = False
    for idx, ch in enumerate(text):
        c = _PUNCT_MAP.get(ch, ch)
        if c.isspace():
            if prev_space:
                continue
            norm_chars.append(" ")
            index_map.append(idx)
            prev_space = True
        else:
            norm_chars.append(c.lower())
            index_map.append(idx)
            prev_space = False
    norm_text = "".join(norm_chars).strip()
    nq = _norm(quote)
    if not nq:
        return None

    j = norm_text.find(nq)
    if j >= 0:
        start = index_map[j]
        end = index_map[min(j + len(nq) - 1, len(index_map) - 1)] + 1
        return start, end

    # 3) 模糊匹配：应对模型对 quote 的轻微改写
    sm = difflib.SequenceMatcher(None, norm_text, nq, autojunk=False)
    block = max(sm.get_matching_blocks(), key=lambda b: b.size, default=None)
    if block and block.size >= max(12, int(len(nq) * 0.6)):
        start = index_map[block.a]
        end = index_map[min(block.a + block.size - 1, len(index_map) - 1)] + 1
        return start, end
    return None


def render_paragraph(text: str, highlights: Sequence[Highlight]
                     ) -> Tuple[str, int]:
    """将高亮片段回填为带 <span class="hl"> 标记的安全 HTML。

    处理流程：定位各片段 -> 去重 -> 消除重叠（保留先出现者）->
    分段转义并插入标记。定位失败的片段被丢弃并计数。

    Returns:
        (渲染后的 HTML, 被丢弃的高亮数量)。
    """
    spans: List[Tuple[int, int, str]] = []
    dropped = 0
    seen: set = set()

    for h in highlights:
        span = _find_span(text, h.quote)
        if not span:
            dropped += 1
            continue
        s, e = span
        if s >= e or (s, e) in seen:
            continue
        seen.add((s, e))
        spans.append((s, e, h.tag))

    spans.sort()
    # 消除重叠：保留先出现的区间，丢弃与之重叠的后续区间
    merged: List[Tuple[int, int, str]] = []
    for s, e, tag in spans:
        if merged and s < merged[-1][1]:
            if e > merged[-1][1]:          # 部分重叠时不保留跨界区间
                e = merged[-1][1] if False else e
                if s >= merged[-1][1]:
                    merged.append((s, e, tag))
            continue
        merged.append((s, e, tag))

    out, pos = [], 0
    for s, e, tag in merged:
        out.append(html.escape(text[pos:s]))
        out.append(f'<span class="hl hl-{tag}">{html.escape(text[s:e])}</span>')
        pos = e
    out.append(html.escape(text[pos:]))
    return "".join(out), dropped


def ledger(highlights: Sequence[Highlight], rendered_ok: int) -> str:
    """生成高亮命中率统计字符串，如 "8/9"。"""
    total = len(highlights)
    if not total:
        return "0/0"
    return f"{rendered_ok}/{total}"