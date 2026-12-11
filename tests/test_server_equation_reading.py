"""The same page-anchored equation table reaches every PDF reading entry point."""
import json
from unittest import TestCase
from unittest.mock import patch

import test_server_service as fixtures
from m5_fixtures import PDF_ARXIV_URL, PDF_BIBLIOGRAPHY, deep_outline, next_reading, pdf_response, position, recap
from test_server_prerequisite_flow import requirements
from server import service

PAPER = fixtures.PAPER
SOURCE = "Synthetic model source text."
ROW = {"page": 1, "label": "1", "latex": r"\frac{x}{y}"}


class EquationReadingTests(TestCase):
    def setUp(self):
        fixtures.ServiceTests.setUp(self)
        self.data = service.core.read_json(self.path / "paper.json")
        self.data.update(source="local_pdf", references=[])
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
        self.mock("server.service._extract_pdf_pages", return_value=[SOURCE + "\nx y\n(1)\n" + PDF_BIBLIOGRAPHY])
        self.assertIsNone(self.app.metadata(PAPER)["equations"])
        self.assertEqual(self.prepare({}, requirements())[0], "result")
        self.assertTrue((self.path / "equations.json").is_file())
        self.assertTrue(any(k == "status" and "公式" in v for _, k, v in self.events))
        for mode, response in (("continue", fixtures.overview()), ("recap", recap()), ("deep", deep_outline()),
                               ("position", position(PDF_ARXIV_URL)), ("next_reading", next_reading(PDF_ARXIV_URL)),
                               ("continue", fixtures.point())):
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

    def test_pdf_without_references_spends_no_text_or_image_calls_and_replays_until_displayed(self):
        kind, overview = self.turn(fixtures.overview(), "continue")
        self.assertEqual(kind, "result", overview)
        self.app.acknowledge(PAPER, overview["id"])
        self.assertEqual((len(self.backend.prompts), len(self.calls)), (1, 1))
        # A changed PDF forces a fresh transcription if the no-references path reaches the image backend.
        self.pdf.write_bytes(b"%PDF changed synthetic source without a bibliography")
        old_log = self.store.log_show(PAPER, last=0)
        notes = []
        cards = []
        for mode in ("position", "next_reading"):
            kind, card = self.turn(None, mode)
            self.assertEqual(kind, "result", card)
            self.assertEqual((card["type"], card["items"]), (mode, []))
            self.assertIn("参考文献", card["note"])
            self.assertNotRegex(card["note"], r"(?i)references|\bref\b|label")
            self.assertEqual(self.turn(None, mode), ("result", card))
            for _ in range(2):
                self.assertEqual(self.app.acknowledge(PAPER, card["id"]), {"id": card["id"], "displayed": True})
            notes.append(card["note"])
            cards.append(card)
        self.assertEqual(notes[0], notes[1])
        self.assertEqual(self.app.history(PAPER), [overview, *cards])
        self.assertEqual(self.store.log_show(PAPER, last=0), old_log)
        self.assertEqual((len(self.backend.prompts), len(self.calls)), (1, 1))

    def test_prerequisites_and_equations_check_both_orders_on_the_marked_page(self):
        reading = ["The first result continues here.\nSecond column.", "Material on another page."]
        layout = ["The first result Second column.\ncontinues here.", reading[1]]
        source = service.PaperMaterial("\n\n".join(reading), reading, layout_pages=layout)
        self.mock("server.service._pdf_material", return_value=source)
        anchors = ["result continues", "result Second column."]
        def where(quote):
            return {"ids": [], "page": 1, "quote": quote}

        item = requirements()["items"][0]
        items = [{**item, "name": f"Result {i}", "where": where(quote)}
                 for i, quote in enumerate(anchors, 1)]
        self.backend.responses = [{"items": items}]
        with patch.object(self.backend, "generate_images", return_value={"equations": [
            {**ROW, "label": str(i), "before": quote}
            for i, quote in enumerate([*anchors, reading[1], "Second column. The first result"], 1)
        ]}) as images:
            kind, result = self.finish(self.app.prepare_prerequisites(PAPER))
        self.assertEqual(kind, "result", result)
        self.assertEqual([entry["where"] for entry in result["items"]], [where(quote) for quote in anchors])
        self.assertEqual([row["label"] for row in self.app.content(PAPER)["equations"]], ["1", "2"])
        for prompt in (images.call_args.args[0], self.material(self.backend.prompts[0])["paper_text"]):
            self.assertIn(reading[0], prompt)
            self.assertNotIn(anchors[1], prompt)

    def test_layout_only_caches_survive_a_change_in_extraction_order(self):
        # The original extractor saw only layout text. Both caches use its anchor.
        layout = SOURCE + "\nA continuation."
        old_source = service.PaperMaterial(layout, [layout])
        extraction = self.mock("server.service._pdf_material", return_value=old_source)
        self.assertEqual(self.prepare()[0], "result")
        cache_paths = [self.path / name for name in ("prerequisites.json", "equations.json")]
        cached = [path.read_bytes() for path in cache_paths]

        reading = "Synthetic model\nA continuation.\nsource text."
        extraction.return_value = service.PaperMaterial(reading, [reading], layout_pages=[layout])
        kind, result = self.prepare()
        self.assertEqual(kind, "result", result)
        self.assertEqual(result["items"][0]["where"]["quote"], SOURCE)
        kind, result = self.turn(fixtures.overview(), "continue")
        self.assertEqual(kind, "result", result)
        self.assertEqual(self.material(self.backend.prompts[-1])["pdf_equations"], [ROW])
        self.assertEqual(len(self.backend.prompts), 2)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual([path.read_bytes() for path in cache_paths], cached)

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

    def test_disabled_setting_reuses_complete_cache_without_rewriting_history(self):
        overview = fixtures.overview()
        overview["model"]["summary"] = "The original explanation used e₀."
        kind, result = self.turn(overview, "continue")
        self.assertEqual(kind, "result", result)
        self.app.acknowledge(PAPER, result["id"])
        self.assertEqual((len(self.calls), self.render.call_count), (1, 1))

        state = self.path / "agent-state.json"
        cache = self.path / "equations.json"
        config = self.home / "config.json"
        old_state, old_cache = state.read_bytes(), cache.read_bytes()
        old_cache_mtime = cache.stat().st_mtime_ns
        old_history = self.app.history(PAPER)
        self.app.update_settings({"pdf_equations": False})
        old_config = config.read_bytes()
        self.assertIsNone(self.app.metadata(PAPER)["equations"])
        self.assertEqual(self.app.content(PAPER)["equations"], [])
        self.calls.clear()
        self.render.reset_mock()

        kind, result = self.prepare()
        self.assertEqual(kind, "result", result)
        self.assertEqual(self.material(self.backend.prompts[-1])["pdf_equations"], [ROW])
        self.assertEqual(state.read_bytes(), old_state)
        kind, result = self.turn(fixtures.point(), "continue")
        self.assertEqual(kind, "result", result)
        self.assertEqual(self.material(self.backend.prompts[-1])["pdf_equations"], [ROW])
        self.assertEqual(self.app.history(PAPER)[:len(old_history)], old_history)
        self.assertEqual(cache.read_bytes(), old_cache)
        self.assertEqual(cache.stat().st_mtime_ns, old_cache_mtime)
        self.assertEqual(config.read_bytes(), old_config)
        self.render.assert_not_called()
        self.assertEqual(self.calls, [])

    def test_disabled_setting_detects_pdf_replacement_before_using_cached_equations(self):
        self.assertEqual(self.prepare()[0], "result")
        self.app.update_settings({"pdf_equations": False})
        cache = self.path / "equations.json"
        original = cache.read_bytes()
        self.backend.prompts.clear()
        self.calls.clear()
        self.render.reset_mock()

        def replace_during_extraction(path):
            path.write_bytes(b"%PDF replaced during extraction")
            text = "A different document on the same number of pages."
            return service.PaperMaterial(text, [text])

        self.mock("server.service._pdf_material", side_effect=replace_during_extraction)
        kind, message = self.turn(fixtures.overview(), "continue")
        self.assertEqual(kind, "error")
        self.assertIn("原件发生变化", message)
        self.assertEqual(self.backend.prompts, [])
        self.assertEqual(self.calls, [])
        self.render.assert_not_called()
        self.assertEqual(self.app.history(PAPER), [])
        self.assertEqual(cache.read_bytes(), original)

    def test_disabled_setting_skips_missing_incomplete_stale_or_empty_tables(self):
        self.app.update_settings({"pdf_equations": False})
        self.mock("server.service._extract_pdf_pages", return_value=[SOURCE] * 4)
        cache = self.path / "equations.json"
        batch = [{**ROW, "before": SOURCE}]
        complete = {"format": 1, "source_sha256": service.pdf_equations.source_sha256(self.pdf),
                    "page_count": 4, "batches": {"1": batch, "4": []}, "reason": None}
        for name, saved in (
            ("missing", None),
            ("partial with rows", {**complete, "batches": {"1": batch}}),
            ("stale PDF", {**complete, "source_sha256": "0" * 64}),
            ("wrong page count", {**complete, "page_count": 1, "batches": {"1": batch}}),
            ("all batches empty", {**complete, "batches": {"1": [], "4": []}}),
        ):
            with self.subTest(name=name):
                if saved is not None:
                    service.core.write_json(cache, saved)
                before = cache.read_bytes() if cache.exists() else None
                kind, result = self.prepare()
                self.assertEqual(kind, "result", result)
                self.assertNotIn("pdf_equations", self.material(self.backend.prompts[-1]))
                self.assertEqual(cache.read_bytes() if cache.exists() else None, before)
                self.assertFalse((self.path / ".equations.lock").exists())
                self.render.assert_not_called()
                self.assertEqual(self.calls, [])
                (self.path / "prerequisites.json").unlink()  # Request a fresh prompt in each case.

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
        for enabled in (True, False):
            with self.subTest(pdf_equations=enabled):
                self.app.update_settings({"pdf_equations": enabled})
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
