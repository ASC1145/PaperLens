"""提示词模板与组装逻辑。

独立成模块的原因：提示词是项目中迭代最频繁的部分，
与业务代码分离后可单独修改与测试，不影响其他模块。

包含两个阶段的提示词：
    Pass 1 —— 全文论证骨架抽取（单次调用）。
    Pass 2 —— 逐段译文与批注生成（并发调用）。
"""

# --------------------------------------------------------------------------- #
# 系统提示：两个 Pass 共用同一角色设定，保证语气与判定标准一致
# --------------------------------------------------------------------------- #
SYS_COMMON = """你是一位受过良好训练的学术论文精读助手，专长是论证分析（argumentation analysis）。
你的读者是中文母语的研究生，正在为课程作业精读一篇英文论文。

铁律（违反了这次输出就作废）：
1. 不准编造原文内容。你看到的英文就是全部事实来源。
2. 不准输出 HTML、Markdown 之外的任何解释性套话。
3. 数值、术语、专有名词必须与原文严格一致。
4. 中文必须是「学术中文」，读起来像《中国社会科学》上的论文，不是翻译腔。
"""

# --------------------------------------------------------------------------- #
# Pass 1：全局论证骨架
# --------------------------------------------------------------------------- #
SYS_PASS1 = SYS_COMMON + """
这一次只做一件事：从全文视角抽取论证骨架。不要逐段分析。
"""

TPL_PASS1 = """下面是论文《{title}》的结构化摘要。每段给出编号与起始文字。

{skeleton_input}

请抽取全文的论证骨架，严格按以下 JSON 输出（不要任何其它文字）：

{{
  "thesis":      [{{"id":"T1","dim":"thesis","claim":"一句话中文概括","para_ids":["p03"]}}],
  "evidence":    [{{"id":"E1","dim":"evidence","claim":"...","para_ids":["p07"]}}],
  "concessions": [{{"id":"C1","dim":"concession","claim":"...","para_ids":["p12"]}}],
  "methods":     [{{"id":"M1","dim":"method","claim":"...","para_ids":["p05"]}}],
  "concepts":    [{{"id":"K1","dim":"concept","claim":"术语名 + 一句话定义","para_ids":["p04"]}}],
  "links":       ["T1 -E1-> E1", "C1 -反驳-> T1"],
  "one_line_thesis": "作者核心主张的一句话版本（中文，40 字以内）",
  "strongest": "全文论证最强的一处（中文，一句话）",
  "weakest":   "全文论证最弱的一处（中文，一句话）",
  "headline": "总览大标题：25 字以内中文短语，概括全文论证走向，如「从X到Y：一条完整的论证链」",
  "title_zh": "论文标题的中文翻译（学术风格，专有名词可保留英文）",
  "chain": [
    {{"stage": "问题", "lead": "一句话粗体导语（20 字内）", "detail": "2-3 句展开，引用原文事实（40-90 字）"}},
    {{"stage": "论点", "lead": "...", "detail": "..."}},
    {{"stage": "证据", "lead": "...", "detail": "..."}},
    {{"stage": "反驳", "lead": "...", "detail": "..."}},
    {{"stage": "结论", "lead": "...", "detail": "..."}}
  ],
  "sections_zh": {{"introduction": "引言", "methods": "方法"}}
}}

要求：
- thesis 只保留 1-3 个真正的核心主张，不要把每个论点都塞进来。
- evidence 挑最能支撑 thesis 的 2-6 条。
- concepts 只收对理解论文必需的术语（3-8 个）。
- id 必须唯一，形如 T1/E1/C1/M1/K1。
- para_ids 必须来自上面给出的段落编号，不能编造。
- chain 固定五步，stage 依次为 问题/论点/证据/反驳/结论，内容必须基于原文。
- sections_zh 必须覆盖输入中出现的所有章节 slug（方括号内的标识符），
  译成 2-6 字的中文学术章节名；front 固定译为「摘要」。
"""

# --------------------------------------------------------------------------- #
# Pass 2：逐段批注
# --------------------------------------------------------------------------- #
SYS_PASS2 = SYS_COMMON + """
这一次只处理一个段落。你的输出会直接进入网页，所以要具体、要有判断，
不要写「承上启下」「提供证据」这种放之四篇皆准的废话。
"""

