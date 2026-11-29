"""Bounded, non-interactive model adapters using only the Python standard library.

The CLI flags disable model-accessible tools; an empty cwd or a prompt is not a
security boundary. CLI authentication/state and administrator-managed policy are
owned by the installed CLI. These adapters do not claim an OS sandbox around the
CLI itself. The API adapter sends no tools and is independent of CLI settings.
"""

import base64
from contextlib import contextmanager
import http.client
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from urllib import error, request

from . import __version__
from .config import Config

MAX_OUTPUT_BYTES = 2 * 1024 * 1024
# Streaming protocols repeat envelopes and partial blocks around the answer.
MAX_STREAM_BYTES = 8 * MAX_OUTPUT_BYTES
MAX_PROMPT_BYTES = 2 * 1024 * 1024
MAX_IMAGE_COUNT = 4
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_IMAGE_BATCH_BYTES = 16 * 1024 * 1024
CLI_REASONING_EFFORT = "high"
API_REASONING_EFFORT = "medium"

# Both public generate and the global CLI runner retain their test interfaces.
_TASK_CONTEXT = threading.local()

CANCELLED_MESSAGE = "已停止这一轮。"
TIMEOUT_MESSAGE = "模型生成超时，请重试、选择更快的模型，或在本机配置中增加 timeout_seconds。"

# Preserve login and ordinary connectivity settings, not runtime preload hooks,
# parent-agent session identifiers, or arbitrary application secrets.
_CLI_ENV_KEYS = {
    "HOME", "PATH", "TMPDIR", "TEMP", "TMP", "LANG", "LC_ALL", "LC_CTYPE",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS",
}
_PROVIDER_ENV_KEYS = {
    "codex": {"OPENAI_API_KEY", "OPENAI_BASE_URL", "CODEX_API_KEY", "CODEX_HOME"},
    "claude": {
        "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
        "ANTHROPIC_MODEL", "ANTHROPIC_DEFAULT_MODEL", "ANTHROPIC_DEFAULT_FABLE_MODEL",
        "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CONFIG_DIR",
    },
}


class BackendError(RuntimeError):
    """Safe to display: never contains provider output, prompts or credentials."""


class UnsupportedImageInput(BackendError):
    """The selected transport or model explicitly cannot accept images."""


class InvalidModelOutput(BackendError):
    """A completed model answer failed JSON parsing; a schema repair may be attempted."""


def _check_image_error(diagnostic):
    if isinstance(diagnostic, bytes):
        diagnostic = diagnostic.decode("utf-8", errors="replace")
    if re.search(
        r"\b(?:unsupported_image_input|image_input_not_supported|unsupported_image_modality)\b"
        r"|\b(?:does not support|doesn't support|cannot accept|unsupported (?:content type|modality):?)\s+"
        r"""['"]?(?:images?|image_url|input_image|vision|multimodal)\b"""
        r"""|\b(?:images?|image_url|input_image|vision|multimodal)(?: inputs?| content| modality)?['"]?\s+"""
        r"(?:is |are )?(?:not supported|unsupported|not allowed|only supported by certain models)\b"
        r"|\b(?:only supports?|can only accept)\s+text(?:-only)?\s+inputs?\b",
        diagnostic[:65_536], re.IGNORECASE,
    ):
        raise UnsupportedImageInput("当前模型不支持图片输入。") from None


class TaskCancellation:
    """Own only one task's processes/sockets, including resources started later."""

    def __init__(self):
        self.event = threading.Event()
        self._lock = threading.RLock()
        self._resources = {}

    def is_set(self):
        return self.event.is_set()

    def check(self):
        if self.is_set():
            raise BackendError(CANCELLED_MESSAGE)

    def register(self, resource, stop):
        with self._lock:
            self._resources[resource] = stop
            if self.is_set():
                self.finish(resource)
                self.check()

    def has_resources(self):
        with self._lock:
            return bool(self._resources)

    def discard(self, resource):
        with self._lock:
            self._resources.pop(resource, None)

    def finish(self, resource):
        with self._lock:
            stop = self._resources.get(resource)
            if stop is not None:
                stop()
                self._resources.pop(resource, None)

    def start_process(self, *args, **kwargs):
        # Check, spawn and registration share the cancellation lock. A cancelled
        # queued task cannot start a process after cancel() has returned.
        with self._lock:
            self.check()
            process = subprocess.Popen(*args, **kwargs)
            self._resources[process] = lambda: _stop_process_group(process)
            return process

    def cancel(self):
        # Keep cleanup under the lock so concurrent cancel calls also wait for
        # process-group termination; no callback acquires the application lock.
        with self._lock:
            self.event.set()
            failures = []
            for resource in tuple(self._resources):
                try:
                    self.finish(resource)
                except (OSError, subprocess.SubprocessError) as exc:
                    failures.append(exc)
            if failures:
                raise BackendError("模型进程未能完全停止，请关闭启动窗口后重新打开。") from None


@contextmanager
def progress_context(callback):
    """Observe only normalized phases on the generating thread, once per change."""
    previous = getattr(_TASK_CONTEXT, "progress", None)
    _TASK_CONTEXT.progress = {"callback": callback, "last": None, "count": 0} if callback is not None else None
    try:
        yield
    finally:
        _TASK_CONTEXT.progress = previous


PROGRESS_PHASES = ("starting", "waiting", "processing", "thinking", "generating", "validating")


def report_progress(phase):
    context = getattr(_TASK_CONTEXT, "progress", None)
    if not context or phase not in PROGRESS_PHASES or context["last"] == phase:
        return
    # Bound a noisy provider's transitions, while allowing the final local check.
    if context["count"] >= 64 and phase != "validating":
        return
    context["last"] = phase
    context["count"] += 1
    context["callback"](phase)


@contextmanager
def cancellation_context(cancellation):
    """Keep generate(prompt, schema) compatible with existing injected backends."""
    previous = getattr(_TASK_CONTEXT, "cancellation", None)
    _TASK_CONTEXT.cancellation = cancellation
    try:
        cancellation.check()
        yield cancellation
    finally:
        _TASK_CONTEXT.cancellation = previous


