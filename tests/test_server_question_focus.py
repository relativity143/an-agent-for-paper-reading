"""Exercise question focus through offline generation, display receipts and reader feedback."""
import unittest

import test_server_m2_service as m2
import test_server_service as fixtures
from server.service import Application

PAPER = fixtures.PAPER
RADIUS = "硬化半径"


class QuestionFocusTests(unittest.TestCase):
    setUp = fixtures.ServiceTests.setUp
    turn = m2.M2ServiceTests.turn
    items = m2.M2ServiceTests.items
    display_point = m2.M2ServiceTests.display_point

    def generate(self, response, request=None, app=None):
        app = app or self.app
        calls = len(app.backend.prompts)
        kind, card = self.turn(response, request, app)
        self.assertEqual(kind, "result", card)
        self.assertEqual(len(app.backend.prompts), calls + 1)
        return card

    def check_direct_question(self, question, model_fields):
        prior = self.display_point(fixtures.point(RADIUS))
        self.app.feedback(PAPER, {"explanation": prior["id"], "kind": "known", "concept": RADIUS})
        before = self.app.update_record(PAPER, {"version": self.app.record(PAPER)["version"], "concepts": [
            {"name": RADIUS, "status": "known", "note": "想重新确认定义"},
            {"name": "双星", "status": "known"}, {"name": "速度弥散", "status": "known"},
            {"name": "轨道硬化", "status": "unsure"}]})
        self.assertEqual(self.items()[RADIUS]["where"], "S1.p1")
        value = fixtures.point(RADIUS)
        value["where"] = {**fixtures.LOCATION, "ids": ["S1.p2"]}
        value["concepts"][0]["in_this_paper_where"] = ["S1.p2"]
        value["concepts"].append(dict(value["concepts"][0], name="双星"))
        value["assumes"] = [
            {"concept": "速度弥散", "status": "known", "explained_at": None, "note": "给出恒星的速度尺度。"},
            {"concept": "轨道硬化", "status": "unsure", "explained_at": None, "note": "用来描述轨道收缩。"}]

        value.update(model_fields)
        previous = self.items()
        card = self.generate(value, {"mode": "ask", "question": question, "where": "S1.p2"})
        self.assertNotIn("asked_concept", card)
        self.assertEqual(self.app.record(PAPER), before)
        self.app.acknowledge(PAPER, card["id"])
        displayed = self.app.record(PAPER)
        current = self.items()
        self.assertEqual(displayed["version"], before["version"] + 1)
        self.assertEqual(current[RADIUS]["status"], "explained")
        self.assertEqual(current[RADIUS]["explained_in"], card["id"])
        self.assertEqual(current[RADIUS]["where"], "S1.p2")
        self.assertEqual(current[RADIUS]["note"], previous[RADIUS]["note"])
        self.assertEqual(current["双星"]["status"], "known")
        for name in ("速度弥散", "轨道硬化"):
            self.assertEqual(current[name], previous[name])

        self.app.acknowledge(PAPER, card["id"])
        self.assertEqual(self.app.record(PAPER), displayed)
        before = self.app.feedback(PAPER, {"explanation": card["id"], "kind": "known", "concept": RADIUS})
        self.app.acknowledge(PAPER, card["id"])
        self.assertEqual(self.items()[RADIUS]["status"], "known")
        self.assertEqual(self.app.record(PAPER), before)

    def test_button_question_with_legacy_output(self):
        self.check_direct_question("讲一下：硬化半径", {})

    def test_typed_definition_with_legacy_output(self):
        self.check_direct_question("什么是硬化半径", {})

    def test_free_form_term_question_with_model_classification(self):
        self.check_direct_question("这里说的这种半径具体指什么？", {"asked_concept": RADIUS})

    def test_first_concept_stays_known_without_a_matching_direct_question(self):
        prior = self.display_point(fixtures.point(RADIUS))
        self.app.feedback(PAPER, {"explanation": prior["id"], "kind": "known", "concept": RADIUS})
        cases = [
            ({"mode": "continue"}, {}),
            ({"mode": "ask", "question": "讲一下：这个公式", "where": "S1.E1"}, {"asked_concept": None}),
            ({"mode": "ask", "question": "为什么硬化半径会影响双星演化？"}, {"asked_concept": None}),
            ({"mode": "ask", "question": "什么是影响半径？"}, {"asked_concept": RADIUS}),
            ({"mode": "ask", "quote": "Original text.", "where": "S1.p1"}, {}),
            ({"mode": "ask", "question": "这里说的这种长度具体指什么？"}, {"asked_concept": [RADIUS]}),
            ({"mode": "ask", "question": "这里说的这种长度具体指什么？"}, {"asked_concept": "影响半径"}),
        ]
        for request, model_fields in cases:
            with self.subTest(request=request, model_fields=model_fields):
                value = fixtures.point(RADIUS)
                value.update(model_fields)
                if request.get("where") == "S1.E1":
                    value["where"] = {**fixtures.LOCATION, "ids": ["S1.E1"]}
                card = self.generate(value, request)
                self.app.acknowledge(PAPER, card["id"])
                self.assertEqual(self.items()[RADIUS]["status"], "known")

    def test_explicitly_named_and_taught_target_can_appear_second(self):
        prior = self.display_point(fixtures.point(RADIUS))
        for name in (RADIUS, "影响半径"):
            self.app.feedback(PAPER, {"explanation": prior["id"], "kind": "known", "concept": name})
        value = fixtures.point("影响半径")
        value["concepts"].append(dict(value["concepts"][0], name=RADIUS))
        value["asked_concept"] = "影响半径"
        card = self.generate(value, {"mode": "ask", "question": "什么是“硬化半径”？"})
        self.app.acknowledge(PAPER, card["id"])
        current = self.items()
        self.assertEqual(current["影响半径"]["status"], "known")
        self.assertEqual((current[RADIUS]["status"], current[RADIUS]["explained_in"]),
                         ("explained", card["id"]))

    def test_assumed_but_untaught_target_keeps_its_record(self):
        prior = self.display_point(fixtures.point(RADIUS))
        self.app.feedback(PAPER, {"explanation": prior["id"], "kind": "known", "concept": RADIUS})
        before = self.items()[RADIUS]
        value = fixtures.point("另一个基础")
        value["assumes"] = [{"concept": RADIUS, "status": "known", "explained_at": "S1.p1",
                             "note": "用它来划定一个尺度。"}]
        card = self.generate(value, {"mode": "ask", "question": "讲一下：硬化半径"})
        self.app.acknowledge(PAPER, card["id"])
        self.assertEqual(self.items()[RADIUS], before)

    def test_known_feedback_on_new_card_before_display_takes_precedence(self):
        prior = self.display_point(fixtures.point(RADIUS))
        self.app.feedback(PAPER, {"explanation": prior["id"], "kind": "known", "concept": RADIUS})
        card = self.generate(fixtures.point(RADIUS), {"mode": "ask", "question": "什么是硬化半径？"})
        self.app.feedback(PAPER, {"explanation": card["id"], "kind": "known", "concept": RADIUS})
        self.app.acknowledge(PAPER, card["id"])
        self.assertEqual(self.items()[RADIUS]["status"], "known")
        self.assertEqual(self.items()[RADIUS]["explained_in"], card["id"])

    def test_pending_first_question_survives_restart_and_continue(self):
        self.app.update_record(PAPER, {"version": 0, "concepts": [{"name": RADIUS, "status": "known"}]})
        question = {"mode": "ask", "question": "什么是硬化半径？"}
        overview = self.generate(fixtures.overview(), question)
        self.app.acknowledge(PAPER, overview["id"])
        before = self.app.record(PAPER)
        self.assertEqual(self.items()[RADIUS]["status"], "known")

        self.app.close()
        restarted = Application(self.store, fixtures.FakeBackend())
        self.addCleanup(restarted.close)
        point = self.generate(fixtures.point(RADIUS), {"mode": "continue"}, app=restarted)
        self.assertEqual(point["asked"]["question"], question["question"])
        self.assertEqual(restarted.record(PAPER), before)
        restarted.close()
        reader = Application(self.store, fixtures.FakeBackend())
        self.addCleanup(reader.close)
        reader.acknowledge(PAPER, point["id"])
        item = self.items(reader)[RADIUS]
        self.assertEqual((item["status"], item["explained_in"], item["where"]),
                         ("explained", point["id"], "S1.p1"))


if __name__ == "__main__":
    unittest.main()
