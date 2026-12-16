"""流水线编排：抽取 -> Pass 1 骨架 -> Pass 2 逐段并发 -> 渲染。

并发模型：
    Pass 1 为单次全局调用，必须串行执行（Pass 2 依赖其结果）。
    Pass 2 为 N 次相互独立的调用，通过 asyncio.gather + Semaphore 并发执行。
    每段结果按内容哈希落盘缓存（cache/<para>/<para>.<prompt_hash>.json），
    重跑时命中缓存可跳过模型调用。

耗时模型：
    wall_clock ≈ T_pass1 + ceil(N / concurrency) * T_para + T_render
    即总耗时取决于并发批次数，而非各段耗时之和。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import List, Optional

from pydantic import ValidationError

from . import prompts
from .extract import extract
from .llm import MockClient, LLMClient, LLMConfig
from .markup import render_paragraph
from .render import render_html
from .schema import (AnnotationSet, PaperDoc, ParaAnnotation, RunStats,
                     Skeleton)


class Pipeline:
    """端到端流水线：PDF 输入 -> 批注 HTML 输出。

    Args:
        cfg: LLM 客户端配置。
        mock: 是否使用 MockClient（无需 API key）。
        mock_tps: mock 模式模拟的生成速度（token/s）。
        concurrency: Pass 2 的最大并发请求数。
        cache_dir: 段落级结果缓存目录。
        verbose: 是否打印进度日志。
        limit: 仅处理前 N 段（调试用），None 表示全部。
    """

    def __init__(self, cfg: Optional[LLMConfig] = None, mock: bool = False,
                 mock_tps: float = 25.0, concurrency: int = 8,
                 cache_dir: str = ".cache", verbose: bool = True,
                 limit: Optional[int] = None):
        self.cfg = cfg or LLMConfig()
        self.mock = mock
        self.concurrency = concurrency
        self.cache_dir = Path(cache_dir)
        self.verbose = verbose
        self.limit = limit
        self.mock_tps = mock_tps
        self.client = None
        self.stats = RunStats()
        self._t0 = 0.0

    # ------------------------------------------------------------------ #
    async def run(self, pdf_path: str, out_path: str,
                  title_override: str = "", course: str = "") -> str:
        """执行完整流水线并将结果写入 out_path。

        Returns:
            输出文件路径。
        """
        self._t0 = time.perf_counter()
        self.stats.started_at = datetime.now().isoformat(timespec="seconds")

        self._log("① 抽取 PDF 结构…")
        t = time.perf_counter()
        doc = extract(pdf_path)
        if title_override:
            doc.title = title_override
        paras = doc.paragraphs[: self.limit] if self.limit else doc.paragraphs
        self._log(f"   {len(doc.sections)} 节 / {len(paras)} 段，耗时 {time.perf_counter()-t:.2f}s")

        self._log(f"   原页 {len(doc.previews)} 页，OCR {sum(v.ocr for v in doc.previews)} 页，"
                  f"图表及公式 {len(doc.visuals)} 处")
        for preview in doc.previews:
            if preview.warning:
                self._log(f"   [!] 第 {preview.page} 页：{preview.warning}")

        if paras:
            self.client = (MockClient(tokens_per_sec=self.mock_tps, max_concurrency=self.concurrency)
                           if self.mock else LLMClient(self.cfg))
            try:
                self._log("② Pass 1：抽取全局论证骨架…")
                sk = await self._pass1(doc, paras)
                self._log("③ Pass 2：逐段并发批注…")
                annos = await self._pass2(doc, paras, sk)
                self.stats.calls = list(self.client.stats)
            finally:
                await self.client.aclose()
        else:
            self._log("   未提取到可批注的正文，跳过模型调用，仅生成原页预览。")
            sk, annos = Skeleton(), {}

        self._log("④ 渲染 HTML…")
        # 渲染前先写入已有统计，使模板能展示真实耗时与 token 用量
        self.stats.seconds = time.perf_counter() - self._t0
        html_text = render_html(doc, paras, sk, annos, self.stats, course=course)
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_text(html_text, encoding="utf-8")

        self.stats.seconds = time.perf_counter() - self._t0
        self.stats.finished_at = datetime.now().isoformat(timespec="seconds")
        self._log(f"   完成，总耗时 {self.stats.seconds:.1f}s → {out_path}")
        return out_path

    # ------------------------------------------------------------------ #
    async def _pass1(self, doc: PaperDoc, paras) -> Skeleton:
        """Pass 1：抽取全局论证骨架；校验失败时降级为空骨架。"""
        user = prompts.build_pass1(doc.title, paras, doc.sections)
        raw = await self.client.json_call("pass1", prompts.SYS_PASS1, user,
                                          max_tokens=4096)
        try:
            return Skeleton(**raw)
        except ValidationError as exc:
            self._log(f"   [!] 骨架校验失败，降级为纯文本结构：{exc.error_count()} 处")
            return Skeleton(one_line_thesis=str(raw)[:200])

    async def _pass2(self, doc: PaperDoc, paras, sk: Skeleton
                     ) -> dict[str, ParaAnnotation]:
        """Pass 2：并发处理全部段落，返回 {段落 id: 批注} 映射。"""
        brief = prompts.skeleton_brief(sk)
        section_total = {}
        for p in paras:
            section_total[p.section] = section_total.get(p.section, 0) + 1

        sem_seen = {}
        tasks = []
        for i, p in enumerate(paras):
            idx = sem_seen.get(p.section, 0) + 1
            sem_seen[p.section] = idx
            position = self._position(sk, p)
            user = prompts.build_pass2(doc.title, p, brief, idx,
                                       section_total[p.section], position)
            tasks.append(self._one(p, user, brief))

        results = await asyncio.gather(*tasks)
        out: dict[str, ParaAnnotation] = {}
        for pid, anno in zip((p.id for p in paras), results):
            if anno is not None:
                out[pid] = anno
        self._log(f"   {len(out)}/{len(paras)} 段完成")
        return out

    async def _one(self, para, user: str, brief: str) -> Optional[ParaAnnotation]:
        """处理单个段落：查缓存 -> 调用模型 -> 校验高亮 -> 写缓存。

        单段失败不影响其他段落，返回 None 由上层跳过。
        """
        key = self._cache_key(para, user)
        cached = self._read_cache(key)
        if cached:
            self.stats.cache_hits += 1
            return ParaAnnotation(**cached)

        try:
            raw = await self.client.json_call(f"pass2:{para.id}",
                                              prompts.SYS_PASS2, user,
                                              max_tokens=1800)
            raw.setdefault("id", para.id)
            anno = ParaAnnotation(**raw)
            # 高亮回填校验：定位失败的片段丢弃并计数
            _, dropped = render_paragraph(para.text, anno.highlights)
            self.stats.dropped_quotes += dropped
            if dropped:
                anno.highlights = [h for h in anno.highlights
                                   if _locatable(para.text, h.quote)]
            self._write_cache(key, anno.model_dump())
            return anno
        except Exception as exc:                      # noqa: BLE001
            self._log(f"   [!] {para.id} 失败：{type(exc).__name__}: {exc}")
            return None

    # ------------------------------------------------------------------ #
    def _position(self, sk: Skeleton, p) -> str:
        """生成段落位置描述：对应的骨架节点，或标记为承接性段落。"""
        for grp, label in ((sk.thesis, "核心论点"), (sk.evidence, "实证证据"),
                           (sk.concessions, "让步/反驳"), (sk.methods, "方法论"),
                           (sk.concepts, "关键概念")):
            for n in grp:
                if p.id in n.para_ids:
                    return f"支撑骨架节点 [{n.id}]（{label}）：{n.claim}"
        return "承接性段落，未直接对应骨架节点"

    def _cache_key(self, para, user: str) -> str:
        """缓存键 = 段落 id + (模型名 | 完整提示词) 的哈希前缀。

        提示词或模型任一变化都会使缓存失效，保证结果与输入一致。
        """
        h = hashlib.sha1(f"{self.cfg.model}|{user}".encode()).hexdigest()[:10]
        return f"{para.id}.{h}"

    def _read_cache(self, key: str):
        """读取段落缓存；文件缺失或损坏时返回 None。"""
        f = self.cache_dir / key.split(".")[0][:2] / f"{key}.json"
        if f.exists():
            try:
                return json.loads(f.read_text(encoding="utf-8"))
            except Exception:                          # noqa: BLE001
                return None
        return None

    def _write_cache(self, key: str, data: dict) -> None:
        """将段落批注结果写入缓存目录。"""
        d = self.cache_dir / key.split(".")[0][:2]
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{key}.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")

    def _log(self, msg: str) -> None:
        """按 verbose 开关输出进度日志。"""
        if self.verbose:
            print(msg, flush=True)


def _locatable(text: str, quote: str) -> bool:
    """判断引用片段能否在原文中定位。"""
    from .markup import _find_span
    return _find_span(text, quote) is not None