@contextmanager
def _backend_scope(backend):
    cancellation = getattr(_TASK_CONTEXT, "cancellation", None) or TaskCancellation()
    with backend._scope_lock:
        if backend.cancelled.is_set():
            raise BackendError(CANCELLED_MESSAGE)
        backend._scopes[cancellation] = backend._scopes.get(cancellation, 0) + 1
    try:
        with cancellation_context(cancellation):
            yield cancellation
            cancellation.check()
    finally:
        with backend._scope_lock:
            count = backend._scopes[cancellation] - 1
            if count or cancellation.has_resources():
                backend._scopes[cancellation] = count
            else:
                del backend._scopes[cancellation]


def _close_backend(backend):
    with backend._scope_lock:
        backend.cancelled.set()
        scopes = tuple(backend._scopes)
    failed = False
    for cancellation in scopes:
        try:
            cancellation.cancel()
        except BackendError:
            failed = True
        finally:
            with backend._scope_lock:
                if backend._scopes.get(cancellation) == 0 and not cancellation.has_resources():
                    backend._scopes.pop(cancellation, None)
    if failed:
        raise BackendError("模型进程未能完全停止，请关闭启动窗口后重新打开。")


def _cli_failure(output, name="模型命令行程序"):
    """Classify a bounded diagnostic; never return raw provider text or values."""
    if isinstance(output, bytes):
        output = output.decode("utf-8", errors="replace")
    text = str(output)[:65_536].lower()
    if "requires a newer version of codex" in text:
        return "当前 Codex 命令行版本过旧，所选模型需要更新版本。请升级 Codex 命令行程序，或暂时选择跟随默认模型。"
    if any(term in text for term in ("invalid model", "model not found", "model_not_found", "unknown model",
                                     "model does not exist", "model is not available", "unsupported model",
                                     "invalid_model", "does not support", "invalid model name")):
        return "模型名可能不对，或当前账号无权使用；请在设置中换一个模型，或恢复默认模型。"
    if any(term in text for term in ("rate_limit_error", "rate limit", "too many requests")) or re.search(r"\b429\b", text):
        return f"{name}的服务暂时限流，请稍后重试，或检查服务商的额度。"
    if any(term in text for term in ("not logged in", "not authenticated", "authentication", "unauthorized",
                                     "invalid api key", "invalid_api_key", "login required", "please log in",
                                     "please login", "token expired", "failed to authenticate")) or re.search(r"\b(?:401|403)\b", text):
        return f"{name}认证失败或无访问权限，请检查本机登录、自定义服务的凭据和模型权限后重试。"
    if any(term in text for term in ("unknown option", "unrecognized option", "unexpected argument", "unknown flag")):
        return f"{name}版本太旧或不支持所需参数，请更新后重试。"
    if "error_max_structured_output_retries" in text:
        return "模型多次未能返回符合要求的结构化结果，请重试或更换模型。"
    gateway = re.search(r"\b(?:http|api error|status(?: code)?)[: ]+(502|503|504)\b"
                        r"|\b(502 bad gateway|503 service unavailable|504 gateway time[- ]?out)\b", text)
    if gateway:
        status = (gateway.group(1) or gateway.group(2))[:3]
        if status == "504":
            return "模型网关等待上游服务响应超时（HTTP 504），请稍后重试。"
        return f"模型服务或网关暂时不可用（HTTP {status}），请稍后重试。"
    if any(term in text for term in ("econnrefused", "econnreset", "enotfound", "eai_again",
                                     "unable to connect", "could not connect", "connection refused",
                                     "connection reset", "connection error", "apiconnectionerror")):
        return "连接模型服务失败，请检查本机网络、代理和模型服务地址，然后重试。"
    if any(term in text for term in ("timed out", "timeout")):
        return TIMEOUT_MESSAGE
    return f"{name}生成失败，请检查本机登录和网络；若指定了模型，模型名可能不对，请换一个或恢复默认。"


def _cli_error_diagnostic(event, depth=0):
    """Select error/status fields, excluding unrelated provider metadata."""
    if depth > 4:
        return ""
    if isinstance(event, str):
        return event[:8192]
    if isinstance(event, list):
        return " ".join(_cli_error_diagnostic(item, depth + 1) for item in event[:4])
    if not isinstance(event, dict):
        return ""
    gateway_status = ""
    for key in ("api_error_status", "status_code", "status", "code"):
        value = event.get(key)
        if value in (401, 403, 429, "401", "403", "429"):
            return f"HTTP {value}"
        if not gateway_status and value in (502, 503, 504, "502", "503", "504"):
            gateway_status = f"HTTP {value}"
    # A provider's typed error is stronger evidence than its message.
    for key in ("code", "error_code", "type"):
        value = event.get(key)
        if value in ("authentication_error", "permission_error", "invalid_api_key", "unauthorized"):
            return "authentication_error"
        if value in ("rate_limit_error", "rate_limit_exceeded"):
            return "rate_limit_error"
    nested = _cli_error_diagnostic(event.get("error"), depth + 1)
    if nested:
        return f"{gateway_status} {nested}".strip()
    if gateway_status:
        return gateway_status
    return " ".join(_cli_error_diagnostic(event.get(key), depth + 1)
                    for key in ("code", "message", "result", "errors", "subtype"))


def backend_summary(config: Config) -> dict:
    """Local installation/configuration checks only, with no network or auth probe."""
    api_ready = config.api.connection_configured and bool(config.api.model)
    return {
        "selected": config.backend,
        "backends": [
            {"name": name, "available": bool(shutil.which(getattr(config, name).executable)),
             "configured": True, "authenticated": None}
            for name in ("claude", "codex")
        ] + [{"name": "api", "available": api_ready, "configured": api_ready, "authenticated": None}],
    }


