"""为可确定的单行原生公式提供 LaTeX，遇到歧义时仅保留原图。"""
from __future__ import annotations

import re
from statistics import median

import pymupdf as fitz


_GREEK = dict(zip(
    "αβγδεζηθικλμνξπρστυφχψωΓΔΘΛΞΠΣΥΦΨΩ",
    "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi "
    "pi rho sigma tau upsilon phi chi psi omega Gamma Delta Theta Lambda Xi "
    "Pi Sigma Upsilon Phi Psi Omega".split(),
))
_COMMANDS = {**_GREEK, "×": "times", "·": "cdot", "÷": "div", "±": "pm",
             "≤": "leq", "≥": "geq", "≈": "approx", "≠": "neq", "≡": "equiv"}
_SCRIPTS = {c: ("^", str(i)) for i, c in enumerate("⁰¹²³⁴⁵⁶⁷⁸⁹")}
_SCRIPTS.update({c: ("_", str(i)) for i, c in enumerate("₀₁₂₃₄₅₆₇₈₉")})
_UNSAFE_FONT = re.compile(r"symbol|dingbat|wingding|glyphless|nonunicode|cmsy|cmex", re.I)


def formula_lines(page: fitz.Page) -> list[dict]:
    """每页只提取一次原始字符坐标。缺少 Unicode 映射时保留缺字符号，避免猜测。"""
    flags = fitz.TEXTFLAGS_RAWDICT & ~fitz.TEXT_PRESERVE_IMAGES
    flags &= ~getattr(fitz, "TEXT_USE_CID_FOR_UNKNOWN_UNICODE", 0)
    return [line for block in page.get_text("rawdict", flags=flags)["blocks"]
            for line in block.get("lines", ())]


def _span_text(spans: list[dict]) -> str:
    """按横坐标重排，用正常字号字符的基线识别真正的上下标。"""
    size = max(s["size"] for s in spans)
    if size <= 0:
        return ""
    glyphs = sorted(((c, s["size"]) for s in spans for c in s["chars"]),
                    key=lambda pair: pair[0]["origin"][0])
    # 以正常字号字符的基线为准：span 原点可能被个别跨基线空格带偏。
    baseline = median(g["origin"][1] for g, h in glyphs if h >= 0.9 * size)
    parts = []
    right = None
    script = ""
    script_x = 0.0
    for glyph, height in glyphs:
        char = glyph["c"].replace("−", "-")
        x, y = glyph["origin"]
        offset = (y - baseline) / size
        if char.isspace():
            parts.append(" ")
            script = ""
            continue
        if right is not None and x - right > size:
            return ""
        if abs(offset) <= 0.09 and height >= 0.85 * size:
            mark, char = _SCRIPTS.get(char, ("", char))
        elif 0.14 <= abs(offset) <= 0.65 and 0.45 * size <= height <= 0.85 * size:
            mark = "^" if offset < 0 else "_"
        else:
            return ""
        if mark:
            if (right is None or not re.fullmatch(r"[A-Za-z0-9]", char)
                    or x - right > size * 0.35):
                return ""
            # 允许同一基底上的单字符上下标。交错的多位上下标不能仅按 x 排序。
            if script and mark != script and abs(x - script_x) > size * 0.15:
                return ""
            if mark == script:
                parts[-1] = parts[-1][:-1] + char + "}"
            elif parts[-1][-1].isalnum() or parts[-1][-1] in ")}":
                parts.append(mark + "{" + char + "}")
                script_x = x
            else:
                return ""
        elif char in _COMMANDS or re.fullmatch(r"[A-Za-z0-9=+*/^_().,<>-]", char):
            parts.append(char)
        else:
            return ""
        script = mark
        right = glyph["bbox"][2]
    return " ".join("".join(parts).split())


def formula_latex(area: fitz.Rect, drawings: list[dict], lines: list[dict]) -> str:
    """仅转写完整、横排、无矢量构件的数学式，失败时返回空字符串。"""
    # 分数线既可能是高度为零的直线，也可能是极细的实心矩形。
    if any(area.intersects(path["rect"] + (-0.3, -0.3, 0.3, 0.3)) for path in drawings):
        return ""
    spans = []
    # 不遗漏因水平间距而被版面分析拆到另一个块中的小字号字符。
    near = area + (-12, 0, 12, 0)
    for line in lines:
        rect = fitz.Rect(line["bbox"])
        if not near.intersects(rect):
            continue
        if line["wmode"] or line["dir"][0] < 0.999 or rect not in area + (-0.5, -0.5, 0.5, 0.5):
            return ""
        if any(_UNSAFE_FONT.search(s["font"]) for s in line["spans"]):
            return ""
        spans.extend(line["spans"])
    if not spans:
        return ""
    text = _span_text(spans)
    if not text or not re.search(r"[=+*/<>≈≡≠≤≥±×·÷^-]", text):
        return ""
    # 明文的 ^2、_i 也统一用花括号，相邻的双位数字应属于同一指数。
    text = re.sub(r"([_^])([0-9]+|[A-Za-z])", r"\1{\2}", text)
    compact = text.replace(" ", "")
    # 跳过空上下标、重复上下标、可疑正文、残缺运算以及不配对的括号。
    if re.search(r"[_^](?!\{)|([_^])\{[^}]+\}\1|(?:[_^]\{[^}]+\}){3}", compact):
        return ""
    if re.search(r"[A-Za-z]{6,}|\.(?!\d)", compact):
        return ""
    if re.search(r"(?:^|[=+*/(<>,≈≡≠≤≥±×·÷-])(?:[=+*/)<>,≈≡≠≤≥×·÷_^]|$)", compact):
        return ""
    depth = 0
    for char in compact:
        depth += (char == "(") - (char == ")")
        if depth < 0:
            return ""
    if depth:
        return ""
    latex = "".join("\\" + _COMMANDS[c] + " " if c in _COMMANDS else c for c in text)
    return " ".join(latex.split())
