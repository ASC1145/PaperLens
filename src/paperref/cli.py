#!/usr/bin/env python
"""PaperLens 命令行入口。

默认服务商为 DeepSeek（base_url 与 model 的默认值均指向 DeepSeek），
仅需设置 PAPERREF_API_KEY 即可真实调用；其他 OpenAI 兼容厂商可通过
--provider / --base-url / --model 切换。

用法示例（PowerShell）::

    # 真实调用（默认 DeepSeek，先设置环境变量）
    $env:PAPERREF_API_KEY='sk-xxx'
    python -m paperref.cli paper.pdf -o out.html --course 创新实践

    # mock 模式：无需 API key 即可验证全流程与模板
    python -m paperref.cli paper.pdf -o out.html --provider mock

    # 并发基准测试：输出 1/2/4/8/16 并发的耗时曲线
    python -m paperref.cli paper.pdf -o out.html --provider mock --bench
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from .llm import LLMConfig, PRESETS
from .pipeline import Pipeline


def build_parser() -> argparse.ArgumentParser:
    """构建命令行参数解析器。"""
    ap = argparse.ArgumentParser("paperref", description="PaperLens：论文 → 双栏批注 HTML（默认 DeepSeek）")
    ap.add_argument("pdf", help="输入 PDF")
    ap.add_argument("-o", "--out", default=None,
                    help="输出 HTML（默认 out/<输入文件名>.html）")
    ap.add_argument("--course", default="", help="课程信息，显示在页头")
    ap.add_argument("--title", default="", help="覆盖论文标题")
    ap.add_argument("--provider", default="",
                    choices=[""] + list(PRESETS) + ["mock"],
                    help="预置厂商参数；缺省使用环境变量配置（默认 DeepSeek）")
    ap.add_argument("--base-url", default="", help="自定义 API 地址")
    ap.add_argument("--model", default="", help="模型名")
    ap.add_argument("--concurrency", type=int, default=8, help="并发请求数")
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 段（调试）")
    ap.add_argument("--mock", action="store_true", help="等同 --provider mock")
    ap.add_argument("--bench", action="store_true",
                    help="跑 1/2/4/8/16 并发的时间曲线")
    ap.add_argument("--mock-tps", type=float, default=25.0,
                    help="mock 模式模拟的每秒 token 数")
    ap.add_argument("--no-thinking", action="store_true",
                    help="关闭模型思考模式（deepseek-flash 等默认开启思考的模型建议加上）")
    ap.add_argument("--no-cache", action="store_true")
    return ap


async def run_once(args, concurrency: int, quiet: bool = False,
                   cache_dir: str = ".cache") -> float:
    """按给定并发数执行一次完整流水线。

    Returns:
        本次运行的总耗时（秒）。
    """
    cfg = LLMConfig()
    if args.provider and args.provider != "mock":
        cfg.base_url = PRESETS[args.provider]["base_url"]
        cfg.model = PRESETS[args.provider]["model"]
    if args.base_url:
        cfg.base_url = args.base_url
    if args.model:
        cfg.model = args.model
    if args.no_thinking:
        cfg.enable_thinking = False

    out = args.out or str(Path("out") / (Path(args.pdf).stem + ".html"))
    if args.bench:
        stem = Path(out).stem
        out = f"{stem}.c{concurrency}.html"

    pipe = Pipeline(cfg=cfg, mock=(args.mock or args.provider == "mock"),
                    mock_tps=args.mock_tps, concurrency=concurrency,
                    cache_dir=cache_dir if not args.no_cache else ".cache_none",
                    verbose=not quiet, limit=args.limit or None)
    await pipe.run(args.pdf, out, title_override=args.title, course=args.course)
    return pipe.stats.seconds


async def bench(args) -> None:
    """并发基准测试：依次以 1/2/4/8/16 并发运行并打印耗时对比。"""
    print(f"{'并发':>4} {'墙钟(s)':>10} {'加速比':>8} {'模型调用':>10}")
    base = None
    for c in (1, 2, 4, 8, 16):
        # 每轮使用独立缓存目录，避免后续轮次全部命中缓存而测不出并发效果
        run_dir = f".cache_bench/c{c}"
        s = await run_once(args, c, quiet=True, cache_dir=run_dir)
        base = base or s
        print(f"{c:>4} {s:>10.1f} {base/s:>7.1f}x {(args.limit or 26) + 1:>10}")


def main(argv=None) -> int:
    """CLI 主函数。返回进程退出码。"""
    args = build_parser().parse_args(argv)
    if not Path(args.pdf).exists():
        print(f"找不到文件：{args.pdf}", file=sys.stderr)
        return 2
    if args.bench:
        asyncio.run(bench(args))
    else:
        asyncio.run(run_once(args, args.concurrency))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())