def _json_object(value: str | bytes, *, model_output=False) -> dict:
    failure = InvalidModelOutput if model_output else BackendError
    try:
        def reject_constant(_value):
            raise ValueError("Non-finite JSON number")
        result = json.loads(value, parse_constant=reject_constant)
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise failure("模型返回的 JSON 格式不正确，请重试或更换模型。") from None
    if not isinstance(result, dict):
        raise failure("模型返回的内容不是 JSON 对象，请重试或更换模型。")
    return result


def _check_input(prompt: str, schema: dict) -> None:
    if not isinstance(prompt, str) or not isinstance(schema, dict):
        raise BackendError("模型请求格式不正确，请重新打开论文后重试。")
    try:
        too_large = len(prompt.encode("utf-8")) > MAX_PROMPT_BYTES
        json.dumps(schema, allow_nan=False)
    except (UnicodeError, TypeError, ValueError, RecursionError):
        raise BackendError("模型请求格式不正确，请重新打开论文后重试。") from None
    if too_large:
        raise BackendError("发给模型的内容过长，请缩小本轮讲解范围后重试。")


def _page_images(images, *, encode, cancellation):
    """Return private PNG paths for Codex, or bounded base64 strings for wire transports."""
    if not isinstance(images, (list, tuple)) or not 1 <= len(images) <= MAX_IMAGE_COUNT:
        raise BackendError("公式转写的页面图片数量超出范围。")
    result = []
    total = 0
    try:
        for path in images:
            cancellation.check()
            if not isinstance(path, Path) or not path.is_absolute() or not path.is_file() or path.is_symlink():
                raise BackendError("无法读取公式转写的页面图片。")
            with path.open("rb") as fp:
                size = os.fstat(fp.fileno()).st_size
                total += size
                if size > MAX_IMAGE_BYTES or total > MAX_IMAGE_BATCH_BYTES:
                    raise BackendError("公式转写的页面图片过大。")
                if fp.read(8) != b"\x89PNG\r\n\x1a\n":
                    raise BackendError("公式转写的页面图片不是有效的 PNG。")
                if encode:
                    fp.seek(0)
                    data = fp.read(size + 1)
                    if len(data) != size:
                        raise BackendError("公式转写的页面图片发生变化。")
                    result.append(base64.b64encode(data).decode("ascii"))
                else:
                    result.append(str(path))
    except OSError:
        raise BackendError("无法读取公式转写的页面图片。") from None
    return result


def _stop_process_group(process: subprocess.Popen) -> None:
    """The child was started as its own session; terminate only that session group."""
    if os.name == "posix":
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=0.2)
        except subprocess.TimeoutExpired:
            pass
        # The leader may exit before a grandchild that ignored SIGTERM.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    else:
        process.kill()
    process.wait(timeout=2)


def _complete_lines(pending, chunk):
    """Yield complete byte lines even if a read split UTF-8 or an event envelope."""
    parts = chunk.split(b"\n")
    pending.extend(parts[0])
    if len(parts) > 1:
        yield bytes(pending)
        pending.clear()
        yield from parts[1:-1]
        pending.extend(parts[-1])


def _report_cli_event(provider, line):
    try:
        event = json.loads(line)
    except (ValueError, UnicodeError, RecursionError):
        return  # The final parser handles malformed output and provider errors.
    if not isinstance(event, dict):
        return
    kind = event.get("type")
    if provider == "codex":
        if kind == "turn.started":
            report_progress("processing")
            return
        item = event.get("item")
        if not isinstance(item, dict) or kind not in ("item.started", "item.updated", "item.completed"):
            return
        if item.get("type") == "reasoning":
            report_progress("thinking")
        elif item.get("type") == "agent_message":
            report_progress("generating")
        else:
            return
        if kind == "item.completed":
            report_progress("waiting")
    elif kind == "stream_event" and isinstance(event.get("event"), dict):
        raw = event["event"]
        if raw.get("type") == "message_start":
            report_progress("processing")
        elif raw.get("type") == "content_block_start":
            block = raw.get("content_block")
            if not isinstance(block, dict):
                return
            if block.get("type") in ("thinking", "redacted_thinking"):
                report_progress("thinking")
            elif block.get("type") == "text" or (block.get("type") == "tool_use" and block.get("name") == "StructuredOutput"):
                report_progress("generating")
        elif raw.get("type") == "content_block_delta" and isinstance(raw.get("delta"), dict):
            if raw["delta"].get("type") == "thinking_delta":
                report_progress("thinking")
            elif raw["delta"].get("type") == "text_delta":
                report_progress("generating")
        elif raw.get("type") == "content_block_stop":
            report_progress("waiting")


def _read_cli_output(process, stderr, timeout, cancellation, event_provider):
    output = bytearray()
    pending = bytearray()
    limit = MAX_STREAM_BYTES if event_provider else MAX_OUTPUT_BYTES
    deadline = time.monotonic() + timeout
    with process.stdout as stdout, selectors.DefaultSelector() as reader:
        reader.register(stdout, selectors.EVENT_READ)
        while True:
            cancellation.check()
            if os.fstat(stderr.fileno()).st_size > MAX_OUTPUT_BYTES:
                raise BackendError("命令行模型的输出过长，已停止本轮；请缩小讲解范围后重试。")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise BackendError(TIMEOUT_MESSAGE)
            interval = min(remaining, 0.1)
            if reader.get_map():
                if reader.select(interval):
                    chunk = os.read(stdout.fileno(), min(65_536, limit + 1 - len(output)))
                    if chunk:
                        output.extend(chunk)
                        if len(output) > limit:
                            raise BackendError("命令行模型的输出过长，已停止本轮；请缩小讲解范围后重试。")
                        if event_provider:
                            for line in _complete_lines(pending, chunk):
                                _report_cli_event(event_provider, line)
                        continue
                    reader.unregister(stdout)
            else:
                try:
                    process.wait(timeout=interval)
                except subprocess.TimeoutExpired:
                    continue
            if process.poll() is not None and (not reader.get_map() or not reader.select(0)):
                break
    cancellation.check()
    if event_provider and pending:
        _report_cli_event(event_provider, pending)
    return bytes(output)


