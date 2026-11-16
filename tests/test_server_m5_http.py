"""Real M5 HTTP, task event streaming and restart tests; never contacts a model or paper service."""
import copy
import json
import threading
import unittest

import test_server_integration as integration
from m5_fixtures import MODES, REFERENCE, deep, deep_outline, next_reading, position, recap
from server.service import core

PAPER = integration.PAPER


class StageHttpTests(unittest.TestCase):
    start = integration.ServerIntegrationTests.start
    stop = integration.ServerIntegrationTests.stop
    stop_all = integration.ServerIntegrationTests.stop_all
    request = integration.ServerIntegrationTests.request
    json_request = integration.ServerIntegrationTests.json_request
    acknowledge = integration.ServerIntegrationTests.acknowledge
    history = integration.ServerIntegrationTests.history
    record = integration.ServerIntegrationTests.record

    def setUp(self):
        integration.ServerIntegrationTests.setUp(self)
        data = core.read_json(self.paper_dir / "paper.json")
        data["references"] = [copy.deepcopy(REFERENCE)]
        core.write_json(self.paper_dir / "paper.json", data)
        self.explain_path = f"/api/papers/{PAPER}/explain"

    def body(self, mode="continue", **fields):
        return {"mode": mode, "reading_context": "从基础讲起。", "record_version": self.record()["version"], **fields}

    def events(self, identifier):
        status, headers, data = self.request("GET", f"/api/tasks/{identifier}/events")
        self.assertEqual(status, 200)
        self.assertIn("text/event-stream", headers["Content-Type"])
        self.assertEqual(headers["Connection"], "close")
        events = []
        for frame in data.decode("utf-8").split("\n\n"):
            fields = {}
            for line in frame.splitlines():
                if ": " in line and not line.startswith(":"):
                    name, value = line.split(": ", 1)
                    fields.setdefault(name, []).append(value)
            if "event" in fields:
                events.append((int(fields["id"][0]), fields["event"][0], "\n".join(fields.get("data", []))))
        self.assertTrue(events, data)
        self.assertEqual([entry[0] for entry in events], sorted({entry[0] for entry in events}))
        self.assertEqual(sum(entry[1] in {"result", "error"} for entry in events), 1)
        self.assertTrue(self.app.wait_closed(2))
        status, _, replay = self.request("GET", f"/api/tasks/{identifier}/events",
                                        headers={"Last-Event-ID": str(events[-1][0])})
        self.assertEqual((status, replay), (200, b""))
        kind, payload = events[-1][1:]
        return kind, json.loads(payload) if kind == "result" else payload

    def turn(self, value=None, mode="continue", **fields):
        if value is not None:
            self.backend.responses = [copy.deepcopy(value)]
        identifier = self.json_request("POST", self.explain_path, self.body(mode, **fields), expected=202)["task"]
        kind, result = self.events(identifier)
        self.assertEqual(kind, "result", result)
        return result

    def shown(self, value, mode="continue", **fields):
        result = self.turn(value, mode, **fields)
        self.acknowledge(result)
        return result

    def test_modes_require_overview_context_and_version_without_starting_tasks(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                error = self.json_request("POST", self.explain_path, self.body(mode), expected=400)
                self.assertIn("导读", error["error"])
        self.assertEqual(self.app.tasks, {})
        self.assertEqual(self.backend.prompts, [])
        self.shown(integration.overview())
        self.json_request("PUT", f"/api/papers/{PAPER}/record", {
            "version": 0, "concepts": [{"name": "Known", "status": "known"}]})
        tasks, prompts = len(self.app.tasks), len(self.backend.prompts)
        for mode in MODES:
            for name in ("record_version", "reading_context"):
                body = self.body(mode)
                body.pop(name)
                self.json_request("POST", self.explain_path, body, expected=400)
            self.json_request("POST", self.explain_path, self.body(mode, record_version=0), expected=409)
        self.assertEqual((len(self.app.tasks), len(self.backend.prompts)), (tasks, prompts))
        self.assertEqual(self.client.attempts, [])

    def test_all_modes_use_existing_explain_receipts_history_and_health_routes(self):
        first = self.turn(integration.overview())
        for mode in MODES:
            self.assertEqual(self.turn(mode=mode), first)
        self.assertEqual(len(self.backend.prompts), 1)
        self.acknowledge(first)
        point = self.shown(integration.point("First foundation"))
        self.json_request("POST", f"/api/papers/{PAPER}/feedback", {
            "explanation": point["id"], "kind": "stuck", "concept": "First foundation"})
        review = self.turn(recap("First foundation", "Future symbol", covered=(point,)), "recap")
        self.assertEqual([item["status"] for item in review["glossary"]], ["unsure", "untaught"])
        self.assertFalse((self.paper_dir / "glossary.md").exists())
        self.acknowledge(review)
        self.assertIn("First foundation", (self.paper_dir / "glossary.md").read_text())
        self.shown(deep_outline(), "deep")
        self.shown(deep(1), "deep")
        for mode, make in (("position", position), ("next_reading", next_reading)):
            value = make()
            value["items"][0]["checked"] = "fulltext"
            result = self.shown(value, mode)
            self.assertEqual(result["items"][0]["checked"], "citation")
        self.assertEqual([item["type"] for item in self.history()],
                         ["overview", "point", "recap", "deep_outline", "deep", "position", "next_reading"])
        self.assertTrue({"stages", "record", "map", "prerequisites"} <=
                        set(self.json_request("GET", "/api/health")["features"]))
        self.assertFalse((self.home / "profile.json").exists())
        self.assertEqual(self.client.attempts, [])

    def test_deep_restart_ask_and_complete_error_preserve_fixed_directory(self):
        self.shown(integration.overview())
        directory = self.shown(deep_outline(), "deep")
        self.shown(deep(1), "deep")
        self.shown(integration.point("Answer foundation"), "ask", question="Why?", where="S1.p1")
        self.stop(self.resources[0])
        self.backend = integration.FakeBackend()
        self.start(self.backend)
        self.shown(deep(2), "deep")
        self.shown(deep(3), "deep")
        calls = len(self.backend.prompts)
        identifier = self.json_request("POST", self.explain_path, self.body("deep"), expected=202)["task"]
        kind, error = self.events(identifier)
        self.assertEqual(kind, "error")
        self.assertRegex(error, "讲完|完成")
        self.assertEqual(len(self.backend.prompts), calls)
        self.assertEqual([item["id"] for item in self.history() if item["type"] == "deep_outline"], [directory["id"]])
        self.assertEqual([item["section"] for item in self.history() if item["type"] == "deep"], [1, 2, 3])
        self.assertEqual(self.client.attempts, [])

    def test_deep_concurrency_cancel_and_retry_share_existing_task_controls(self):
        self.shown(integration.overview())
        self.shown(deep_outline(), "deep")
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        original = self.backend.generate
        def generate(prompt, schema):
            self.backend.prompts.append(prompt)
            entered.set()
            release.wait(3)
            return deep(1)
        self.backend.generate = generate
        identifier = self.json_request("POST", self.explain_path, self.body("deep"), expected=202)["task"]
        self.assertTrue(entered.wait(2))
        for mode in MODES:
            self.json_request("POST", self.explain_path, self.body(mode), expected=409)
        self.json_request("PUT", f"/api/papers/{PAPER}/record", self.record(), expected=409)
        self.json_request("POST", f"/api/tasks/{identifier}/cancel", {})
        release.set()
        self.assertEqual(self.events(identifier)[0], "error")
        self.backend.generate = original
        self.assertEqual(self.shown(deep(1), "deep")["section"], 1)
        self.assertEqual(len([item for item in self.history() if item["type"] == "deep"]), 1)

    def test_invalid_stage_gets_one_correction_then_error_without_saved_card(self):
        self.shown(integration.overview())
        bad = position()
        bad["items"][0].update(said_by="source", checked="fulltext")
        self.backend.responses = [bad, bad]
        before = self.history()
        calls = len(self.backend.prompts)
        identifier = self.json_request("POST", self.explain_path, self.body("position"), expected=202)["task"]
        kind, error = self.events(identifier)
        self.assertEqual(kind, "error")
        self.assertIn("未保存", error)
        self.assertEqual(len(self.backend.prompts), calls + 2)
        self.assertEqual(self.history(), before)
        self.assertEqual(self.record(), {"version": 0, "concepts": []})
        self.assertEqual(self.client.attempts, [])


if __name__ == "__main__":
    unittest.main()
