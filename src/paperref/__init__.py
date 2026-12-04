"""PaperLens（包名 paperref）：英文论文 PDF → 英中对照 + 论证结构批注的单文件 HTML。

对外导出核心接口：
    Pipeline  —— 端到端流水线。
    LLMConfig —— LLM 客户端配置。
    PRESETS   —— 常见厂商的预置参数。
    extract   —— PDF 结构化抽取。
"""
from .pipeline import Pipeline
from .llm import LLMConfig, PRESETS
from .extract import extract
__all__ = ["Pipeline", "LLMConfig", "PRESETS", "extract"]