def _run_cli(command: list[str], prompt: str, cwd: Path, timeout: float) -> bytes:
    if os.name != "posix":
        # Windows requires a Job Object for reliable descendant cleanup.
        raise BackendError("命令行模型后端目前需要 macOS 或 Linux；Windows 请切换到 API 后端。")
    process = None
    cancellation = getattr(_TASK_CONTEXT, "cancellation", None) or TaskCancellation()
    try:
        provider = getattr(_TASK_CONTEXT, "provider", None)
        env_keys = _CLI_ENV_KEYS | _PROVIDER_ENV_KEYS.get(provider, set())
        with tempfile.TemporaryFile() as stdin, tempfile.TemporaryFile() as stderr:
            stdin.write(prompt.encode("utf-8"))
            stdin.seek(0)
            process = cancellation.start_process(
                command, stdin=stdin, stdout=subprocess.PIPE, stderr=stderr,
                cwd=cwd, shell=False, start_new_session=True,
                env={key: value for key, value in os.environ.items() if key in env_keys},
            )
            is_request = "--json-schema" in command or "--output-schema" in command
            image_input = "--input-format" in command or "--image" in command
            if is_request:
                report_progress("waiting")
            streaming = is_request and ("stream-json" in command or "--json" in command)
            observer = provider if streaming and (image_input or getattr(_TASK_CONTEXT, "progress", None)) else None
            output = _read_cli_output(process, stderr, timeout, cancellation, observer)
            if process.returncode != 0:
                stderr.seek(0)
                diagnostic = stderr.read(16_384)
                if is_request:
                    # Classify only terminal error envelopes. Ordinary generated
                    # content can contain unrelated diagnostic words/numbers.
                    candidates = reversed(output[-65_536:].splitlines()) if streaming else (output,)
                    for line in candidates:
                        try:
                            event = _json_object(line)
                        except BackendError:
                            continue
                        claude_error = (provider == "claude" and event.get("type") == "result"
                                        and event.get("subtype", "success") != "success")
                        if claude_error or event.get("type") in ("error", "turn.failed") or event.get("is_error"):
                            details = _cli_error_diagnostic(event).strip()
                            if details:
                                diagnostic = details
                            break
                else:
                    diagnostic += b"\n" + output[-48_000:]
                if image_input:
                    _check_image_error(diagnostic)
                raise BackendError(_cli_failure(diagnostic))
            return output
    except (OSError, ValueError, UnicodeError):
        cancellation.check()
        raise BackendError("无法启动模型命令行程序，请检查是否已安装，以及本机配置中的程序路径。") from None
    finally:
        if process is not None:
            try:
                cancellation.finish(process)
            except (OSError, subprocess.SubprocessError):
                raise BackendError("模型进程未能完全退出，请关闭启动窗口后重新打开。") from None


