"""M5 stage transitions, display receipts and provenance with synthetic model output."""
import copy
import json
import re
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import test_server_service as fixtures
from m5_fixtures import MODES, REFERENCE, deep, deep_outline, foundation, next_reading, pdf_response, position, recap
from server.paper_material import MATH_NOTATION_RULE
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

    def test_all_reading_prompts_share_math_notation_rule(self):
        turns = [
            ("continue", fixtures.overview(), {}),
            ("recap", recap(), {}),
            ("deep", deep_outline(), {}),
            ("deep", deep(), {}),
            ("position", position(), {}),
            ("next_reading", next_reading(), {}),
            ("continue", fixtures.point(), {}),
            ("ask", dict(fixtures.point("弛豫时间"), asked_concept="弛豫时间"), {"question": "什么是弛豫时间？"}),
        ]
        for mode, response, fields in turns:
            with self.subTest(mode=mode, card=response["type"]):
                result = self.shown(response, mode, **fields)
                self.assertEqual(result["type"], response["type"])
                instructions, _ = self.backend.prompts[-1].split("本轮材料（JSON 数据）：\n", 1)
                self.assertEqual(instructions.count(MATH_NOTATION_RULE), 1)

        for example in ("$...$", "$$...$$", "$e_0$", r"$\rho_{\mathrm{pc}}$"):
            self.assertIn(example, MATH_NOTATION_RULE)
        json_examples = re.findall(r'"\$[^"\n]+\$"', MATH_NOTATION_RULE)
        self.assertEqual([json.loads(example) for example in json_examples],
                         [r"$\rho_{\mathrm{pc}}$", r"$\frac{a}{b}$"])

    def test_bare_symbols_in_a_point_pass_on_the_first_call(self):
        self.shown(fixtures.overview())
        value = fixtures.point("e₀")
        value["intro"] = "初始偏心率 e₀ 对应较低的所需密度 ρpc，谱指数记为 γ。"
        calls = len(self.backend.prompts)
        result = self.shown(value)
        self.assertEqual(len(self.backend.prompts), calls + 1)
        self.assertEqual(result["intro"], value["intro"])
        self.assertIn("e₀", self.items())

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

    def test_pdf_recap_restores_route_fields_and_checks_displayed_point_groups(self):
        data = core.read_json(self.path / "paper.json")
        data.update(source="local_pdf", sections=[], paragraphs=[], figures=[], equations=[])
        core.write_json(self.path / "paper.json", data)
        (self.path / "paper.pdf").write_bytes(b"%PDF-synthetic-only")
        pages = [f"Synthetic model source text. Page {page}." for page in range(1, 21)]
        ranges = ["PDF 第 1 页", "PDF 第 2 页", "PDF第10页式（6）及影响半径定义；第17页初始条件",
                  "PDF第10页种群积分；第17–20页种群模型", "PDF 第 18–19 页", "第20页讨论与结论"]
        route = [{"step": number, "name": f"主线第{number}步", "range": span}
                 for number, span in enumerate(ranges, start=1)]
        overview = pdf_response(fixtures.overview())
        overview["route"]["steps"] = copy.deepcopy(route)

        with patch("server.service._extract_pdf_pages", return_value=pages):
            self.shown(overview)
            model = pdf_response(recap())
            del model["remaining"]
            model["note"] = None
            for step in (1, 2):
                point = pdf_response(fixtures.point(f"Foundation {step}"))
                point["point"] = f"Taught point {step}"
                point["where"]["page"] = step
                point["concepts"][0]["in_this_paper_where"] = [f"PDF 第 {step} 页"]
                point["progress"].update(step=step, steps_total=len(route))
                point["progress"]["next"]["where"]["page"] = step + 1
                displayed = self.shown(point)
                covered = recap(covered=[displayed])["steps"][0]["covered"]
                model["steps"].append({"step": step, "covered": covered})

            legacy = copy.deepcopy(model)
            legacy["steps"][0]["name"] = "主线第1部"
            legacy["steps"][1]["name"] = route[1]["name"]
            legacy["remaining"] = [{"step": 2, "name": "讲过的步骤", "range": "模型改写的范围"}]
            reviews = []
            for label, response in (("omitted", model), ("legacy", legacy)):
                with self.subTest(response=label):
                    calls = len(self.backend.prompts)
                    review = self.shown(response, "recap")
                    self.assertEqual(len(self.backend.prompts), calls + 1)
                    self.assertEqual(review["remaining"], route[2:])
                    self.assertEqual(review["steps"], [
                        dict(group, name=step["name"]) for group, step in zip(model["steps"], route)
                    ])
                    reviews.append(review)

            invalid = copy.deepcopy(model)
            first, second = invalid["steps"]
            first["covered"], second["covered"] = second["covered"], first["covered"]
            self.backend.responses = [invalid, invalid]
            calls = len(self.backend.prompts)
            kind, message = self.turn(mode="recap")
            self.assertEqual(kind, "error")
            self.assertIn("未保存", message)
            self.assertIn("stage.covered", self.backend.prompts[-1])
            self.assertEqual(len(self.backend.prompts), calls + 2)

        reopened = Application(self.store, fixtures.FakeBackend())
        self.addCleanup(reopened.close)
        history = reopened.history(PAPER)
        self.assertEqual(history[0]["route"]["steps"], route)
        self.assertEqual([item for item in history if item["type"] == "recap"], reviews)
        receipts = [item["explanation_id"] for item in self.store.log_show(PAPER, last=0)
                    if item["type"] == "recap"]
        self.assertEqual(receipts, [review["id"] for review in reviews])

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

    def test_deep_uses_displayed_outline_and_record_while_checking_new_pdf_quotes(self):
        data = core.read_json(self.path / "paper.json")
        data.update(source="pdf_only", sections=[], paragraphs=[], figures=[], equations=[])
        core.write_json(self.path / "paper.json", data)
        (self.path / "paper.pdf").write_bytes(b"%PDF-synthetic-only")
        with patch("server.service._extract_pdf_pages", return_value=["Synthetic model source text."]):
            self.shown(pdf_response(fixtures.overview()))
            self.shown(pdf_response(fixtures.point("Recorded concept")))
            outline = self.shown(pdf_response(deep_outline()), "deep")
            state_path = self.path / "agent-state.json"
            state = core.read_json(state_path)
            legacy_range = "PDF第1页模型设定及图中使用的定义"
            state["explanations"][-1]["sections"][0]["range"] = legacy_range
            core.write_json(state_path, state)

            value = pdf_response(deep(1, [foundation("Recorded concept", False)]))
            for name in ("sections_total", "title", "range"):
                del value[name]
            del value["foundations"][0]["explained_at"]
            value["assumes"] = [{"concept": "Recorded concept", "note": "沿用前文定义。"}]
            calls = len(self.backend.prompts)
            result = self.shown(value, "deep")
            self.assertEqual(len(self.backend.prompts), calls + 1)
            self.assertEqual(result["sections_total"], len(outline["sections"]))
            self.assertEqual(result["title"], outline["sections"][0]["title"])
            self.assertEqual(result["range"], legacy_range)
            self.assertEqual(result["assumes"][0], dict(value["assumes"][0], status="explained",
                                                        explained_at="PDF 第 1 页"))
            self.assertEqual(result["foundations"][0]["explained_at"], "PDF 第 1 页")

            invalid = pdf_response(deep(2))
            invalid["where"]["quote"] = "A passage absent from the source."
            self.backend.responses = [invalid, invalid]
            self.assertEqual(self.turn(mode="deep")[0], "error")
            self.assertEqual(self.app.history(PAPER)[-1], result)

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
        self.assertEqual(self.material()["references"], [REFERENCE])
        for mode, make in (("position", position), ("next_reading", next_reading)):
            value = make()
            value["items"][0]["checked"] = "fulltext"
            result = self.shown(value, mode)
            self.assertEqual(result["items"][0]["checked"], "citation")
            self.assertEqual(self.material()["type"], mode)
            self.assertEqual(self.material()["references"], [REFERENCE])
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

    def test_html_without_a_bibliography_returns_reader_note_without_generating(self):
        data = core.read_json(self.path / "paper.json")
        data["references"] = []
        core.write_json(self.path / "paper.json", data)
        self.shown(fixtures.overview())
        for mode in ("position", "next_reading"):
            card = self.shown(None, mode)
            self.assertEqual((card["type"], card["items"]), (mode, []))
            self.assertTrue(card["note"].strip())
            self.assertNotRegex(card["note"], r"(?i)PDF|references|\bref\b|label")
        self.assertEqual(len(self.backend.prompts), 1)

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
            # This metadata still carries the original HTML fixture's stale reference.
            for prompt in self.backend.prompts:
                material = json.loads(prompt.split("本轮材料（JSON 数据）：\n", 1)[1])
                self.assertFalse(material.get("references"))
                self.assertNotIn(REFERENCE["links"][0], prompt)
            for mode in ("position", "next_reading"):
                self.assertEqual(self.shown(None, mode)["items"], [])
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
