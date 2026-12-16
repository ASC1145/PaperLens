"""检查 OCR 的重试上限、候选结果选择和倾斜行的阅读顺序。"""
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf

from paperref import ocr


TESSDATA = Path(__file__).resolve().parents[1] / ".cache" / "tessdata"
PROSE = "Students read the article and compared their answers."
NOISY = "Students read the article ! ? 3 2 : 1 # +"


def words(text, y=20, height=12):
    result = []
    x = 10
    for word in text.split():
        end = x + len(word) * 5
        result.append((x, y, end, y + height, word))
        x = end + 4
    return result


class OCRTests(unittest.TestCase):
    def setUp(self):
        self.pdf = pymupdf.open()
        self.addCleanup(self.pdf.close)
        self.page = self.pdf.new_page()

    def recognize_with(self, *results):
        with patch.object(Path, "is_file", return_value=True), \
                patch.object(ocr, "_read_words", side_effect=results) as read:
            lines, warning = ocr.recognize(self.page, tessdata=TESSDATA)
        return [line["text"] for line in lines], warning, [c.args[2] for c in read.call_args_list]

    def test_readable_page_needs_one_pass(self):
        lines, warning, dpis = self.recognize_with(words(PROSE))
        self.assertEqual((lines, warning, dpis), ([PROSE], "", [250]))

    def test_empty_page_retries_once_with_bounded_resolution(self):
        lines, warning, dpis = self.recognize_with([], words(PROSE))
        self.assertEqual((lines, warning), ([PROSE], ""))
        self.assertEqual(len(dpis), 2)
        self.assertGreater(dpis[1], dpis[0])
        self.assertLessEqual(self.page.rect.height * dpis[1] / 72, 4200)

    def test_oversized_page_stays_bounded_and_warns_when_both_attempts_fail(self):
        self.page = self.pdf.new_page(width=2400, height=3600)
        lines, warning, dpis = self.recognize_with([], [])
        self.assertEqual(lines, [])
        self.assertIn("OCR", warning)
        self.assertEqual(len(set(dpis)), 2)
        self.assertLessEqual(self.page.rect.height * max(dpis) / 72, 4200)

    def test_a_few_words_cannot_replace_the_first_attempt(self):
        lines, warning, dpis = self.recognize_with(words(NOISY), words("One stray label"))
        self.assertEqual(lines, [NOISY])
        self.assertTrue(warning)
        self.assertEqual(len(dpis), 2)

    def test_failed_retry_keeps_first_attempt_and_restores_rotation(self):
        self.page.set_rotation(90)
        lines, warning, _ = self.recognize_with(words(NOISY), RuntimeError("unavailable"))
        self.assertEqual(self.page.rotation, 90)
        self.assertEqual(lines, [NOISY])
        self.assertIn("重试失败", warning)

    def test_overlapping_boxes_do_not_interleave_slanted_rows(self):
        second = "Each reader wrote a brief summary."
        boxes = words(PROSE, y=20, height=38) + words(second, y=35, height=38)
        lines = list(ocr._lines(boxes, 1))
        self.assertEqual([line["text"] for line in lines], [PROSE, second])
        self.assertEqual(lines[0]["y1"], 58)

    @unittest.skipUnless((TESSDATA / "eng.traineddata").is_file(), "未安装英文 OCR 语言包")
    def test_small_print_scan(self):
        # 小字扫描页在低分辨率渲染时笔画容易粘连。
        text = ("Students read a short article about the history of libraries. "
                "Each reader then wrote a summary of the central argument. "
                "The researchers compared their answers with the original text.")
        self.page = self.pdf.new_page(width=260, height=110)
        with pymupdf.open() as source:
            page = source.new_page(width=260, height=110)
            self.assertGreaterEqual(page.insert_textbox((15, 20, 245, 100), text, fontsize=1.8), 0)
            self.page.insert_image(self.page.rect, pixmap=page.get_pixmap(dpi=540))
        lines, warning = ocr.recognize(self.page, tessdata=TESSDATA)
        body = " ".join(line["text"] for line in lines).lower()
        self.assertFalse(warning)
        self.assertIn("short article", body)
        self.assertGreater(len(body.split()), 12)
