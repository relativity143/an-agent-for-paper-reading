"""M5 stage transitions, display receipts and provenance with synthetic model output."""
import copy
import json
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import test_server_service as fixtures
from m5_fixtures import MODES, REFERENCE, deep, deep_outline, foundation, next_reading, pdf_response, position, recap
from server.service import Application, core

PAPER = fixtures.PAPER


class StageServiceTests(unittest.TestCase):
    def setUp(self):
        fixtures.ServiceTests.setUp(self)
        data = core.read_json(self.path / "paper.json")
        data["references"] = [copy.deepcopy(REFERENCE)]
        core.write_json(self.path / "paper.json", data)

    def turn(self, value=None, mode="continue", app=None, **fields):
        app = app or self.app
        if value is not None:
            app.backend.responses = [copy.deepcopy(value)]
        identifier = app.explain(PAPER, fixtures.reading_request({"mode": mode, **fields}, app=app))
        events = [event for event in app.task_events(identifier) if event]
        self.assertTrue(app.wait_closed(2))
        return events[-1][1:]

    def shown(self, value, mode="continue", app=None, **fields):
        app = app or self.app
        kind, result = self.turn(value, mode, app=app, **fields)
        self.assertEqual(kind, "result", result)
        app.acknowledge(PAPER, result["id"])
        return result

    def material(self, app=None):
        prompt = (app or self.app).backend.prompts[-1]
        return json.JSONDecoder().raw_decode(prompt.split("本轮材料（JSON 数据）：\n", 1)[1])[0]

    def items(self):
        return {item["name"]: item for item in self.app.record(PAPER)["concepts"]}

    def test_modes_without_overview_fail_before_task_or_model(self):
        for mode in MODES:
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, "导读"):
                self.app.explain(PAPER, fixtures.reading_request({"mode": mode}, app=self.app))
        self.assertEqual(self.app.tasks, {})
        self.assertEqual(self.backend.prompts, [])
        self.assertEqual(self.app.history(PAPER), [])

    def test_modes_require_reading_context_and_current_record_version(self):
        self.shown(fixtures.overview())
        self.app.update_record(PAPER, {"version": 0, "concepts": [{"name": "Known", "status": "known"}]})
        task_count, prompt_count = len(self.app.tasks), len(self.backend.prompts)
        for mode in MODES:
            for missing in ("reading_context", "record_version"):
                body = fixtures.reading_request({"mode": mode}, app=self.app)
                body.pop(missing)
                with self.subTest(mode=mode, missing=missing), self.assertRaises(ValueError):
                    self.app.explain(PAPER, body)
            body = fixtures.reading_request({"mode": mode, "record_version": 0}, app=self.app)
            with self.subTest(mode=mode), self.assertRaises(RuntimeError):
                self.app.explain(PAPER, body)
        self.assertEqual((len(self.app.tasks), len(self.backend.prompts)), (task_count, prompt_count))

    def test_modes_recover_latest_undisplayed_result_before_generating(self):
        kind, first = self.turn(fixtures.overview())
        self.assertEqual(kind, "result")
        for mode in MODES:
            with self.subTest(mode=mode):
                self.assertEqual(self.turn(mode=mode), ("result", first))
        self.assertEqual(len(self.backend.prompts), 1)
        self.app.acknowledge(PAPER, first["id"])
        kind, second = self.turn(deep_outline(), "deep")
        self.assertEqual(kind, "result")
        for mode in ("continue", *MODES):
            with self.subTest(mode=mode):
                self.assertEqual(self.turn(mode=mode), ("result", second))
        self.assertEqual(len(self.backend.prompts), 2)

    def test_recap_before_points_has_empty_steps_and_truthful_note(self):
        self.shown(fixtures.overview())
        kind, result = self.turn(recap(), "recap")
        self.assertEqual(kind, "result", result)
        self.assertEqual(result["steps"], [])
        self.assertTrue(result["note"].strip())
        self.assertFalse((self.path / "glossary.md").exists())
        self.assertEqual(self.app.record(PAPER)["version"], 0)
        self.assertEqual(self.material()["type"], "recap")

    def test_missing_definition_gets_one_repair_in_recap_and_deep(self):
        self.shown(fixtures.overview())
        self.shown(deep_outline(), "deep")
        for mode, field, valid in (("recap", "glossary", recap()), ("deep", "foundations", deep())):
            with self.subTest(mode=mode):
                missing = copy.deepcopy(valid)
                del missing[field][0]["definition"]
                self.backend.responses = [missing, valid]
                before = len(self.backend.prompts)
                kind, result = self.turn(mode=mode)
                self.assertEqual(kind, "result", result)
                self.assertEqual(len(self.backend.prompts) - before, 2)
                self.assertIn(f"{field}[0].definition", self.backend.prompts[-1])
                self.assertEqual(result[field][0]["definition"], valid[field][0]["definition"])
                self.app.acknowledge(PAPER, result["id"])
                if mode == "recap":
                    markdown = (self.path / "glossary.md").read_text()
                    self.assertIn(result[field][0]["definition"] + " | " + result[field][0]["meaning"], markdown)

    def test_recap_uses_displayed_points_and_record_without_private_legacy_data(self):
        self.shown(fixtures.overview())
        first = self.shown(fixtures.point("First taught"))
        second = self.shown(fixtures.point("Second taught"))
        self.app.feedback(PAPER, {"explanation": first["id"], "kind": "stuck", "concept": "First taught"})
        self.app.feedback(PAPER, {"explanation": second["id"], "kind": "known", "concept": "Second taught"})
        core.write_json(self.home / "profile.json", {"background": "LEGACY_PRIVATE_PROFILE", "areas": {}, "concepts": {}})
        self.store.log_add(PAPER, {"explained": ["LEGACY_PRIVATE_LOG"]})
        before = (self.home / "profile.json").read_bytes()
        self.shown(position(), "position")
        value = recap(" first TAUGHT ", "Second taught", "Future symbol", covered=(first, second))
        for term in value["glossary"]:
            term.update(status="known", explained_at="S1.p2")
        kind, result = self.turn(value, "recap")
        self.assertEqual(kind, "result", result)
        self.assertEqual([entry["status"] for entry in result["glossary"]], ["unsure", "known", "untaught"])
        self.assertEqual([entry["explained_at"] for entry in result["glossary"]], ["S1.p1", "S1.p1", None])
        prompt = self.backend.prompts[-1]
        self.assertIn(first["id"], prompt)
        self.assertIn(second["id"], prompt)
        self.assertEqual(self.material()["concept_record"], self.app.record(PAPER))
        for private in ("LEGACY_PRIVATE_PROFILE", "LEGACY_PRIVATE_LOG", str(self.home)):
            self.assertNotIn(private, prompt)
        self.assertEqual((self.home / "profile.json").read_bytes(), before)

    def test_recap_glossary_is_written_on_display_and_latest_replaces_old(self):
        self.shown(fixtures.overview())
        kind, first = self.turn(recap("Old term"), "recap")
        self.assertEqual(kind, "result", first)
        target = self.path / "glossary.md"
        self.assertFalse(target.exists())
        self.app.acknowledge(PAPER, first["id"])
        self.assertIn("Old term", target.read_text())
        self.assertIn("未讲", target.read_text())
        second = self.shown(recap("New term"), "recap")
        latest = target.read_bytes()
        self.assertIn(b"New term", latest)
        self.assertNotIn(b"Old term", latest)
        self.app.acknowledge(PAPER, first["id"])
        self.app.acknowledge(PAPER, second["id"])
        self.assertEqual(target.read_bytes(), latest)
        self.assertEqual(self.app.record(PAPER)["version"], 0)
        logs = [entry for entry in self.store.log_show(PAPER, last=0) if entry["type"] == "recap"]
        self.assertEqual(len(logs), 2)
        self.assertEqual(logs[-1]["terms"], ["New term"])

    def test_recap_receipt_recovers_each_write_failure_without_loss_or_duplicates(self):
        self.shown(fixtures.overview())
        for failure in ("glossary", "log", "state"):
            with self.subTest(failure=failure):
                kind, result = self.turn(recap("Term " + failure), "recap")
                self.assertEqual(kind, "result", result)
                if failure == "glossary":
                    original = core.atomic_write
                    def write(target, content):
                        if Path(target).name == "glossary.md":
                            raise OSError("Synthetic glossary write failure")
                        return original(target, content)
                    error = patch.object(core, "atomic_write", side_effect=write)
                elif failure == "log":
                    error = patch.object(self.store, "log_add", side_effect=OSError("Synthetic log failure"))
                else:
                    error = patch.object(core, "write_json", side_effect=OSError("Synthetic state failure"))
                with error, self.assertRaises(OSError):
                    self.app.acknowledge(PAPER, result["id"])
                restarted = Application(self.store, fixtures.FakeBackend())
                self.addCleanup(restarted.close)
                for _ in range(2):
                    self.assertEqual(restarted.acknowledge(PAPER, result["id"]), {"id": result["id"], "displayed": True})
                self.assertIn("Term " + failure, (self.path / "glossary.md").read_text())
                receipts = [item for item in self.store.log_show(PAPER, last=0)
                            if item.get("explanation_id") == result["id"] and not item.get("feedback_id")]
                self.assertEqual(len(receipts), 1)
                self.assertEqual(restarted.record(PAPER)["version"], 0)

    def test_deep_sequence_survives_ask_failure_and_restart_then_stops_without_model(self):
        self.shown(fixtures.overview())
        directory = self.shown(deep_outline(), "deep")
        first = self.shown(deep(1), "deep")
        answer = self.shown(fixtures.point("Asked foundation"), "ask", question="Why here?", where="S1.p1")
        self.assertEqual(answer["type"], "point")
        bad = deep(3)
        self.backend.responses = [bad, bad]
        self.assertEqual(self.turn(mode="deep")[0], "error")
        second = self.shown(deep(2), "deep")
        self.assertEqual((first["section"], second["section"]), (1, 2))
        restarted = Application(self.store, fixtures.FakeBackend(deep(3)))
        self.addCleanup(restarted.close)
        last = self.shown(deep(3), "deep", app=restarted)
        self.assertEqual(last["section"], 3)
        self.assertEqual([item["id"] for item in restarted.history(PAPER) if item["type"] == "deep_outline"], [directory["id"]])
        calls = len(restarted.backend.prompts)
        kind, error = self.turn(mode="deep", app=restarted)
        self.assertEqual(kind, "error")
        self.assertRegex(error, "讲完|完成")
        self.assertEqual(len(restarted.backend.prompts), calls)
        self.assertEqual([item["section"] for item in restarted.history(PAPER) if item["type"] == "deep"], [1, 2, 3])

    def test_cancelled_deep_does_not_skip_a_section(self):
        self.shown(fixtures.overview())
        self.shown(deep_outline(), "deep")
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def generate(prompt, schema):
            self.backend.prompts.append(prompt)
            entered.set()
            release.wait(3)
            return deep(1)
        original = self.backend.generate
        self.backend.generate = generate
        identifier = self.app.explain(PAPER, fixtures.reading_request({"mode": "deep"}, app=self.app))
        self.assertTrue(entered.wait(2))
        self.app.cancel_task(identifier)
        release.set()
        events = [event for event in self.app.task_events(identifier) if event]
        self.assertTrue(self.app.wait_closed(2))
        self.assertEqual(events[-1][1], "error")
        self.backend.generate = original
        self.assertEqual(self.shown(deep(1), "deep")["section"], 1)
        self.assertEqual(len([item for item in self.app.history(PAPER) if item["type"] == "deep"]), 1)

    def test_deep_teaches_only_taught_foundations_and_preserves_reader_status(self):
        self.shown(fixtures.overview())
        point = fixtures.point("Used earlier")
        for name in ("Already known", "Still unsure"):
            point["concepts"].append(dict(point["concepts"][0], name=name))
        first = self.shown(point)
        for name, kind in (("Already known", "known"), ("Still unsure", "stuck")):
            self.app.feedback(PAPER, {"explanation": first["id"], "kind": kind, "concept": name})
        self.shown(deep_outline(), "deep")
        before = self.app.record(PAPER)
        value = deep(1, [foundation("Used earlier", False, "S1.p1"), foundation("Already known"),
                         foundation("Still unsure"), foundation("New deep term")])
        kind, result = self.turn(value, "deep")
        self.assertEqual(kind, "result", result)
        self.assertEqual(self.app.record(PAPER), before)
        self.app.acknowledge(PAPER, result["id"])
        self.assertEqual(self.app.record(PAPER)["version"], before["version"] + 1)
        self.assertEqual({name: entry["status"] for name, entry in self.items().items()},
                         {"Used earlier": "explained", "Already known": "known", "Still unsure": "unsure", "New deep term": "explained"})
        self.assertEqual(self.items()["Used earlier"]["explained_in"], first["id"])
        self.assertEqual(self.items()["New deep term"]["explained_in"], result["id"])
        self.app.acknowledge(PAPER, result["id"])
        self.assertEqual(self.app.record(PAPER)["version"], before["version"] + 1)

    def test_deep_unclear_marks_taught_terms_without_repeating_mainline(self):
        self.shown(fixtures.overview())
        self.shown(fixtures.point(next_id="S1.p2"))
        self.shown(deep_outline(), "deep")
        section = self.shown(deep(1), "deep")
        self.app.feedback(PAPER, {"explanation": section["id"], "kind": "unclear"})
        self.assertEqual(self.items()["Deep foundation"]["status"], "unsure")
        forward = fixtures.point("Later mainline")
        forward["where"] = dict(fixtures.LOCATION, ids=["S1.p2"])
        forward["progress"]["step"] = 2
        self.shown(forward)
        material = self.material()
        self.assertIsNone(material["repeat_point"])
        self.assertTrue(all(item["type"] in {"overview", "point"} for item in material["reading_progress"]))
        self.assertEqual(self.shown(deep(2), "deep")["section"], 2)

    def test_field_modes_fill_checked_and_reject_unsupported_provenance(self):
        self.shown(fixtures.overview())
        for mode, make in (("position", position), ("next_reading", next_reading)):
            value = make()
            value["items"][0]["checked"] = "fulltext"
            result = self.shown(value, mode)
            self.assertEqual(result["items"][0]["checked"], "citation")
            self.assertEqual(self.material()["type"], mode)
        invalid = position()
        invalid["items"][0]["said_by"] = "source"
        outside = next_reading()
        outside["items"][0].update(ref=None, checked="fulltext", url="https://example.org/unverified-external")
        for mode, value in (("position", invalid), ("next_reading", outside)):
            with self.subTest(mode=mode):
                before = self.app.history(PAPER)
                self.backend.responses = [value, value]
                self.assertEqual(self.turn(mode=mode)[0], "error")
                self.assertEqual(self.app.history(PAPER), before)
        fields = [item for item in self.store.log_show(PAPER, last=0) if item["type"] == "field"]
        self.assertEqual(fields, [])

    def test_pdf_stages_use_page_locations_through_display_and_glossary(self):
        data = core.read_json(self.path / "paper.json")
        data.update(source="pdf_only", sections=[], paragraphs=[], figures=[], equations=[])
        core.write_json(self.path / "paper.json", data)
        (self.path / "paper.pdf").write_bytes(b"%PDF-synthetic-only")
        with patch("server.service._extract_pdf_pages", return_value=["Synthetic model source text."]):
            self.shown(pdf_response(fixtures.overview()))
            self.shown(pdf_response(recap()), "recap")
            self.shown(pdf_response(deep_outline()), "deep")
            section = self.shown(pdf_response(deep(1)), "deep")
            self.assertEqual(section["where"], {"ids": [], "page": 1, "quote": "Synthetic model source text."})
            self.assertEqual(self.items()["Deep foundation"]["where"], "PDF 第 1 页")
            self.shown(position(), "position")
            self.shown(next_reading(), "next_reading")
        self.assertIn("PDF 第 1 页", (self.path / "glossary.md").read_text())

    def test_stages_do_not_consume_the_first_pending_question(self):
        self.shown(fixtures.overview(), "ask", question="Explain this initial question", where="S1.p1")
        for value, mode in ((recap(), "recap"), (deep_outline(), "deep"),
                            (position(), "position"), (next_reading(), "next_reading")):
            self.shown(value, mode)
        answer = self.shown(fixtures.point("Pending answer"))
        self.assertEqual(answer["asked"]["question"], "Explain this initial question")
        self.assertEqual(self.material()["request"]["mode"], "ask")
        self.assertTrue(all(item["type"] in {"overview", "point"}
                            for item in self.material()["reading_progress"]))

    def test_hidden_legacy_cards_do_not_count_as_recap_or_deep_progress(self):
        self.shown(fixtures.overview())
        directory = self.shown(deep_outline(), "deep")
        state = core.read_json(self.path / "agent-state.json")
        hidden_point = dict(fixtures.point("Never displayed"), id="hidden-point", paper=PAPER)
        hidden_deep = dict(deep(1), id="hidden-deep", paper=PAPER)
        # Legacy state can contain an unseen card before a later displayed card.
        state["explanations"][1:1] = [hidden_point, hidden_deep]
        core.write_json(self.path / "agent-state.json", state)
        review = self.shown(recap(), "recap")
        self.assertEqual(review["steps"], [])
        material = self.material()
        self.assertNotIn("hidden-point", json.dumps(material))
        self.assertNotIn("hidden-deep", json.dumps(material))
        first = self.shown(deep(1), "deep")
        self.assertEqual(first["section"], 1)
        self.assertEqual(len([item for item in self.app.history(PAPER)
                             if item["id"] == directory["id"]]), 1)

    def test_health_reports_supported_optional_features(self):
        self.assertTrue({"stages", "record", "map", "prerequisites"} <= set(self.app.health()["features"]))


if __name__ == "__main__":
    unittest.main()
