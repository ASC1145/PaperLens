"""检查图表和公式截图的内容、坐标与去重，不依赖外部文件。"""
import base64
import unittest
from unittest.mock import patch

import pymupdf

from paperref.extract import _page_blocks
from paperref.visuals import detect_visuals, image_uri


def decode(uri):
    return pymupdf.Pixmap(base64.b64decode(uri.split(",", 1)[1], validate=True))


class VisualTests(unittest.TestCase):
    def setUp(self):
        doc = pymupdf.open()
        self.addCleanup(doc.close)
        self.page = doc.new_page(width=600, height=800)

    def detect(self):
        return detect_visuals(self.page, _page_blocks(self.page))

    def test_rotation_keeps_clip_content_and_unrotated_location(self):
        page = self.page
        page.draw_rect((30, 320, 180, 380), fill=(1, 0, 0))
        for angle in (0, 90, 180, 270):
            with self.subTest(angle=angle):
                page.set_rotation(angle)
                chart, = self.detect()
                self.assertEqual(chart.kind, "figure")
                self.assertEqual(chart.bbox, [30, 320, 180, 380])
                image = decode(chart.src)
                self.assertEqual(image.width > image.height, angle in (0, 180))
                self.assertEqual(image.pixel(image.width // 2, image.height // 2), (255, 0, 0))

    def test_columns_keep_superscript_and_exclude_inline_math(self):
        page = self.page
        page.insert_text((35, 35), "PAPERLENS / SYNTHETIC SAMPLE")
        page.insert_text((35, 65), "The value x = 1 was used in all experiments.")
        page.insert_text((35, 90), "Fig. 2. x = a + b.")
        page.insert_text((35, 110), "We set x = 0.")
        page.insert_text((330, 110), "DOI: 10.1234/abc.123")
        page.insert_text((110, 150), "E = mc", fontsize=14)
        page.insert_text((155, 142), "2", fontsize=9)
        page.insert_text((380, 150), "F = ma", fontsize=14)
        left, right = self.detect()
        self.assertEqual([left.kind, right.kind], ["formula", "formula"])
        self.assertIn("^{2}", left.latex)
        self.assertEqual(right.latex.replace(" ", ""), "F=ma")
        self.assertGreater(left.bbox[2], 155)
        self.assertLess(left.bbox[2], 300)
        self.assertGreater(right.bbox[0], 300)

    def test_letters_with_subscripts_do_not_look_like_two_words(self):
        for x, y, text, size in [(140, 230, "x", 14), (147, 234, "i", 9),
                                 (151, 230, " = a+b", 14), (192, 234, "j", 9)]:
            self.page.insert_text((x, y), text, fontsize=size)
        formula, = self.detect()
        self.assertEqual(formula.latex.replace(" ", ""), "x_{i}=a+b_{j}")

    def test_stacked_fraction_stays_together(self):
        page = self.page
        page.insert_text((40, 280), "f(x) =")
        page.insert_text((70, 270), "x + 1")
        page.draw_line((70, 275), (100, 275))
        page.insert_text((70, 289), "x - 1")
        formula, = self.detect()
        self.assertEqual(formula.kind, "formula")
        self.assertEqual(formula.latex, "", "不能把分子、分母连成一行")
        self.assertLess(formula.bbox[1], 264)
        self.assertGreater(formula.bbox[3], 289)

    def test_failed_grid_detection_keeps_formula(self):
        page = self.page
        for x in [10, 55, 100]:
            page.draw_line((x, 40), (x, 75))
        page.insert_text((110, 210), "E = mc^2")
        with patch.object(pymupdf.Page, "find_tables", return_value=None):
            with self.assertWarnsRegex(RuntimeWarning, "表格检测失败"):
                formula, = self.detect()
        self.assertEqual(formula.kind, "formula")

    def test_borderless_columns_and_vector_labels(self):
        page = self.page
        data = [("Method", "Accuracy"), ("A", "0.76"), ("B", "0.89")]
        for i, cells in enumerate(data):
            for j, text in enumerate(cells):
                page.insert_text((45 + j * 100, 200 + i * 23), text)
        page.draw_rect((340, 212, 395, 255), fill=(0, 0, 1))
        page.draw_rect((410, 185, 465, 255), fill=(0, 0, 1))
        page.insert_text((360, 268), "A")
        page.insert_text((430, 268), "B")
        page.insert_text((340, 282), "Fig. 1. Accuracy.")
        visuals = self.detect()
        self.assertEqual(next(v.cells for v in visuals if v.kind == "table"),
                         [list(row) for row in data])
        regions = {v.kind: v.bbox for v in visuals}
        self.assertEqual(set(regions), {"table", "figure"})
        self.assertLess(regions["table"][2], 300)
        self.assertGreater(regions["figure"][3], 268)
        self.assertLess(regions["figure"][3], 282)

    def add_grid(self, merge_header=False):
        rows = [["Method", "Score"], ["A, B", "-0.53"], ["Sample", ""]]
        for i in range(4):
            y = 150 + 30 * i
            self.page.draw_line((45, y), (315, y))
        for x in (45, 180, 315):
            y = 180 if merge_header and x == 180 else 150
            self.page.draw_line((x, y), (x, 240))
        if merge_header:
            rows[0] = ["Merged label", ""]
        for i, row in enumerate(rows):
            for j, value in enumerate(row):
                if value:
                    self.page.insert_text((55 + j * 135, 170 + i * 30), value)
        return rows

    def test_grid_preserves_negative_numbers_empty_cells_and_orientation(self):
        rows = self.add_grid()
        for angle in (0, 90, 180, 270):
            with self.subTest(angle=angle):
                self.page.set_rotation(angle)
                table, = self.detect()
                self.assertEqual(table.kind, "table")
                self.assertEqual(table.cells, rows)
                self.assertEqual(self.page.rotation, angle)

    def test_sideways_text_uses_its_own_reading_direction(self):
        rows = [["Method", "Score"], ["A", "0.78"], ["B", "0.85"]]
        for x in (120, 150, 180, 210):
            self.page.draw_line((x, 480), (x, 730))
        for y in (480, 605, 730):
            self.page.draw_line((120, y), (210, y))
        for i, row in enumerate(rows):
            for j, cell in enumerate(row):
                self.page.insert_text((140 + i * 30, 725 - j * 125), cell, rotate=90)
        table, = self.detect()
        self.assertEqual(table.cells, rows)

    def test_merged_header_and_ragged_borderless_table_keep_only_images(self):
        self.add_grid(merge_header=True)
        for i, row in enumerate([("Method", "Hits", "Time"), ("A", "1"), ("B", "2", "3")]):
            for j, value in enumerate(row):
                self.page.insert_text((45 + 100 * j, 310 + 23 * i), value)
        visuals = self.detect()
        self.assertEqual([v.kind for v in visuals], ["table", "table"])
        for table in visuals:
            self.assertFalse(table.cells)
            self.assertGreater(decode(table.src).width, 100)

    def test_cell_read_error_does_not_remove_screenshots(self):
        self.add_grid()
        self.page.insert_text((100, 440), "F = ma")
        with patch("paperref.visuals._table_cells", side_effect=RuntimeError("bad table")):
            with self.assertWarnsRegex(RuntimeWarning, "已保留截图"):
                table, formula = self.detect()
        self.assertFalse(table.cells)
        self.assertTrue(formula.latex)
        self.assertTrue(table.src)

    def test_preview_uses_smaller_encoding_at_same_resolution(self):
        self.page.insert_text((50, 180), "Caption with a few words.")
        pix = self.page.get_pixmap(matrix=pymupdf.Matrix(120 / 72, 120 / 72))
        expected = min(pix.tobytes("png"), pix.tobytes("jpeg", jpg_quality=88), key=len)
        uri = image_uri(self.page)
        self.assertEqual(base64.b64decode(uri.split(",", 1)[1]), expected)
        self.assertEqual((decode(uri).width, decode(uri).height), (pix.width, pix.height))

    def test_aligned_prose_is_not_a_table(self):
        for i in range(3):
            self.page.insert_text((40, 80 + i * 25), "The two columns are aligned.")
            self.page.insert_text((330, 80 + i * 25), "2025 was a year of rapid change.")
        self.assertEqual(self.detect(), [])

    def test_logo_and_full_scan_are_not_figures(self):
        page = self.page
        with pymupdf.open() as source:
            src = source.new_page(width=150, height=200)
            src.insert_text((10, 50), "Scanned page")
            pix = src.get_pixmap()
        page.insert_image(page.rect, pixmap=pix)
        page.insert_image((30, 20, 45, 40), pixmap=pix)
        self.assertEqual(self.detect(), [])

    def test_large_page_preview_has_bounded_resolution(self):
        with pymupdf.open() as doc:
            page = doc.new_page(width=9500, height=14000)
            pix = decode(image_uri(page))
            self.assertLessEqual(max(pix.width, pix.height), 2400)
