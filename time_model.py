"""耗时对比模型：估算「整篇一次生成」与「本项目分层并发」两种方案的耗时。

用于实验分析：所有数字均由同一组输入（原文长度统计）经可解释的
公式推导得出，无需实际调用 API 即可给出对比结论。

运行方式::

    python time_model.py
"""
from __future__ import annotations

import math
import sys

sys.path.insert(0, "src")

# 基准样本：一份整篇生成的 HTML 的实测构成（由脚本统计得出）
EN_CHARS = 28_366        # 英文原文字符数
ZH_CJK = 5_993           # 中文译文汉字数
NOTE_CJK = 7_436         # 批注汉字数
CSS_JS = 15_000          # 样式与脚本字符数
N_PARA = 26              # 本项目抽取到的正文段数
N_PARA_OLD = 33          # 基准 HTML 的段数（含图注等）

# token 换算系数：英文约 3.6 字符/token；中文约 1.6 字符/token；HTML 标签约 2.6 字符/token
def en_tok(c): return c / 3.6
def zh_tok(c): return c / 1.6


def old_plan():
    """基准方案：整篇 HTML（原文 + 译文 + 批注 + CSS/JS）一次性生成。"""
    html_tags = N_PARA_OLD * 9 * 14          # 每段约 9 个高亮 span，每个约 14 字符
    out = (en_tok(EN_CHARS) + zh_tok(ZH_CJK) + zh_tok(NOTE_CJK)
           + en_tok(CSS_JS) + en_tok(html_tags))
    return {
        "calls": 1,
        "out_tok": out,
        "wall": out / 21.0 / 60,             # 由实测约 20 min 反推生成速度 ≈ 21 tok/s
        "note": "整篇 HTML 一次生成",
    }


def new_plan(concurrency: int, cached: bool = False):
    """本项目方案：Pass 1 骨架 + Pass 2 逐段并发，可选缓存全命中。

    Args:
        concurrency: Pass 2 并发数。
        cached: 为 True 时假设全部段落命中缓存，仅剩渲染耗时。
    """
    # Pass 1：输入为全文摘要（约 3000 字符），输出骨架约 700 token
    pass1_out = 700
    # Pass 2：每段输出 = 译文 + 高亮（含 quote 复制）+ 批注，不含英文原文与 CSS
    per_para = (zh_tok(ZH_CJK / N_PARA) + zh_tok(NOTE_CJK / N_PARA)
                + 130)                                   # quote 与 JSON 键名的固定开销
    pass2_out = per_para * N_PARA
    out = pass1_out + pass2_out
    t_pass1 = 1.2 + pass1_out / 21.0
    t_para = 1.2 + per_para / 21.0
    if cached:
        wall = 0.2
    else:
        wall = t_pass1 + math.ceil(N_PARA / concurrency) * t_para + 0.2
    return {
        "calls": N_PARA + 1,
        "out_tok": out,
        "wall": wall / 60,
        "note": f"并发 {concurrency}{' + 缓存' if cached else ''}",
    }


def main():
    """打印方案对比表、提速拆解与生成速度敏感性分析。"""
    old = old_plan()
    print("=" * 68)
    print(f"{'方案':<26}{'调用次数':>8}{'输出tok':>10}{'墙钟(min)':>12}")
    print("-" * 68)
    rows = [("旧：整篇一次生成", old)]
    for c in (1, 2, 4, 8, 16):
        rows.append((f"新：并发 {c}", new_plan(c)))
    rows.append(("新：并发 8 + 缓存", new_plan(8, cached=True)))
    for name, r in rows:
        print(f"{name:<26}{r['calls']:>8}{r['out_tok']:>10,.0f}{r['wall']:>12.1f}")
    print("=" * 68)

    base = old["wall"]
    c8 = new_plan(8)["wall"]
    print(f"输出 token：{old['out_tok']:,.0f} → {new_plan(8)['out_tok']:,.0f} "
          f"（-{100*(1-new_plan(8)['out_tok']/old['out_tok']):.0f}%）")
    print(f"墙钟：{base:.1f} min → {c8:.1f} min （{base/c8:.1f}x 提速）")
    print(f"其中「减少输出」贡献 {old['out_tok']/new_plan(8)['out_tok']:.1f}x，"
          f"「并发」贡献 {new_plan(1)['wall']/c8:.1f}x")

    # 生成速度敏感性分析：不同 tok/s 下的墙钟（并发 8）
    print("\n不同生成速度下（并发 8）的墙钟：")
    for tps in (15, 21, 30, 50, 80):
        p = new_plan(8)
        per_para = p["out_tok"] / N_PARA
        t_para = 1.2 + per_para / tps
        wall = 1.2 + 700 / tps + math.ceil(N_PARA / 8) * t_para + 0.2
        print(f"  {tps:>3} tok/s → {wall/60:>5.1f} min")


if __name__ == "__main__":
    main()