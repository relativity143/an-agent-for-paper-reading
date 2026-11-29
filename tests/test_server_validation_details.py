"""Two validation attempts have private, ordered and bounded failure details."""
from concurrent.futures import ThreadPoolExecutor
import json
import threading
import unittest
from unittest.mock import patch

import test_server_service as fixtures
from m5_fixtures import deep_outline, pdf_response
from server import service
from server.backends import BackendError, InvalidModelOutput
from server.paper_material import PaperMaterial
from server.validation_details import validation_detail, write_diagnostic

PAPER = fixtures.PAPER
PRIVATE = "PRIVATE_MODEL_SENTINEL"
GENERIC_ERROR = "模型输出连续两次未通过格式、字段或原文定位校验，本轮未保存。"


class ValidationDetailTests(unittest.TestCase):
    setUp = fixtures.ServiceTests.setUp

    def run_task(self, *responses, mode="continue"):
        self.backend.responses = list(responses)
        if mode == "prerequisites":
            identifier = self.app.prepare_prerequisites(PAPER)
        else:
            identifier = self.app.explain(PAPER, fixtures.reading_request({"mode": mode}, app=self.app))
        task = self.app.get_task(identifier)
        task.future.result(timeout=5)
        return [event[1:] for event in self.app.task_events(identifier) if event]

    def read_diagnostics(self):
        return [json.loads(line) for line in (self.path / "diagnostics.jsonl").read_text().splitlines()]

    def assert_failure(self, events, message=GENERIC_ERROR, *, logged=True):
        self.assertEqual(events[-1], ("error", message))
        kind, detail = events[-2]
        self.assertEqual(kind, "error_detail")
        self.assertEqual(set(detail), {"reasons"})
        reasons = detail["reasons"]
        self.assertEqual(len(reasons), 2)
        for attempt, reason in enumerate(reasons, 1):
            self.assertTrue(reason.startswith(f"第 {attempt} 次："))
            self.assertLessEqual(len(reason), 300)
        self.assertNotIn(PRIVATE, str(events))
        if logged:
            self.assertEqual(self.read_diagnostics()[-1], detail)
        return reasons

    def test_pdf_overview_identifies_quote_and_out_of_bounds_pages(self):
        source = PaperMaterial("Synthetic model source text.", ["Synthetic model source text.", "Other page."])
        missing = pdf_response(fixtures.overview())
        missing["question"]["where"] = {"ids": [], "page": 2, "quote": PRIVATE}
        out_of_bounds = pdf_response(fixtures.overview())
        out_of_bounds["next"]["where"] = {"ids": [], "page": 3, "quote": "Other page."}
        with patch.object(self.app, "_read_source", return_value=source):
            events = self.run_task(missing, out_of_bounds)
        first, second = self.assert_failure(events)
        self.assertIn("question.where.quote（PDF 第 2 页）", first)
        self.assertIn("原文", first)
        self.assertIn("next.where.page（PDF 第 3 页）", second)
        self.assertIn("越界", second)
        self.assertEqual(len(self.backend.prompts), 2)
        self.assertEqual(self.app.history(PAPER), [])

    def test_quote_only_repair_records_both_reasons_and_only_verified_field_paths(self):
        source = PaperMaterial("Synthetic model source text.", ["Synthetic model source text.", "Second page."])
        with patch.object(self.app, "_read_source", return_value=source):
            _, overview = self.run_task(pdf_response(fixtures.overview()))[-1]
            self.app.acknowledge(PAPER, overview["id"])
            first = pdf_response(fixtures.point())
            first["progress"]["next"]["where"] = {"ids": [], "page": 2, "quote": PRIVATE}
            self.app.backend_info["backend"] = "codex"
            events = self.run_task(first, {"repairs": [{"path": PRIVATE, "segment_id": PRIVATE}]})
        reasons = self.assert_failure(events)
        for reason in reasons:
            self.assertIn("progress.next.where.quote（PDF 第 2 页）", reason)
        self.assertIn("原文", reasons[0])
        self.assertIn("修正", reasons[1])
        self.assertEqual(len(self.backend.prompts), 3)
        self.assertEqual(len(self.app.history(PAPER)), 1)

    def test_stage_reports_missing_fields_and_hides_an_unparseable_response(self):
        _, overview = self.run_task(fixtures.overview())[-1]
        self.app.acknowledge(PAPER, overview["id"])
        events = self.run_task({"type": "recap", PRIVATE: PRIVATE}, InvalidModelOutput(PRIVATE), mode="recap")
        first, second = self.assert_failure(events)
        self.assertIn("stage.steps", first)
        self.assertIn("必填", first)
        self.assertIn("JSON", second)
        self.assertEqual(len(self.app.history(PAPER)), 1)

    def test_stage_range_reports_the_offending_page_on_each_attempt(self):
        source = PaperMaterial("Synthetic model source text.", ["Synthetic model source text.", "Second page."])
        with patch.object(self.app, "_read_source", return_value=source):
            _, overview = self.run_task(pdf_response(fixtures.overview()))[-1]
            self.app.acknowledge(PAPER, overview["id"])
            first, second = pdf_response(deep_outline()), pdf_response(deep_outline())
            first["sections"][1]["range"] = "PDF 第 1–3 页"
            second["sections"][2]["range"] = "PDF 第 2–1 页"
            reasons = self.assert_failure(self.run_task(first, second, mode="deep"))
        self.assertIn("stage.sections[1].range（PDF 第 3 页）", reasons[0])
        self.assertIn("stage.sections[2].range（PDF 第 2 页）", reasons[1])

    def test_prerequisite_schema_reports_sibling_page_without_unknown_field_or_value(self):
        source = PaperMaterial("Page.", ["Page."])
        row = {"name": "Concept", "description": "A definition.", "why": "Used here.",
               "where": {"ids": [], "page": 1, "quote": PRIVATE, PRIVATE: PRIVATE}}
        with patch.object(self.app, "_read_source", return_value=source):
            events = self.run_task({"items": [row]}, {"items": []}, mode="prerequisites")
        first, second = self.assert_failure(events, "模型两次返回的基础清单缺项或无法定位，本轮未保存。")
        self.assertIn("prerequisites.items[0].where（PDF 第 1 页）", first)
        self.assertIn("不支持的字段", first)
        self.assertIn("prerequisites.items", second)
        self.assertFalse((self.path / "prerequisites.json").exists())

    def test_unknown_exception_never_exposes_raw_text_in_either_reason_or_correction_prompt(self):
        with patch("server.service.validate_explanation", side_effect=ValueError(PRIVATE)):
            reasons = self.assert_failure(self.run_task(fixtures.overview(), fixtures.overview()))
        self.assertTrue(all("字段或原文定位校验" in reason for reason in reasons))
        self.assertNotIn(PRIVATE, self.backend.prompts[-1])

    def test_single_rejection_or_transport_failure_creates_no_diagnostic(self):
        for responses, outcome in (([BackendError("Unavailable")], "error"),
                                   ([{}, fixtures.overview()], "result")):
            with self.subTest(outcome=outcome):
                events = self.run_task(*responses)
                self.assertEqual(events[-1][0], outcome)
                self.assertNotIn("error_detail", [kind for kind, _ in events])
                self.assertFalse((self.path / "diagnostics.jsonl").exists())

    def test_disk_failure_and_symlink_preserve_terminal_event_and_existing_files(self):
        for obstacle in ("write error", "symlink"):
            with self.subTest(obstacle=obstacle):
                if obstacle == "write error":
                    with patch.object(service.core, "atomic_write", side_effect=OSError("Disk full")):
                        reasons = self.assert_failure(self.run_task({}, {}), logged=False)
                    self.assertFalse((self.path / "diagnostics.jsonl").exists())
                else:
                    target = self.path / "separate-record"
                    target.write_text("existing")
                    (self.path / "diagnostics.jsonl").symlink_to(target)
                    reasons = self.assert_failure(self.run_task({}, {}), logged=False)
                    self.assertEqual(target.read_text(), "existing")
                self.assertIn("type", reasons[0])

    def test_disk_write_does_not_hold_application_lock_or_delay_terminal_event(self):
        recording = threading.Event()
        release = threading.Event()

        def slow_write(*args):
            recording.set()
            release.wait(4)

        self.backend.responses = [{}, {}]
        with patch("server.service.write_diagnostic", side_effect=slow_write):
            identifier = self.app.explain(PAPER, fixtures.reading_request(app=self.app))
            try:
                self.assertTrue(recording.wait(2))
                self.assertTrue(self.app.lock.acquire(timeout=0.5))
                try:
                    events = self.app.get_task(identifier).events
                    self.assertEqual([kind for _, kind, _ in events[-2:]], ["error_detail", "error"])
                finally:
                    self.app.lock.release()
            finally:
                release.set()
            self.app.get_task(identifier).future.result(timeout=5)

    def test_recent_fifty_retained_and_concurrent_writers_do_not_lose_records(self):
        self.assertEqual([len(r) for r in validation_detail(["字" * 320, "字" * 320])["reasons"]], [300, 300])

        def append(index):
            write_diagnostic(self.path, validation_detail([str(index), "另一条检查"]), service.core)
        for index in range(55):
            append(index)
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(append, range(55, 63)))
        records = self.read_diagnostics()
        self.assertEqual(len(records), 50)
        ids = [int(row["reasons"][0].split("：", 1)[1]) for row in records]
        self.assertEqual(ids[:42], list(range(13, 55)))
        self.assertEqual(set(ids[42:]), set(range(55, 63)))
