"""用原生 PDF 字符和布局验证保守的 LaTeX 转写。"""
import unittest

import pymupdf as fitz

from paperref.formula import formula_latex, formula_lines


class FormulaTests(unittest.TestCase):
    def setUp(self):
        doc = fitz.open()
        self.addCleanup(doc.close)
        self.page = doc.new_page(width=480, height=600)

    def write(self, x, y, text, size=14):
        self.page.insert_text((x, y), text, fontsize=size)
        return x + fitz.get_text_length(text, fontsize=size)

    def latex(self, area=None):
        return formula_latex(area or self.page.rect, self.page.get_drawings(),
                             formula_lines(self.page))

    def test_native_greek_and_arithmetic_share_page(self):
        self.write(30, 50, "m = P / n")
        self.write(240, 50, "y = a x + b")
        self.page.insert_font(fontname="F0", fontbuffer=fitz.Font(fontname="helv").buffer)
        self.page.insert_text((30, 100), "α = β x + γ", fontname="F0", fontsize=14)
        lines = formula_lines(self.page)
        for box, expected in [((25, 30, 150, 60), "m = P / n"),
                              ((225, 30, 350, 60), "y = a x + b"),
                              ((25, 80, 180, 110), r"\alpha = \beta x + \gamma")]:
            with self.subTest(expected=expected):
                self.assertEqual(formula_latex(fitz.Rect(box), [], lines), expected)

    def test_positioned_superscript_and_subscript(self):
        x = self.write(60, 106, "x")
        x = self.write(x, 110, "i", 9)
        x = self.write(x + 3, 106, " = mc")
        self.write(x, 99, "2", 9)
        self.assertEqual(self.latex(), "x_{i} = mc^{2}")

    def test_overlapping_scripts_do_not_move_normal_text(self):
        x = self.write(60, 158, "y = x")
        self.write(x, 153, "2", 10)
        self.write(x, 163, "i", 10)
        self.write(x + 9, 158, " + b")
        self.assertEqual(self.latex(), "y = x^{2}_{i} + b")

    def test_interleaved_script_digits_are_ambiguous(self):
        x = self.write(60, 158, "y = x")
        self.write(x, 153, "23", 10)
        self.write(x, 163, "ij", 10)
        self.assertEqual(self.latex(), "")

    def test_explicit_and_unicode_scripts(self):
        self.write(40, 50, "E = mc^2")
        self.write(40, 100, "E = mc²")
        for y in (50, 100):
            self.assertEqual(self.latex(fitz.Rect(30, y - 20, 160, y + 10)), "E = mc^{2}")

    def test_stacked_fraction_is_never_flattened(self):
        x = self.write(60, 214, "f(x) = ")
        self.write(x + 1, 204, "x + 1", 12)
        self.write(x + 1, 224, "x - 1", 12)
        self.page.draw_line((x, 209), (x + 33, 209))
        self.assertEqual(self.latex(), "")

    def test_ambiguous_or_incomplete_text_is_rejected(self):
        for i, text in enumerate(("x =", "a = (x + y", "y = x +", "z = x^",
                                  r"x = \foo", " ²x = a")):
            y = 50 + i * 50
            self.write(40, y, text)
            with self.subTest(text=text):
                self.assertEqual(self.latex(fitz.Rect(30, y - 20, 200, y + 10)), "")
        self.page.insert_text((50, 345), "D = a + b", fontname="symb")
        self.assertEqual(self.latex(fitz.Rect(40, 315, 180, 360)), "")
        self.write(40, 430, "x = a + b")
        self.assertEqual(self.latex(fitz.Rect(35, 400, 80, 445)), "")
