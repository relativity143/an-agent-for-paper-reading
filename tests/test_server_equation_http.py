"""Public equation state through upload, generation, settings and cache invalidation."""
import sys
import threading
import unittest
from unittest.mock import patch

import test_server_upload_integration as upload
from server import backends


class EquationHttpTests(unittest.TestCase):
    setUp = upload.UploadIntegrationTests.setUp
    close_server = upload.UploadIntegrationTests.close_server
    request = upload.UploadIntegrationTests.request
    json_request = upload.UploadIntegrationTests.json_request
    upload = upload.UploadIntegrationTests.upload

    def test_completed_equations_are_exposed_only_for_enabled_current_pdf(self):
        self.assertIn("pdf_equations", self.json_request("GET", "/api/health")["features"])
        self.assertIs(self.json_request("GET", "/api/settings")["pdf_equations"], True)
        metadata = self.upload("equations.pdf")
        resource = "/api/papers/" + metadata["paper"]
        self.assertIsNone(metadata["equations"])
        row = {"page": 1, "label": "1", "latex": r"\frac{x}{y}"}
        text = "Synthetic upload fixture."
        with patch("server.service._extract_pdf_pages", return_value=[text]), \
                patch("server.pdf_equations.shutil.which", return_value="offline-renderer"), \
                patch("server.pdf_equations._render_page") as render, \
                patch.object(self.backend, "generate_images", create=True,
                             return_value={"equations": [{**row, "before": text}]}) as images:
            task = self.json_request("POST", resource + "/explain", {
                "mode": "continue", "reading_context": "从基础开始。", "record_version": 0,
            }, expected=202)["task"]
            status, _, stream = self.request("GET", f"/api/tasks/{task}/events")
            self.assertEqual(status, 200)
            self.assertIn(b"event: result\n", stream)
            self.assertTrue(self.app.wait_closed(2))
            history = self.json_request("GET", resource + "/explanations")
            self.assertEqual([item["type"] for item in history], ["overview"])
            for enabled in (True, False, True):
                settings = self.json_request("PUT", "/api/settings", {"pdf_equations": enabled})
                self.assertIs(settings["pdf_equations"], enabled)
                equation_state = self.json_request("GET", resource)["equations"]
                self.assertEqual(equation_state, {"status": "done", "count": 1, "reason": None} if enabled else None)
                self.assertEqual(self.json_request("GET", resource + "/content"), {
                    "pdf": resource + "/pdf", "equations": [row] if enabled else [],
                })
            render.assert_called_once()
            images.assert_called_once()
        (self.store.papers / metadata["paper"] / "paper.pdf").write_bytes(self.pdf + b"\n% replacement\n")
        self.assertIsNone(self.json_request("GET", resource)["equations"])
        self.assertEqual(self.json_request("GET", resource + "/content")["equations"], [])

    def test_shutdown_retries_failed_renderer_cleanup_and_reaps_child(self):
        paper = self.upload("rendering.pdf")["paper"]
        entered = threading.Event()
        processes = []
        original_start = backends.TaskCancellation.start_process
        original_stop = backends._stop_process_group

        def start(cancellation, command, **options):
            self.assertEqual(command[0], "offline-renderer")
            process = original_start(cancellation, [sys.executable, "-c", "import time; time.sleep(10)"], **options)
            processes.append(process)
            entered.set()
            return process

        with patch("server.service._extract_pdf_pages", return_value=["Synthetic upload fixture."]), \
                patch("server.pdf_equations.shutil.which", return_value="offline-renderer"), \
                patch.object(backends.TaskCancellation, "start_process", start), \
                patch.object(self.backend, "generate_images", create=True) as images:
            task_id = self.json_request("POST", f"/api/papers/{paper}/prerequisites", {}, expected=202)["task"]
            task = self.app.get_task(task_id)
            self.addCleanup(task.cancellation.cancel)
            self.assertTrue(entered.wait(2))
            with patch.object(backends, "_stop_process_group", side_effect=OSError("simulated cleanup failure")):
                with self.assertRaises(backends.BackendError):
                    self.app.close(wait=False)
            self.assertTrue(task.cleanup_pending)
            self.assertEqual(self.app.active.get(paper), task_id)
            self.assertIsNone(processes[0].poll())
            with patch.object(backends, "_stop_process_group", wraps=original_stop) as stop:
                self.app.close(wait=False)
                self.assertTrue(self.app.wait_closed(2))
                stop.assert_called_once_with(processes[0])
            self.assertIsNotNone(processes[0].poll())
            self.assertFalse(task.cleanup_pending)
            self.assertNotIn(paper, self.app.active)
            self.assertEqual(task.events[-1][1], "error")
            self.assertFalse((self.store.papers / paper / "equations.json").exists())
            images.assert_not_called()
