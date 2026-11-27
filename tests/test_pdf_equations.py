"""Offline transcription, source anchoring, cancellation and cache recovery."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
import hashlib
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from server import pdf_equations as equations
from server.backends import BackendError, InvalidModelOutput, UnsupportedImageInput
from server.service import Task


def row(page, *, label="1", latex="E=mc^2", before="field strength"):
    return {"page": page, "label": label, "latex": latex, "before": before}


class EquationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.pdf = self.root / "paper.pdf"
        self.pdf.write_bytes(b"Synthetic source for a stub renderer.")
        self.pages = [f"Page {n}: The ﬁeld stren-\ngth before the display." for n in range(1, 8)]
        self.target = self.root / "equations.json"
        self.task = Task("paper")
        self.model = Mock(spec=["generate_images"])
        self.rendered = []

        def render(exe, pdf, number, directory, cancellation):
            cancellation.check()
            output = directory / f"{number}.png"
            output.write_bytes(b"stub")
            self.rendered.append(output)
            return output

        stack = ExitStack()
        self.addCleanup(stack.close)
        self.renderer = stack.enter_context(patch.object(equations, "_render_page", side_effect=render))
        self.which = stack.enter_context(patch.object(equations.shutil, "which", return_value="/fake/pdftoppm"))

    def prepare(self, pages=None, task=None, **kwargs):
        return equations.prepare(self.root, self.pdf, self.pages if pages is None else pages,
                                 self.model, task or self.task, commit_lock=threading.RLock(), **kwargs)

    def cache(self):
        return equations.inspect_cache(self.root, self.pdf)

    def test_rows_drop_missing_anchors_dedupe_only_numbered_and_preserve_page_order(self):
        latex = r"\left\{\frac{x}{y}\right."
        self.model.generate_images.return_value = {"equations": [
            row(2), row(1, before="unrelated citation"), row(1, latex=latex),
            row(1, latex="duplicate"), row(1, label=None, latex="a=1"),
            row(1, label=None, latex="b=2"), row(1, before=" \u00ad- ", label="3"),
        ]}
        result = self.prepare(self.pages[:2])
        self.assertEqual([(r["page"], r["label"], r["latex"]) for r in result], [
            (1, "1", latex), (1, None, "a=1"), (1, None, "b=2"), (2, "1", "E=mc^2")])
        self.assertTrue(all(set(r) == {"page", "label", "latex"} for r in result))
        self.assertEqual(self.cache(), ({"status": "done", "count": 4, "reason": None}, result))
        saved = json.loads(self.target.read_text())
        self.assertEqual(saved["source_sha256"], hashlib.sha256(self.pdf.read_bytes()).hexdigest())
        self.assertEqual(saved["batches"]["1"][0]["before"], "field strength")
        prompt, schema, images = self.model.generate_images.call_args.args
        self.assertIn(self.pages[1], prompt)
        self.assertIn("1, 2", prompt)
        self.assertIn("行内", prompt)
        self.assertEqual(schema["properties"]["equations"]["type"], "array")
        self.assertEqual(images, self.rendered)
        self.assertTrue(all(not path.parent.exists() for path in images))
        self.which.reset_mock()
        self.assertEqual(self.prepare(self.pages[:2]), result)
        self.which.assert_not_called()
        self.model.generate_images.assert_called_once()

    def test_invalid_batch_repaired_once_then_only_failed_batch_runs_next_time(self):
        for bad in (row(99), row(True), row(1, latex=""), row(1, latex="}{"),
                    row(1, latex="x" * 2001), {"page": 1}, row(1, label="(1)")):
            with self.subTest(bad=str(bad)[:50]):
                self.target.unlink(missing_ok=True)
                response = {"equations": [bad]}
                self.model.generate_images.reset_mock()
                self.model.generate_images.side_effect = [response, response, {"equations": [row(4)]}]
                self.assertEqual(self.prepare(self.pages[:4])[0]["page"], 4)
                self.assertEqual(self.model.generate_images.call_count, 3)
                calls = self.model.generate_images.call_args_list
                self.assertIn("重新核对", calls[1].args[0])
                self.assertEqual(calls[0].args[2], calls[1].args[2])
                self.assertEqual(self.cache()[0]["status"], "partial")
                self.model.generate_images.side_effect = [{"equations": [row(2)]}]
                self.assertEqual([r["page"] for r in self.prepare(self.pages[:4])], [2, 4])
                self.assertEqual(self.cache()[0]["status"], "done")

    def test_empty_batches_are_checkpoints_and_all_pages_are_candidates(self):
        self.model.generate_images.return_value = {"equations": []}
        self.pages[-1] = "References and further materials\nE=mc2 (A.1)"
        self.prepare()
        self.assertEqual([image.stem for image in self.rendered], list("1234567"))
        self.assertEqual(self.cache()[0], {"status": "done", "count": 0, "reason": None})
        self.assertTrue(any("第 3/3 批" in message for _, kind, message in self.task.events if kind == "status"))
        self.prepare()
        self.assertEqual(self.renderer.call_count, 7)

    def test_cancel_aborts_active_batch_and_restarts_from_checkpoint(self):
        def generate(prompt, schema, images):
            if images[0].stem == "4":
                self.task.cancellation.cancel()
                raise BackendError("stopped")
            return {"equations": [row(1)]}

        self.model.generate_images.side_effect = generate
        with self.assertRaises(BackendError):
            self.prepare()
        self.assertEqual(self.cache()[0]["status"], "partial")
        self.assertEqual(set(json.loads(self.target.read_text())["batches"]), {"1"})
        self.assertTrue(all(not path.parent.exists() for path in self.rendered))
        self.rendered.clear()
        self.model.generate_images.side_effect = [{"equations": [row(4)]}, {"equations": []}]
        self.assertEqual([r["page"] for r in self.prepare(task=Task("paper"))], [1, 4])
        self.assertEqual([image.stem for image in self.rendered], list("4567"))

    def test_cancel_wins_before_atomic_write(self):
        @contextmanager
        def cancelled_at_commit():
            self.task.cancellation.cancel()
            yield

        self.model.generate_images.return_value = {"equations": [row(1)]}
        with self.assertRaises(BackendError):
            equations.prepare(self.root, self.pdf, self.pages[:1], self.model, self.task,
                              commit_lock=cancelled_at_commit())
        self.assertFalse(self.target.exists())

    def test_changed_source_invalidates_cache_and_cannot_commit_old_results(self):
        self.model.generate_images.return_value = {"equations": [row(1)]}
        self.prepare(self.pages[:1])
        old_digest = json.loads(self.target.read_text())["source_sha256"]
        self.pdf.write_bytes(b"replacement")
        self.assertEqual(self.cache(), (None, []))
        with self.assertRaises(equations.SourceChanged):
            self.prepare(self.pages[:1], expected_sha256=old_digest)
        self.model.generate_images.assert_called_once()

        def replace_during_call(*args):
            self.pdf.write_bytes(b"third PDF")
            return {"equations": [row(1, latex="stale")]}

        self.model.generate_images.side_effect = replace_during_call
        with self.assertRaises(equations.SourceChanged):
            self.prepare(self.pages[:1])
        self.assertEqual(json.loads(self.target.read_text())["source_sha256"], old_digest)
        self.model.generate_images.side_effect = None
        self.assertEqual(self.prepare(self.pages[:1])[0]["latex"], "E=mc^2")
        self.assertEqual(self.cache()[0]["status"], "done")

    def test_unavailable_renderer_or_image_backend_and_recovery(self):
        self.which.return_value = None
        self.assertEqual(self.prepare(), [])
        self.assertIn("pdftoppm", self.cache()[0]["reason"])
        self.renderer.assert_not_called()
        self.which.return_value = "/fake/pdftoppm"
        self.model = object()
        self.assertEqual(self.prepare(), [])
        self.renderer.assert_not_called()
        self.assertIn("不支持", self.cache()[0]["reason"])
        self.model = Mock(spec=["generate_images"])
        self.model.generate_images.side_effect = UnsupportedImageInput("provider diagnostic")
        self.assertEqual(self.prepare(), [])
        self.assertEqual(self.cache()[0]["status"], "unavailable")
        self.model.generate_images.assert_called_once()
        self.assertNotIn("provider diagnostic", self.target.read_text())
        self.model.generate_images.side_effect = None
        self.model.generate_images.return_value = {"equations": []}
        self.assertEqual(self.prepare(), [])
        self.assertEqual(self.cache()[0]["status"], "done")

    def test_render_or_model_failures_do_not_escape_into_the_reading_task(self):
        self.renderer.side_effect = OSError("private filesystem path")
        self.assertEqual(self.prepare(self.pages[:1]), [])
        self.assertIn("可读图片", self.cache()[0]["reason"])
        self.renderer.side_effect = None
        self.model.generate_images.side_effect = BackendError("private provider error")
        self.assertEqual(self.prepare(), [])
        self.assertEqual(self.cache()[0]["status"], "unavailable")
        self.assertEqual(self.model.generate_images.call_count, 2)
        self.assertFalse(any("第 3/3 批" in message for _, _, message in self.task.events))
        self.assertNotIn("private", self.target.read_text())
        self.assertNotIn("private", self.model.generate_images.call_args.args[0])

    def test_failed_cleanup_retains_ownership_and_blocks_repair_fallback_and_saving(self):
        original_render = self.renderer.side_effect
        for stage, error in (("renderer", OSError), ("model", BackendError), ("model", InvalidModelOutput)):
            with self.subTest(stage=stage, error=error):
                task = Task("paper")
                resource = object()
                stop = Mock(side_effect=[error("private cleanup detail"), None])

                def fail_cleanup(*args):
                    task.cancellation.register(resource, stop)
                    task.cancellation.finish(resource)

                self.renderer.side_effect = fail_cleanup if stage == "renderer" else original_render
                self.model.generate_images.reset_mock()
                self.model.generate_images.side_effect = fail_cleanup
                with self.assertRaisesRegex(BackendError, "尚未完全退出") as caught:
                    self.prepare(task=task)
                self.assertNotIn("private cleanup detail", str(caught.exception))
                self.assertEqual(self.model.generate_images.call_count, 0 if stage == "renderer" else 1)
                self.assertTrue(task.cancellation.has_resources())
                self.assertFalse(self.target.exists())
                task.cancellation.cancel()
                self.assertFalse(task.cancellation.has_resources())
                self.assertEqual(stop.call_count, 2)

    def test_invalid_final_json_gets_one_repair_for_the_same_images(self):
        self.model.generate_images.side_effect = [
            InvalidModelOutput("private model text"), {"equations": [row(1)]}]
        self.assertEqual(len(self.prepare(self.pages[:1])), 1)
        self.assertEqual(self.renderer.call_count, 1)
        first, repaired = self.model.generate_images.call_args_list
        self.assertEqual(first.args[2], repaired.args[2])
        self.assertNotIn("private model text", repaired.args[0])
        self.assertEqual(self.cache()[0]["status"], "done")

    def test_damaged_cache_rebuilds_but_symlink_targets_remain_private(self):
        self.target.write_text("{invalid")
        self.assertEqual(self.cache(), (None, []))
        self.model.generate_images.return_value = {"equations": []}
        self.prepare(self.pages[:1])
        self.assertEqual(self.cache()[0]["status"], "done")
        self.target.unlink()
        secret = self.root / "private.json"
        secret.write_text("private")
        self.target.symlink_to(secret)
        self.assertEqual(self.cache(), (None, []))
        self.assertEqual(self.prepare(), [])
        self.assertTrue(self.target.is_symlink())
        self.assertEqual(secret.read_text(), "private")
        self.model.generate_images.assert_called_once()

    def test_two_workers_share_a_single_transcription(self):
        entered, release = threading.Event(), threading.Event()

        def delayed(*args):
            entered.set()
            if not release.wait(3):
                raise AssertionError("Test worker did not release the first model call.")
            return {"equations": [row(1)]}

        self.model.generate_images.side_effect = delayed
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.prepare, self.pages[:1])
            try:
                self.assertTrue(entered.wait(3))
                second = pool.submit(self.prepare, self.pages[:1], Task("paper"))
            finally:
                release.set()
            self.assertEqual(first.result(timeout=3), second.result(timeout=3))
        self.model.generate_images.assert_called_once()


if __name__ == "__main__":
    unittest.main()
