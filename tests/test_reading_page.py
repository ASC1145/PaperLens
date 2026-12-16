"""验证 PDF 抽取到 HTML 的边界，不调用在线服务。"""
import asyncio
import base64
import csv
import io
import re
import tempfile
import unittest
from html import unescape
from pathlib import Path
from unittest.mock import patch

import pymupdf

from paperref.pipeline import Pipeline
from paperref.render import render_html
from paperref.schema import (PagePreview, PaperDoc, Paragraph, RunStats, Section,
                             Skeleton, Visual)


class ReadingPageTests(unittest.TestCase):
    def test_image_only_pdf_needs_no_api_key(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "illustration.pdf"
            output = source.with_suffix(".html")
            with pymupdf.open() as pdf:
                page = pdf.new_page()
                page.draw_rect((70, 220, 480, 340), fill=(0.2, 0.4, 0.6))
                pdf.save(str(source))
            with patch("paperref.pipeline.LLMClient") as client:
                pipeline = Pipeline(verbose=False)
                asyncio.run(pipeline.run(str(source), str(output)))
                client.assert_not_called()
            self.assertFalse(pipeline.stats.calls)
            html = output.read_text(encoding="utf-8")
            self.assertIn('id="page-1" open', html)
            self.assertEqual(html.count('src="data:image/'), 1)
            self.assertNotIn('id="c-skeleton"', html)
            self.assertNotIn('id="legend"', html)

    def test_preview_links_and_order_under_limit(self):
        paragraphs = [
            Paragraph(id="p01", section="a", section_title="A", order=0, page=1,
                      end_page=2, text="First <page>"),
            Paragraph(id="p02", section="a", section_title="A", order=1, page=3,
                      text="Last page"),
        ]
        previews = [
            PagePreview(page=i, src=f"data:image/jpeg;base64,abc{i}", ocr=i == 2)
            for i in range(1, 4)
        ]
        images = [
            Visual(kind="table", page=1, src="data:image/png;base64,abcd",
                   bbox=[10, 20, 30, 40], anchor_id="p01", before=True),
            Visual(kind="formula", page=2, src="data:image/png;base64,efgh",
                   bbox=[10, 20, 30, 40], anchor_id="p01"),
        ]
        doc = PaperDoc(title="Reading & Analysis", n_pages=3, previews=previews,
                       visuals=images, paragraphs=paragraphs, sections=[Section(slug="a", title="A")])
        html = render_html(doc, paragraphs[:1], Skeleton(), {}, RunStats())
        for n in (1, 2):
            self.assertIn(f'href="#page-{n}"', html)
            self.assertEqual(html.count(previews[n - 1].src), 1)
        self.assertNotIn(previews[2].src, html)
        self.assertNotIn("Last page", html)
        self.assertNotIn('<details class="extracted-data"', html)
        self.assertIn('class="ocr-badge"', html)
        self.assertLess(html.index(images[0].src), html.index("First &lt;page&gt;"))
        self.assertLess(html.index("First &lt;page&gt;"), html.index(images[1].src))

    def test_fallback_warning_is_escaped(self):
        preview = PagePreview(page=1, src="https://example.invalid/image",
                              warning="OCR <missing>")
        doc = PaperDoc(title="Page", n_pages=1, previews=[preview])
        html = render_html(doc, [], Skeleton(), {}, RunStats())
        self.assertIn("OCR &lt;missing&gt;", html)
        self.assertNotIn(preview.src, html)

    def test_table_exports_preserve_cells_and_neutralize_formulas(self):
        cells = [
            ["说明", "原始值", "第二列", "补充"],
            ['a, "b"', "left\tright", "line\nbreak", "</textarea><b>"],
            ["=1+2", " +SUM(A1:B3)", "@name", "-A1"],
            ["-0.375", "+12", "-1.5e-3", "-12%"],
            ["x\r\ny", "", "\t=1", "\ufeff@name"],
        ]
        para = Paragraph(id="p01", section="a", section_title="A", order=0, page=1,
                         text="Data")
        table = Visual(kind="table", page=1, src="data:image/png;base64,abcd",
                       bbox=[10, 20, 30, 40], anchor_id=para.id, cells=cells)
        doc = PaperDoc(title="Table", n_pages=1, paragraphs=[para], visuals=[table],
                       sections=[Section(slug="a", title="A")])
        html = render_html(doc, [para], Skeleton(), {}, RunStats())
        self.assertIn("<td>&lt;/textarea&gt;&lt;b&gt;</td>", html)
        self.assertIn("<td>=1+2</td>", html)
        self.assertNotIn("</textarea><b>", html)
        self.assertLess(html.index(table.src), html.index('<details class="extracted-data"'))
        self.assertIn("自动提取", html)
        self.assertIn('download="paperlens-p1-table-1.csv"', html)

        expected = [cells[0], cells[1], ["'" + cell for cell in cells[2]], cells[3],
                    ["x\r\ny", "", "'\t=1", "'\ufeff@name"]]
        data = re.search(r'href="data:text/csv;charset=utf-8;base64,([^"]+)"', html)
        self.assertIsNotNone(data)
        raw = base64.b64decode(data.group(1), validate=True)
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        self.assertTrue(raw.endswith(b"\r\n"))
        stream = io.StringIO(raw.decode("utf-8-sig"), newline="")
        self.assertEqual(list(csv.reader(stream)), expected)

        source = re.search(r'<textarea[^>]* hidden>(.*?)</textarea>', html, re.S)
        self.assertIsNotNone(source)
        tsv = unescape(source.group(1))
        self.assertNotIn("\r", tsv)
        expected[4][0] = "x\ny"  # HTML 文本域按 LF 换行。
        self.assertEqual(list(csv.reader(io.StringIO(tsv), delimiter="\t")), expected)

    def test_unanchored_data_is_available_below_original_page(self):
        preview = PagePreview(page=1, src="data:image/jpeg;base64,abc1")
        table = Visual(kind="table", page=1, src="data:image/png;base64,tab1",
                       bbox=[10, 20, 30, 40], cells=[["a"], ["b"]])
        formula = Visual(kind="formula", page=1, src="data:image/png;base64,eqn1",
                         bbox=[10, 42, 30, 50], latex=r"x_{i} < \alpha & y")
        other = table.model_copy(update={"cells": [["c"], ["d"]]})
        doc = PaperDoc(title="Page", n_pages=1, previews=[preview],
                       visuals=[table, formula, other])
        html = render_html(doc, [], Skeleton(), {}, RunStats())
        self.assertEqual(html.count('src="data:image/'), 1)
        self.assertEqual(html.count('<details class="extracted-data"'), 3)
        self.assertLess(html.index(preview.src), html.index('<details class="extracted-data"'))
        self.assertIn('download="paperlens-p1-table-1.csv"', html)
        self.assertIn('download="paperlens-p1-table-2.csv"', html)
        self.assertIn('复制 LaTeX', html)
        self.assertIn(r'x_{i} &lt; \alpha &amp; y</textarea>', html)

    def test_limit_excludes_removed_anchors_and_unrelated_page_data(self):
        paras = [Paragraph(id=f"p{i}", section="a", section_title="A", order=i,
                           page=1, text=f"Para {i}") for i in range(2)]
        previews = [PagePreview(page=i, src=f"data:image/jpeg;base64,abc{i}")
                    for i in (1, 2)]
        table = Visual(kind="table", page=1, src="data:image/png;base64,tab1",
                       bbox=[10, 20, 30, 40], cells=[["excluded"]], anchor_id="p1")
        formula = Visual(kind="formula", page=2, src="data:image/png;base64,eqn1",
                         bbox=[10, 42, 30, 50], latex="excludeMe")
        kept = formula.model_copy(update={"page": 1, "latex": "x^2"})
        doc = PaperDoc(title="Page", n_pages=2, previews=previews, paragraphs=paras,
                       sections=[Section(slug="a", title="A")], visuals=[table, formula, kept])
        html = render_html(doc, paras[:1], Skeleton(), {}, RunStats())
        self.assertNotIn(table.src, html)
        self.assertNotIn("excluded", html)
        self.assertNotIn("data:text/csv", html)
        self.assertNotIn("excludeMe", html)
        self.assertIn("x^2</textarea>", html)
