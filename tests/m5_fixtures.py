"""Synthetic M5 model responses shared by offline service and HTTP tests."""
import copy

from test_server_service import LOCATION

MODES = ("recap", "deep", "position", "next_reading")
REFERENCE = {"id": "bib.bib3", "label": "[3]", "text": "Synthetic foundation used by the authors.",
             "links": ["https://example.org/synthetic-foundation"]}


def recap(*terms, covered=()):
    covered = list(covered)
    entries = []
    for item in covered:
        entry = next((entry for entry in entries
                      if entry["point"] == item["point"] and entry["where"] == item["where"]), None)
        if entry is None:
            entry = {"point": item["point"], "where": copy.deepcopy(item["where"]), "foundations": [],
                     "back": "The explained ingredient connects to the toy model."}
            entries.append(entry)
        for concept in item["concepts"]:
            if concept["name"] not in entry["foundations"]:
                entry["foundations"].append(concept["name"])
    return {"type": "recap", "steps": ([{"step": 1, "name": "Step 1", "covered": entries}] if covered else []),
        "off_route": [], "remaining": [{"step": n, "name": f"Step {n}", "range": "S1"}
                                         for n in range(2 if covered else 1, 4)],
        "note": None if covered else "尚未进行逐点讲解，导读提到的基础不算讲过。",
        "glossary": [{"term": term, "meaning": f"{term} defines an ingredient of this model.",
                      "first_seen": "S1.p1", "explained_at": None, "status": "untaught"}
                     for term in (terms or ("Future symbol",))],
        "next": "有不清楚的地方可以问；也可以进入完整讲解。"}


def deep_outline():
    return {"type": "deep_outline", "scope": "Explain the toy model and state its limits.",
            "sections": [{"n": 1, "title": "设定与假设", "range": "S1"},
                         {"n": 2, "title": "定义与推导", "range": "S1"},
                         {"n": 3, "title": "结论、证据与边界", "range": "S1"}]}


def foundation(name="Deep foundation", taught=True, explained_at=None):
    return {"name": name, "taught": taught, "use": "Needed to define the model precisely.",
            "itself": "Definition, conditions and a worked implication." if taught else None,
            "explained_at": explained_at}


def deep(section=1, foundations=None):
    item = deep_outline()["sections"][section - 1]
    return {"type": "deep", "section": section, "sections_total": 3,
            "title": item["title"], "range": item["range"], "where": copy.deepcopy(LOCATION),
            "assumes": [], "foundations": foundations if foundations is not None else [foundation()],
            "picture": "The result follows only under the stated assumptions.",
            "body": "Define x as the parameter; with the specified convention, x=1.",
            "simplified_before": [],
            "evidence": ([{"claim": "x=1 in this model", "support": "The supplied defining equation.",
                           "strength": "Valid inside the toy model", "limits": "No experimental test"}]
                         if section == 3 else []),
            "unexpanded": [], "progress": {"text": f"第 {section} 段，共 3 段。"}, "highlights": []}


def position():
    return {"type": "position", "items": [{"role": "foundation", "ref": "[3]",
            "name": "Synthetic foundation", "what": "Defines the toy model.",
            "relation": "The authors use this definition.", "said_by": "authors",
            "checked": "citation", "url": REFERENCE["links"][0]}],
            "note": "只核对了本文的引用上下文。"}


def next_reading():
    return {"type": "next_reading", "items": [{"kind": "notes", "name": "Synthetic foundation",
            "why": "Review the definition used here.", "missing": [], "ref": "[3]",
            "checked": "citation", "url": REFERENCE["links"][0]}],
            "note": "只根据本文参考文献推荐，未读取来源摘要。"}


def pdf_response(value):
    """Translate synthetic HTML locations without introducing actual PDF dependencies."""
    value = copy.deepcopy(value)
    def convert(item):
        if isinstance(item, dict):
            if {"ids", "page", "quote"} <= set(item):
                item.update(ids=[], page=1, quote="Synthetic model source text.")
            for name in ("range", "first_seen", "explained_at"):
                if isinstance(item.get(name), str) and item[name].startswith("S1"):
                    item[name] = "PDF 第 1 页"
            if "in_this_paper_where" in item:
                item["in_this_paper_where"] = ["PDF 第 1 页"]
            for child in item.values():
                convert(child)
        elif isinstance(item, list):
            for child in item:
                convert(child)
    convert(value)
    return value
