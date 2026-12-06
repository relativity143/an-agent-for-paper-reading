"""Question-specific point instructions, exercised with an offline model."""
import unittest

import test_server_service as fixtures
from m5_fixtures import recap


class QuestionPromptTests(unittest.TestCase):
    setUp = fixtures.ServiceTests.setUp

    def show(self, value, mode, **fields):
        self.backend.responses = [value]
        body = fixtures.reading_request({"mode": mode, **fields}, app=self.app)
        identifier = self.app.explain(fixtures.PAPER, body)
        events = [event for event in self.app.task_events(identifier) if event]
        self.assertTrue(self.app.wait_closed(2))
        _, kind, result = events[-1]
        self.assertEqual(kind, "result", result)
        self.app.acknowledge(fixtures.PAPER, result["id"])
        instructions = self.backend.prompts[-1].split("本轮材料（JSON 数据）：\n", 1)[0]
        return result, instructions

    def test_initial_question_waits_for_point_and_survives_an_intervening_recap(self):
        question = "什么是硬化半径"
        _, overview = self.show(fixtures.overview(), "ask", question=question)
        self.assertIn("首次 overview 只给导读", overview)
        self.assertNotIn("asked_concept", overview)
        _, stage = self.show(recap(), "recap")
        self.assertNotIn("asked_concept", stage)

        value = dict(fixtures.point("硬化半径"), asked_concept="硬化半径")
        answer, pending_instructions = self.show(value, "continue")
        self.assertEqual(answer["asked"]["question"], question)
        _, button_instructions = self.show(value, "ask", question="讲一下：硬化半径")
        self.assertEqual(button_instructions, pending_instructions)
        for phrase in ("intro 第一句直接回答问题", "第一句就说明它是什么", "不在 intro 重述全文",
                       "concepts[0] 就讲 X", "in_this_paper（在本文中）", "itself（它本身）",
                       "known 或 explained", "不把 X 放进 assumes", "asked_concept 填 concepts[0].name",
                       "通常不超过一个", "assumes.note 用一句话", "unsure 只有在回答离不开时才重讲"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, button_instructions)
        for obsolete in ("三到五行", "unsure：本轮用到时必须重新讲", "按上轮 progress.next 接着讲",
                         "known：直接使用，不再展开或铺垫"):
            self.assertNotIn(obsolete, button_instructions)

    def test_question_and_mainline_both_require_definitions_and_substantive_teaching(self):
        self.show(fixtures.overview(), "continue")
        for request in ({"mode": "continue"}, {"mode": "ask", "question": "讲一下：弛豫时间"}):
            with self.subTest(request=request):
                _, prompt = self.show(fixtures.point("弛豫时间"), **request)
                for phrase in ("definition", "一到两句", "单位和成立条件", "来源核验说明", "直观图像",
                               "关键关系或公式", "每个符号的意思", "适用范围", "小例子或数量级",
                               "放进 unexpanded", "progress.next 接着讲"):
                    self.assertIn(phrase, prompt)

    def test_question_about_a_formula_can_use_an_unsure_term_without_reteaching_it(self):
        self.show(fixtures.overview(), "continue")
        self.app.update_record(fixtures.PAPER, {"version": 0, "concepts": [
            {"name": "影响半径", "status": "unsure"}]})
        value = dict(fixtures.point(), concepts=[], asked_concept=None, assumes=[
            {"concept": "影响半径", "status": "unsure", "explained_at": None, "note": "它给出距离的参照。"}])
        _, instructions = self.show(value, "ask", question="为什么这个公式里的距离要除以影响半径？")
        self.assertIn("归到它所属的点", instructions)
        self.assertIn("asked_concept 填 null", instructions)
        self.assertIn("其余用到而未展开的概念放在 assumes，包括 unsure", instructions)
        self.assertEqual(self.app.record(fixtures.PAPER)["concepts"][0]["status"], "unsure")

    def test_plain_continue_and_quote_only_share_the_original_instructions(self):
        self.show(fixtures.overview(), "continue")
        _, original = self.show(fixtures.point(), "continue")
        self.assertIn("按上轮 progress.next 接着讲", original)
        self.assertIn("unsure：本轮用到时必须重新讲", original)
        self.assertNotIn("asked_concept", original)
        for extra in ({}, {"question": "  \n"}):
            with self.subTest(extra=extra):
                _, quote_only = self.show(fixtures.point(), "ask", quote="Original text.", where="S1.p1", **extra)
                self.assertEqual(quote_only, original)
