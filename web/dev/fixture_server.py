"""前端联调用的本机服务：真实的 HTTP、SSE、显示回执和续读逻辑，模型输出换成固定内容。

不调用任何模型，不联网，数据放在临时目录里，退出时删除，不碰真实的阅读记录。
在页面上切换模型后端也不会真的换模型：选择会保存到临时目录，讲解仍然是固定输出。
它只用来检查页面和后端的配合，不能说明真实模型的讲解质量。

    python3 web/dev/fixture_server.py --port 8766
    python3 web/dev/fixture_server.py --port 8766 --delay 8   每一轮先等 8 秒，看“生成中”的样子

然后打开：
    http://127.0.0.1:8766/?paper=2610.27436v1   HTML 论文：导读 → 两轮讲解 → 一次模型失败 → 主线结束
    http://127.0.0.1:8766/?paper=2601.00002v1   只有 PDF 的论文：开场失败一次 → 导读 → 一轮讲解
"""
import argparse
import copy
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

HTML_PAPER = "2610.27436v1"
PDF_PAPER = "2601.00002v1"
PDF_PAGES = [
    "Fixture paper, page one. A toy chain has two sites per unit cell.",
    "Fixture paper, page two. The winding number counts loops around the origin.",
    "Fixture paper, page three. The count changes only when the gap closes.",
]


def html_paper_json(core):
    """把 web/mock 里的正文还原成后端缓存的 paper.json 结构。"""
    mock = json.loads((ROOT / "web/mock" / f"paper-{HTML_PAPER}.json").read_text(encoding="utf-8"))
    data = {"arxiv_id": "2610.27436", "version": "v1", "title": mock["title"], "authors": mock["authors"],
            "source": "arxiv_html", "source_url": mock["source_url"], "parser_version": core.PARSER_VERSION,
            "sections": [], "paragraphs": [], "equations": [], "figures": [], "references": []}
    order = 0
    for block in mock["blocks"]:
        order += 10
        if block["type"] == "section":
            data["sections"].append({"id": block["id"], "title": block["title"], "level": block["level"],
                                     "order": order, "end_order": order + 9})
        elif block["type"] == "paragraph":
            inside = [eq for eq in mock["equations"] if f"⟨{eq}⟩" in block["text"]]
            data["paragraphs"].append({"id": block["id"], "section": block["section"], "text": block["text"],
                                       "sentences": [block["text"]], "equations": inside, "notes": [],
                                       "order": order, "end_order": order + 9})
            for offset, eq in enumerate(inside, 1):
                data["equations"].append({"id": eq, "latex": mock["equations"][eq], "paragraph": block["id"],
                                          "section": block["section"], "order": order + offset})
        elif block["type"] == "figure":
            data["figures"].append({"id": block["id"], "caption": block["caption"], "subcaptions": [],
                                    "section": block["section"], "order": order})
    # 样例正文不带参考文献。讲解引用的外部来源要出现在参考文献里，后端才接受，这里补上那一条。
    data["references"].append({"id": "bib.bib9", "label": "[3]",
                               "text": "J. K. Asbóth, L. Oroszlány, and A. Pályi (2016) A short course on topological insulators.",
                               "links": ["https://dx.doi.org/10.1007/978-3-319-25607-8"]})
    return data


def html_script(backend_error):
    """HTML 论文的固定输出：导读、两轮讲解、一次失败、主线结束。"""
    mock = json.loads((ROOT / "web/mock" / f"explanations-{HTML_PAPER}.json").read_text(encoding="utf-8"))
    overview, first, second = (copy.deepcopy(x) for x in mock["explanations"])
    # 步骤名里放进引号和尖括号，检查页面只把它当文字显示。
    overview["route"]["steps"][2]["name"] = '单杂质基线 <b>"x"</b>'
    # 读者档案是空的，除了上一轮实际讲过的概念，其余都只能标成“这一轮补”。
    for assumption in second["assumes"]:
        if assumption["status"] == "unsure":
            assumption["status"] = "new"
    last = copy.deepcopy(second)
    last.update(point="式 (4) 的谱选择规则", where={"ids": ["S2.E4"], "page": None, "quote": None},
                intro="固定样例的最后一轮：用来检查主线结束时页面的表现。", assumes=[], unexpanded=[],
                together="样例文字：只有一个概念，没有需要合起来说的。", back_to_text="样例到这里结束。",
                highlights=[{"ids": ["S2.E4"], "page": None, "quote": None, "label": "式 (4)"}])
    last["concepts"] = last["concepts"][:1]
    last["concepts"][0].update(name="谱选择", in_this_paper="样例文字：式 (4) 按本征值实部的符号给每个分量配上正负号。",
                               in_this_paper_where=["S2.E4"], itself="样例文字，不是真实讲解。", sources=[])
    last["progress"] = {"step": 2, "steps_total": 6, "text": "固定样例的主线到这里结束。", "next": None}
    return [overview, first, second, backend_error("固定样例：模拟一次模型失败。"), last]


