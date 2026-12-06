"""M1 state-machine tests. All reader data and model output are synthetic."""
import copy
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from server.backends import BackendError, InvalidModelOutput
from server.service import Application, core, outline_steps

PAPER = "2601.00001v1"
LOCATION = {"ids": ["S1.p1"], "page": None, "quote": None}
POINT_DEFINITION = r"弛豫时间 $\tau$ 是系统的小偏离在指数衰减过程中降至初值的 $1/e$ 所需的时间，单位是秒。"
POINT_TEACHING = (
    "设想把温度略高于环境的一杯水放在室内。水和环境之间温差越大，单位时间内流出的热量就越多，因此温差起初缩小得快，随后逐渐放慢。"
    "令温差为 $x$、时间为 $t$、弛豫时间为 $\\tau$，它们满足 $dx/dt=-x/\\tau$。负号表示温差的变化总是指向平衡。"
    "这个关系要求环境温度稳定、水内温度近似均匀，而且传热速率在这段温差范围内与温差成正比。"
    "例如初始温差为十摄氏度，弛豫时间为一分钟。经过一分钟，温差约为三点七摄氏度，再过一分钟，温差约为一点四摄氏度。"
    "每次经过相同的弛豫时间，温差都会缩小到该段起点的同一比例。用温度计在三个等间隔时刻记录温差，即可检验相邻读数的比值是否近似相同。"
    "如果把水杯中途移到更冷的房间，原来的环境温度就不再是平衡参照，这时应重新计算温差，再检验同一个衰减规律。"
)


def reading_request(request=None, *, app, paper=PAPER):
    """Confirm the current paper record without changing persisted question fixtures."""
    return {"reading_context": "从基础讲起。", "record_version": app.record(paper)["version"],
            **({"mode": "continue"} if request is None else request)}


def overview():
    return {"type": "overview", "title": "Synthetic paper", "question": {"text": "A question", "where": LOCATION},
            "model": {"summary": "A model", "items": []}, "conclusions": {"text": "Limited result", "where": LOCATION},
            "foundations": [{"name": "Only mentioned", "note": "Prerequisite"}], "previously": [],
            "route": {"steps": [{"step": i, "name": f"Step {i}", "range": "S1"} for i in range(1, 4)], "skim": "None"},
            "next": {"text": "Read here", "where": LOCATION}, "highlights": []}


def point(name="Necessary foundation", next_id="S1.p1"):
    return {"type": "point", "point": "Current point", "where": LOCATION, "intro": "Why this matters",
            "assumes": [{"concept": "Only assumed", "status": "new", "explained_at": None, "note": "Not yet taught"}],
            "concepts": [{"name": name, "definition": POINT_DEFINITION, "in_this_paper": "Used here",
                          "in_this_paper_where": ["S1.p1"], "itself": POINT_TEACHING, "sources": []}], "together": "How it fits",
            "back_to_text": "Basic knowledge remains; defer the derivation.", "unexpanded": ["Not taught"],
            "progress": {"step": 1, "steps_total": 3, "text": "Still explaining necessary basics",
                         "next": {"point": "Remaining basics", "where": {**LOCATION, "ids": [next_id]}}}, "highlights": []}


