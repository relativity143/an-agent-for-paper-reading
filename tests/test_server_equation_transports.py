"""Offline native image transport checks. No provider subprocess or network request."""

import base64
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest import mock
from urllib import error
import zlib

from server import backends
from server.config import APIConfig, Config


CLAUDE_HELP = (b"--tools --safe-mode --strict-mcp-config --json-schema --disable-slash-commands "
               b"--no-session-persistence --effort --verbose --input-format --output-format stream-json")
CODEX_HELP = b"--ignore-user-config --ignore-rules --ephemeral --output-schema --image"
SCHEMA = {"type": "object", "properties": {"equations": {"type": "array"}}}
RESULT = {"equations": []}
PROMPT = "仅转写下列两页\nprivate-fixture-prompt"
KEY = "fixture-key-never-echo"


def grayscale_png(pixel):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0)) +
            chunk(b"IDAT", zlib.compress(bytes([0, pixel]))) + chunk(b"IEND", b""))


def json_lines(*events):
    return b"".join(json.dumps(event).encode() + b"\n" for event in events)


class EquationTransportTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.images = [self.root / "page 2.png", self.root / "page,10.png"]
        self.data = [grayscale_png(8), grayscale_png(11)]
        for path, data in zip(self.images, self.data):
            path.write_bytes(data)
        self.config = Config(home=self.root, api=APIConfig("https://example.invalid/v1", "fixture-model", KEY))
        self.api = backends.APIBackend(self.config)
        self.api.opener = mock.Mock()
        self.which = mock.patch.object(backends.shutil, "which", return_value="/fixture/cli")
        self.which.start()
        self.addCleanup(self.which.stop)

    def test_claude_native_message_has_ordered_images_and_requires_terminal_result(self):
        backend = backends.CLIBackend(self.config, "claude")
        final = json_lines({"type": "assistant", "message": {"content": "partial"}},
                           {"type": "result", "subtype": "success", "structured_output": RESULT})
        with mock.patch.object(backends, "_run_cli", side_effect=[CLAUDE_HELP, final]) as run:
            self.assertEqual(backend.generate_images(PROMPT, SCHEMA, self.images), RESULT)
        self.assertEqual(run.call_count, 2)
        command, stdin, cwd, _ = run.call_args.args
        self.assertEqual(command[command.index("--input-format") + 1], "stream-json")
        self.assertEqual(command[command.index("--output-format") + 1], "stream-json")
        self.assertIn("--verbose", command)
        self.assertEqual(command[command.index("--tools") + 1], "")
        self.assertEqual(command[command.index("--permission-mode") + 1], "dontAsk")
        self.assertEqual(command[command.index("--effort") + 1], "high")
        self.assertIn("--strict-mcp-config", command)
        self.assertIn("--safe-mode", command)
        self.assertFalse(cwd.exists())
        self.assertEqual(len(stdin.splitlines()), 1)
        message = json.loads(stdin)
        self.assertEqual((message["type"], message["message"]["role"]), ("user", "user"))
        text, *pages = message["message"]["content"]
        self.assertEqual(text, {"type": "text", "text": PROMPT})
        self.assertEqual([page["type"] for page in pages], ["image", "image"])
        for path, page, raw in zip(self.images, pages, self.data):
            self.assertEqual(page["source"], {"type": "base64", "media_type": "image/png",
                                              "data": base64.b64encode(raw).decode()})
            for private in (page["source"]["data"], str(path), PROMPT, KEY):
                self.assertNotIn(private, " ".join(command))
        partial = json_lines({"type": "assistant", "structured_output": RESULT})
        with mock.patch.object(backends, "_run_cli", side_effect=[CLAUDE_HELP, partial]):
            with self.assertRaisesRegex(backends.BackendError, "完整"):
                backend.generate_images(PROMPT, SCHEMA, self.images)

    def test_codex_image_flags_preserve_order_stdin_and_tool_restrictions(self):
        def run(command, prompt, cwd, timeout):
            self.assertEqual(list(cwd.iterdir()), [])
            if "--help" in command:
                return CODEX_HELP
            if "features" in command:
                names = [arg.split(".", 1)[1].split("=")[0] for arg in command if arg.startswith("features.")]
                return "\n".join(f"{name} stable false" for name in names).encode()
            self.assertEqual(command[-1], "-")
            flags = [idx for idx, arg in enumerate(command) if arg == "--image"]
            paths = [(cwd / command[idx + 1]).resolve() for idx in flags]
            self.assertEqual(paths, self.images)
            self.assertTrue(command[flags[-1] + 2].startswith("--"))
            self.assertEqual(prompt, PROMPT)
            self.assertNotIn(PROMPT, " ".join(command))
            self.assertIn('model_reasoning_effort="high"', command)
            self.assertEqual(command[command.index("--sandbox") + 1], "read-only")
            for arg in ("--ephemeral", "--ignore-rules", "features.shell_tool=false",
                        "features.view_image=false", "features.plugins=false", "mcp_servers={}"):
                self.assertIn(arg, command)
            self.assertEqual(json.loads(Path(command[command.index("--output-schema") + 1]).read_text()), SCHEMA)
            return json_lines({"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(RESULT)}},
                              {"type": "turn.completed"})

        with mock.patch.object(backends, "_run_cli", side_effect=run) as runner:
            self.assertEqual(backends.CLIBackend(self.config, "codex").generate_images(PROMPT, SCHEMA, self.images), RESULT)
        self.assertEqual(runner.call_count, 3)  # local help, local feature probe, and one generation

    def test_cli_missing_native_flag_stops_after_local_help(self):
        for name, help_text in [("claude", CLAUDE_HELP.replace(b"--input-format", b"")),
                                ("codex", CODEX_HELP.replace(b"--image", b""))]:
            with self.subTest(name=name), mock.patch.object(backends, "_run_cli", return_value=help_text) as run:
                with self.assertRaisesRegex(backends.UnsupportedImageInput, "图片"):
                    backends.CLIBackend(self.config, name).generate_images(PROMPT, SCHEMA, self.images)
                self.assertEqual(run.call_count, 1)
                self.assertIn("--help", run.call_args.args[0])

    def test_terminal_cli_image_refusal_is_safe_and_distinct_from_a_bad_page(self):
        for name, terminal in (("codex", {"type": "turn.failed", "error": {"message": "image inputs not supported"}}),
                               ("claude", {"type": "result", "is_error": True, "result": "Unsupported content type: image_url"})):
            terminal["session_id"] = KEY
            backend = backends.CLIBackend(self.config, name)
            with self.subTest(name=name), self.assertRaises(backends.UnsupportedImageInput) as caught:
                backend._parse_output(json_lines(terminal), claude_stream=True, image_input=True)
            self.assertNotIn(KEY, str(caught.exception))

    def test_api_uses_ordered_png_data_uris_and_existing_response_schema(self):
        response = {"choices": [{"message": {"content": json.dumps(RESULT)}, "finish_reason": "stop"}]}
        self.api.opener.open.return_value = io.BytesIO(json.dumps(response).encode())
        self.assertEqual(self.api.generate_images(PROMPT, SCHEMA, self.images), RESULT)
        self.api.opener.open.assert_called_once()
        req = self.api.opener.open.call_args.args[0]
        self.assertEqual(req.full_url, "https://example.invalid/v1/chat/completions")
        body = json.loads(req.data)
        self.assertEqual(body["reasoning_effort"], "medium")
        self.assertNotIn("tools", body)
        self.assertEqual(body["response_format"]["json_schema"]["schema"], SCHEMA)
        self.assertNotIn(KEY, str(body))
        self.assertEqual(body["messages"][1], {"role": "user", "content": [
            {"type": "text", "text": PROMPT},
            *[{"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(raw).decode()}}
              for raw in self.data],
        ]})

    def test_api_classifies_explicit_image_refusal_without_replay_or_private_diagnostics(self):
        for message, unsupported in [("This model does not support image inputs", True),
                                     ("Invalid content type. image_url is only supported by certain models.", True),
                                     ("Unsupported content type: image_url", True),
                                     ("invalid PNG encoding", False)]:
            with self.subTest(message=message):
                raw = json.dumps({"error": {"message": message + " " + KEY}}).encode()
                self.api.opener.open.side_effect = error.HTTPError("", 400, "", {}, io.BytesIO(raw))
                self.api.opener.open.reset_mock()
                with backends.progress_context(lambda _: None), self.assertRaises(backends.BackendError) as caught:
                    self.api.generate_images(PROMPT, SCHEMA, self.images)
                self.api.opener.open.assert_called_once()
                self.assertEqual(isinstance(caught.exception, backends.UnsupportedImageInput), unsupported)
                self.assertNotIn(KEY, str(caught.exception))

    def test_repairable_json_is_only_the_answer_inside_a_complete_provider_response(self):
        bad_answer = f"malformed-{KEY}"
        for name, events in (
            ("claude", [{"type": "result", "subtype": "success", "result": bad_answer}]),
            ("codex", [{"type": "item.completed", "item": {"type": "agent_message", "text": bad_answer}},
                       {"type": "turn.completed"}]),
        ):
            cli = backends.CLIBackend(self.config, name)
            with self.subTest(name=name):
                with self.assertRaises(backends.InvalidModelOutput) as caught:
                    cli._parse_output(json_lines(*events), claude_stream=True, image_input=True)
                self.assertNotIn(KEY, str(caught.exception))
                for incomplete in (json_lines(*events[:-1]), bad_answer.encode()):
                    with self.assertRaises(backends.BackendError) as error_result:
                        cli._parse_output(incomplete, claude_stream=True, image_input=True)
                    self.assertNotIsInstance(error_result.exception, backends.InvalidModelOutput)
        for wire, repairable in [
            (json.dumps({"choices": [{"finish_reason": "stop", "message": {"content": "[]"}}]}).encode(), True),
            (bad_answer.encode(), False),
            (json.dumps({"choices": [{"finish_reason": "length", "message": {"content": "[]"}}]}).encode(), False),
        ]:
            with self.subTest(repairable=repairable):
                self.api.opener.open.return_value = io.BytesIO(wire)
                with self.assertRaises(backends.BackendError) as caught:
                    self.api.generate_images(PROMPT, SCHEMA, self.images)
                self.assertEqual(isinstance(caught.exception, backends.InvalidModelOutput), repairable)

    def test_quota_bounds_png_validation_and_cancellation_precede_generation(self):
        self.images[0].write_bytes(b"not PNG")
        excessive = self.root / "large.png"
        excessive.write_bytes(b"\x89PNG\r\n\x1a\n")
        with excessive.open("ab") as fp:
            fp.truncate(backends.MAX_IMAGE_BYTES + 1)
        for images in (None, [], self.images, [excessive], [self.images[1]] * (backends.MAX_IMAGE_COUNT + 1)):
            with self.subTest(images=images), self.assertRaises(backends.BackendError):
                self.api.generate_images(PROMPT, SCHEMA, images)
        with mock.patch.object(backends, "MAX_IMAGE_BATCH_BYTES", len(self.data[1]) + 1):
            with self.assertRaisesRegex(backends.BackendError, "过大"):
                self.api.generate_images(PROMPT, SCHEMA, [self.images[1]] * 2)
        for adapter in (self.api, backends.CLIBackend(self.config, "claude")):
            with backends.cancellation_context(backends.TaskCancellation()) as scope:
                scope.cancel()
                with mock.patch.object(backends, "_page_images") as read, self.assertRaisesRegex(backends.BackendError, "停止"):
                    adapter.generate_images(PROMPT, SCHEMA, self.images)
                read.assert_not_called()
        self.api.opener.open.assert_not_called()
