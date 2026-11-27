"""Offline PDF extraction contracts using synthetic text for both backends."""

from pathlib import Path
import subprocess
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from server import service


class PDFExtractionTests(unittest.TestCase):
    def extract(self, backend, pages):
        path = Path("/unused/synthetic-paper.pdf")
        if backend == "pdftotext":
            raw = "\f".join(pages) + "\f"

            def run(command, **kwargs):
                Path(command[-1]).write_text(raw, encoding="utf-8")
                return subprocess.CompletedProcess(command, 0)

            with patch.object(service.shutil, "which", return_value="/fake/pdftotext"), \
                    patch.object(service.subprocess, "run", side_effect=run):
                return service.extract_pdf(path)

        module = ModuleType("pypdf")
        module.PdfReader = Mock(return_value=SimpleNamespace(
            pages=[SimpleNamespace(extract_text=Mock(return_value=text)) for text in pages]))
        with patch.object(service.shutil, "which", return_value=None), \
                patch.dict(sys.modules, {"pypdf": module}):
            return service.extract_pdf(path)

    def test_backends_compact_layout_preserving_pages_lines_and_math(self):
        pages = [
            " \t Synthetic   first\t\tpage with   physics. \t\n"
            "   E = mc²;  α + β = γ;\tψ(x) = e^{ikx}. \n"
            " \t\n\n\n"
            "  ∫₀^∞ f(x) dx = 1;\t x\u00a0∈\u00a0ℝ.  \n \t",
            "\n\tSecond   page preserves   the order.\t\n"
            "  H|ψ⟩ = E|ψ⟩;\t Δx Δp ≥ ℏ/2. \n",
        ]
        expected = (
            "[PDF 第 1 页]\n"
            "Synthetic first page with physics.\n"
            "E = mc²; α + β = γ; ψ(x) = e^{ikx}.\n\n"
            "∫₀^∞ f(x) dx = 1; x\u00a0∈\u00a0ℝ.\n\n"
            "[PDF 第 2 页]\n"
            "Second page preserves the order.\n"
            "H|ψ⟩ = E|ψ⟩; Δx Δp ≥ ℏ/2."
        )
        for backend in ("pdftotext", "pypdf"):
            with self.subTest(backend=backend):
                self.assertEqual(self.extract(backend, pages), (expected, 2))

    def test_backends_normalize_crlf_and_cr_without_joining_lines(self):
        page = ("  First line contains readable content.\r\n"
                "\tSecond line has\tseparate content.\r\r\r"
                "  Third line follows a blank line.  ")
        expected = ("[PDF 第 1 页]\nFirst line contains readable content.\n"
                    "Second line has separate content.\n\n"
                    "Third line follows a blank line.")
        for backend in ("pdftotext", "pypdf"):
            with self.subTest(backend=backend):
                self.assertEqual(self.extract(backend, [page]), (expected, 1))

    def test_layout_bytes_above_old_guard_succeed_after_compaction(self):
        padding = " \t" * (service.MAX_PAPER_CHARS * 2 + 1)
        page = "Readable synthetic physics content." + padding + "E = mc²."
        self.assertGreater(len(page.encode("utf-8")), service.MAX_PAPER_CHARS * 4)
        expected = "[PDF 第 1 页]\nReadable synthetic physics content. E = mc²."
        for backend in ("pdftotext", "pypdf"):
            with self.subTest(backend=backend):
                self.assertEqual(self.extract(backend, [page]), (expected, 1))

    def test_compacted_limit_counts_unicode_characters_and_includes_page_marker(self):
        marker = "[PDF 第 1 页]\n"
        page = "文" * (service.MAX_PROMPT_CHARS - len(marker))
        expected = marker + page
        self.assertEqual(len(expected), service.MAX_PROMPT_CHARS)
        self.assertGreater(len(expected.encode("utf-8")), service.MAX_PROMPT_CHARS)
        for backend in ("pdftotext", "pypdf"):
            with self.subTest(backend=backend):
                self.assertEqual(self.extract(backend, [" \t" + page + "\t "]), (expected, 1))

    def test_bilingual_pdf_above_former_paper_limit_keeps_both_languages_in_full(self):
        bilingual = ("The bilingual model retains the original English text.\n"
                     "双语模型保留对应的完整中文译文。")
        page = "\n\n".join([bilingual] * (service.MAX_PAPER_CHARS // len(bilingual) + 100))
        expected = "[PDF 第 1 页]\n" + page
        self.assertGreater(len(expected), service.MAX_PAPER_CHARS)
        self.assertLess(len(expected), service.MAX_PROMPT_CHARS)
        for backend in ("pdftotext", "pypdf"):
            with self.subTest(backend=backend):
                self.assertEqual(self.extract(backend, [" \t" + page + "\t "]), (expected, 1))

    def test_one_character_over_compacted_limit_reports_counts_and_remedies(self):
        marker = "[PDF 第 1 页]\n"
        page = "文" * (service.MAX_PROMPT_CHARS - len(marker) + 1)
        actual_count = len(marker + page)
        for backend in ("pdftotext", "pypdf"):
            with self.subTest(backend=backend):
                with self.assertRaises(ValueError) as caught:
                    self.extract(backend, [" \t" + page + "\t "])
                message = str(caught.exception)
                numeric_text = message.replace(",", "")
                self.assertIn(str(actual_count), numeric_text)
                self.assertIn(str(service.MAX_PROMPT_CHARS), numeric_text)
                self.assertIn("字符", message)
                self.assertIn("上限", message)
                self.assertIn("PDF", message)
                self.assertIn("页", message)
                self.assertIn("较短", message)
                self.assertIn("中英对照", message)
                self.assertNotIn("原版", message)
                self.assertNotIn("M1", message)

    def test_empty_short_and_whitespace_padded_unreadable_pages_are_rejected(self):
        readable = "A synthetic page with enough readable text."
        fixtures = [
            [""],
            [readable, ""],
            [" \t\n" * 50, readable],
            [readable, "short"],
            [readable, "A" + " \t" * 100 + "B"],
        ]
        for backend in ("pdftotext", "pypdf"):
            for index, pages in enumerate(fixtures):
                with self.subTest(backend=backend, fixture=index):
                    with self.assertRaisesRegex(ValueError, "无法读取"):
                        self.extract(backend, pages)

    def test_pypdf_page_without_text_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "无法读取"):
            self.extract("pypdf", [None])


if __name__ == "__main__":
    unittest.main()
