"""The same page-anchored equation table reaches every PDF reading entry point."""
import json
from unittest import TestCase
from unittest.mock import patch

import test_server_service as fixtures
from m5_fixtures import REFERENCE, deep_outline, next_reading, pdf_response, position, recap
from test_server_prerequisite_flow import requirements
from server import service

PAPER = fixtures.PAPER
SOURCE = "Synthetic model source text."
ROW = {"page": 1, "label": "1", "latex": r"\frac{x}{y}"}


class EquationReadingTests(TestCase):
    def setUp(self):
        fixtures.ServiceTests.setUp(self)
        self.data = service.core.read_json(self.path / "paper.json")
        self.data.update(source="local_pdf", references=[REFERENCE])
        service.core.write_json(self.path / "paper.json", self.data)
        self.pdf = self.path / "paper.pdf"
        self.pdf.write_bytes(b"%PDF isolated synthetic source")
        self.calls = []
        self.events = []
        self.backend.generate_images = self.images
        self.mock("server.service._extract_pdf_pages", return_value=[SOURCE + "\nx y\n(1)"])
        self.mock("server.pdf_equations.shutil.which", return_value="/synthetic/pdftoppm")
        self.render = self.mock("server.pdf_equations._render_page", side_effect=self.render_page)

    def mock(self, target, **opts):
        manager = patch(target, **opts)
        self.addCleanup(manager.stop)
        return manager.start()

    @staticmethod
    def render_page(executable, pdf_path, page_number, directory, cancellation):
        image = directory / f"page-{page_number}.png"
        image.write_bytes(b"synthetic image for injected backend")
        return image

    def images(self, prompt, schema, images):
        self.calls.append(prompt)
        self.assertTrue(all(image.is_file() for image in images))
        return {"equations": [{**ROW, "before": SOURCE}]}

    def finish(self, identifier):
        self.app.get_task(identifier).future.result(timeout=5)
        self.events = list(self.app.task_events(identifier))
        return self.events[-1][1:]

    def prepare(self, *responses):
        self.backend.responses = [pdf_response(value) for value in responses or [requirements()]]
        return self.finish(self.app.prepare_prerequisites(PAPER))

    def turn(self, value, mode):
        self.backend.responses = [pdf_response(value)]
        return self.finish(self.app.explain(PAPER, fixtures.reading_request({"mode": mode}, app=self.app)))

    def material(self, prompt):
        return json.JSONDecoder().raw_decode(prompt.split("本轮材料（JSON 数据）：\n", 1)[1])[0]

    def test_table_in_every_flow_and_in_repair_is_cached_by_pdf_bytes(self):
        self.assertIsNone(self.app.metadata(PAPER)["equations"])
        self.assertEqual(self.prepare({}, requirements())[0], "result")
        self.assertTrue((self.path / "equations.json").is_file())
        self.assertTrue(any(k == "status" and "公式" in v for _, k, v in self.events))
        for mode, response in (("continue", fixtures.overview()), ("recap", recap()), ("deep", deep_outline()),
                               ("position", position()), ("next_reading", next_reading()), ("continue", fixtures.point())):
            kind, result = self.turn(response, mode)
            self.assertEqual(kind, "result", result)
            self.app.acknowledge(PAPER, result["id"])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(self.backend.prompts), 8)
        for prompt in self.backend.prompts:
            m = self.material(prompt)
            self.assertEqual(m["pdf_equations"], [ROW])
            self.assertNotIn(ROW["latex"], m["paper_text"])
            self.assertIn("quote 只能摘录", prompt)
        self.assertEqual(self.app.metadata(PAPER)["equations"], {"status":"done", "count":1, "reason":None})
        self.assertEqual(self.app.content(PAPER)["equations"], [ROW])
        self.pdf.write_bytes(b"%PDF revised synthetic source")
        self.assertIsNone(self.app.metadata(PAPER)["equations"])
        self.assertEqual(self.app.content(PAPER)["equations"], [])
        self.assertEqual(self.prepare()[0], "result")
        self.assertEqual(len(self.calls), 2)

    def test_replaced_pdf_during_reading_does_not_save_an_old_explanation(self):
        def replace_source(prompt, schema):
            self.pdf.write_bytes(b"%PDF new version while reading")
            return pdf_response(fixtures.overview())

        self.backend.generate = replace_source
        kind, message = self.turn(fixtures.overview(), "continue")
        self.assertEqual(kind, "error")
        self.assertIn("原件发生变化", message)
        self.assertEqual(self.app.history(PAPER), [])
        self.assertIsNone(self.app.metadata(PAPER)["equations"])

    def test_disabled_setting_hides_existing_cache_and_never_renders(self):
        self.assertEqual(self.prepare()[0], "result")
        self.app.update_settings({"pdf_equations": False})
        self.assertIsNone(self.app.metadata(PAPER)["equations"])
        self.assertEqual(self.app.content(PAPER)["equations"], [])
        kind, result = self.turn(fixtures.overview(), "continue")
        self.assertEqual(kind, "result", result)
        self.assertNotIn("pdf_equations", self.material(self.backend.prompts[-1]))
        self.assertEqual((len(self.calls), self.render.call_count), (1, 1))

    def test_transcription_only_latex_cannot_be_used_as_source_quote(self):
        bad = pdf_response(requirements())
        bad["items"][0]["where"]["quote"] = ROW["latex"]
        self.backend.responses = [bad, bad]
        status, _ = self.finish(self.app.prepare_prerequisites(PAPER))
        self.assertEqual(status, "error")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(self.backend.prompts), 2)
        self.assertFalse((self.path / "prerequisites.json").exists())

    def test_equation_table_counts_against_complete_prompt_budget(self):
        with patch("server.service.MAX_PROMPT_CHARS", 50_000):
            self.assertEqual(self.prepare()[0], "result")
        unaugmented = service.prerequisite_analysis.prompt(paper=PAPER, title=self.data["title"],
            text=self.material(self.backend.prompts[0])["paper_text"], source_url=None, pages=1,
            valid_ids=sorted(service.source_ids(self.data)))
        (self.path / "prerequisites.json").unlink()  # Explicitly regenerate with the cached equation.
        self.backend.prompts.clear()
        with patch("server.service.MAX_PROMPT_CHARS", len(unaugmented)):
            kind, message = self.prepare()
        self.assertEqual(kind, "error")
        self.assertIn("上下文上限", message)
        self.assertEqual(self.backend.prompts, [])
        self.assertEqual(len(self.calls), 1)

    def test_oversized_reading_request_spends_no_image_calls(self):
        with patch("server.service.MAX_PROMPT_CHARS", 120):
            kind, message = self.prepare()
        self.assertEqual(kind, "error")
        self.assertIn("上下文上限", message)
        self.render.assert_not_called()
        self.assertEqual(self.calls, [])

    def test_missing_renderer_degrades_for_the_same_task(self):
        with patch("server.pdf_equations.shutil.which", return_value=None):
            kind, result = self.prepare()
        self.assertEqual(kind, "result", result)
        state = self.app.metadata(PAPER)["equations"]
        self.assertEqual(state["status"], "unavailable")
        self.assertTrue(state["reason"])
        self.render.assert_not_called()
        self.assertEqual(self.calls, [])

    def test_html_never_attempts_transcription(self):
        self.data["source"] = "arxiv_html"
        service.core.write_json(self.path / "paper.json", self.data)
        self.backend.responses = [requirements()]
        self.assertEqual(self.finish(self.app.prepare_prerequisites(PAPER))[0], "result")
        self.assertNotIn("pdf_equations", self.material(self.backend.prompts[-1]))
        self.assertIsNone(self.app.metadata(PAPER)["equations"])
        self.render.assert_not_called()
