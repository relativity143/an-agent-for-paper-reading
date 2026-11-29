"""PDF layout padding must not consume the reading budget in any task flow."""
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import test_server_service as fixtures
from m5_fixtures import pdf_response, recap
from test_server_prerequisite_flow import requirements
from server import service

PAPER = fixtures.PAPER
SOURCE = "Synthetic model source text."
COMPACT = f"[PDF 第 1 页]\n{SOURCE}\n\nE = mc²\n\n[PDF 第 2 页]\nSecond page keeps its original position."


class PdfFlowTests(unittest.TestCase):
    def setUp(self):
        fixtures.ServiceTests.setUp(self)
        self.data = service.core.read_json(self.path / "paper.json")
        self.data.update(source="local_pdf", sections=[], paragraphs=[], figures=[], equations=[])
        service.core.write_json(self.path / "paper.json", self.data)
        (self.path / "paper.pdf").write_bytes(b"%PDF-synthetic-only")
        self.raw = SOURCE + "\f"

        def extract(command, **kwargs):
            Path(command[-1]).write_text(self.raw, encoding="utf-8")

        for mocked in (patch("server.service.shutil.which", return_value="pdftotext"),
                       patch("server.service.subprocess.run", side_effect=extract)):
            mocked.start()
            self.addCleanup(mocked.stop)

    def finish(self, identifier):
        self.app.get_task(identifier).future.result(timeout=5)
        return [event[1:] for event in self.app.task_events(identifier) if event][-1]

    def prepare(self):
        return self.finish(self.app.prepare_prerequisites(PAPER))

    def turn(self, mode="continue"):
        request = fixtures.reading_request({"mode": mode}, app=self.app)
        return self.finish(self.app.explain(PAPER, request))

    def shown_overview(self):
        self.backend.responses = [pdf_response(fixtures.overview())]
        kind, result = self.turn()
        self.assertEqual(kind, "result", result)
        self.app.acknowledge(PAPER, result["id"])
        self.backend.prompts.clear()

    def test_pdf_point_sends_canonical_page_choices_to_the_generator(self):
        self.raw = "\f".join(f"{SOURCE} Page {p}." for p in range(1, 9))
        with patch.object(self.backend, "generate", wraps=self.backend.generate) as generate:
            self.shown_overview()
            self.assertEqual(generate.call_args.args[1], service.explanation_schema("overview"))
            response = pdf_response(fixtures.point())
            response["where"]["page"] = 8
            response["concepts"][0]["in_this_paper_where"] = ["PDF 第 1 页", "PDF 第 8 页"]
            self.backend.responses = [response]
            request = fixtures.reading_request({"mode": "ask", "question": "Which equation?", "page": 8},
                                               app=self.app)
            kind, result = self.finish(self.app.explain(PAPER, request))
            self.assertEqual(kind, "result", result)
            self.assertEqual(generate.call_count, 2)
            prompt, schema = generate.call_args.args
        field = schema["properties"]["concepts"]["items"]["properties"]["in_this_paper_where"]
        self.assertEqual(field["items"]["enum"], [f"PDF 第 {p} 页" for p in range(1, 9)])
        self.assertIn("in_this_paper_where", prompt)
        self.assertIn("式号", prompt)
        self.assertIn("段落", prompt)
        html_field = service.explanation_schema("point")["properties"]["concepts"]["items"]["properties"]
        self.assertNotIn("enum", html_field["in_this_paper_where"]["items"])

    def test_long_pdf_reference_schema_does_not_list_every_page(self):
        schema = service.explanation_schema("point", pdf_pages=800)
        refs = schema["properties"]["concepts"]["items"]["properties"]["in_this_paper_where"]
        self.assertNotIn("enum", refs["items"])
        self.assertIn("800", refs["items"]["description"])
        self.assertLess(len(json.dumps(refs, ensure_ascii=False)), 500)

    def test_equation_without_a_page_is_never_assigned_the_question_page(self):
        self.shown_overview()
        response = pdf_response(fixtures.point())
        response["concepts"][0]["in_this_paper_where"] = ["Eq. (8)"]
        self.backend.responses = [response, response]
        request = fixtures.reading_request({"mode": "ask", "question": "Which equation?", "page": 1},
                                           app=self.app)
        kind, message = self.finish(self.app.explain(PAPER, request))
        self.assertEqual(kind, "error")
        self.assertIn("未保存", message)
        self.assertEqual([item["type"] for item in self.app.history(PAPER)], ["overview"])

    def test_padding_over_raw_byte_limit_reaches_all_three_model_flows_compacted(self):
        self.raw = ("  Synthetic" + " " * (service.MAX_PAPER_CHARS * 4) +
                    "model \t source text.  \n \t\n\n\n  E  =  mc² \n\f"
                    "  Second page keeps its original position.  \n\f")
        self.assertGreater(len(self.raw.encode("utf-8")), service.MAX_PAPER_CHARS * 4)
        self.assert_all_flows_receive(COMPACT, pages=2)

    def test_full_bilingual_pdf_above_old_paper_limit_reaches_all_three_flows(self):
        bilingual = "The model describes particles. 该模型描述粒子。\n" * 5_200
        self.raw = SOURCE + "\n" + bilingual + "\f"
        expected = "[PDF 第 1 页]\n" + SOURCE + "\n" + bilingual.rstrip("\n")
        self.assertGreater(len(expected), service.MAX_PAPER_CHARS)
        self.assertLess(len(expected), service.MAX_PROMPT_CHARS)
        self.assert_all_flows_receive(expected, pages=1)

    def assert_all_flows_receive(self, expected, *, pages):
        self.backend.responses = [pdf_response(requirements()), pdf_response(fixtures.overview()),
                                  pdf_response(fixtures.point())]
        kind, result = self.prepare()
        self.assertEqual(kind, "result", result)
        for _ in range(2):
            kind, result = self.turn()
            self.assertEqual(kind, "result", result)
            self.app.acknowledge(PAPER, result["id"])
        self.backend.responses = [pdf_response(recap(covered=(result,)))]
        kind, result = self.turn("recap")
        self.assertEqual(kind, "result", result)
        self.app.acknowledge(PAPER, result["id"])
        self.assertEqual(len(self.backend.prompts), 4)
        for prompt in self.backend.prompts:
            material = json.loads(prompt.split("本轮材料（JSON 数据）：\n", 1)[1])
            self.assertEqual(material["paper_text"], expected)
            self.assertEqual(material["pdf_pages"], pages)
            self.assertLessEqual(len(prompt), service.MAX_PROMPT_CHARS)
        self.assertTrue(self.app.prerequisites(PAPER)["ready"])
        self.assertEqual([item["type"] for item in self.app.history(PAPER)], ["overview", "point", "recap"])

    def assert_all_flows_reject(self, actual_length, limit):
        before = self.app.history(PAPER)
        messages = []
        for name, action in (("prerequisites", self.prepare), ("explain", self.turn),
                             ("recap", lambda: self.turn("recap"))):
            with self.subTest(flow=name):
                kind, message = action()
                self.assertEqual(kind, "error", message)
                self.assertIn(f"{actual_length:,}", message)
                self.assertIn(f"{limit:,}", message)
                self.assertNotIn("M1", message)
                messages.append(message)
        self.assertEqual(len(set(messages)), 1)
        self.assertEqual(self.backend.prompts, [])
        self.assertEqual(self.app.history(PAPER), before)
        self.assertFalse((self.path / "prerequisites.json").exists())
        return messages[0]

    def test_compacted_pdf_still_over_limit_errors_without_model_or_saved_results(self):
        self.shown_overview()
        content = "x" * (service.MAX_PROMPT_CHARS + 1)
        self.raw = "  " + content + "  \n\f"
        message = self.assert_all_flows_reject(len("[PDF 第 1 页]\n") + len(content), service.MAX_PROMPT_CHARS)
        self.assertIn("保留中英对照", message)
        self.assertIn("较短的 PDF", message)

    def test_html_length_checks_share_the_same_counts_without_pdf_specific_advice(self):
        self.shown_overview()
        self.data["source"] = "arxiv_html"
        service.core.write_json(self.path / "paper.json", self.data)
        text = "x" * (service.MAX_PAPER_CHARS + 1)
        with patch("server.service.core.paper_text", return_value=text):
            message = self.assert_all_flows_reject(len(text), service.MAX_PAPER_CHARS)
        self.assertNotIn("PDF", message)

    def test_prompt_budget_still_applies_to_all_flows_with_no_internal_milestone_label(self):
        self.shown_overview()
        before = self.app.history(PAPER)
        # The paper alone fits; JSON framing, instructions and history must also fit.
        self.raw = "x" * (service.MAX_PROMPT_CHARS - len("[PDF 第 1 页]\n")) + "\f"
        for name, action in (("prerequisites", self.prepare), ("explain", self.turn),
                             ("recap", lambda: self.turn("recap"))):
            with self.subTest(flow=name):
                kind, message = action()
                self.assertEqual(kind, "error", message)
                self.assertIn("上下文上限", message)
                self.assertIn("完整输入共", message)
                self.assertIn(f"{service.MAX_PROMPT_CHARS:,}", message)
                self.assertNotIn("M1", message)
        self.assertEqual(self.backend.prompts, [])
        self.assertEqual(self.app.history(PAPER), before)

    def test_explanation_repair_over_budget_stops_before_second_model_call(self):
        self.assert_repair_over_budget_is_not_saved("continue", "point")

    def test_recap_repair_over_budget_stops_before_second_model_call(self):
        self.assert_repair_over_budget_is_not_saved("recap", "recap")

    def assert_repair_over_budget_is_not_saved(self, mode, kind):
        self.shown_overview()
        state = self.app._state(self.path)
        before = (self.path / "agent-state.json").read_bytes()
        request = fixtures.reading_request({"mode": mode}, app=self.app)
        builder = self.app._stage_prompt if mode == "recap" else self.app._prompt
        initial_prompt, _ = builder(self.path, self.data, {"mode": mode}, state, kind,
            reading_context=request["reading_context"], record=self.app._record(state))
        limit = len(initial_prompt)
        # The initial full prompt fits exactly; a malformed response needs repair.
        self.backend.responses = [{"type": kind}]
        with patch("server.service.MAX_PROMPT_CHARS", limit):
            event, message = self.turn(mode)
        self.assertEqual(event, "error", message)
        self.assertEqual(self.backend.prompts, [initial_prompt])
        self.assertIn("修正提示超过上下文上限", message)
        self.assertIn(f"上限为 {limit:,} 字符", message)
        actual = message.split("本次完整输入共 ", 1)[1].split(" 字符", 1)[0]
        self.assertGreater(int(actual.replace(",", "")), limit)
        self.assertIn("保留中英对照", message)
        self.assertNotIn("M1", message)
        self.assertEqual((self.path / "agent-state.json").read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
