"""Offline provider event, privacy and gateway compatibility contracts."""

import io
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock
from urllib import error

from server import backends
from server.config import APIConfig, CLIConfig, Config


PRIVATE = "private-fixture-content"


class CLIProgressTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "posix", "POSIX CLI support")
    def test_real_child_must_report_thinking_before_it_can_finish(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            release = root / "release"
            executable = root / "fixture-claude"
            executable.write_text(
                f"#!{sys.executable}\n"
                "import json, os, sys, time\n"
                "if '--help' in sys.argv:\n"
                "    print('--tools --safe-mode --strict-mcp-config --json-schema --disable-slash-commands "
                "--no-session-persistence --effort stream-json --verbose --include-partial-messages')\n"
                "    sys.exit(0)\n"
                "assert '--include-partial-messages' in sys.argv and 'stream-json' in sys.argv\n"
                "assert sys.stdin.read() == 'private-fixture-content'\n"
                "def emit(type, **fields):\n"
                "    print(json.dumps(dict(type='stream_event', event=dict(type=type, **fields))), flush=True)\n"
                "emit('message_start')\n"
                "emit('content_block_start', content_block=dict(type='thinking',thinking='private-fixture-content'))\n"
                f"while not os.path.exists({str(release)!r}): time.sleep(0.01)\n"
                "emit('content_block_delta', delta=dict(type='thinking_delta', thinking='private-fixture-content'))\n"
                "emit('content_block_stop')\n"
                "emit('content_block_start',content_block=dict(type='tool_use',name='StructuredOutput'))\n"
                "emit('content_block_stop')\n"
                "print(json.dumps(dict(type='result',subtype='success',structured_output=dict(ok=True))))\n",
                encoding="utf-8",
            )
            executable.chmod(0o700)
            config = Config(home=root, timeout_seconds=5, claude=CLIConfig(str(executable)))
            backend = backends.CLIBackend(config, "claude")
            phases = []

            def observe(phase):
                phases.append(phase)
                if phase == "thinking":
                    release.touch()

            with backends.progress_context(observe):
                self.assertEqual(backend.generate(PRIVATE, {}), {"ok": True})
            self.assertEqual(phases, ["starting", "waiting", "processing", "thinking", "waiting",
                                      "generating", "waiting", "validating"])
            self.assertFalse(backend._scopes)

    def test_intermediate_structured_output_cannot_complete_a_claude_request(self):
        backend = backends.CLIBackend(Config(home=Path("/unused")), "claude")
        line = json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "StructuredOutput", "input": {"ok": True}}]}}).encode()
        with self.assertRaisesRegex(backends.BackendError, "完整"):
            backend._parse_output(line, claude_stream=True)
        rejected = json.dumps({"type": "result", "is_error": True, "result": PRIVATE}).encode()
        with self.assertRaises(backends.BackendError) as caught:
            backend._parse_output(line + b"\n" + rejected, claude_stream=True)
        self.assertNotIn(PRIVATE, str(caught.exception))

    def test_codex_items_and_private_text_never_become_phase_names(self):
        phases = []
        with backends.progress_context(phases.append):
            for kind, item_type in [("turn.started", None), ("item.started", "reasoning"), ("item.updated", "reasoning"),
                                    ("item.completed", "reasoning"), ("item.completed", PRIVATE),
                                    ("item.completed", "agent_message")]:
                event = {"type": kind, "item": {"type": item_type, "text": PRIVATE}}
                backends._report_cli_event("codex", json.dumps(event).encode())
            backends.report_progress(PRIVATE)
        self.assertEqual(phases, ["processing", "thinking", "waiting", "generating", "waiting"])

    def test_noisy_events_are_bounded_and_scopes_are_restored(self):
        phases = []
        nested = []
        with backends.progress_context(phases.append):
            for _ in range(100):
                backends.report_progress("thinking")
                backends.report_progress("waiting")
            with backends.progress_context(nested.append):
                backends.report_progress("starting")
            backends.report_progress("validating")
        backends.report_progress("starting")
        self.assertEqual(len(phases), 65)
        self.assertEqual(phases[-1], "validating")
        self.assertEqual(nested, ["starting"])

    @unittest.skipUnless(os.name == "posix", "POSIX CLI support")
    def test_gateway_environment_is_available_only_to_its_provider(self):
        claude = ["ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_MODEL", "ANTHROPIC_DEFAULT_MODEL",
                  "ANTHROPIC_DEFAULT_FABLE_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL",
                  "ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL"]
        codex = ["OPENAI_API_KEY", "OPENAI_BASE_URL", "CODEX_HOME"]
        arbitrary = ["ANTHROPIC_PRIVATE_EXTRA", "NODE_OPTIONS"]
        names = claude + codex + arbitrary
        code = f"import os,json; print(json.dumps([k for k in {names!r} if os.environ.get(k)=={PRIVATE!r}]))"
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(os.environ, dict.fromkeys(names, PRIVATE)):
            cwd = Path(directory)
            for provider, permitted in (("claude", claude), ("codex", codex)):
                with self.subTest(provider=provider):
                    backend = backends.CLIBackend(Config(home=cwd), provider)
                    self.assertEqual(json.loads(backend._run_cli([sys.executable, "-c", code], "", cwd, 3)), permitted)

    @unittest.skipUnless(os.name == "posix", "POSIX CLI support")
    def test_terminal_gateway_auth_error_has_priority_over_generated_text_and_duration(self):
        with tempfile.TemporaryDirectory() as directory:
            cwd = Path(directory)
            backend = backends.CLIBackend(Config(home=cwd), "claude")
            misleading = json.dumps({"type": "assistant", "message": {"content": "invalid model, 429"}})
            terminal = json.dumps({"type": "result", "is_error": True, "duration_ms": 429,
                                   "result": "rate limit 1429", "api_error_status": 401})
            code = f"import sys; print({misleading!r}); print({terminal!r}); sys.exit(1)"
            with self.assertRaisesRegex(backends.BackendError, "认证") as caught:
                backend._run_cli([sys.executable, "-c", code, "--json-schema", "{}", "stream-json"], "", cwd, 5)
            self.assertNotIn("限流", str(caught.exception))

    def test_claude_terminal_errors_explain_the_cause_without_exposing_provider_text(self):
        backend = backends.CLIBackend(Config(home=Path("/unused")), "claude")
        cases = [
            ({"api_error_status": 502}, "HTTP 502"),
            ({"error": {"status_code": "503"}}, "HTTP 503"),
            ({"result": "API Error: 504 Gateway Timeout"}, "HTTP 504"),
            ({"result": "502 Bad Gateway"}, "HTTP 502"),
            ({"result": "Unable to connect to API (ECONNREFUSED)"}, "连接模型服务失败"),
            ({"result": "Connection error."}, "连接模型服务失败"),
            ({"subtype": "error_max_structured_output_retries"}, "结构化结果"),
            ({"api_error_status": 401, "result": "502 Bad Gateway"}, "认证"),
            ({"api_error_status": 429, "result": "504 Gateway Timeout"}, "限流"),
            ({"result": "Failed to authenticate."}, "认证"),
        ]
        for fields, expected in cases:
            with self.subTest(fields=fields):
                event = {"type": "result", "is_error": True, "errors": [PRIVATE], **fields}
                with self.assertRaisesRegex(backends.BackendError, expected) as caught:
                    backend._parse_output(json.dumps(event).encode(), claude_stream=True)
                self.assertNotIn(PRIVATE, str(caught.exception))

    @unittest.skipUnless(os.name == "posix", "POSIX CLI support")
    def test_nonzero_claude_exit_uses_structured_retry_error_subtype(self):
        with tempfile.TemporaryDirectory() as directory:
            cwd = Path(directory)
            backend = backends.CLIBackend(Config(home=cwd), "claude")
            terminal = {"type": "result", "subtype": "error_max_structured_output_retries",
                        "is_error": False, "errors": [PRIVATE]}
            script = (
                "import sys; "
                f"print({json.dumps(terminal)!r}); "
                "sys.stderr.write('connection error'); sys.exit(1)"
            )
            with self.assertRaisesRegex(backends.BackendError, "结构化结果") as caught:
                backend._run_cli([sys.executable, "-c", script, "--json-schema", "{}", "stream-json"],
                                 "", cwd, 5)
            self.assertNotIn(PRIVATE, str(caught.exception))


