"""Pure display-receipt projections for the per-paper M5 stages.

Inputs are validated stage objects. The service owns acknowledgement, persistence,
record snapshots and retry deduplication; these helpers never read a file, profile,
log, clock or model. Legacy field logs describe verified sources only, so citation
context stays in explanation history instead of being promoted to a checked source.
"""

from html import escape
from urllib.parse import urlparse

from . import records


_STATUS_LABELS = {
    "known": "确认懂了", "explained": "讲过", "unsure": "仍不确定", "untaught": "未讲",
}


def _cell(value):
    if value is None:
        return "—"
    # Entities keep even a pipe preceded by a LaTeX backslash in one table cell.
    value = escape(str(value), quote=False).replace("|", "&#124;")
    return value.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br>")


def glossary_markdown(value, *, title=None, generated_at=None):
    """Render the entire glossary snapshot without consulting live concept state.

    The service supplies paper metadata and its receipt timestamp. Omitting either
    remains deterministic; this helper does not invent a paper title or read time.
    """
    paper = str(value["paper"])
    title = title or value.get("title") or paper
    heading = _cell(" ".join(str(title).split()))
    if title != paper:
        heading += "（" + _cell(paper) + "）"
    snapshot = "状态是生成时的快照，以本篇概念记录为准。"
    if generated_at is not None:
        snapshot = "生成于 " + _cell(str(generated_at).split("T", 1)[0]) + "。" + snapshot
    columns = [("term", "术语或符号"), ("meaning", "本文中的意思"),
               ("first_seen", "首次出现"), ("explained_at", "讲过的位置")]
    # Older pending recaps still render the five-column snapshot they generated.
    if not value["glossary"] or any("definition" in item for item in value["glossary"]):
        columns.insert(1, ("definition", "定义"))
    headings = [label for _, label in columns] + ["状态"]
    lines = ["# 术语表：" + heading, "", snapshot, "",
             "| " + " | ".join(headings) + " |", "| " + " | ".join(["---"] * len(headings)) + " |"]
    for item in value["glossary"]:
        cells = [item.get(key) for key, _ in columns] + [_STATUS_LABELS[item["status"]]]
        lines.append("| " + " | ".join(_cell(cell) for cell in cells) + " |")
    return "\n".join(lines) + "\n"


def _unique(names):
    result, seen = [], set()
    for name in names:
        key = name.strip().casefold()
        if key not in seen:
            result.append(name.strip())
            seen.add(key)
    return result


def _source_link(value):
    try:
        parsed = urlparse(value.strip()) if isinstance(value, str) else None
        return bool(parsed is not None and parsed.scheme in {"http", "https"}
                    and parsed.hostname and not any(char.isspace() for char in value.strip()))
    except ValueError:
        return False


def log_entry(value):
    """Project an M5 object to a legacy-compatible log entry, or no legacy log.

    A directory has not taught a segment. A citation-only or empty reading list
    has no verified source. Both still receive normal persisted display receipts
    and explanation history, but cannot truthfully satisfy the legacy log format.
    Timestamps are supplied by Store.log_add, never by this pure projection.
    """
    kind = value["type"]
    base = {"explanation_id": value["id"], "where": None, "feedback": None}
    if kind == "recap":
        covered = [point for step in value["steps"] for point in step["covered"]]
        covered.extend(value["off_route"])
        return dict(base, type="recap", next=value["next"],
                    covered=_unique(name for point in covered for name in point["foundations"]),
                    terms=[item["term"] for item in value["glossary"]])
    if kind == "deep_outline":
        return None
    if kind == "deep":
        return dict(base, type="deep", where=value["range"], segment=value["section"],
                    quote=value["where"].get("quote") or "",
                    explained=records.taught_names(value),
                    uses=_unique(item["name"] for item in value["foundations"] if item["taught"] is False),
                    unexpanded_terms=list(value["unexpanded"]))
    if kind in {"position", "next_reading"}:
        items = []
        for item in value["items"]:
            if item["checked"] not in {"abstract", "fulltext"} or not _source_link(item["url"]):
                continue
            role = item["role"] if kind == "position" else item["kind"]
            entry = {"label": item["ref"], "title": item["name"],
                     "role": "foundational" if role == "foundation" else role,
                     "checked": item["checked"], "link": item["url"]}
            if kind == "next_reading":
                entry["missing"] = list(item["missing"])
            items.append(entry)
        if not items:
            return None
        return dict(base, type="field", kind="position" if kind == "position" else "next", items=items)
    raise ValueError("不是可记录的读后阶段。")