TPL_PASS2 = """论文：《{title}》
当前章节：{section}（第 {idx} 段 / 本节共 {total} 段）
本段在全文中的位置：{position}

【全文论证骨架】（批注时可引用其中的 id）
{skeleton_brief}

【本段英文原文】
[{pid}] {text}

请输出如下 JSON（不要任何其它文字）：

{{
  "id": "{pid}",
  "zh": "本段的中文意译",
  "highlights": [
    {{"tag":"thesis","quote":"原文中的一个连续片段（必须是原文子串）","why":"为什么标它"}}
  ],
  "note": {{
    "function":  "段落功能：这一段在做什么（12 字以内）",
    "role":      "逻辑角色：它在论证链的哪一环，回答了什么、又引出什么",
    "technique": "论证技巧：作者用了什么具体手法（举例 / 对比 / 让步 / 数据压制…）",
    "weakness":  "潜在漏洞：这一段最容易被审稿人追问的地方；若确实没有，写「无明显漏洞」"
  }},
  "supports": ["T1", "E2"]
}}

对 zh 的要求：
- 意译，不逐字直译；句子结构按中文习惯重排。
- 术语首次出现保留英文原词并加括号，例如「共空间模式（CSP）」。
- 不加任何颜色标记、不加 HTML 标签。

对 highlights 的要求：
- 每段 1-4 处，宁可少而准。
- quote 必须是上面英文的**连续子串**，逐字复制，不要改标点、不要省略。
- 五类维度：thesis 核心论点 / concept 关键概念 / evidence 实证证据 /
  concession 让步反驳 / method 方法论说明。
- 一句话只标一个维度，不要重复标注同一片文本。
- 关键概念只在「首次出现且定义性」时标，后文复现不必标。

对 supports 的要求：引用上面骨架里真实存在的 id，2-4 个；没有可留空数组。
{lede_field}"""

LEDE_FIELD = """
另外，这是本节的第一段，请额外在 JSON 中加一个字段：
  "section_lede": "用 60-90 字概括本节要解决的问题与它在全文中的作用"
"""


def build_pass1(title: str, paragraphs, sections=None,
                max_chars_per_para: int = 120) -> str:
    """组装 Pass 1 提示词：完整章节大纲 + 各段编号与起始片段。

    Args:
        title: 论文标题。
        paragraphs: 段落列表（Paragraph）。
        sections: 章节列表（Section）。提供时按完整大纲输出，
            确保没有直属段落的一级章节也出现在提示词中。
        max_chars_per_para: 每段注入的起始字符数上限，用于控制输入 token。
    """
    by_sec: dict = {}
    for p in paragraphs:
        by_sec.setdefault(p.section, []).append(p)
    if sections:
        order = [(s.slug, s.title) for s in sections]
    else:
        order, seen = [], set()
        for p in paragraphs:
            if p.section not in seen:
                seen.add(p.section)
                order.append((p.section, p.section_title))
    lines = []
    for slug, sec_title in order:
        lines.append(f"\n## [{slug}] {sec_title}")
        for p in by_sec.get(slug, []):
            snippet = " ".join(p.text.split())[:max_chars_per_para]
            lines.append(f"[{p.id}] {snippet}")
    return TPL_PASS1.format(title=title, skeleton_input="\n".join(lines))


def build_pass2(title: str, para, skeleton_brief: str, idx: int, total: int,
                position: str) -> str:
    """组装 Pass 2 提示词：单段原文 + 骨架摘要 + 段落位置信息。

    章节首段（idx == 1）额外要求输出 section_lede 字段。
    """
    is_first = idx == 1
    return TPL_PASS2.format(
        title=title, section=para.section_title, idx=idx, total=total,
        position=position, skeleton_brief=skeleton_brief, pid=para.id,
        text=para.text, lede_field=LEDE_FIELD if is_first else "",
    )


def skeleton_brief(sk) -> str:
    """将论证骨架压缩为简短列表，控制注入 Pass 2 的 token 量。"""
    rows = []
    for grp, label in ((sk.thesis, "论点"), (sk.evidence, "证据"),
                       (sk.concessions, "让步"), (sk.methods, "方法"),
                       (sk.concepts, "概念")):
        for n in grp:
            rows.append(f"- [{n.id}] ({label}) {n.claim}")
    return "\n".join(rows) if rows else "（无）"
