"""Synthetic M5 model responses shared by offline service and HTTP tests."""
import copy

from test_server_service import LOCATION

MODES = ("recap", "deep", "position", "next_reading")
REFERENCE = {"id": "bib.bib3", "label": "[3]", "text": "Synthetic foundation used by the authors.",
             "links": ["https://example.org/synthetic-foundation"]}
PDF_ARXIV_URL = "https://arxiv.org/abs/2301.01234"
PDF_BIBLIOGRAPHY = """References
[1] A. Smith, A synthetic initialization method, J. Models 1, 10 (2017).
[2] B. Jones, An independent comparison, J. Models 2, 20 (2018). doi:10.1234/comparison
[3] C. Chen, A synthetic foundation, J. Models 3, 30 (2023). doi:10.1234/foundation arXiv:2301.01234
[4] D. Lee, Other measurements, J. Models 4, 40 (2024)."""

BASIS_DEFINITION = "在给定向量空间里，基矢是一组线性无关且能张成整个空间的向量中的一个。"
BASIS_TEACHING = (
    "可以从平面上的位移看出为什么要选基矢。选互相垂直的东、北两个单位向量，将一支箭的首尾分别投影到两条轴上，"
    "沿每个方向要走多远就成为这支箭的两个分量。用符号表示，位移等于东向分量乘东向基矢，再加上北向分量乘北向基矢。"
    "基矢只给出方向，两个分量携带长度单位。例如向东走三米再向北走四米，总位移长度为五米，换一组旋转过的轴，"
    "这两个数通常会变，位移这支箭和它的长度却保持不变。唯一分解需要两根箭线性无关，若都朝东，无论怎样组合也到不了北方。"
    "用内积直接求分量还要求选用归一化的正交基。在斜交基上仍能唯一分解，但投影会混入另一个方向的贡献，"
    "必须联立求出系数。量子态也可以按同样的线性关系展开，只是系数可以是复数。"
)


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
            if not concept.get("brief") and concept["name"] not in entry["foundations"]:
                entry["foundations"].append(concept["name"])
    return {"type": "recap", "steps": ([{"step": 1, "name": "Step 1", "covered": entries}] if covered else []),
        "off_route": [], "remaining": [{"step": n, "name": f"Step {n}", "range": "S1"}
                                         for n in range(2 if covered else 1, 4)],
        "note": None if covered else "尚未进行逐点讲解，导读提到的基础不算讲过。",
        "glossary": [{"term": term, "definition": BASIS_DEFINITION, "meaning": "用来展开模型中的态。",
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
            "definition": BASIS_DEFINITION if taught else None, "itself": BASIS_TEACHING if taught else None,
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


def position(url=REFERENCE["links"][0]):
    return {"type": "position", "items": [{"role": "foundation", "ref": "[3]",
            "name": "Synthetic foundation", "what": "Defines the toy model.",
            "relation": "The authors use this definition.", "said_by": "authors",
            "checked": "citation", "url": url}],
            "note": "只核对了本文的引用上下文。"}


def next_reading(url=REFERENCE["links"][0]):
    return {"type": "next_reading", "items": [{"kind": "notes", "name": "Synthetic foundation",
            "why": "Review the definition used here.", "missing": [], "ref": "[3]",
            "checked": "citation", "url": url}],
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