class FakeBackend:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.prompts = []

    def generate(self, prompt, schema):
        self.prompts.append(prompt)
        value = self.responses.pop(0)
        if isinstance(value, Exception):
            raise value
        return copy.deepcopy(value)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="paperread-server-test-")
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name).resolve()
        self.store = core.Store(self.home)
        self.path = self.home / "papers" / PAPER
        data = {"title": "Synthetic paper", "authors": [], "source": "arxiv_html", "parser_version": core.PARSER_VERSION,
                "source_url": "https://arxiv.org/html/" + PAPER,
                "sections": [{"id": "S1", "title": "Setup", "level": 1, "order": 1, "end_order": 15}],
                "paragraphs": [{"id": "S1.p1", "section": "S1", "text": "Original text. ⟨S1.E1⟩", "order": 2,
                                "end_order": 5, "equations": ["S1.E1"], "sentences": ["Original text."]},
                               {"id": "S1.p2", "section": "S1", "text": "Next paragraph.", "order": 6,
                                "end_order": 7, "equations": [], "sentences": ["Next paragraph."]}],
                "equations": [{"id": "S1.E1", "latex": "x=1", "order": 3, "section": "S1", "paragraph": "S1.p1"}],
                "figures": [{"id": "S1.T1", "caption": "Table 1: Synthetic table", "order": 9, "section": "S1", "subcaptions": []}],
                "references": []}
        core.write_json(self.path / "paper.json", data)
        self.backend = FakeBackend(overview(), point(), point("Second foundation"))
        self.app = Application(self.store, self.backend)
        self.addCleanup(self.app.close)

    def run_turn(self, request=None):
        task_id = self.app.explain(PAPER, reading_request(request, app=self.app, paper=PAPER))
        events = [event for event in self.app.task_events(task_id) if event is not None]
        # Wait until the generation worker releases its per-paper active slot.
        with self.app.get_task(task_id).condition:
            pass
        return events[-1]

    def display_overview(self):
        _, kind, result = self.run_turn()
        self.assertEqual(kind, "result")
        self.app.acknowledge(PAPER, result["id"])
        return result

    def test_content_order_equation_not_duplicated_and_table_retained(self):
        value = self.app.content(PAPER)
        self.assertEqual([b["id"] for b in value["blocks"]], ["S1", "S1.p1", "S1.p2", "S1.T1"])
        self.assertEqual(value["equations"], {"S1.E1": "x=1"})
        self.assertNotIn(str(self.home), json.dumps(value))

    def test_overview_then_point_waits_for_display_and_never_assumes_known(self):
        _, kind, result = self.run_turn()
        self.assertEqual(kind, "result")
        self.assertEqual(self.store.log_show(PAPER), [])
        self.assertFalse((self.home / "profile.json").exists())
        _, _, repeated = self.run_turn()
        self.assertEqual(result["id"], repeated["id"])
        self.assertEqual(len(self.backend.prompts), 1)
        self.app.acknowledge(PAPER, result["id"])
        self.assertFalse((self.home / "profile.json").exists())
        _, kind, explained = self.run_turn()
        self.assertEqual(kind, "result")
        self.assertIs(explained["concepts"][0]["brief"], False)
        self.app.acknowledge(PAPER, explained["id"])
        self.app.acknowledge(PAPER, explained["id"])
        self.assertEqual(len(self.store.log_show(PAPER, last=0)), 2)
        record = self.app.record(PAPER)
        self.assertEqual(record["version"], 1)
        self.assertEqual([item["name"] for item in record["concepts"]], ["Necessary foundation"])
        self.assertEqual(record["concepts"][0]["status"], "explained")
        self.assertEqual(record["concepts"][0]["explained_in"], explained["id"])
        self.assertFalse((self.home / "profile.json").exists())
        self.assertEqual(len(outline_steps(self.path / "outline.md")), 3)

    def test_first_question_persists_across_restart_and_continue(self):
        question = {"mode": "ask", "question": "Why this term?", "where": "S1.p1"}
        _, _, first = self.run_turn(question)
        self.app.acknowledge(PAPER, first["id"])
        other = Application(self.store, FakeBackend(point()))
        self.addCleanup(other.close)
        task = other.explain(PAPER, reading_request({"mode": "continue"}, app=other, paper=PAPER))
        events = [e for e in other.task_events(task) if e]
        self.assertEqual(events[-1][1], "result")
        self.assertIn('"request": {"mode": "ask", "question": "Why this term?"', other.backend.prompts[0])
        self.assertIsNone(core.read_json(self.path / "agent-state.json")["pending"])

    def test_pending_foundations_keep_same_point_and_reject_jumping(self):
        self.display_overview()
        _, _, first = self.run_turn()
        self.app.acknowledge(PAPER, first["id"])
        bad = point()
        bad["where"] = {**LOCATION, "ids": ["S1.p2"]}
        self.backend.responses = [bad, point("Second foundation")]
        _, kind, second = self.run_turn()
        self.assertEqual(kind, "result")
        self.assertEqual(second["point"], first["point"])
        self.assertEqual(second["progress"]["step"], 1)
        self.assertEqual(second["where"]["ids"], ["S1.p1"])
        context, _ = json.JSONDecoder().raw_decode(self.backend.prompts[-1].split("本轮材料（JSON 数据）：\n", 1)[1])
        self.assertEqual(context["reading_progress"][-1]["next"], {"where": first["progress"]["next"]["where"]})
        self.assertNotIn("Remaining basics", self.backend.prompts[-1])

    def test_missing_fields_retry_once_and_no_partial_state(self):
        self.display_overview()
        bad = point()
        del bad["assumes"]
        self.backend.responses = [bad, bad]
        _, kind, error = self.run_turn()
        self.assertEqual(kind, "error")
        self.assertEqual(len(self.app.history(PAPER)), 1)
        self.assertEqual(len(self.store.log_show(PAPER, last=0)), 1)
        self.assertIn("未保存", error)

    def test_missing_definition_gets_one_structural_repair(self):
        self.display_overview()
        missing = point()
        del missing["concepts"][0]["definition"]
        self.backend.responses = [missing, point()]
        _, kind, result = self.run_turn()
        self.assertEqual(kind, "result", result)
        self.assertEqual(len(self.backend.prompts), 3)
        self.assertIn("concepts[0].definition", self.backend.prompts[-1])
        self.assertEqual(result["concepts"][0]["definition"], POINT_DEFINITION)

    def test_short_teaching_is_returned_and_logged_without_explained_credit(self):
        self.display_overview()
        short = point()
        short["concepts"][0].update(itself="背景知识，外部来源未核验。热水像一个缓慢放松的弹簧。", brief=False)
        self.backend.responses = [short]
        _, kind, result = self.run_turn()
        self.assertEqual(kind, "result", result)
        self.assertIs(result["concepts"][0]["brief"], True)
        self.assertEqual(len(self.backend.prompts), 2)
        self.app.acknowledge(PAPER, result["id"])
        self.assertEqual(self.app.history(PAPER)[-1], result)
        self.assertEqual(self.app.record(PAPER), {"version": 0, "concepts": []})
        self.assertEqual(self.store.log_show(PAPER)[-1]["explained"], [])

    def test_reopened_history_keeps_legacy_point_and_record(self):
        self.display_overview()
        _, _, result = self.run_turn()
        self.app.acknowledge(PAPER, result["id"])
        path = self.path / "agent-state.json"
        state = core.read_json(path)
        legacy = state["explanations"][-1]
        legacy["concepts"][0].pop("definition")
        legacy["concepts"][0].pop("brief")
        core.write_json(path, state)
        before = path.read_bytes()
        reopened = Application(self.store, FakeBackend())
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.history(PAPER)[-1], legacy)
        self.assertEqual(reopened.record(PAPER), state["concept_record"])
        self.assertEqual(path.read_bytes(), before)

    def test_point_repairs_malformed_json_once_without_echoing_model_text(self):
        self.display_overview()
        self.backend.responses = [InvalidModelOutput("PRIVATE_MODEL_OUTPUT"), point()]
        request = {"mode": "ask", "question": "Why this term?", "where": "S1.p1"}
        _, kind, result = self.run_turn(request)
        self.assertEqual(kind, "result")
        self.assertEqual(result["asked"]["question"], request["question"])
        self.assertEqual(len(self.backend.prompts), 3)  # Overview, point, corrected point.
        original, corrected = self.backend.prompts[-2:]
        self.assertTrue(corrected.startswith(original))
        self.assertIn("JSON", corrected[len(original):])
        self.assertNotIn("PRIVATE_MODEL_OUTPUT", corrected)

    def test_overview_shares_one_repair_between_schema_and_malformed_json(self):
        self.backend.responses = [{}, InvalidModelOutput("PRIVATE_MODEL_OUTPUT"), overview()]
        _, kind, error = self.run_turn()
        self.assertEqual(kind, "error")
        self.assertEqual(len(self.backend.prompts), 2)
        self.assertIn("未保存", error)
        self.assertNotIn("PRIVATE_MODEL_OUTPUT", error)
        self.assertEqual(self.app.history(PAPER), [])

    def test_backend_failures_do_not_trigger_format_repair(self):
        for message in ("认证失败", "请求超时", "连接中断"):
            with self.subTest(message=message):
                self.backend.prompts.clear()
                self.backend.responses = [BackendError(message), overview()]
                _, kind, error = self.run_turn()
                self.assertEqual(kind, "error")
                self.assertIn(message, error)
                self.assertEqual(len(self.backend.prompts), 1)
                self.assertEqual(self.app.history(PAPER), [])

    def test_legacy_known_and_unsure_remain_unchanged_on_display(self):
        self.display_overview()
        for name, status in (("Necessary foundation", "known"), ("Second foundation", "unsure")):
            self.store.update_profile("mark", SimpleNamespace(concept=name, status=status, source="Reader explicit", paper=PAPER, where="S1.p1"))
        before = (self.home / "profile.json").read_bytes()
        for _ in range(2):
            _, kind, result = self.run_turn()
            self.assertEqual(kind, "result")
            self.app.acknowledge(PAPER, result["id"])
        self.assertEqual(self.store.profile()["concepts"]["Necessary foundation"]["status"], "known")
        self.assertEqual(self.store.profile()["concepts"]["Second foundation"]["status"], "unsure")
        self.assertEqual((self.home / "profile.json").read_bytes(), before)
        self.assertEqual({item["name"]: item["status"] for item in self.app.record(PAPER)["concepts"]},
                         {"Necessary foundation": "explained", "Second foundation": "explained"})

    def test_crash_between_log_and_receipt_does_not_duplicate(self):
        first = self.display_overview()
        state = core.read_json(self.path / "agent-state.json")
        state["displayed"] = []
        core.write_json(self.path / "agent-state.json", state)
        self.app.acknowledge(PAPER, first["id"])
        self.assertEqual(len(self.store.log_show(PAPER, last=0)), 1)

    def test_private_profile_and_local_paths_not_in_prompt(self):
        core.write_json(self.home / "profile.json", {"background": "PRIVATE_IDENTITY", "areas": {"Quantum": {"level": "none"}},
                        "concepts": {"Vector": {"status": "known", "source": "PRIVATE_CONFIRMATION"}}})
        self.run_turn()
        prompt = self.backend.prompts[0]
        self.assertNotIn("PRIVATE_IDENTITY", prompt)
        self.assertNotIn("PRIVATE_CONFIRMATION", prompt)
        self.assertNotIn(str(self.home), prompt)
        self.assertNotIn('"Quantum": "none"', prompt)

    def test_invalid_requests_and_ids_rejected_before_model(self):
        for request in ({"mode": "unknown"}, {"mode": "ask"}, {"mode": "ask", "question": "Q", "where": "no-such-id"}):
            with self.subTest(request=request), self.assertRaises(ValueError):
                self.app.explain(PAPER, reading_request(request, app=self.app, paper=PAPER))
        self.assertEqual(self.backend.prompts, [])
        with self.assertRaises(FileNotFoundError):
            self.app.acknowledge(PAPER, "unknown")

    def test_model_error_does_not_expose_sensitive_response(self):
        self.backend.responses = [RuntimeError("PRIVATE_MODEL_KEY")]
        _, kind, error = self.run_turn()
        self.assertEqual(kind, "error")
        self.assertNotIn("PRIVATE_MODEL_KEY", error)
        self.assertEqual(self.app.history(PAPER), [])

    def test_nonexistent_source_rejected(self):
        self.display_overview()
        bad = point()
        bad["concepts"][0]["sources"] = [{"title": "Made up", "url": "https://made-up.invalid/book"}]
        self.backend.responses = [bad, bad]
        self.assertEqual(self.run_turn()[1], "error")

    def test_model_cannot_invent_known_or_continue_past_end(self):
        self.display_overview()
        bad = point()
        bad["assumes"][0]["status"] = "known"
        self.backend.responses = [bad, bad]
        self.assertEqual(self.run_turn()[1], "error")
        last = point()
        last["progress"]["next"] = None
        self.backend.responses = [last]
        _, kind, result = self.run_turn()
        self.assertEqual(kind, "result")
        self.app.acknowledge(PAPER, result["id"])
        before = len(self.backend.prompts)
        self.assertEqual(self.run_turn()[1], "error")
        self.assertEqual(len(self.backend.prompts), before)

    def test_pdf_concept_reference_must_fit_document(self):
        result = point()
        result["concepts"][0]["in_this_paper_where"] = ["PDF 第 999 页"]
        with self.assertRaisesRegex(ValueError, "页码越界"):
            self.app._check_result(result, {"mode": "ask"}, {"explanations": []}, {}, 2)

    def test_latex_in_outline_name_survives_replacement(self):
        (self.path / "outline.md").write_text("## 主线步骤\nPending\n## Other\nKeep me\n", encoding="utf-8")
        value = overview()
        value["route"]["steps"][0]["name"] = r"$\rho$ state"
        self.app._save_outline(self.path, value)
        text = (self.path / "outline.md").read_text(encoding="utf-8")
        self.assertIn(r"$\rho$ state", text)
        self.assertIn("Keep me", text)

    def test_duplicate_task_is_rejected_and_workers_finish(self):
        entered, release = threading.Event(), threading.Event()
        original = self.backend.generate
        def blocking(prompt, schema):
            entered.set()
            release.wait(3)
            return original(prompt, schema)
        self.backend.generate = blocking
        task_id = self.app.explain(PAPER, reading_request({"mode": "continue"}, app=self.app, paper=PAPER))
        self.assertTrue(entered.wait(2))
        try:
            with self.assertRaises(RuntimeError):
                self.app.explain(PAPER, reading_request({"mode": "continue"}, app=self.app, paper=PAPER))
        finally:
            release.set()
        events = [event for event in self.app.task_events(task_id) if event]
        replay = list(self.app.task_events(task_id, after=events[-2][0]))
        self.assertEqual(replay[-1], events[-1])

    def test_pdf_content_and_unreadable_pdf_fail_without_generated_explanation(self):
        data = core.read_json(self.path / "paper.json")
        data["source"] = "pdf_only"
        core.write_json(self.path / "paper.json", data)
        (self.path / "paper.pdf").write_bytes(b"%PDF- synthetic test only")
        self.assertEqual(self.app.content(PAPER), {"pdf": f"/api/papers/{PAPER}/pdf", "equations": []})
        self.assertEqual(self.app.pdf_path(PAPER), self.path / "paper.pdf")
        with patch("server.service._extract_pdf_pages", side_effect=ValueError("PDF unreadable")):
            self.assertEqual(self.run_turn()[1], "error")
        self.assertEqual(self.backend.prompts, [])
        with self.assertRaises(ValueError):
            self.app.explain(PAPER, reading_request({"mode": "ask", "quote": "text", "page": True}, app=self.app, paper=PAPER))


if __name__ == "__main__":
    unittest.main()
