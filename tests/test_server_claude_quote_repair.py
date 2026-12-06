"""PDF point answers keep their content when a model corrects individual source quotes."""
import json
from unittest import TestCase
from unittest.mock import patch

import test_server_service as fixtures
from m5_fixtures import pdf_response
from server import service
from server.backends import InvalidModelOutput

PAPER = fixtures.PAPER
SOURCE = "Synthetic model source text."
FIRST = "The first page defines the measured quantity."
SECOND = "The second page describes the comparison."
THIRD = "The third page discusses unrelated observations."
PAGES = [SOURCE + "\n" + FIRST, SECOND, THIRD]
ASK = {"mode": "ask", "question": "How is the measured quantity defined?", "page": 1}


def point():
    response = pdf_response(fixtures.point())
    response["where"]["quote"] = FIRST
    response["progress"]["next"]["where"].update(page=2, quote=SECOND)
    response["highlights"] = [{"ids": [], "page": 3, "quote": THIRD, "label": "Later observations"}]
    return response


def repair(path, segment_id):
    return {"path": path, "segment_id": segment_id}


class ClaudeQuoteRepairTests(TestCase):
    def setUp(self):
        fixtures.ServiceTests.setUp(self)
        metadata = service.core.read_json(self.path / "paper.json")
        metadata.update(source="local_pdf", sections=[], paragraphs=[], figures=[], equations=[])
        service.core.write_json(self.path / "paper.json", metadata)
        (self.path / "paper.pdf").write_bytes(b"%PDF synthetic quote repair fixture")
        extraction = patch("server.service._extract_pdf_pages", return_value=PAGES)
        extraction.start()
        self.addCleanup(extraction.stop)
        self.app.update_settings({"pdf_equations": False})
        self.app.backend_info["backend"] = "claude"
        generate = patch.object(self.backend, "generate", wraps=self.backend.generate)
        self.generate = generate.start()
        self.addCleanup(generate.stop)
        kind, overview = self.turn([pdf_response(fixtures.overview())], {"mode": "continue"})
        self.assertEqual(kind, "result", overview)
        self.app.acknowledge(PAPER, overview["id"])
        self.generate.reset_mock()

    def turn(self, responses, request=ASK):
        self.backend.responses = list(responses)
        identifier = self.app.explain(PAPER, fixtures.reading_request(request, app=self.app))
        self.app.get_task(identifier).future.result(timeout=5)
        return [event[1:] for event in self.app.task_events(identifier) if event][-1]

    def test_all_bad_quotes_are_repaired_together_and_only_quotes_change(self):
        first_answer = point()
        first_answer["where"]["quote"] = "Paraphrase about the definition"
        first_answer["progress"]["next"]["where"]["quote"] = "Paraphrase about the comparison"
        first_answer["highlights"].append({"ids": [], "page": 1, "quote": "Invented anchor", "label": "Setup"})
        patches = [repair("/progress/next/where/quote", "p2s1"), repair("/highlights/1/quote", "p1s1"),
                   repair("/where/quote", "p1s2")]
        kind, result = self.turn([first_answer, {"repairs": patches}])
        self.assertEqual(kind, "result", result)
        self.assertEqual(self.generate.call_count, 2)
        prompt, schema = self.generate.call_args.args
        self.assertEqual(schema["required"], ["repairs"])
        material = json.loads(prompt.split("\n", 1)[1])
        targets = {target["path"]: target for target in material["targets"]}
        self.assertEqual(set(targets), {row["path"] for row in patches})
        self.assertIn(first_answer["intro"], targets["/where/quote"]["claim"])
        self.assertEqual(targets["/highlights/1/quote"]["claim"], "Setup")
        self.assertEqual(targets["/progress/next/where/quote"]["page"], 2)
        offered = {page["page"]: {row["id"]: row["text"] for row in page["segments"]} for page in material["pages"]}
        self.assertEqual(offered, {1: {"p1s1": SOURCE, "p1s2": FIRST}, 2: {"p2s1": SECOND}})
        correction_fields = schema["properties"]["repairs"]["items"]
        self.assertEqual(set(correction_fields["properties"]), {"path", "segment_id"})
        self.assertFalse(correction_fields["additionalProperties"])
        self.assertNotIn(THIRD, prompt)
        expected = point()
        expected["concepts"][0]["brief"] = False
        expected["highlights"].append({"ids": [], "page": 1, "quote": SOURCE, "label": "Setup"})
        self.assertEqual({k: v for k, v in result.items() if k not in {"asked", "id", "paper"}}, expected)
        self.assertEqual(result["asked"]["question"], ASK["question"])
        self.assertEqual(self.app.history(PAPER)[-1], result)

    def test_bilingual_quotes_preserve_ligatures_line_breaks_and_punctuation(self):
        english = "The ﬁnal ﬂuorescence de-\ncreases when the ﬁeld is switched off."
        chinese = "关闭磁场后，荧光逐渐减弱。"
        raw_page = "\n\n".join((SOURCE, english, chinese))
        first_answer = point()
        first_answer["where"]["quote"] = "The observed flux decays immediately."
        first_answer["highlights"].append({"ids": [], "page": 1, "quote": "关掉磁场后荧光消失", "label": "荧光响应"})
        selections = [repair("/where/quote", "p1s2"), repair("/highlights/1/quote", "p1s3")]
        with patch("server.service._extract_pdf_pages", return_value=[raw_page, SECOND, THIRD]):
            kind, result = self.turn([first_answer, {"repairs": selections}])
        self.assertEqual(kind, "result", result)
        self.assertEqual(self.generate.call_count, 2)
        offered = json.loads(self.generate.call_args.args[0].split("\n", 1)[1])["pages"][0]["segments"]
        excerpts = {row["id"]: row["text"] for row in offered}
        self.assertEqual(excerpts["p1s2"], english)
        self.assertEqual(excerpts["p1s3"], chinese)
        self.assertEqual(result["where"]["quote"], english)
        self.assertEqual(result["highlights"][1]["quote"], chinese)
        self.assertEqual(self.app.history(PAPER)[-1], result)

    def test_valid_claude_and_codex_answers_use_the_same_full_request_once(self):
        def successful_request(backend):
            self.app.backend_info["backend"] = backend
            self.generate.reset_mock()
            kind, result = self.turn([point()])
            self.assertEqual(kind, "result", result)
            self.generate.assert_called_once()
            self.assertEqual(self.app.history(PAPER)[-1], result)
            return self.generate.call_args.args

        # Both backends start from the same acknowledged overview and its record.
        state_path = self.path / "agent-state.json"
        baseline = state_path.read_bytes()
        codex_prompt, codex_schema = successful_request("codex")
        state_path.write_bytes(baseline)
        claude_prompt, claude_schema = successful_request("claude")
        self.assertEqual(claude_prompt, codex_prompt)
        self.assertEqual(claude_schema, codex_schema)

    def test_failed_repairs_leave_no_partial_answer_and_never_retry_again(self):
        first_answer = point()
        first_answer["where"]["quote"] = "Missing from the cited page."
        first_answer["progress"]["next"]["where"]["quote"] = "Also unsupported."
        valid = repair("/where/quote", "p1s2")
        next_quote = repair("/progress/next/where/quote", "p2s1")
        failures = {
            "no supporting segment": {"repairs": [valid, repair(next_quote["path"], None)]},
            "blank choice": {"repairs": [valid, repair(next_quote["path"], "")]},
            "segment from wrong page": {"repairs": [valid, repair(next_quote["path"], "p1s2")]},
            "unlisted segment": {"repairs": [valid, repair(next_quote["path"], "p2s999")]},
            "exact source text as an ID": {"repairs": [valid, repair(next_quote["path"], SECOND)]},
            "free-form quote instead of ID": {"repairs": [valid, {"path": next_quote["path"], "quote": SECOND}]},
            "extra quote with valid ID": {"repairs": [valid, {**next_quote, "quote": "Invented text."}]},
            "missing target": {"repairs": [valid]},
            "duplicate target": {"repairs": [valid, valid]},
            "alter valid quote": {"repairs": [valid, repair("/highlights/0/quote", "p3s1")]},
            "alter explanation": {"repairs": [valid, next_quote], "intro": "Rewritten intro"},
            "malformed JSON": InvalidModelOutput("malformed synthetic envelope"),
        }
        history = self.app.history(PAPER)
        record = self.app.record(PAPER)
        for case, response in failures.items():
            with self.subTest(case=case):
                self.generate.reset_mock()
                kind, message = self.turn([first_answer, response])
                self.assertEqual(kind, "error", message)
                self.assertEqual(self.generate.call_count, 2)
                self.assertEqual(self.generate.call_args.args[1]["required"], ["repairs"])
                self.assertEqual(self.app.history(PAPER), history)
                self.assertEqual(self.app.record(PAPER), record)

    def test_codex_and_api_repair_a_quote_without_regenerating_the_explanation(self):
        for backend in ("codex", "api"):
            with self.subTest(backend=backend):
                self.app.backend_info["backend"] = backend
                self.generate.reset_mock()
                first_answer = point()
                first_answer["where"]["quote"] = SECOND
                patches = {"repairs": [repair("/where/quote", "p1s2")]}
                kind, result = self.turn([first_answer, patches])
                self.assertEqual(kind, "result", result)
                self.assertEqual(result["where"]["quote"], FIRST)
                self.assertEqual(result["intro"], first_answer["intro"])
                self.assertEqual(self.generate.call_count, 2)
                initial, retry = (call.args for call in self.generate.call_args_list)
                self.assertEqual(initial[1], service.explanation_schema("point", pdf_pages=len(PAGES),
                                                                        question_focus=True))
                self.assertEqual(retry[1]["required"], ["repairs"])
                self.assertIn(THIRD, initial[0])
                self.assertNotIn(THIRD, retry[0])
                self.app.acknowledge(PAPER, result["id"])

    def test_other_validation_failures_use_one_full_retry_for_claude(self):
        for invalid in ("missing field", "wrong page"):
            with self.subTest(invalid=invalid):
                self.generate.reset_mock()
                first_answer = point()
                first_answer["where"]["quote"] = "Invalid quote as well."
                if invalid == "missing field":
                    first_answer.pop("intro")
                else:
                    first_answer["where"]["page"] = len(PAGES) + 1
                kind, result = self.turn([first_answer, point()])
                self.assertEqual(kind, "result", result)
                self.assertEqual(self.generate.call_count, 2)
                initial, retry = (call.args for call in self.generate.call_args_list)
                self.assertEqual(retry[1], initial[1])
                self.assertIn("输出完整对象", retry[0])
                self.app.acknowledge(PAPER, result["id"])

    def test_quote_failure_on_a_full_retry_spends_no_third_call(self):
        first_answer = point()
        first_answer.pop("intro")
        second_answer = point()
        second_answer["where"]["quote"] = SECOND
        history = self.app.history(PAPER)
        kind, message = self.turn([first_answer, second_answer])
        self.assertEqual(kind, "error", message)
        self.assertEqual(self.generate.call_count, 2)
        self.assertEqual(self.generate.call_args.args[1]["properties"]["type"]["const"], "point")
        self.assertEqual(self.app.history(PAPER), history)