class CLIBackend:
    def __init__(self, config: Config, name: str):
        self.config = config
        self.name = name
        self.settings = getattr(config, name)
        self.cancelled = threading.Event()
        self._scope_lock = threading.Lock()
        self._scopes = {}

    def close(self):
        _close_backend(self)

    def _run_cli(self, command, prompt, cwd, timeout):
        with _backend_scope(self):
            previous = getattr(_TASK_CONTEXT, "provider", None)
            _TASK_CONTEXT.provider = self.name
            try:
                return _run_cli(command, prompt, cwd, timeout)
            finally:
                _TASK_CONTEXT.provider = previous

    def generate(self, prompt: str, schema: dict) -> dict:
        with _backend_scope(self):
            return self._generate(prompt, schema)

    def generate_images(self, prompt: str, schema: dict, images: list[Path]) -> dict:
        with _backend_scope(self) as cancellation:
            attachments = _page_images(images, encode=self.name == "claude", cancellation=cancellation)
            return self._generate(prompt, schema, attachments)

    def _generate(self, prompt: str, schema: dict, attachments=None) -> dict:
        report_progress("starting")
        _check_input(prompt, schema)
        executable = shutil.which(self.settings.executable)
        if not executable:
            name = "Claude Code" if self.name == "claude" else "Codex"
            raise BackendError(f"未找到 {name} 命令行程序，请先安装并在本机登录，或切换到其他后端。")
        deadline = time.monotonic() + self.config.timeout_seconds
        try:
            with tempfile.TemporaryDirectory(prefix="paperread-model-") as directory:
                root = Path(directory)
                cwd = root / "work"
                cwd.mkdir()
                def probe(arguments):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise BackendError(TIMEOUT_MESSAGE)
                    return self._run_cli([executable, *arguments], "", cwd, min(10, remaining))
                claude_stream = False
                if self.name == "claude":
                    help_text = probe(["--help"])
                    if attachments and not all(flag in help_text for flag in
                                               (b"--input-format", b"--output-format", b"stream-json", b"--verbose")):
                        raise UnsupportedImageInput("当前 Claude Code 版本不支持所需的图片输入格式。")
                    required = (b"--tools", b"--safe-mode", b"--strict-mcp-config", b"--json-schema",
                                b"--disable-slash-commands", b"--no-session-persistence", b"--effort")
                    if not all(flag in help_text for flag in required):
                        raise BackendError("Claude Code 版本太旧，缺少所需的隔离或推理强度参数；请更新后重试。")
                    partial = bool(getattr(_TASK_CONTEXT, "progress", None)) and all(
                        flag in help_text for flag in (b"stream-json", b"--verbose", b"--include-partial-messages"))
                    claude_stream = partial or bool(attachments)
                    command = self._claude_command(executable, schema, streaming=claude_stream, partial=partial)
                    if attachments:
                        command.extend(["--input-format", "stream-json"])
                        content = [{"type": "text", "text": prompt}]
                        content.extend({"type": "image", "source": {
                            "type": "base64", "media_type": "image/png", "data": image,
                        }} for image in attachments)
                        prompt = json.dumps({"type": "user", "message": {"role": "user", "content": content},
                                             "parent_tool_use_id": None}, ensure_ascii=False) + "\n"
                else:
                    help_text = probe(["exec", "--help"])
                    if attachments and b"--image" not in help_text:
                        raise UnsupportedImageInput("当前 Codex 版本缺少传入页面图片的参数。")
                    required = (b"--ignore-user-config", b"--ignore-rules", b"--ephemeral", b"--output-schema")
                    if not all(flag in help_text for flag in required):
                        raise BackendError("Codex 版本太旧，缺少所需的隔离参数；请更新后重试。")
                    schema_path = root / "schema.json"
                    schema_path.write_text(json.dumps(schema), encoding="utf-8")
                    command = self._codex_command(executable, schema_path)
                    if attachments:
                        # A following option terminates clap's variadic --image before the stdin '-'.
                        image_args = []
                        for index, path in enumerate(attachments):
                            if "," in path:
                                # Codex splits commas, even inside a single argv value.
                                alias = root / f"page-{index + 1}.png"
                                alias.symlink_to(path)
                                path = os.path.relpath(alias, cwd)
                            image_args.extend(["--image", path])
                        command[2:2] = image_args
                    overrides = [part for index, argument in enumerate(command) if argument == "-c"
                                 for part in command[index:index + 2]]
                    feature_output = probe([*overrides, "features", "list"])
                    features = {line.split()[0]: line.split()[-1] for line in feature_output.splitlines() if line.split()}
                    required_features = {part.split("=")[0].split(".", 1)[1].encode()
                                         for part in overrides if part.startswith("features.")}
                    if any(features.get(name) != b"false" for name in required_features):
                        raise BackendError("Codex 缺少所需的工具禁用功能，或被本机策略强制开启；请更新 Codex 或检查本机策略。")
                if self.settings.model:
                    command.extend(["--model", self.settings.model])
                if self.name == "codex":
                    command.append("-")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise BackendError(TIMEOUT_MESSAGE)
                output = self._run_cli(command, prompt, cwd, remaining)
                report_progress("validating")
                return self._parse_output(output, claude_stream=claude_stream, image_input=bool(attachments))
        except OSError:
            raise BackendError("无法创建模型的临时工作目录，请检查本机磁盘空间和临时目录权限。") from None

    @staticmethod
    def _claude_command(executable: str, schema: dict, streaming=False, partial=False) -> list[str]:
        # Safe mode disables executable customizations while preserving Claude's
        # existing authentication/model setup. An empty --setting-sources also
        # removes apiKeyHelper and incorrectly makes an authenticated CLI fail.
        return [
            executable, "--print", "--output-format", "stream-json" if streaming else "json",
            *(["--verbose"] if streaming else []),
            *(["--include-partial-messages"] if partial else []),
            "--json-schema", json.dumps(schema),
            "--tools", "", "--safe-mode", "--disable-slash-commands", "--no-session-persistence",
            "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
            "--permission-mode", "dontAsk", "--no-chrome",
            "--effort", CLI_REASONING_EFFORT,
        ]

    @staticmethod
    def _codex_command(executable: str, schema_path: Path) -> list[str]:
        # read-only alone still permits reading user files. Disable the tool
        # surfaces separately, and ignore customization/rules from user config.
        overrides = {
            "model_reasoning_effort": json.dumps(CLI_REASONING_EFFORT),
            "approval_policy": '"never"', "web_search": '"disabled"',
            "features.shell_tool": "false", "features.view_image": "false",
            "features.shell_snapshot": "false", "features.code_mode": "false",
            "features.code_mode_host": "false", "features.code_mode_only": "false",
            "features.browser_use": "false", "features.browser_use_external": "false",
            "features.browser_use_full_cdp_access": "false", "features.in_app_browser": "false",
            "features.computer_use": "false", "features.image_generation": "false",
            "features.apps": "false", "features.plugins": "false",
            "features.remote_plugin": "false", "features.recommended_plugins": "false",
            "features.enable_mcp_apps": "false",
            "features.multi_agent": "false", "features.multi_agent_v2": "false",
            "features.hooks": "false", "features.memories": "false",
            "features.skill_search": "false", "features.skill_mcp_dependency_install": "false",
            "features.request_permissions_tool": "false", "skills.bundled.enabled": "false",
            "skills.include_instructions": "false", "project_doc_max_bytes": "0",
            "mcp_servers": "{}", "history.persistence": '"none"',
        }
        command = [executable, "exec", "--ignore-user-config", "--ignore-rules", "--ephemeral",
                   "--skip-git-repo-check", "--sandbox", "read-only", "--color", "never",
                   "--json", "--output-schema", str(schema_path)]
        for key, value in overrides.items():
            command.extend(["-c", f"{key}={value}"])
        return command

    def _parse_output(self, output: bytes, claude_stream=False, image_input=False) -> dict:
        if self.name == "claude":
            if claude_stream:
                response = None
                for line in output.splitlines():
                    if line.strip():
                        event = _json_object(line)
                        if event.get("type") == "result":
                            if len(line) > MAX_OUTPUT_BYTES:
                                raise BackendError("Claude Code 返回的结构化结果过长，请缩小讲解范围后重试。")
                            response = event
                if response is None:
                    raise BackendError("Claude Code 未返回完整的结构化讲解，请重试或更换模型。")
            else:
                response = _json_object(output)
            if response.get("is_error") or response.get("subtype", "success") != "success":
                diagnostic = _cli_error_diagnostic(response)
                if image_input:
                    _check_image_error(diagnostic)
                raise BackendError(_cli_failure(diagnostic, "Claude Code"))
            result = response.get("structured_output")
            if isinstance(result, dict):
                return result
            if isinstance(response.get("result"), str):
                return _json_object(response["result"], model_output=True)
            if result is not None:
                raise InvalidModelOutput("模型返回的内容不是 JSON 对象，请重试或更换模型。")
            raise BackendError("Claude Code 未返回完整的结构化讲解，请重试或更换模型。")
        result = None
        completed = False
        try:
            for line in output.splitlines():
                if not line.strip():
                    continue
                event = _json_object(line)
                if event.get("type") in ("error", "turn.failed"):
                    diagnostic = _cli_error_diagnostic(event)
                    if image_input:
                        _check_image_error(diagnostic)
                    raise BackendError(_cli_failure(diagnostic, "Codex"))
                if event.get("type") == "turn.completed":
                    completed = True
                item = event.get("item", {})
                if (event.get("type") == "item.completed" and isinstance(item, dict)
                        and item.get("type") == "agent_message" and isinstance(item.get("text"), str)):
                    result = item["text"]
        except (TypeError, ValueError):
            raise BackendError("Codex 返回的事件格式不正确，请更新后重试或更换模型。") from None
        if result is None or not completed:
            raise BackendError("Codex 未返回完整的结构化讲解，请重试或更换模型。")
        if len(result.encode("utf-8", errors="surrogatepass")) > MAX_OUTPUT_BYTES:
            raise BackendError("Codex 返回的结构化结果过长，请缩小讲解范围后重试。")
        return _json_object(result, model_output=True)


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never resend the Authorization header or paper text at a redirected URL.
        return None


