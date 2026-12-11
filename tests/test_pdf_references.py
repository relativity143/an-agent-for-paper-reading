"""Offline regression examples for reading-order PDF bibliographies."""
import unittest

from server.pdf_references import parse_references


class PDFReferenceTests(unittest.TestCase):
    def test_bilingual_out_of_order_duplicates_keep_the_original_row_and_its_links(self):
        pages = {8: """References
参考文献
[1] A. Lee. The first work. doi:10.1234/one
[1] 李某，第一篇。doi:10.1234/translated
[3] 王某，第三篇。arXiv:2301.12345
[2] B. Wu. A second work. arXiv:1901.12345
[3] C. Wang. A third work.
[3] C. Wang. A third work."""}
        rows = parse_references(pages)
        self.assertEqual([r["label"] for r in rows], ["[1]", "[2]", "[3]"])
        self.assertEqual(rows[0], {"id": "bib-1", "label": "[1]", "page": 8,
                                    "text": "A. Lee. The first work. doi:10.1234/one",
                                    "links": ["https://doi.org/10.1234/one"]})
        self.assertEqual(rows[1]["links"], ["https://arxiv.org/abs/1901.12345"])
        self.assertEqual(rows[2]["links"], [])

    def test_explicit_main_bibliography_after_an_appendix(self):
        pages = {1: "Appendix A\nDerivation.\nBibliography\n[1] An undated monograph."}
        self.assertEqual([r["text"] for r in parse_references(pages)], ["An undated monograph."])

    def test_chinese_numbered_bibliography(self):
        rows = parse_references({1: "参考文献\n[1] 张三，量子力学，2020。\n[2] 李四，物理学，2021。"})
        self.assertEqual([r["text"] for r in rows], ["张三，量子力学，2020。", "李四，物理学，2021。"])

    def test_headingless_columns_pages_and_running_headers(self):
        pages = {4: "Journal of Physics | 4\nOur main result\n[12] illustrates this.\n\n"
                    "[1] A. Li, J. Phys. 5, 611\n4",
                 5: "5\nJournal of Physics | 5\n(2001).\n[2] B. Wu, A study of acoustic\n\n"
                    "modes, Phys. Rev. B (2005).\n[3] J. Chan, Optics (2006).\n"
                    "Supplemental Material for this article\n[1] Another paper (2010)."}
        rows = parse_references(pages)
        self.assertEqual([r["page"] for r in rows], [4, 5, 5])
        self.assertEqual([r["text"] for r in rows], [
            "A. Li, J. Phys. 5, 611 (2001).",
            "B. Wu, A study of acoustic modes, Phys. Rev. B (2005).",
            "J. Chan, Optics (2006)."])

    def test_heading_takes_priority_over_a_numbered_list_in_the_body(self):
        pages = {1: "[1] We used the 1997 data.\n[2] We used the 1999 data.",
                 2: "IV. Bibliography\n[1] A completely different paper.\n[2] Its sequel."}
        self.assertEqual([r["text"] for r in parse_references(pages)],
                         ["A completely different paper.", "Its sequel."])

    def test_supplement_cannot_supply_or_complete_a_main_bibliography(self):
        main = "References\n[1] First (2001).\n[2] Second (2002)."
        supplement = "Supplementary material\nReferences\n[1] Extra (2003).\n[2] More (2004)."
        self.assertEqual(parse_references({1: "Authors cited by year.", 2: supplement}), [])
        self.assertEqual(parse_references({1: main.replace("[2]", "[3]"), 2: supplement}), [])
        self.assertEqual([r["text"] for r in parse_references({1: main, 2: supplement})],
                         ["First (2001).", "Second (2002)."])
        self.assertEqual(len(parse_references({1: main, 2: "Appendix A\n" + supplement.split("\n", 1)[1]})), 2)

    def test_supplement_mentioned_in_prose_does_not_hide_the_main_references(self):
        pages = {1: "Methods\nSupplemental Material is available online.",
                 2: "References\n[1] One (2001).\n[2] Two (2002)."}
        self.assertEqual(len(parse_references(pages)), 2)

    def test_completion_of_a_partial_doi_never_consumes_another_identifier(self):
        pages = {1: "References\n[1] A. doi:10.1234/\narXiv:2301.12345\n"
                    "[2] B. 10.1234/abc-\narXiv:1901.12345\n"
                    "[3] C. 10.1002/(SICI)1097-4571(199601)47:1<1::AID-ASI1>3.0.CO;2-8\n"
                    "[4] D. 10.1234/abc%20b\n[5] E. 10.1234/Isa\nacs.\n"
                    "[6] F. 10.1234/abc, quoted in another paper."}
        self.assertEqual([r["links"] for r in parse_references(pages)],
                         [["https://arxiv.org/abs/2301.12345"], ["https://arxiv.org/abs/1901.12345"],
                          [], [], [], ["https://doi.org/10.1234/abc"]])

    def test_stray_body_citations_do_not_mask_an_unheaded_run(self):
        pages = {1: "[1] discusses this.\n[12] also appears.", 2: "[1] A. One (2001).\n[2] B. Two (2002)."}
        self.assertEqual([r["page"] for r in parse_references(pages)], [2, 2])

    def test_reject_gaps_reordering_and_unnumbered_references(self):
        for lines in ("[2] B (2010).\n[3] C (2011).", "[1] A (2000).\n[3] C (2011).",
                      "[1] A (2000).\n[3] C (2011).\n[2] B (2010).",
                      "Chen et al. (2022).\nLi et al. (2023).", "[1]"):
            with self.subTest(lines=lines):
                self.assertEqual(parse_references({2: "References\n" + lines}), [])
        self.assertEqual(parse_references({1: "[1] Select a point.\n[2] Draw a line.\n[3] Repeat."}), [])

    def test_repair_identifiers_across_lines_within_their_own_entry(self):
        pages = {1: """References
[1] A. https: //doi.org/10.3847/
2041-8213/ac17f4 arXiv:2107.12112.
[2] B. 10.
1103/PhysRev.
131.435
[3] C. arXiv:astro-ph/0108028. doi:10.1016/S1384-1076(96)00003-6.
[4] D. An incomplete doi:10.3847/
[5] E. arXiv:astroph/9912111 doi:10.1234/one-
[6] F. doi:10.1086/
144517
[7] G. doi:10.1037/opaque
q26."""}
        rows = parse_references(pages)
        self.assertEqual([r["links"] for r in rows], [
            ["https://arxiv.org/abs/2107.12112", "https://doi.org/10.3847/2041-8213/ac17f4"],
            ["https://doi.org/10.1103/PhysRev.131.435"],
            ["https://arxiv.org/abs/astro-ph/0108028", "https://doi.org/10.1016/S1384-1076(96)00003-6"],
            [], [], ["https://doi.org/10.1086/144517"], []])

    def test_ignore_detached_translation_links_and_interleaved_appendix_prose(self):
        pages = {4: """References
[1] A. One (2010). arXiv:2010.02010

Appendix E: derivations
The figure describes modes and refers to doi:10.1234/figure.

[2] B. Two (2011).

doi:10.1234/from-the-translation

[3] C. Three, with authors A. Jones and
""", 5: """Fig. 29. Observed oscillations in 2012.

D. Wu, Nature 531, 206 (2016).

[4] D. Four, arXiv:2301.12345."""}
        rows = parse_references(pages)
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[0]["text"], "A. One (2010). arXiv:2010.02010")
        self.assertEqual(rows[1]["text"], "B. Two (2011).")
        self.assertEqual(rows[1]["links"], [])
        self.assertTrue(rows[2]["text"].endswith("A. Jones and D. Wu, Nature 531, 206 (2016)."))

    def test_final_entry_continues_on_following_page(self):
        rows = parse_references({6: "References\n[1] A long title, Phys. Rev. B 94,",
                                 7: "7\n123456 (2022)."})
        self.assertEqual(rows[0]["text"], "A long title, Phys. Rev. B 94, 123456 (2022).")
