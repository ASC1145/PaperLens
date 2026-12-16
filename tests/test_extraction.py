"""使用临时合成 PDF 测试本地抽取，无需模型服务。"""
import base64
import tempfile
import unittest
from pathlib import Path

import pymupdf

from paperref.extract import extract


TESSDATA = Path(__file__).resolve().parents[1] / ".cache" / "tessdata"
BODY = (
    "Students read a short article about the history of libraries. "
    "Each reader then wrote a summary of the central argument. "
    "The researchers compared their answers with the original text."
)


class ExtractionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "sample.pdf"
        self.pdf = pymupdf.open()
        self.addCleanup(self.pdf.close)

    def read(self, tessdata=None):
        self.pdf.save(str(self.path))
        if tessdata is None:
            tessdata = self.path.parent / "empty"
            tessdata.mkdir()
        return extract(str(self.path), tessdata=str(tessdata))

    def write_body(self, page, text=BODY, x=50, y=60, width=490):
        space = page.insert_textbox((x, y, x + width, y + 165), text, fontsize=12)
        self.assertGreaterEqual(space, 0, "测试段落未能写入 PDF")

    def add_scan(self):
        with pymupdf.open() as source:
            self.write_body(source.new_page(), "Library records were digitized. " + BODY)
            image = source[0].get_pixmap(dpi=200).tobytes("png")
        page = self.pdf.new_page()
        page.insert_image(page.rect, stream=image)

    def assert_image(self, src):
        header, encoded = src.split(",", 1)
        self.assertRegex(header, r"^data:image/\w+;base64$")
        pixmap = pymupdf.Pixmap(base64.b64decode(encoded, validate=True))
        self.assertGreater(min(pixmap.width, pixmap.height), 0)

    def test_native_columns_keep_reading_order(self):
        page = self.pdf.new_page()
        names = ["Garden", "Forest", "Valley", "River", "Island", "Mountain"]
        # 故意按先行后列写入，检验抽取器能还原先左栏再右栏的顺序。
        for i in (0, 3, 1, 4, 2, 5):
            self.write_body(page, names[i] + " paths were mapped. " + BODY,
                            x=40 + 280 * (i // 3), y=50 + 215 * (i % 3), width=230)
        doc = self.read()
        self.assertEqual([p.text.split()[0] for p in doc.paragraphs], names)
        self.assertFalse(doc.previews[0].ocr)
        self.assertFalse(doc.previews[0].warning)

    @unittest.skipUnless((TESSDATA / "eng.traineddata").is_file(), "未安装英文 OCR 语言包")
    def test_only_scanned_page_needs_ocr(self):
        self.write_body(self.pdf.new_page(), "Native text is searchable. " + BODY)
        self.add_scan()
        doc = self.read(TESSDATA)
        self.assertEqual([(p.page, p.ocr) for p in doc.previews], [(1, False), (2, True)])
        self.assertEqual(sum("Native text" in p.text for p in doc.paragraphs), 1)
        scanned = " ".join(p.text for p in doc.paragraphs if p.page == 2).lower()
        self.assertIn("library records", scanned)
        self.assertFalse(doc.visuals, "扫描页的整页底图不应重复插入正文")

    @unittest.skipUnless((TESSDATA / "eng.traineddata").is_file(), "未安装英文 OCR 语言包")
    def test_rotated_scan_with_native_running_header(self):
        self.add_scan()
        page = self.pdf[-1]
        page.insert_text((36, 35), "Journal of reading research and the history of public libraries")
        page.set_rotation(90)
        doc = self.read(TESSDATA)
        self.assertTrue(doc.previews[0].ocr)
        self.assertIn("library records", " ".join(p.text for p in doc.paragraphs).lower())
        with pymupdf.open(str(self.path)) as source:
            self.assertEqual(source[0].rotation, 90)

    def test_boxed_prose_keeps_text(self):
        page = self.pdf.new_page()
        page.draw_rect((35, 48, 552, 150), fill=(0.9, 0.9, 0.9))
        body = "This is a short paragraph in a shaded box. Its text should be preserved."
        self.write_body(page, body)
        doc = self.read()
        self.assertEqual([p.text for p in doc.paragraphs], [body])
        self.assertFalse(doc.visuals)

    def test_missing_ocr_data_preserves_scan_and_blank_page(self):
        self.add_scan()
        self.pdf.new_page()
        doc = self.read()
        self.assertEqual(doc.paragraphs, [])
        self.assertEqual([p.page for p in doc.previews], [1, 2])
        self.assertRegex(doc.previews[0].warning, r"(?i)ocr|traineddata|语言包")
        for preview in doc.previews:
            self.assertFalse(preview.ocr)
            self.assert_image(preview.src)

    @unittest.skipUnless((TESSDATA / "eng.traineddata").is_file(), "未安装英文 OCR 语言包")
    def test_scanned_columns_below_full_width_introduction(self):
        first = self.pdf.new_page()
        first.insert_text((50, 52), "1 Results", fontsize=22)
        self.write_body(first, y=88)
        with pymupdf.open() as source:
            page = source.new_page()
            page.insert_text((50, 52), "2 Discussion", fontsize=18)
            self.write_body(page, y=88)
            for i, name in enumerate(("Garden", "Forest", "River", "Island")):
                self.write_body(page, name + " paths were mapped. " + BODY,
                                x=42 + 275 * (i // 2), y=220 + 235 * (i % 2), width=225)
            scan = self.pdf.new_page()
            scan.insert_image(scan.rect, pixmap=page.get_pixmap(dpi=180))
            scan.insert_text((275, 815), "12")  # 扫描件附有原生页码
        doc = self.read(TESSDATA)
        self.assertTrue(doc.previews[1].ocr)
        self.assertEqual([s.slug for s in doc.sections if s.level == 1], ["results", "discussion"])
        scanned = [p for p in doc.paragraphs if p.page == 2]
        self.assertEqual([p.text.split()[0] for p in scanned],
                         ["Students", "Garden", "Forest", "River", "Island"])
        self.assertEqual({p.section for p in scanned}, {"discussion"})

    def test_paragraph_continued_on_next_page(self):
        self.write_body(self.pdf.new_page(), BODY + " They repeated the experiment")
        self.write_body(self.pdf.new_page(), "with a second class. " + BODY)
        doc = self.read()
        self.assertEqual(len(doc.paragraphs), 1)
        paragraph = doc.paragraphs[0]
        self.assertIn("experiment with a second class", paragraph.text)
        self.assertEqual((paragraph.page, paragraph.end_page), (1, 2))

    def test_visuals_are_anchored_once_and_do_not_enter_prose(self):
        page = self.pdf.new_page()
        self.write_body(page)
        with pymupdf.open() as source:
            chart = source.new_page(width=300, height=120)
            for x, height in [(40, 35), (125, 75), (210, 100)]:
                chart.draw_rect((x, 110 - height, x + 50, 110), fill=(0, 0.4, 0.8))
            page.insert_image((145, 180, 445, 300), stream=chart.get_pixmap().tobytes("png"))
        for i in range(4):
            page.draw_line((120, 360 + 36 * i), (480, 360 + 36 * i))
            page.draw_line((120 + 120 * i, 360), (120 + 120 * i, 468))
        for row, cells in enumerate([("Trial", "Time", "Score"), ("1", "12.34", "97.21"),
                                     ("2", "23.45", "89.63")]):
            for col, value in enumerate(cells):
                page.insert_text((132 + 120 * col, 383 + 36 * row), value)
        page.insert_text((220, 555), "y = a x + b", fontsize=16)
        doc = self.read()
        self.assertEqual([p.text for p in doc.paragraphs], [BODY])
        self.assertCountEqual([item.kind for item in doc.visuals], ["figure", "table", "formula"])
        for item in doc.visuals:
            self.assertEqual((item.page, item.anchor_id, item.before),
                             (1, doc.paragraphs[0].id, False))
            self.assert_image(item.src)