# 一段够深的“它本身”（约定 4.2 节：后端按字数判 brief）。样例 PDF 的“绕数”用它，显示后记作讲过；
# 其余样例的“它本身”很短，后端判为 brief，页面标“只简单提到，不算讲过”。
DEEP_ITSELF = (
    "固定样例。直观图像：在平面上画一条闭合曲线，站在原点看它，沿着曲线走一圈，记下视线一共转了多少圈，"
    "逆时针记正，顺时针记负，这个整数就是绕数。关键关系：把曲线上的点写成复数 $z$，"
    "$W=\\frac{1}{2\\pi i}\\oint \\frac{\\mathrm{d}z}{z}$，其中 $z$ 是曲线上的点，积分沿曲线走一圈，"
    "分母里的 $2\\pi i$ 把总转角换算成圈数。成立条件：曲线必须闭合，而且不能经过原点；"
    "只要连续变形时不碰到原点，绕数就不会改变，所以它是一个拓扑量。具体例子：单位圆逆时针走一圈，"
    "绕数是一；同一个圆走两圈，绕数是二；把圆整个平移到不含原点的地方，绕数变成零。"
    "在一维能带里，把每个动量下的哈密顿量参数画成平面上的一个点，动量走过布里渊区一圈，"
    "这个点也画出一条闭合曲线，它绕原点的圈数就是这条能带的绕数。"
)


def pdf_location(page):
    return {"ids": [], "page": page, "quote": PDF_PAGES[page - 1][:40]}


def pdf_script(backend_error):
    """PDF 论文的固定输出：开场先失败一次，然后是导读和一轮讲解。"""
    overview = {
        "type": "overview", "title": "Fixture PDF paper",
        "question": {"text": "样例 PDF：一条玩具链的绕数怎样定义？", "where": pdf_location(1)},
        "model": {"summary": "样例文字，不是真实讲解。", "items": []},
        "conclusions": {"text": "样例结论。", "where": pdf_location(2)},
        "foundations": [{"name": "绕数", "note": "样例里提到，还没有展开。"}], "previously": [],
        "route": {"steps": [{"step": 1, "name": "模型", "range": "PDF 第 1 页"},
                            {"step": 2, "name": "绕数", "range": "PDF 第 2 页"},
                            {"step": 3, "name": "能隙关闭", "range": "PDF 第 3 页"}], "skim": None},
        "next": {"text": "从第 2 页的绕数讲起。", "where": pdf_location(2)},
        "highlights": [dict(pdf_location(1), label="全文的问题")],
    }
    point = {
        "type": "point", "point": "绕数数的是什么", "section": None, "where": pdf_location(2),
        "intro": "样例文字：这一页给出绕数的说法。",
        "assumes": [{"concept": "绕数", "status": "new", "explained_at": None, "note": "这一轮补。"}],
        "concepts": [{"name": "绕数", "in_this_paper": "样例文字：第 2 页用它数闭合曲线绕原点的圈数。",
                      "definition": "闭合曲线 $\\gamma$ 的绕数 $W$ 是它绕某一点逆时针转过的净圈数，"
                                    "$W=\\frac{1}{2\\pi i}\\oint_\\gamma \\frac{\\mathrm{d}z}{z}$，曲线不能经过该点。",
                      "in_this_paper_where": ["PDF 第 2 页"], "itself": DEEP_ITSELF, "sources": []}],
        "together": "样例文字：只有一个概念，没有需要合起来说的。", "back_to_text": "对应第 2 页的那句话。", "unexpanded": [],
        "progress": {"step": 2, "steps_total": 3, "text": "样例到这里结束。", "next": None},
        "highlights": [dict(pdf_location(2), label="这一点")],
    }
    return [backend_error("固定样例：开场的模型失败。"), overview, point]


