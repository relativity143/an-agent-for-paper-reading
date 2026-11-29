"""User-visible details for two rejected model responses."""
import json
import os
import re
import stat

from .paper_material import QuoteValidationError
from .schema import FieldValidationError

_MAX_RECORDS = 50
_MAX_LINE_BYTES = 4096  # Two 300-character reasons, including JSON escaping.
_RULES = {
    "required field is missing": "缺少必填字段。",
    "unexpected field": "含有不支持的字段。",
    "unexpected field (only schema-defined fields are allowed)": "含有不支持的字段。",
    "must not be empty or whitespace": "内容不能为空或仅含空白。",
    "expected object": "须返回有效的 JSON 对象。",
    "expected array": "须返回数组。",
    "expected string": "须返回文字。",
    "PDF range exceeds page count or is reversed": "页码范围超过 PDF 总页数，或起止顺序有误。",
    "exceeds PDF page count": "页码超过 PDF 总页数。",
    "exceeds the PDF page count": "页码超过 PDF 总页数。",
}


def _location_page(field, raw):
    """Look up a location on a validated schema path without displaying any source strings."""
    value, previous = raw, None
    for part in re.findall(r"[a-z_]+|[0-9]+", field)[1:]:
        if part.isdigit() and isinstance(value, list) and int(part) < len(value):
            value = value[int(part)]
        elif isinstance(value, dict):
            value = value.get(part)
        else:
            break
        if (part == "where" or previous == "highlights") and isinstance(value, dict):
            return value.get("page")
        previous = part
    return None


def validation_reason(error, raw=None, *, pdf=False):
    if isinstance(error, QuoteValidationError):
        return str(error)
    if isinstance(error, FieldValidationError):
        rule = _RULES.get(error.rule, error.rule)
        page = error.page
        if page is None and pdf:
            page = _location_page(error.field, raw)
        location = f"（PDF 第 {page} 页）" if type(page) is int and 0 < page <= 10**9 else ""
        return f"{error.field}{location}：{rule}"
    # ValueError can also originate from libraries and include the offending input.
    return "模型输出未通过字段或原文定位校验。"


def validation_detail(reasons):
    return {"reasons": [f"第 {index} 次：{reason}"[:300] for index, reason in enumerate(reasons, 1)]}


def write_diagnostic(directory, detail, core):
    """Append one logical record and atomically retain the newest 50 per paper."""
    path = directory / "diagnostics.jsonl"
    record = json.dumps(detail, ensure_ascii=False).encode("utf-8")
    try:
        with core.file_lock(directory / ".diagnostics.lock", timeout=2):
            if path.is_symlink():
                return
            retained = []
            try:
                fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
            except FileNotFoundError:
                pass
            else:
                with os.fdopen(fd, "rb") as stream:
                    status = os.fstat(stream.fileno())
                    if not stat.S_ISREG(status.st_mode):
                        return
                    start = max(0, status.st_size - _MAX_RECORDS * _MAX_LINE_BYTES)
                    stream.seek(start)
                    tail = stream.read(_MAX_RECORDS * _MAX_LINE_BYTES)
                    lines = tail.split(b"\n")
                    if start:
                        lines = lines[1:]  # The first line may start mid-record.
                    retained = [line for line in lines if line][-(_MAX_RECORDS - 1):]
            core.atomic_write(path, b"\n".join([*retained, record, b""]))
    except (OSError, core.PaperError):
        # Disk errors or a busy lock must never mask the original validation failure.
        pass
