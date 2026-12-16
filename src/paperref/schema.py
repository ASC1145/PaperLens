"""数据模型定义：抽取层、LLM 层与渲染层之间的统一数据契约。

核心设计约束：
    1. 英文原文仅由 extract 模块产出，LLM 不参与原文的复制与改写。
    2. LLM 仅输出结构化数据（中文译文、批注、原文引用片段 quote），
       quote 的定位与回填由 markup 模块完成。

本模块是全项目唯一的接口定义，各层之间只通过这些 Pydantic 模型交换数据。
"""
from __future__ import annotations

from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator

# 批注维度：核心论点 / 关键概念 / 实证证据 / 让步反驳 / 方法论说明
Dim = Literal["thesis", "concept", "evidence", "concession", "method"]
# 段落类型：正文段落 / 图表标题 / 列表
Kind = Literal["para", "caption", "list"]


# --------------------------------------------------------------------------- #
# 抽取层产物
# --------------------------------------------------------------------------- #
class Paragraph(BaseModel):
    """单个正文段落，由 extract 模块产出。"""

    id: str                      # 段落编号，如 "p07"
    section: str                 # 所属章节的 slug
    section_title: str
    order: int                   # 全文顺序（从 0 开始）
    kind: Kind = "para"
    page: int
    end_page: int = 0  # 跨页段落的末页；0 表示仅在首页
    bbox: List[float] = Field(default_factory=list)
    text: str
    n_words: int = 0

    @property
    def preview(self) -> str:
        """返回不超过 90 字符的单行预览文本。"""
        t = " ".join(self.text.split())
        return t if len(t) <= 90 else t[:90] + "…"


class Section(BaseModel):
    """章节元信息及其包含的段落编号列表。"""

    slug: str
    title: str
    title_zh: Optional[str] = None
    level: int = 1
    parent: str = ""             # 所属一级章节的 slug；一级章节为空
    paragraph_ids: List[str] = Field(default_factory=list)


class PagePreview(BaseModel):
    """按页保存原貌。没有可用正文时仍可阅读。"""

    page: int
    src: str = Field(repr=False)
    ocr: bool = False
    warning: str = ""


class Visual(BaseModel):
    """原页中的图表、独立公式及在正文中的插入位置。"""

    page: int
    kind: Literal["figure", "table", "formula"]
    bbox: List[float]
    src: str = Field(repr=False)
    anchor_id: str = ""
    before: bool = False
    cells: List[List[str]] = Field(default_factory=list)  # 仅保留可确定行列的原生表格
    latex: str = ""  # 简单独立公式的转写，无法确定时只展示截图


class PaperDoc(BaseModel):
    """整篇论文的结构化表示：元数据 + 章节 + 段落。"""

    title: str
    authors: List[str] = Field(default_factory=list)
    year: Optional[str] = None
    doi: Optional[str] = None
    venue: Optional[str] = None
    source_file: str = ""
    n_pages: int = 0
    sections: List[Section] = Field(default_factory=list)
    paragraphs: List[Paragraph] = Field(default_factory=list)
    previews: List[PagePreview] = Field(default_factory=list)
    visuals: List[Visual] = Field(default_factory=list)

    def para(self, pid: str) -> Paragraph:
        """按编号查找段落；不存在时抛出 KeyError。"""
        for p in self.paragraphs:
            if p.id == pid:
                return p
        raise KeyError(pid)


# --------------------------------------------------------------------------- #
# Pass 1：全局论证骨架
# --------------------------------------------------------------------------- #
class SkeletonNode(BaseModel):
    """论证骨架中的单个节点。"""

    id: str                                   # 节点编号，如 "T1" / "E2" / "C1"
    dim: Dim                                  # 所属批注维度
    claim: str                                # 一句话概括
    para_ids: List[str] = Field(default_factory=list)


class ChainStep(BaseModel):
    """论证链五步中的一步（问题 / 论点 / 证据 / 反驳 / 结论）。"""

    stage: str = ""     # 环节名
    lead: str = ""      # 粗体导语（一句话）
    detail: str = ""    # 展开说明（2-3 句）


class Skeleton(BaseModel):
    """全文论证骨架：五类节点 + 节点间的论证关系。"""

    thesis: List[SkeletonNode] = Field(default_factory=list)
    evidence: List[SkeletonNode] = Field(default_factory=list)
    concessions: List[SkeletonNode] = Field(default_factory=list)
    methods: List[SkeletonNode] = Field(default_factory=list)
    concepts: List[SkeletonNode] = Field(default_factory=list)
    links: List[str] = Field(default_factory=list)   # 论证关系边，如 "T1 -E1-> C"
    one_line_thesis: str = ""
    strongest: str = ""
    weakest: str = ""
    headline: str = ""                               # 总览大标题（中文短语）
    title_zh: str = ""                               # 论文标题的中文翻译
    chain: List[ChainStep] = Field(default_factory=list)   # 五步论证链
    sections_zh: Dict[str, str] = Field(default_factory=dict)  # 章节 slug -> 中文名

    def node_ids(self) -> List[str]:
        """返回全部骨架节点的 id 列表。"""
        out: List[str] = []
        for grp in (self.thesis, self.evidence, self.concessions,
                    self.methods, self.concepts):
            out.extend(n.id for n in grp)
        return out


# --------------------------------------------------------------------------- #
# Pass 2：逐段批注
# --------------------------------------------------------------------------- #
class Highlight(BaseModel):
    """单处高亮标注。"""

    tag: Dim
    quote: str                      # 必须为该段英文原文的子串，由 markup 模块校验
    why: str = ""                   # 标注理由（可选）

    @field_validator("quote")
    @classmethod
    def _no_empty(cls, v: str) -> str:
        """拒绝过短的引用片段。"""
        v = v.strip()
        if len(v) < 3:
            raise ValueError("quote too short")
        return v


class Note(BaseModel):
    """段落批注的四个固定维度。"""

    function: str = ""      # 段落功能
    role: str = ""          # 逻辑角色
    technique: str = ""     # 论证技巧
    weakness: str = ""      # 潜在漏洞


class ParaAnnotation(BaseModel):
    """单段的完整批注结果（Pass 2 输出）。"""

    id: str
    zh: str = ""                                   # 中文意译
    highlights: List[Highlight] = Field(default_factory=list)
    note: Note = Field(default_factory=Note)
    supports: List[str] = Field(default_factory=list)   # 引用的骨架节点 id
    section_lede: str = ""                              # 章节导语，仅章节首段填写


class AnnotationSet(BaseModel):
    """全文批注结果：骨架 + 逐段批注。"""

    skeleton: Skeleton = Field(default_factory=Skeleton)
    paragraphs: Dict[str, ParaAnnotation] = Field(default_factory=dict)


# --------------------------------------------------------------------------- #
# 运行统计（用于耗时与 token 成本分析）
# --------------------------------------------------------------------------- #
class CallStat(BaseModel):
    """单次模型调用的统计记录。"""

    tag: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    seconds: float = 0.0
    retries: int = 0


class RunStats(BaseModel):
    """一次完整运行的汇总统计。"""

    started_at: str = ""
    finished_at: str = ""
    seconds: float = 0.0
    calls: List[CallStat] = Field(default_factory=list)
    cache_hits: int = 0
    dropped_quotes: int = 0

    @property
    def prompt_tokens(self) -> int:
        """输入 token 总数。"""
        return sum(c.prompt_tokens for c in self.calls)

    @property
    def completion_tokens(self) -> int:
        """输出 token 总数。"""
        return sum(c.completion_tokens for c in self.calls)