class StreamResponse(io.BytesIO):
    headers = {"Content-Type": "text/event-stream; charset=utf-8"}

    def read1(self, size):
        # Exercise fragmented UTF-8, JSON, SSE framing and CRLF separators.
        return self.read(min(size, 3))


def event(delta, finish=None):
    data = json.dumps({"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}, ensure_ascii=False)
    return ("data: " + data + "\r\n\r\n").encode()


class APIProgressTests(unittest.TestCase):
    def setUp(self):
        self.backend = backends.APIBackend(Config(home=Path("/unused"), max_retries=1,
            api=APIConfig("https://example.invalid/v1", "fixture", PRIVATE)))
        self.backend.opener = mock.Mock()

    def test_stream_reports_only_observed_phases_and_decodes_the_final_answer(self):
        data = (b": keepalive\r\n\r\n" + event({"role": "assistant"}) + event({"reasoning_content": PRIVATE}) +
                event({"reasoning": PRIVATE}) + event({"content": '{"answer":'}) +
                event({"content": [{"type": "text", "text": '"答"}'}]}) +
                event({}, "stop") + b"data: [DONE]\r\n\r\n")
        self.backend.opener.open.return_value = StreamResponse(data)
        phases = []
        with backends.progress_context(phases.append):
            self.assertEqual(self.backend.generate(PRIVATE, {}), {"answer": "答"})
        self.assertTrue(json.loads(self.backend.opener.open.call_args.args[0].data)["stream"])
        self.assertEqual(phases, ["starting", "waiting", "thinking", "generating", "validating"])

    def test_api_finish_diagnostics_are_specific_private_and_do_not_replay(self):
        content = {"content": json.dumps({"answer": PRIVATE})}
        cases = [
            ("length", content, "输出长度上限"),
            ("max_tokens", content, "输出长度上限"),
            ("content_filter", content, "内容过滤"),
            ("refusal", content, "拒绝"),
            ("stop", {**content, "refusal": PRIVATE}, "拒绝"),
            ("stop", {"content": [{"type": "refusal", "refusal": PRIVATE}]}, "拒绝"),
            ("tool_calls", content, "工具调用"),
            ("function_call", content, "工具调用"),
            (PRIVATE, content, "无法识别的结束原因"),
            ({"private": PRIVATE}, content, "无法识别的结束原因"),
        ]
        for reason, answer, expected in cases:
            response = {"choices": [{"finish_reason": reason, "message": answer}]}
            for stream, wire in ((False, io.BytesIO(json.dumps(response).encode())),
                                 (True, StreamResponse(event(answer, reason)))):
                with self.subTest(reason=reason, stream=stream, expected=expected):
                    self.backend.opener.open.reset_mock()
                    self.backend.opener.open.return_value = wire
                    with self.assertRaisesRegex(backends.BackendError, expected) as caught:
                        self.backend.generate(PRIVATE, {})
                    self.assertNotIn(PRIVATE, str(caught.exception))
                    self.backend.opener.open.assert_called_once()

    def test_nonstream_completion_accepts_legacy_missing_reason_and_stop(self):
        for fields in ({}, {"finish_reason": None}, {"finish_reason": "stop"}):
            with self.subTest(fields=fields):
                choice = {**fields, "message": {"content": '{"answer":1}'}}
                self.backend.opener.open.return_value = io.BytesIO(json.dumps({"choices": [choice]}).encode())
                self.assertEqual(self.backend.generate(PRIVATE, {}), {"answer": 1})

    def test_incomplete_refused_or_oversized_stream_never_becomes_a_result(self):
        for data in (event({"content": "{}"}), event({"content": "{}"}, "length"),
                     event({"refusal": PRIVATE}, "stop"), b"data: [DONE]\n\n",
                     event({"content": [{"type": "refusal", "refusal": PRIVATE}]}, "stop"),
                     event({"content": "{}"}, "stop") + event({"content": " "}),
                     event({"content": '{"long":"private-fixture-content"}'}, "stop")):
            with self.subTest(size=len(data)), mock.patch.object(backends, "MAX_OUTPUT_BYTES", 16):
                self.backend.opener.open.reset_mock()
                self.backend.opener.open.return_value = StreamResponse(data)
                with backends.progress_context(lambda _: None), self.assertRaises(backends.BackendError) as caught:
                    self.backend.generate(PRIVATE, {})
                self.assertEqual(self.backend.opener.open.call_count, 1)
                self.assertNotIn(PRIVATE, str(caught.exception))

    def test_interrupted_stream_does_not_replay_request(self):
        response = StreamResponse(event({"reasoning": PRIVATE}))
        response.read1 = mock.Mock(side_effect=[response.read(), ConnectionResetError(PRIVATE)])
        self.backend.opener.open.return_value = response
        with backends.progress_context(lambda _: None), self.assertRaisesRegex(backends.BackendError, "中断"):
            self.backend.generate(PRIVATE, {})
        self.assertEqual(self.backend.opener.open.call_count, 1)

    def test_explicitly_unsupported_stream_falls_back_once_without_inventing_thinking(self):
        unsupported = io.BytesIO(json.dumps({"error": {"param": "stream", "message": PRIVATE}}).encode())
        self.backend.opener.open.side_effect = [
            error.HTTPError("https://example.invalid", 400, "", {}, unsupported),
            io.BytesIO(b'{"choices":[{"message":{"content":"{}"},"finish_reason":"stop"}]}'),
        ]
        phases = []
        with backends.progress_context(phases.append):
            self.assertEqual(self.backend.generate(PRIVATE, {}), {})
        self.assertEqual(phases, ["starting", "waiting", "validating"])
        self.assertEqual([json.loads(c.args[0].data)["stream"] for c in self.backend.opener.open.call_args_list],
                         [True, False])

    def test_unrelated_bad_request_does_not_repeat_generation(self):
        body = io.BytesIO(json.dumps({"error": {"param": "model", "message": "upstream model not supported"}}).encode())
        self.backend.opener.open.side_effect = error.HTTPError("https://example.invalid", 400, "", {}, body)
        with backends.progress_context(lambda _: None), self.assertRaises(backends.BackendError):
            self.backend.generate(PRIVATE, {})
        self.assertEqual(self.backend.opener.open.call_count, 1)

    def test_stream_option_error_body_uses_remaining_deadline_on_underlying_socket(self):
        body = io.BytesIO(b"partial")
        body.fp = mock.Mock()
        response = error.HTTPError("https://example.invalid", 400, "", {}, body)
        with mock.patch.object(backends.time, "monotonic", side_effect=[1, 3, 3]), self.assertRaisesRegex(backends.BackendError, "超时"):
            self.backend._stream_unsupported(response, 2)
        body.fp.raw._sock.settimeout.assert_called_once_with(1)
        response.close()

    def test_cancel_interrupts_slow_http_error_body(self):
        entered = threading.Event()
        release = threading.Event()

        class SlowError(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(422)
                self.send_header("Content-Length", "100")
                self.end_headers()
                self.wfile.write(b"{")
                self.wfile.flush()
                entered.set()
                release.wait(5)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), SlowError)
        serving = threading.Thread(target=server.serve_forever)
        serving.start()
        backend = backends.APIBackend(Config(home=Path("/unused"), max_retries=0,
            api=APIConfig(f"http://127.0.0.1:{server.server_port}/v1", "fixture", "")))
        token = backends.TaskCancellation()
        errors = []

        def generate():
            with backends.cancellation_context(token), backends.progress_context(lambda _: None):
                try:
                    backend.generate(PRIVATE, {})
                except backends.BackendError as exc:
                    errors.append(str(exc))

        worker = threading.Thread(target=generate)
        worker.start()
        try:
            self.assertTrue(entered.wait(2))
            token.cancel()
            worker.join(2)
            self.assertFalse(worker.is_alive())
            self.assertEqual(errors, [backends.CANCELLED_MESSAGE])
        finally:
            release.set()
            backend.close()
            server.shutdown()
            server.server_close()
            serving.join(2)
            worker.join(2)