def _shutdown_socket(sock):
    if sock is not None:
        try:
            # Wake blocked HTTP reads before buffered readers are closed by the
            # worker itself. Use the base socket operation for TLS too: changing
            # SSLSocket._sslobj or closing its fd while a handshake is running
            # can race that worker. Shutdown disconnects the peer immediately.
            socket.socket.shutdown(sock, socket.SHUT_RDWR)
        except OSError:
            # An unconnected socket cannot be shut down; close a pending connect.
            sock.close()


def _shutdown_response(response):
    raw = getattr(getattr(response, "fp", None), "raw", None)
    _shutdown_socket(getattr(raw, "_sock", None))


class _CancellableConnection:
    """Expose connecting/header-reading sockets before urllib returns a body."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._task = getattr(_TASK_CONTEXT, "cancellation", None)
        self._connecting_socket = None
        self._create_connection = self._connect_socket
        if self._task is not None:
            self._task.register(self, self._abort)

    def _abort(self):
        _shutdown_socket(self.sock)
        if self._connecting_socket is not self.sock:
            _shutdown_socket(self._connecting_socket)

    def _connect_socket(self, address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None):
        last_error = None
        for family, kind, proto, _, target in socket.getaddrinfo(*address, 0, socket.SOCK_STREAM):
            sock = socket.socket(family, kind, proto)
            try:
                if self._task is not None:
                    with self._task._lock:
                        self._task.check()
                        self._connecting_socket = sock
                if timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                    sock.settimeout(timeout)
                if source_address:
                    sock.bind(source_address)
                sock.connect(target)
                if self._task is not None:
                    self._task.check()
                return sock
            except OSError as exc:
                last_error = exc
                sock.close()
                if self._task is not None:
                    self._task.check()
            except BaseException:
                sock.close()
                raise
        if last_error is not None:
            raise last_error
        raise OSError("No connection address")


class _CancellableHTTPConnection(_CancellableConnection, http.client.HTTPConnection):
    pass


class _CancellableHTTPSConnection(_CancellableConnection, http.client.HTTPSConnection):
    def connect(self):
        # Publish the TLS socket before the handshake, which may itself stall.
        http.client.HTTPConnection.connect(self)
        hostname = self._tunnel_host or self.host
        if self._task is None:
            self.sock = self._context.wrap_socket(self.sock, server_hostname=hostname)
            return
        with self._task._lock:
            self._task.check()
            self.sock = self._context.wrap_socket(self.sock, server_hostname=hostname, do_handshake_on_connect=False)
            # HTTPConnection may transfer ownership to a response and clear
            # self.sock; keep the actual TLS socket reachable during handoff.
            self._connecting_socket = self.sock
        self.sock.do_handshake()
        self._task.check()


class _CancellableHandler:
    def _open(self, connection_class, req, **kwargs):
        connection = None
        def factory(*args, **connection_kwargs):
            nonlocal connection
            connection = connection_class(*args, **connection_kwargs)
            return connection
        try:
            response = self.do_open(factory, req, **kwargs)
            if connection._task is not None:
                try:
                    # Register the body before discarding its connection, so
                    # cancellation cannot slip between those ownership steps.
                    connection._task.register(response, lambda: _shutdown_response(response))
                except BaseException:
                    response.close()
                    raise
            return response
        finally:
            if connection is not None and connection._task is not None:
                connection._task.discard(connection)


class _CancellableHTTPHandler(_CancellableHandler, request.HTTPHandler):
    def http_open(self, req):
        return self._open(_CancellableHTTPConnection, req)


class _CancellableHTTPSHandler(_CancellableHandler, request.HTTPSHandler):
    def https_open(self, req):
        return self._open(_CancellableHTTPSConnection, req, context=self._context)


def _api_https_handler():
    # Some python.org macOS installations have no OpenSSL trust paths.
    if sys.platform == "darwin" and "SSL_CERT_FILE" not in os.environ and "SSL_CERT_DIR" not in os.environ:
        paths = ssl.get_default_verify_paths()
        if not (paths.cafile or paths.capath) and Path("/etc/ssl/cert.pem").is_file():
            context = ssl.create_default_context(cafile="/etc/ssl/cert.pem")
            return _CancellableHTTPSHandler(context=context)
    return _CancellableHTTPSHandler()


def _api_failure(code):
    if code in (401, 403):
        return f"API 认证失败或没有访问权限（HTTP {code}），请检查本机配置中的 API 密钥和账号权限。"
    if code in (400, 404, 422):
        return (f"API 请求未被接受（HTTP {code}）；模型名可能不对，请检查模型、API 地址、响应格式，"
                f"以及模型是否支持固定的 {API_REASONING_EFFORT} reasoning_effort。")
    if code in (408, 504):
        return TIMEOUT_MESSAGE
    if code == 429:
        return "API 请求过于频繁或额度不足（HTTP 429），请稍后重试并检查账号额度。"
    if 300 <= code <= 399:
        return "API 地址发生跳转，已停止发送；请在本机配置中填写最终的 API 地址后重试。"
    return f"模型 API 暂时无法完成请求（HTTP {code}），请稍后重试或更换后端。"


_API_REFUSAL_MESSAGE = "模型拒绝回答本轮问题。可以调整提问后重试。"


def _check_api_completion(reason, refusal):
    if reason == "content_filter":
        raise BackendError("模型 API 报告本轮输出触发了内容过滤。可以调整提问后重试。")
    if refusal or reason == "refusal":
        raise BackendError(_API_REFUSAL_MESSAGE)
    if reason in (None, "stop"):
        return
    if reason in ("length", "max_tokens"):
        raise BackendError("模型 API 报告已达到输出长度上限，本轮讲解未完成。可缩小提问范围，或在本机 "
                           "config.json 的 api.max_completion_tokens_by_model 中为当前模型设置更高的上限。")
    if reason in ("tool_calls", "function_call"):
        raise BackendError("模型请求了工具调用。请选择支持直接返回 JSON 讲解的模型。")
    raise BackendError("模型 API 返回了无法识别的结束原因，请检查 API 兼容性或更换模型。")


class APIBackend:
    def __init__(self, config: Config):
        self.config = config
        self.settings = config.api
        self.opener = request.build_opener(_NoRedirect(), _CancellableHTTPHandler(), _api_https_handler())
        self.cancelled = threading.Event()
        self._scope_lock = threading.Lock()
        self._scopes = {}
        self._response_lock = threading.Lock()
        self._responses = set()

    def close(self):
        _close_backend(self)

    def generate(self, prompt: str, schema: dict) -> dict:
        with _backend_scope(self) as cancellation:
            return self._generate(prompt, schema, cancellation)

    def generate_images(self, prompt: str, schema: dict, images: list[Path]) -> dict:
        with _backend_scope(self) as cancellation:
            attachments = _page_images(images, encode=True, cancellation=cancellation)
            return self._generate(prompt, schema, cancellation, attachments)

    def _generate(self, prompt: str, schema: dict, cancellation: TaskCancellation, attachments=None) -> dict:
        report_progress("starting")
        _check_input(prompt, schema)
        settings = self.settings
        if not settings.connection_configured or not settings.model:
            raise BackendError("请先在本机 config.json 中填写 API 的 base_url、model 和 api_key，再重试。")
        response_format = {"type": settings.response_format}
        if settings.response_format == "json_schema":
            response_format["json_schema"] = {"name": "paperread_response", "strict": True, "schema": schema}
        content = prompt
        image_input = bool(attachments)
        if image_input:
            content = [{"type": "text", "text": prompt}]
            for image in attachments:
                content.append({"type": "image_url", "image_url": {"url": "data:image/png;base64," + image}})
        payload = {
            "model": settings.model,
            "messages": [
                {"role": "system", "content": "Return only a JSON object matching this JSON Schema: " + json.dumps(schema)},
                {"role": "user", "content": content},
            ],
            "response_format": response_format,
            "reasoning_effort": API_REASONING_EFFORT,
            "stream": bool(getattr(_TASK_CONTEXT, "progress", None)),
        }
        limit = settings.max_completion_tokens_by_model.get(settings.model)
        if limit is not None:
            payload["max_completion_tokens"] = limit
        headers = {
            "Content-Type": "application/json",
            "User-Agent": f"PaperRead/{__version__} (Python-urllib/{sys.version_info.major}.{sys.version_info.minor})",
        }
        if settings.api_key:
            headers["Authorization"] = "Bearer " + settings.api_key
        endpoint = settings.base_url.rstrip("/") + "/chat/completions"
        deadline = time.monotonic() + self.config.timeout_seconds
        attempt = 0
        while True:
            cancellation.check()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise BackendError(TIMEOUT_MESSAGE)
            headers["Accept"] = "text/event-stream, application/json" if payload["stream"] else "application/json"
            req = request.Request(endpoint, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
            try:
                report_progress("waiting")
                with self.opener.open(req, timeout=remaining) as response:
                    cancellation.register(response, lambda: _shutdown_response(response))
                    with self._response_lock:
                        self._responses.add(response)
                    try:
                        response_type = getattr(response, "headers", {}).get("Content-Type", "").split(";")[0].strip().lower()
                        if response_type == "text/event-stream":
                            try:
                                chunks = self._response_chunks(response, deadline, MAX_STREAM_BYTES)
                                content = self._stream_content(chunks, image_input=image_input)
                            except (OSError, http.client.HTTPException) as exc:
                                cancellation.check()
                                message = TIMEOUT_MESSAGE if isinstance(exc, TimeoutError) else "模型 API 的响应流已中断，请重试。"
                                raise BackendError(message) from None
                            cancellation.check()
                            report_progress("validating")
                            return _json_object(content, model_output=True)
                        output = self._read_response(response, deadline)
                    finally:
                        cancellation.discard(response)
                        with self._response_lock:
                            self._responses.discard(response)
                cancellation.check()
                report_progress("validating")
                return self._parse_response(_json_object(output), image_input=image_input)
            except error.HTTPError as exc:
                code = exc.code
                try:
                    unsupported_stream = False
                    if code in (400, 422) and (image_input or payload["stream"]):
                        unsupported_stream = self._stream_unsupported(exc, deadline, image_input=image_input)
                finally:
                    cancellation.discard(exc.fp)
                    exc.close()
                    cancellation.check()
                if payload["stream"] and unsupported_stream:
                    payload["stream"] = False
                    continue
                retryable = code in (408, 429) or 500 <= code <= 599
                message = _api_failure(code)
            except (error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
                cancellation.check()
                retryable = True
                reason = getattr(exc, "reason", exc)
                message = (TIMEOUT_MESSAGE if isinstance(reason, TimeoutError) else
                           "无法连接模型 API，请检查本机网络、代理和 API 地址后重试。")
            except (ValueError, UnicodeError, RecursionError):
                cancellation.check()
                raise BackendError("模型 API 返回的内容格式不正确，请重试或检查响应格式配置。") from None
            if not retryable or attempt >= self.config.max_retries:
                raise BackendError(message) from None
            delay = min(0.25 * (2 ** attempt), max(0, deadline - time.monotonic()))
            attempt += 1
            cancellation.event.wait(delay)

    @classmethod
    def _stream_unsupported(cls, response, deadline, image_input=False):
        # Compatibility fallback only on an explicit refusal of the stream
        # option. Never repeat a generation that started delivering events.
        try:
            details = _json_object(b"".join(cls._response_chunks(response.fp, deadline, 8192))).get("error")
        except TimeoutError:
            raise BackendError(TIMEOUT_MESSAGE) from None
        except (OSError, BackendError, http.client.HTTPException):
            if time.monotonic() >= deadline:
                raise BackendError(TIMEOUT_MESSAGE) from None
            return False
        if not isinstance(details, dict):
            return False
        if image_input:
            _check_image_error(_cli_error_diagnostic(details))
        message = details.get("message")
        if details.get("param") == "stream":
            return True
        if not isinstance(message, str):
            return False
        # Match an explicit statement about the stream option. In particular,
        # an "upstream model not supported" error is unrelated to streaming.
        return bool(re.search(
            r"""\bstream(?:ing)?\b["'`]?(?:\s+(?:option|mode|parameter|responses?))?\s+"""
            r"(?:(?:is|are)\s+)?(?:not supported|unsupported|not allowed|must be (?:set to )?false)\b"
            r"""|\b(?:does not support|unsupported(?: parameter:?| option:?)?)\s+["'`]?stream(?:ing)?\b""",
            message, re.IGNORECASE,
        ))

    @staticmethod
    def _read_response(response, deadline: float) -> bytes:
        return b"".join(APIBackend._response_chunks(response, deadline, MAX_OUTPUT_BYTES))

    @staticmethod
    def _response_chunks(response, deadline, limit):
        length = 0
        # HTTPResponse.read1 returns after one underlying read, allowing a
        # deadline check even when a peer slowly trickles out response bytes.
        read = getattr(response, "read1", response.read)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise BackendError(TIMEOUT_MESSAGE)
            # urllib does not expose a public way to reduce the read timeout;
            # tighten it when using its standard HTTPResponse socket wrapper.
            raw = getattr(getattr(response, "fp", None), "raw", None)
            sock = getattr(raw, "_sock", None)
            if sock is not None:
                sock.settimeout(remaining)
            chunk = read(min(65_536, limit + 1 - length))
            if not chunk:
                return
            length += len(chunk)
            if length > limit:
                raise BackendError("API 返回的内容过长，已停止本轮；请缩小讲解范围后重试。")
            yield chunk

    @staticmethod
    def _sse_data(chunks):
        pending = bytearray()
        fields = []
        for chunk in chunks:
            for line in _complete_lines(pending, chunk):
                line = line.removesuffix(b"\r")
                if not line and fields:
                    yield b"\n".join(fields)
                    fields.clear()
                elif line.startswith(b"data:"):
                    fields.append(line[5:].removeprefix(b" "))

    @classmethod
    def _stream_content(cls, chunks, image_input=False):
        parts = []
        output_size = 0
        finished = False
        for data in cls._sse_data(chunks):
            if data.strip() == b"[DONE]":
                break
            event = _json_object(data)
            if image_input and "error" in event:
                _check_image_error(_cli_error_diagnostic(event))
            choices = event.get("choices")
            if "error" in event or not isinstance(choices, list):
                raise BackendError("模型 API 返回的响应流不完整，请重试或检查 API 兼容性。")
            for choice in choices:
                if not isinstance(choice, dict) or choice.get("index", 0) != 0:
                    continue
                if finished:
                    raise BackendError("模型 API 在结束后返回了额外内容，请检查 API 兼容性。")
                delta = choice.get("delta")
                if not isinstance(delta, dict):
                    raise BackendError("模型 API 返回的流事件格式不正确，请检查 API 兼容性。")
                _check_api_completion(choice.get("finish_reason"), delta.get("refusal"))
                if any(isinstance(delta.get(key), str) and delta[key] for key in ("reasoning_content", "reasoning")):
                    report_progress("thinking")
                content = delta.get("content")
                if content is not None:
                    content = cls._answer_text(content)
                if content:
                    report_progress("generating")
                    output_size += len(content.encode("utf-8"))
                    if output_size > MAX_OUTPUT_BYTES:
                        raise BackendError("API 返回的内容过长，已停止本轮；请缩小讲解范围后重试。")
                    parts.append(content)
                if choice.get("finish_reason") == "stop":
                    finished = True
        if not finished:
            raise BackendError("模型 API 未返回完整的讲解，请重试或更换模型。")
        return "".join(parts)

    @staticmethod
    def _answer_text(content):
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            texts = []
            for part in content:
                if not isinstance(part, dict):
                    break
                if part.get("type") == "refusal":
                    raise BackendError(_API_REFUSAL_MESSAGE)
                if part.get("type") == "text":
                    if not isinstance(part.get("text"), str):
                        break
                    texts.append(part["text"])
            else:
                return "".join(texts)
        raise BackendError("模型 API 未返回 JSON 文本，请检查响应格式配置或更换模型。")

    @staticmethod
    def _parse_response(response: dict, image_input=False) -> dict:
        if image_input and "error" in response:
            _check_image_error(_cli_error_diagnostic(response))
        try:
            choice = response["choices"][0]
            message = choice["message"]
            _check_api_completion(choice.get("finish_reason"), message.get("refusal"))
            return _json_object(APIBackend._answer_text(message["content"]), model_output=True)
        except (KeyError, IndexError, TypeError, AttributeError):
            raise BackendError("模型 API 返回的响应结构不正确，请检查 API 是否兼容或更换后端。") from None


def create_backend(config: Config):
    if config.backend == "api":
        return APIBackend(config)
    if config.backend in ("claude", "codex"):
        return CLIBackend(config, config.backend)
    raise BackendError("无法识别所选的模型后端，请重新选择。")
