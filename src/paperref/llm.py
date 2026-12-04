"""LLM API 客户端：全项目调用大模型的唯一入口。

默认服务商为 DeepSeek（LLMConfig 的 base_url / model 默认值），
设置环境变量 PAPERREF_API_KEY 后即可直接调用。

职责划分（业务代码无需关心以下细节）：
    1. 协议统一：基于 OpenAI 兼容接口，DeepSeek、通义、Moonshot、
       本地 vLLM 等共用同一套调用方式，切换厂商仅需修改 base_url 与 model。
    2. 并发限流：通过 asyncio.Semaphore 控制同时在途的请求数，避免触发限流。
    3. 失败重试：指数退避，仅重试可恢复错误（429 / 5xx / 超时 / 连接失败）。
    4. 调用记账：记录每次调用的 token 用量与耗时，供运行统计与成本分析使用。

另提供 MockClient，用于无 API key 环境下的全流程验证与并发耗时基准测试。
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from openai import AsyncOpenAI

from .schema import CallStat


def _load_env_file() -> None:
    """加载 .env 配置（工作目录优先，其次项目根目录）。

    已存在的环境变量优先，.env 只作补充；便于克隆仓库后
    复制 .env.example 为 .env 填入密钥即可运行，密钥不进仓库。
    """
    for path in (Path.cwd() / ".env",
                 Path(__file__).resolve().parents[2] / ".env"):
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value


_load_env_file()


# --------------------------------------------------------------------------- #
# 配置：全部从环境变量读取，避免将密钥写入代码
# --------------------------------------------------------------------------- #
@dataclass
class LLMConfig:
    """LLM 客户端配置。默认值可通过环境变量覆盖。"""

    base_url: str = field(default_factory=lambda: os.getenv(
        "PAPERREF_BASE_URL", "https://api.deepseek.com/v1"))
    api_key: str = field(default_factory=lambda: os.getenv("PAPERREF_API_KEY", ""))
    model: str = field(default_factory=lambda: os.getenv(
        "PAPERREF_MODEL", "deepseek-flash"))
    temperature: float = 0.3
    max_concurrency: int = 8
    max_retries: int = 4
    timeout: float = 180.0
    # 各厂商 JSON 模式参数存在差异，提供开关以便兼容
    json_mode: bool = True
    # 思考模式开关：None 表示不干预（用服务端默认）；
    # deepseek-flash 等模型默认开启思考，会占用输出 token 配额，可显式关闭
    enable_thinking: Optional[bool] = None


#: 常见厂商的预置参数，可直接用于 --provider 或环境变量配置
PRESETS: Dict[str, Dict[str, str]] = {
    "deepseek": {"base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat"},
    "dashscope": {"base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                  "model": "qwen-plus"},
    "moonshot": {"base_url": "https://api.moonshot.cn/v1", "model": "moonshot-v1-8k"},
    "zhipu": {"base_url": "https://open.bigmodel.cn/api/paas/v4", "model": "glm-4-flash"},
    "openai": {"base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini"},
    "local": {"base_url": "http://127.0.0.1:8000/v1", "model": "qwen2.5-7b-instruct"},
}


def _extract_json(text: str) -> Dict[str, Any]:
    """从模型输出中提取 JSON 对象。

    容错处理两种常见情况：JSON 被包裹在 Markdown 代码块中，
    或 JSON 前后附带解释性文字。
    """
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.+?)\s*```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # 兜底策略：截取首个 "{" 到末个 "}" 之间的内容
    i, j = text.find("{"), text.rfind("}")
    if i >= 0 and j > i:
        return json.loads(text[i:j + 1])
    raise json.JSONDecodeError("model did not return JSON", text, 0)


class LLMClient:
    """异步 LLM 客户端：并发限流、重试与调用统计。"""

    def __init__(self, cfg: Optional[LLMConfig] = None):
        self.cfg = cfg or LLMConfig()
        if not self.cfg.api_key:
            raise RuntimeError(
                "未设置 PAPERREF_API_KEY。\n"
                "  复制 .env.example 为 .env 并填入密钥（推荐）\n"
                "  PowerShell:  $env:PAPERREF_API_KEY='sk-xxx'\n"
                "  或使用 mock 模式跑通流程: --provider mock")
        self._client = AsyncOpenAI(
            api_key=self.cfg.api_key,
            base_url=self.cfg.base_url,
            timeout=self.cfg.timeout,
            max_retries=0,          # 关闭 SDK 内置重试，由本层实现以便统一记账
        )
        self._sem = asyncio.Semaphore(self.cfg.max_concurrency)
        self.stats: List[CallStat] = []

    async def json_call(self, tag: str, system: str, user: str,
                        max_tokens: int = 2048) -> Dict[str, Any]:
        """发起一次要求返回 JSON 的模型调用。

        Args:
            tag: 调用标识，用于统计记账（如 "pass2:p07"）。
            system: 系统提示词。
            user: 用户提示词。
            max_tokens: 输出 token 上限。

        Returns:
            解析后的 JSON 字典。

        Raises:
            Exception: 不可恢复错误，或重试次数耗尽后仍失败时抛出。
        """
        stat = CallStat(tag=tag)
        t0 = time.perf_counter()
        async with self._sem:                      # 并发闸门
            for attempt in range(self.cfg.max_retries + 1):
                try:
                    kwargs: Dict[str, Any] = dict(
                        model=self.cfg.model,
                        messages=[{"role": "system", "content": system},
                                  {"role": "user", "content": user}],
                        temperature=self.cfg.temperature,
                        max_tokens=max_tokens,
                    )
                    if self.cfg.json_mode:
                        kwargs["response_format"] = {"type": "json_object"}
                    if self.cfg.enable_thinking is not None:
                        kwargs["extra_body"] = {"thinking": {
                            "type": "enabled" if self.cfg.enable_thinking else "disabled"}}

                    resp = await self._client.chat.completions.create(**kwargs)
                    stat.prompt_tokens = resp.usage.prompt_tokens
                    stat.completion_tokens = resp.usage.completion_tokens
                    stat.seconds = time.perf_counter() - t0
                    stat.retries = attempt
                    self.stats.append(stat)
                    return _extract_json(resp.choices[0].message.content or "")

                except Exception as exc:           # noqa: BLE001
                    retriable = _is_retriable(exc)
                    if attempt >= self.cfg.max_retries or not retriable:
                        stat.seconds = time.perf_counter() - t0
                        stat.retries = attempt
                        self.stats.append(stat)
                        raise
                    await asyncio.sleep(min(2 ** attempt + random.random(), 20))

        raise RuntimeError("unreachable")

    async def aclose(self) -> None:
        """关闭底层 HTTP 连接。"""
        await self._client.close()


def _is_retriable(exc: Exception) -> bool:
    """判断异常是否可恢复：限流、超时、连接失败、5xx 及 JSON 解析失败可重试。"""
    name = type(exc).__name__
    if name in {"RateLimitError", "APITimeoutError", "APIConnectionError",
                "InternalServerError", "ServiceUnavailableError"}:
        return True
    # 模型偶发输出坏 JSON（截断 / 未转义引号），重试一次通常即可恢复
    if isinstance(exc, json.JSONDecodeError):
        return True
    status = getattr(exc, "status_code", None)
    return isinstance(status, int) and (status == 429 or 500 <= status < 600)


# --------------------------------------------------------------------------- #
# Mock 客户端：无 API key 环境下的全流程验证与本地耗时基准
# --------------------------------------------------------------------------- #
class MockClient:
    """模拟真实 API 的响应延迟（TTFT + 输出 token 数 / 生成速度）。

    用途：
        * 在无 API key 的环境下验证完整流水线的正确性。
        * 测量并发编排的实际墙钟时间：真实瓶颈在于每个请求的
          token 生成耗时，用 sleep 即可较准确地复现。
    """

    def __init__(self, tokens_per_sec: float = 25.0,
                 ttft: float = 1.2, max_concurrency: int = 8,
                 out_tokens_per_call: float = 420.0):
        self.tps = tokens_per_sec
        self.ttft = ttft
        self.out_tokens_per_call = out_tokens_per_call
        self._sem = asyncio.Semaphore(max_concurrency)
        self.stats: List[CallStat] = []

    async def json_call(self, tag: str, system: str, user: str,
                        max_tokens: int = 2048) -> Dict[str, Any]:
        """模拟一次模型调用：按输出量计算延迟并返回结构合法的假数据。"""
        t0 = time.perf_counter()
        # 输出量随输入长度轻微变化，以更接近真实调用
        n_out = self.out_tokens_per_call * (0.6 + 0.8 * min(len(user) / 3000, 1.0))
        n_in = (len(system) + len(user)) // 4
        async with self._sem:
            await asyncio.sleep(self.ttft + n_out / self.tps)
        self.stats.append(CallStat(tag=tag, prompt_tokens=n_in,
                                   completion_tokens=int(n_out),
                                   seconds=time.perf_counter() - t0))
        return _mock_payload(tag, user)

    async def aclose(self) -> None:
        """兼容真实客户端的关闭接口，无实际资源需要释放。"""
        return None


def _mock_payload(tag: str, user: str) -> Dict[str, Any]:
    """按调用标识生成结构合法的模拟数据，保证渲染层可完整执行。"""
    if tag == "pass1":
        # 从提示词中解析章节 slug，按关键词给出模拟中文译名
        zh_map = {"introduction": "引言", "materials": "材料与方法", "methods": "方法",
                  "results": "结果", "discussion": "讨论", "conclusion": "结论",
                  "back-matter": "附录", "front": "摘要"}
        sections_zh = {}
        for slug, title in re.findall(r"## \[([a-z0-9-]+)\] (.+)", user):
            sections_zh[slug] = next((v for k, v in zh_map.items() if k in slug), title)
        return {
            "thesis": [{"id": "T1", "dim": "thesis", "claim": "单一数据集验证不足以代表算法能力",
                        "para_ids": ["p01"]}],
            "evidence": [{"id": "E1", "dim": "evidence", "claim": "12 数据集 250 被试",
                          "para_ids": ["p01"]}],
            "concessions": [], "methods": [], "concepts": [],
            "links": ["T1 -E1-> E1"],
            "one_line_thesis": "MOABB 用统一数据集与接口证明：只在单一数据集上验证的 BCI 算法不具代表性。",
            "strongest": "跨 12 个数据集的重分析给出了可复现的反例。",
            "weakest": "只覆盖两类运动想象，未涉及多类与迁移场景。",
            "headline": "从单库验证到领域议程：一条完整的论证链",
            "title_zh": "脑机接口中公开运动想象与运动执行数据集综述",
            "chain": [
                {"stage": "问题", "lead": "单数据集验证不可靠。",
                 "detail": "样本量小、缺乏公开核验，算法优劣难以在单一数据集上被可靠判定。"},
                {"stage": "论点", "lead": "做统一聚合而非单一大库。",
                 "detail": "以统一格式汇聚多来源数据，配统一接口，使可比性成为平台属性。"},
                {"stage": "证据", "lead": "12 数据集、250 被试。",
                 "detail": "跨数据集重分析显示数据集间方差远大于算法间差异。"},
                {"stage": "反驳", "lead": "主动限定结论边界。",
                 "detail": "承认只覆盖两类运动想象，未涉及多类与迁移场景。"},
                {"stage": "结论", "lead": "单库验证不具代表性。",
                 "detail": "BCI 算法评估需要元分析式的持续积累来回答什么真正有效。"},
            ],
            "sections_zh": sections_zh,
        }
    # 从提示词中的「【本段英文原文】\n[pid] text」提取段落文本，
    # 确保 quote 为原文子串，使 markup 的回填逻辑得到真实检验。
    m = re.search(r"\[(p\d+)\]\s*(.+?)(?:\n\n|$)", user, re.S)
    pid = m.group(1) if m else "p00"
    text = " ".join(m.group(2).split()) if m else ""
    # 模拟真实模型的标注行为：选取一句 40-90 字符的连续片段作为高亮
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if len(s.strip()) > 35]
    quote = sents[0] if sents else text
    if len(quote) > 120:                       # 截断时对齐词边界，避免截断单词
        quote = quote[:120].rsplit(" ", 1)[0]
    return {
        "id": pid,
        "zh": f"【模拟译文】{text[:150]}",
        "highlights": [{"tag": "thesis", "quote": quote, "why": "模拟标注"}],
        "note": {"function": "模拟段落功能", "role": "模拟逻辑角色",
                 "technique": "模拟技巧", "weakness": "模拟漏洞"},
        "supports": ["T1"],
        "section_lede": "",
    }