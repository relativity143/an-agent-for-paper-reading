"""Safe settings views and atomic, local-only model settings changes."""

from contextlib import contextmanager
from dataclasses import replace
import json
import os
from pathlib import Path
import re
import tempfile
import time
from urllib.parse import unquote, urlsplit

from .backends import backend_summary
from .config import (Config, ConfigError, config_from_data, is_public_api_model, read_config,
                     validate_pdf_equations, validate_timeout)


def public_settings(config: Config, selected: str | None = None, *, running: Config | None = None) -> dict:
    """Expose only the agreed public fields; never serialize Config itself."""
    api_keys = (config.api.api_key, running.api.api_key if running else "")
    if running is not None:
        # Show the settings in use, while allowing suggestions to be edited locally.
        selected = running.backend
        config = replace(config, timeout_seconds=running.timeout_seconds, pdf_equations=running.pdf_equations)
        if selected in {"claude", "codex"}:
            cli = replace(getattr(config, selected), model=getattr(running, selected).model)
            config = replace(config, **{selected: cli})
        elif selected == "api":
            config = replace(config, api=replace(running.api, model_suggestions=config.api.model_suggestions))
    api_model = config.api.model if is_public_api_model(config.api.model, *api_keys) else ""
    summary = backend_summary(config)
    for backend in summary["backends"]:
        if backend["name"] == "api":
            backend["can_set_model"] = config.api.connection_configured
            backend["model"] = api_model or None
            backend["model_suggestions"] = [
                model for model in config.api.model_suggestions if is_public_api_model(model, *api_keys)
            ]
        else:
            cli = getattr(config, backend["name"])
            backend["model"] = _public_api_text(cli.model or "", *api_keys) or None
            backend["model_suggestions"] = [
                safe for model in cli.model_suggestions
                if (safe := _public_api_text(model, *api_keys))
            ]
    return {
        "backend": config.backend if selected is None else selected,
        "backends": summary["backends"],
        "timeout_seconds": config.timeout_seconds,
        "pdf_equations": config.pdf_equations,
        "api": {"base_url": _public_api_text(config.api.base_url, *api_keys),
                "model": api_model,
                "key_configured": bool(config.api.api_key)},
    }


def _public_api_text(value: str, *api_keys: str) -> str:
    # Model names can themselves be configured as local file paths, and some
    # providers put credentials in URL path segments. Neither belongs in HTTP.
    decoded = unquote(value)
    if (any(key and (key in value or key in decoded) for key in api_keys)
            or re.match(r"^(?:/|~[/\\]|[A-Za-z]:[/\\]|\\\\)", decoded)):
        return ""
    try:
        parsed = urlsplit(value)
        if parsed.username is not None or parsed.password is not None or parsed.scheme == "file":
            return ""
    except ValueError:
        return ""
    return value


@contextmanager
def _config_lock(home: Path, timeout: float = 10):
    """Coordinate cooperating processes using the same scheme as profile writes."""
    path = home / ".config.lock"
    try:
        home.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + timeout
        while True:
            try:
                descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                break
            except FileExistsError:
                if time.monotonic() >= deadline:
                    raise ConfigError("设置正在保存，请稍后重试。") from None
                time.sleep(0.05)
    except OSError:
        raise ConfigError("无法准备本机设置，请检查配置文件的访问权限。") from None
    try:
        try:
            with os.fdopen(descriptor, "w") as stream:
                stream.write(str(os.getpid()))
        except OSError:
            raise ConfigError("无法锁定本机设置，请稍后重试。") from None
        yield
    finally:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            # Replacement may already have succeeded; never report a failed
            # transaction after committing the file. A stale lock is bounded
            # by the next request's timeout and never contains configuration.
            pass


def _atomic_write(home: Path, raw: dict) -> None:
    temporary = None
    try:
        encoded = (json.dumps(raw, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8")
        if len(encoded) > 65_536:
            raise ConfigError("配置文件过大，无法保存设置。")
        with tempfile.NamedTemporaryFile(dir=home, prefix=".config.json.", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, home / "config.json")
    except (OSError, ValueError, UnicodeError, RecursionError):
        raise ConfigError("无法保存本机设置，请检查配置文件的内容和访问权限。") from None
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


@contextmanager
def prepare_settings_change(home: Path, changes: dict, current_backend: str | None = None):
    """Yield a candidate under lock; persist only if runtime preparation succeeds.

    Prepare any replacement backend inside this context, then publish it only
    after the context exits successfully. A transcription-only change leaves
    the persisted backend untouched and needs no installed model adapter.
    An omitted backend targets the currently running backend, including when a
    reader has independently edited the file since the application started.
    """
    if (not isinstance(changes, dict) or not changes
            or set(changes) - {"backend", "model", "timeout_seconds", "pdf_equations"}):
        raise ConfigError("请至少填写后端、模型、讲解时限或 PDF 公式转写开关之一。")
    changes = dict(changes)
    if "backend" in changes and changes["backend"] not in ("claude", "codex", "api"):
        raise ConfigError("请选择 Claude、Codex 或 API 后端。")
    if current_backend is not None and current_backend not in ("claude", "codex", "api"):
        raise ConfigError("请选择 Claude、Codex 或 API 后端。")
    if "timeout_seconds" in changes:
        validate_timeout(changes["timeout_seconds"])
    if "pdf_equations" in changes:
        validate_pdf_equations(changes["pdf_equations"])
    home = Path(home).expanduser().resolve()
    with _config_lock(home):
        try:
            raw = read_config(home)
            # Existing invalid known fields must not be repaired implicitly.
            existing = config_from_data(home, raw)
        except ConfigError:
            raise ConfigError("本机配置文件内容不合法，请修正后重试。") from None
        equations_only = changes.keys() == {"pdf_equations"}
        name = existing.backend if equations_only else changes.get("backend", current_backend or existing.backend)
        updated = dict(raw)
        if "backend" in changes or name != existing.backend:
            updated["backend"] = name
        if "model" in changes:
            if name == "api" and not is_public_api_model(changes["model"], existing.api.api_key):
                raise ConfigError("请填写有效的 API 模型 ID（最长 128 字符），例如 provider/model。")
            updated[name] = {**raw.get(name, {}), "model": changes["model"]}
        if "timeout_seconds" in changes:
            updated["timeout_seconds"] = changes["timeout_seconds"]
        if "pdf_equations" in changes:
            updated["pdf_equations"] = changes["pdf_equations"]
        candidate = config_from_data(home, updated)
        if not equations_only:
            selected = next(item for item in backend_summary(candidate)["backends"] if item["name"] == name)
            if not selected["available"]:
                if name == "api":
                    raise ConfigError("API 尚未在本机配置文件中填写完整。")
                label = "Claude" if name == "claude" else "Codex"
                raise ConfigError(f"没有找到 {label} 的命令行程序，请先安装后重试。")
        yield candidate
        _atomic_write(home, updated)


@contextmanager
def prepare_backend_change(home: Path, name: str):
    """Compatibility wrapper for existing backend-only callers."""
    with prepare_settings_change(home, {"backend": name}) as config:
        yield config


def write_backend(home: Path, name: str) -> Config:
    """Validate availability and preserve every other field while saving."""
    with prepare_backend_change(home, name) as config:
        pass
    return config