def pdf_bytes(pages):
    """手写一份最小的 PDF，每页一行文字。"""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>",
               "<< /Type /Pages /Kids [%s] /Count %d >>" % (" ".join(f"{4 + 2 * i} 0 R" for i in range(len(pages))), len(pages)),
               "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for index, text in enumerate(pages):
        stream = "BT /F1 14 Tf 72 720 Td (%s) Tj ET" % text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        objects.append("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents %d 0 R "
                       "/Resources << /Font << /F1 3 0 R >> >> >>" % (5 + 2 * index))
        objects.append("<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream))
    out = b"%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("latin-1")
    out += b"".join(f"{offset:010d} 00000 n \n".encode("latin-1") for offset in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("latin-1")
    return out


def current_cancellation():
    """这一轮的取消状态。服务把它放在当前线程里（server.backends 的内部约定），拿不到就当作没有。"""
    backends = sys.modules.get("server.backends")
    return getattr(getattr(backends, "_TASK_CONTEXT", None), "cancellation", None)


class ScriptedBackend:
    """按论文依次给出固定输出；输出是异常时就抛出它。"""

    def __init__(self, scripts, delay=0.0):
        self.scripts = scripts
        self.delay = delay
        self.last_point = {}  # 论文编号 → 上一份逐点讲解的输出，“还是不懂”之后重讲时用

    @staticmethod
    def material(prompt):
        """提示末尾的“本轮材料”（JSON）。读不出来时返回空字典。"""
        try:
            return json.loads(prompt.split("本轮材料（JSON 数据）：\n", 1)[1])
        except (IndexError, ValueError):
            return {}

    @staticmethod
    def prerequisites(material):
        """基础清单的固定输出。名字和后面讲解里的概念对得上，选择才会反映到之后各轮的状态标签上。"""
        pages = material.get("pdf_pages")
        valid = material.get("valid_ids") or []
        def where(preferred):
            if pages:
                return {"ids": [], "page": 1, "quote": PDF_PAGES[0][:40]}
            return {"ids": [preferred if preferred in valid else valid[0]], "page": None, "quote": None}
        names = ["绕数"] if pages else ["动量空间绕数", "非厄米哈密顿量", "本征值与本征向量"]
        return {"items": [{
            "name": name,
            "description": f"固定样例：用一句浅显的话说明“{name}”是什么。",
            "why": f"固定样例：这篇论文在哪里用到“{name}”。",
            "where": where("S2.SS2.p1"),
        } for name in names]}

    @staticmethod
    def stage(material):
        """读完之后各阶段的固定输出（接口约定 4.10 节）。内容是占位文字，结构跟着实际历史走，这样才过得了后端的校验。"""
        from server import stages  # 用它的内部函数算“这一点属于主线哪一步”，和校验保持一致
        kind = material["type"]
        history = material.get("history") or []
        record = (material.get("concept_record") or {}).get("concepts", [])
        pages = material.get("pdf_pages")
        valid = material.get("valid_ids") or []
        here = (lambda n: f"PDF 第 {n} 页") if pages else None

        if kind == "recap":
            route = [x for x in history if x.get("type") == "overview"][-1]["route"]["steps"]
            points = [x for x in history if x.get("type") == "point"]
            groups, off, done = {}, [], set()
            for point in points:
                step = stages._route_step(point, route, set(valid), pages)
                key = (step, point["point"], json.dumps(point["where"], sort_keys=True))
                if key in done:
                    continue
                done.add(key)
                entry = {"point": point["point"], "where": point["where"],
                         "foundations": [c["name"] for c in point.get("concepts", [])],
                         "back": "固定样例：这一点怎样接回论文的论证。"}
                (off if step is None else groups.setdefault(step, [])).append(entry)
            fallback = here(1) if pages else valid[0]
            glossary = [{"term": c["name"], "definition": f"固定样例：“{c['name']}”是什么，一到两句的定义。", "meaning": f"固定样例：“{c['name']}”在本文里指什么、起什么作用。",
                         "first_seen": c.get("where") or fallback, "explained_at": None, "status": "untaught"}
                        for c in record[:12]]
            glossary.append({"term": "固定样例术语", "definition": "固定样例：这个词的定义。", "meaning": "完整讲解会用到、第一部分没讲过的词。",
                             "first_seen": fallback, "explained_at": None, "status": "untaught"})
            return {"type": "recap",
                    "steps": [{"step": item["step"], "name": item["name"], "covered": groups[item["step"]]}
                              for item in route if item["step"] in groups],
                    "off_route": off,
                    "remaining": [item for item in route if item["step"] not in groups],
                    "note": None if points else "固定样例：第一部分没有逐点讲解，回顾只有主线和术语表。",
                    "glossary": glossary,
                    "next": "固定样例：哪条还不清楚可以直接问；没有的话可以开始完整讲解。"}

        if kind == "deep_outline":
            ranges = ([here(min(n, pages)) for n in (1, 2, 3)] if pages
                      else [r if r in valid else valid[0] for r in ("S2.SS1", "S2.SS2", "S7")])
            titles = ["设定与假设", "核心推导", "结论、证据与边界"]
            return {"type": "deep_outline", "scope": "固定样例：只分三段，用来看目录和逐段讲解的流程。",
                    "sections": [{"n": i + 1, "title": titles[i], "range": ranges[i]} for i in range(3)]}

        if kind == "deep":
            outline, number = stages.deep_progress(history)
            section = outline["sections"][number - 1]
            total = len(outline["sections"])
            if pages:
                page = int(re.search(r"\d+", section["range"])[0])
                where = {"ids": [], "page": page, "quote": PDF_PAGES[page - 1][:40]}
            else:
                where = {"ids": [section["range"]], "page": None, "quote": None}
            foundations = [{"name": f"固定样例基础 {number}", "taught": True, "use": "固定样例：这一段拿它做什么。",
                            "definition": f"固定样例：基础 {number} 的定义。",
                            "itself": "固定样例：它本身是什么，这里当场补讲。", "explained_at": None}]
            for concept in record:
                # 第一部分讲过、读者没说不懂的，这一段直接用。
                if concept["status"] in ("known", "explained") and concept.get("where"):
                    foundations.append({"name": concept["name"], "taught": False, "use": "固定样例：这一段直接用它。",
                                        "definition": None,
                                        "itself": None, "explained_at": concept["where"]})
                    break
            last = number == total
            return {"type": "deep", "section": number, "sections_total": total,
                    "title": section["title"], "range": section["range"], "where": where,
                    "assumes": [], "foundations": foundations,
                    "picture": f"固定样例：第 {number} 段先说结论和必要条件。",
                    "body": f"固定样例：第 {number} 段的严谨正文。\n\n这里会写全符号、约定和适用条件，例如 $E = \\hbar\\omega$。",
                    "simplified_before": ["固定样例：前面的某个说法是简化的。"] if number == 1 else [],
                    "evidence": [{"claim": "固定样例结论。", "support": "固定样例：由哪张图或哪步计算支持。",
                                  "strength": "固定样例：支持到什么程度。", "limits": "固定样例：局限。"}] if last else [],
                    "unexpanded": [], "progress": {"text": f"固定样例：第 {number} 段，共 {total} 段。"},
                    "highlights": [{**where, "label": "这一段"}]}

        # 领域位置和下一篇：只从本篇参考文献里选编号不重复的第一条；没有参考文献就老实不列。
        labels = [r.get("label") for r in material.get("references") or []]
        usable = [r for r in material.get("references") or [] if r.get("label") and labels.count(r["label"]) == 1]
        if not usable:
            return {"type": kind, "items": [], "note": "固定样例：这篇没有解析出参考文献，这次不列。"}
        reference = usable[0]
        links = [link if isinstance(link, str) else link.get("url") for link in reference.get("links", [])]
        common = {"name": f"固定样例：参考文献 {reference['label']}", "ref": reference["label"],
                  "checked": "citation", "url": links[0] if links else None}
        if kind == "position":
            return {"type": "position", "note": "固定样例：只列一项。", "items": [{
                **common, "role": "foundation", "what": "固定样例：那项工作做了什么。",
                "relation": "固定样例：本文怎样依赖它。", "said_by": "authors"}]}
        return {"type": "next_reading", "note": "固定样例：只列一篇。", "items": [{
            **common, "kind": "notes", "why": "固定样例：为什么读它。", "missing": []}]}

    @staticmethod
    def follow_record(output, record):
        """让输出里 assumes 的状态和读者的概念记录一致（接口约定 4.7 节），和真实模型该做的一样。"""
        known = {item["name"].strip().lower(): item for item in (record or {}).get("concepts", [])}
        for assume in output.get("assumes", []):
            entry = known.get(str(assume.get("concept", "")).strip().lower())
            assume["status"] = entry["status"] if entry else "new"
            assume["explained_at"] = entry["where"] if entry else None
        return output

    def generate_images(self, prompt, schema, images):
        """PDF 公式转写（约定 4.11 节）：样例 PDF 的第 2 页给一条带编号的公式，第 3 页给一条没编号的。
        别的页没有公式。不看图片，只按提示里列的页码回答。"""
        time.sleep(min(self.delay, 1.0))
        listed = re.search(r"图片依次为文件第 ([\d, ]+) 页", prompt)
        numbers = [int(n) for n in listed.group(1).split(",")] if listed else []
        rows = []
        if 2 in numbers:
            rows.append({"page": 2, "label": "1",
                         "latex": r"W=\frac{1}{2\pi i}\oint_{\mathrm{BZ}} \mathrm{d}k\,\partial_k \ln \det h(k)",
                         "before": PDF_PAGES[1][:30]})
        if 3 in numbers:
            rows.append({"page": 3, "label": None, "latex": r"E_\pm(k)=\pm\lvert v+w e^{ik}\rvert",
                         "before": PDF_PAGES[2][:30]})
        return {"equations": rows}

    def generate(self, prompt, schema):
        # 真实模型一轮要一两分钟。加上等待，才能看到“生成中”时页面的样子。
        # 等的时候留意“停止”：被停止的这一轮不取固定输出，和真实后端一样马上结束。
        deadline = time.monotonic() + self.delay
        while True:
            cancellation = current_cancellation()
            if cancellation is not None:
                cancellation.check()
            if time.monotonic() >= deadline:
                break
            time.sleep(0.1)
        # 只认“本轮材料”开头的那一个论文编号：阅读记录里也会出现别的论文的编号。
        current = re.search(r'本轮材料[^\n]*\n\{"paper": "([^"]+)"', prompt)
        material = self.material(prompt)
        if material.get("type") == "prerequisites":
            # 开场的“本文需要哪些基础”：不占用讲解的固定输出，按论文给一份小清单。
            return self.prerequisites(material)
        if material.get("type") in ("recap", "deep_outline", "deep", "position", "next_reading"):
            # “读完之后”的四个阶段：按本轮材料里的实际历史和记录现编，不占用讲解的固定输出。
            return self.stage(material)
        for paper, queue in self.scripts.items():
            if current and current.group(1) == paper:
                repeat = material.get("repeat_point")
                if repeat and paper in self.last_point:
                    # 读者说“还是不懂”：不取下一份固定输出，把上一点在原位置再讲一遍。
                    again = copy.deepcopy(self.last_point[paper])
                    again["point"] = f"{again.get('point', '')}（换一种讲法）"
                    again["intro"] = f"固定样例：这是同一点的第二种讲法。{again.get('intro', '')}"
                    return self.follow_record(again, material.get("concept_record"))
                if not queue:
                    raise RuntimeError("固定样例已经用完。")
                item = queue.pop(0)
                if isinstance(item, Exception):
                    raise item
                output = copy.deepcopy(item)
                if output.get("type") == "point":
                    # 讲解对象的概念要有定义（约定 4.2 节）；固定样例里没写的补一句。
                    for concept in output.get("concepts", []):
                        concept.setdefault("definition", f"固定样例：“{concept['name']}”是什么，一到两句的定义。")
                    self.last_point[paper] = copy.deepcopy(output)
                return self.follow_record(output, material.get("concept_record"))
        raise RuntimeError("固定样例里没有这篇论文。")


class NoNetwork:
    def get(self, url):
        raise OSError("联调服务不联网。")


def main():
    parser = argparse.ArgumentParser(description="前端联调用的固定输出服务")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--delay", type=float, default=0.0, help="每一轮固定输出之前等待的秒数，模拟真实模型的耗时")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="paperread-fixture-") as home:
        os.environ["PAPERREAD_HOME"] = home
        from server.backends import BackendError
        from server.http import create_server
        from server.service import Application, core

        papers = Path(home) / "papers"
        core.write_json(papers / HTML_PAPER / "paper.json", html_paper_json(core))
        core.write_json(papers / PDF_PAPER / "paper.json", {
            "arxiv_id": "2601.00002", "version": "v1", "title": "Fixture PDF paper", "authors": ["Synthetic Author"],
            "source": "pdf_only", "source_url": None, "parser_version": core.PARSER_VERSION,
            "sections": [], "paragraphs": [], "equations": [], "figures": [], "references": []})
        (papers / PDF_PAPER / "paper.pdf").write_bytes(pdf_bytes(PDF_PAGES))

        class FixtureApplication(Application):
            """设置可以照常切换，也会写进临时目录里的 config.json；但模型始终是固定输出。"""

            def update_settings(self, body):
                scripted = self.backend
                try:
                    return super().update_settings(body)
                finally:
                    self.backend = scripted

        backend = ScriptedBackend({HTML_PAPER: html_script(BackendError), PDF_PAPER: pdf_script(BackendError)},
                                  delay=max(0.0, args.delay))
        app = FixtureApplication(core.Store(client=NoNetwork()), backend,
                                 backend_info={"backend": "fixture", "backends": []})
        server = create_server(app, port=args.port)
        print(f"联调服务已启动：http://127.0.0.1:{server.server_port}/?paper={HTML_PAPER}（固定输出，不调用模型）", flush=True)
        try:
            server.serve_forever(poll_interval=0.2)
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
            app.close()


if __name__ == "__main__":
    main()
