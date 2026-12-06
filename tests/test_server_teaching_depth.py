"""Depth at the service boundary, with no model or network access."""
import unittest

import test_server_m5_service as stage_tests
import test_server_service as fixtures
from m5_fixtures import deep, deep_outline, foundation
from server import records


class TeachingLengthTests(unittest.TestCase):
    def test_only_explanatory_prose_counts_towards_the_boundary(self):
        math = (r"$a_1$ " + r"$$\frac{numerator}{denominator}$$ "
                + r"\(v_{\mathrm{ref}}\) " + "\\[a\n+ b\\]")
        for prefix in ("背景知识，未核验外部来源。", "背景知识，外部来源未核验。", "背景图像，未核验外部来源。"):
            with self.subTest(prefix=prefix):
                text = prefix + math + " ！\n" + "例" * 219
                self.assertEqual(records.teaching_length(text), 219)
                self.assertTrue(records.is_brief({"definition": "定义", "itself": text}))
                self.assertFalse(records.is_brief({"definition": "定义", "itself": text + "A"}))
                self.assertTrue(records.is_brief({"itself": text + "A"}))
                self.assertTrue(records.is_brief({"definition": " ", "itself": text + "A"}))

    def test_escaped_dollars_and_an_unclosed_delimiter_preserve_visible_prose(self):
        self.assertEqual(records.teaching_length(r"甲\$9乙 \(a+b\) 丙"), 4)
        self.assertEqual(records.teaching_length(r"甲 \( unfinished text"), 15)


class TeachingReceiptTests(unittest.TestCase):
    setUp = stage_tests.StageServiceTests.setUp
    turn = stage_tests.StageServiceTests.turn
    shown = stage_tests.StageServiceTests.shown

    def test_brief_answer_to_known_question_preserves_reader_status_and_sources(self):
        paper = fixtures.PAPER
        self.shown(fixtures.overview())
        self.app.update_record(paper, {"version": 0, "concepts": [
            {"name": "硬化半径", "status": "known", "note": "自行确认"},
        ]})
        before = self.app.record(paper)
        answer = fixtures.point("硬化半径")
        answer["concepts"][0].update(itself="这里只顺带提到这个尺度。", brief=False)
        result = self.shown(answer, "ask", question="什么是硬化半径？")
        self.assertTrue(result["concepts"][0]["brief"])
        self.assertEqual(self.app.record(paper), before)
        self.assertEqual(self.store.log_show(paper)[-1]["explained"], [])
        self.app.acknowledge(paper, result["id"])
        self.assertEqual(self.app.record(paper), before)

    def test_mixed_deep_foundations_only_credit_the_one_taught_in_depth(self):
        paper = fixtures.PAPER
        self.shown(fixtures.overview())
        self.shown(deep_outline(), "deep")
        shallow = dict(foundation("浅讲"), itself="背景知识，外部来源未核验。它就像一支箭。", brief=False)
        thorough = dict(foundation("基矢"), brief=True)
        calls = len(self.backend.prompts)
        kind, result = self.turn(deep(foundations=[shallow, thorough]), "deep")
        self.assertEqual(kind, "result", result)
        self.assertEqual(len(self.backend.prompts), calls + 1)
        self.assertEqual([item["brief"] for item in result["foundations"]], [True, False])
        self.assertEqual(self.app.record(paper), records.empty_record())
        self.app.acknowledge(paper, result["id"])
        saved = self.app.record(paper)
        self.assertEqual([(item["name"], item["status"], item["explained_in"]) for item in saved["concepts"]],
                         [("基矢", "explained", result["id"])])
        self.assertEqual(self.store.log_show(paper)[-1]["explained"], ["基矢"])
        self.assertEqual(self.app.history(paper)[-1]["foundations"], result["foundations"])
