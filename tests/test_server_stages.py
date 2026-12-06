"""Offline M5 contract checks; no model, network, or user learning data."""

from copy import deepcopy
import json
import unittest

from server import stages
from server.schema import ValidationError
from m5_fixtures import BASIS_DEFINITION, BASIS_TEACHING


def location(identifier="S1.p1", page=None):
    return {"ids": [identifier] if page is None else [], "page": page,
            "quote": None if page is None else "Original PDF passage."}


def outline():
    return {"type": "deep_outline", "scope": "模型与证据；略去附录的代数。",
            "sections": [{"n": 1, "title": "设定与假设", "range": "S1"},
                         {"n": 2, "title": "核心推导", "range": "S2"},
                         {"n": 3, "title": "结论、证据与边界", "range": "S3"}]}


def deep(section=1):
    part = outline()["sections"][section - 1]
    return {"type": "deep", "section": section, "sections_total": 3,
            "title": part["title"], "range": part["range"],
            "where": location(f"S{section}.p1"), "assumes": [],
            "foundations": [{"name": "基矢", "taught": True, "use": "表示态。",
                             "definition": BASIS_DEFINITION, "itself": BASIS_TEACHING, "explained_at": None}],
            "picture": "先交代结果及条件。", "body": "符号定义与完整推导。",
            "simplified_before": [],
            "evidence": ([{"claim": "结论", "support": "测量", "strength": "有限支持",
                           "limits": "尚未排除的因素"}] if section == 3 else []),
            "unexpanded": [], "progress": {"text": "本段进度。"}, "highlights": []}


def point(name="模型假设", step=1, identifier="S1.p1", concepts=("基矢",)):
    return {"type": "point", "point": name, "where": location(identifier),
            "concepts": [{"name": name, "itself": "展开说明。"} for name in concepts],
            "progress": {"step": step}}


def covered(value):
    return {"point": value["point"], "where": deepcopy(value["where"]),
            "foundations": [item["name"] for item in value["concepts"]],
            "back": "支持本文的论证。"}


def citation(kind="position", ref="[1]", url="https://example.org/one"):
    item = {"name": "相关文献", "ref": ref, "url": url, "checked": "fulltext"}
    if kind == "position":
        item.update(role="foundation", what="本文作者说它建立了模型。",
                    relation="本文沿用模型。", said_by="authors")
    else:
        item.update(kind="notes", why="补充模型的基础。", missing=[])
    return {"type": kind, "items": [item], "note": None}


class StageContractTests(unittest.TestCase):
    def setUp(self):
        self.paper = "synthetic"
        self.ids = {"S1", "S2", "S3", "S1.p1", "S1.p2", "S2.p1", "S3.p1", "Appendix"}
        self.route = [{"step": index, "name": f"主线 {index}", "range": f"S{index}"}
                      for index in range(1, 4)]
        self.overview = {"type": "overview", "route": {"steps": deepcopy(self.route)},
                         "foundations": [{"name": "只在导读提到的基础", "note": "待讲。"}]}
        self.history = [self.overview]
        self.record = {"version": 0, "concepts": []}
        self.references = [{"id": "bib1", "label": "[1]", "links": ["https://example.org/one"]},
                           {"id": "bib2", "label": "[2]", "links": [{"url": "https://example.org/two"}]},
                           {"id": "bib3", "label": "[3]", "links": []}]

    def check(self, value, **changes):
        options = dict(kind=value["type"], paper=self.paper, valid_ids=self.ids, pages=None,
                       record=self.record, history=self.history, references=self.references)
        options.update(changes)
        return stages.validate(value, **options)

    def invalid(self, value, fragment=None, **changes):
        with self.assertRaises(ValidationError) as caught:
            self.check(value, **changes)
        if fragment:
            self.assertIn(fragment, str(caught.exception))

    def concept(self, name="基矢", status="unsure", where="S1.p1"):
        self.record["concepts"].append({"name": name, "status": status, "where": where,
                                       "explained_in": "shown-1", "note": None,
                                       "updated": "2026-11-16T00:00:00Z"})

    def recap(self, points=()):
        self.history = [self.overview, *deepcopy(points)]
        used = {item["progress"]["step"] for item in points}
        return {"type": "recap",
                "steps": [{"step": item["step"], "name": item["name"],
                           "covered": [covered(p) for p in points if p["progress"]["step"] == item["step"]]}
                          for item in self.route if item["step"] in used],
                "off_route": [covered(p) for p in points if p["progress"]["step"] is None],
                "remaining": [deepcopy(item) for item in self.route if item["step"] not in used],
                "note": None if points else "第一部分没有逐点讲解。",
                "glossary": [{"term": "基矢", "definition": BASIS_DEFINITION,
                              "meaning": "展开本文中的态。", "first_seen": "S1.p1"}],
                "next": "哪条不清楚可以直接问；也可以自主开始完整讲解。"}

    def test_strict_schemas_are_fresh_and_have_no_service_owned_fields(self):
        def visit(value):
            if isinstance(value, dict):
                if value.get("type") == "object":
                    self.assertEqual(set(value["required"]), set(value["properties"]))
                    self.assertFalse(value["additionalProperties"])
                for child in value.values():
                    visit(child)
            elif isinstance(value, list):
                for child in value:
                    visit(child)
        self.assertEqual(stages.MODES, {"recap", "deep", "position", "next_reading"})
        for kind in stages.TYPES:
            contract = stages.schema(kind)
            visit(contract)
            self.assertNotIn("paper", contract["properties"])
            self.assertNotIn("id", contract["properties"])
            contract["properties"].clear()
            self.assertIn("type", stages.schema(kind)["properties"])

    def test_shape_rejects_unknown_missing_wrong_and_service_field_mismatch(self):
        for field, replacement in [("scope", "  "), ("scope", 7), ("sections", None), ("surprise", True)]:
            value = outline()
            value[field] = replacement
            self.invalid(value)
        value = outline()
        del value["scope"]
        self.invalid(value, "scope")
        value = outline()
        value.update(id="one", paper="synthetic")
        self.assertEqual(self.check(value), value)
        value["paper"] = "other"
        self.invalid(value, "paper")
        self.invalid(outline(), kind="position")
        self.invalid(outline(), history=[{**self.overview, "paper": "other"}])

    def test_recap_groups_history_in_route_order_and_fills_states_without_mutating_input(self):
        self.concept(status="unsure")
        first, second = point(), point("观测量", 2, "S2.p1", ("新概念",))
        value = self.recap([second, first])
        value["glossary"].extend([
            {"term": " 新概念 ", "definition": "计数率是每单位时间记录的事件数。",
             "meaning": "本文使用的量。", "first_seen": "S2.p1",
             "status": "known", "explained_at": "invented"},
            {"term": "只在导读提到的基础", "definition": "位移是连接初位置与末位置的有向线段。",
             "meaning": "必要基础。", "first_seen": "S1"},
        ])
        value["glossary"][0].update(status={"model": "wrong"}, explained_at=900)
        original = deepcopy(value)
        result = self.check(value)
        self.assertEqual(value, original)
        self.assertEqual([item["step"] for item in result["steps"]], [1, 2])
        self.assertEqual(result["glossary"][0]["status"], "unsure")
        self.assertEqual(result["glossary"][0]["explained_at"], "S1.p1")
        self.assertEqual(result["glossary"][1]["status"], "untaught")
        self.assertIsNone(result["glossary"][1]["explained_at"])
        self.assertEqual(result["glossary"][2]["status"], "untaught")

    def test_glossary_known_and_explained_statuses_come_from_record_case_insensitively(self):
        for status in ("known", "explained", "unsure"):
            with self.subTest(status=status):
                self.record["concepts"] = []
                self.concept("Basis", status, None)
                value = self.recap()
                value["glossary"][0]["term"] = " BASIS "
                result = self.check(value)
                self.assertEqual(result["glossary"][0]["status"], status)
                self.assertIsNone(result["glossary"][0]["explained_at"])

    def test_recap_without_points_keeps_empty_steps_and_explanatory_note(self):
        self.concept()
        value = self.recap()
        self.assertEqual(self.check(value)["steps"], [])
        self.invalid({**value, "note": None}, "note")
        self.invalid({**value, "off_route": [covered(point())]})
        self.assertEqual(self.check({**value, "remaining": []})["remaining"], self.route)
        self.invalid(value, history=[])

    def test_new_glossary_requires_both_definition_and_paper_meaning(self):
        value = self.recap()
        for field in ("definition", "meaning"):
            changed = deepcopy(value)
            del changed["glossary"][0][field]
            self.invalid(changed, field)
            changed["glossary"][0][field] = "   "
            self.invalid(changed, field)
        self.assertEqual(self.check(value)["glossary"][0]["definition"], BASIS_DEFINITION)

    def test_recap_keeps_the_point_but_excludes_its_brief_foundation_even_if_previously_known(self):
        self.concept("浅讲", "known")
        actual = point(concepts=("旧讲解", "深入", "浅讲"))
        actual["concepts"][1]["brief"] = False
        actual["concepts"][2]["brief"] = True
        value = self.recap([actual])
        result = self.check(value)
        self.assertEqual(result["steps"][0]["covered"][0]["foundations"], ["旧讲解", "深入"])

    def test_recap_computes_route_metadata_after_validating_the_model_fields(self):
        first = point(step=1)
        value = self.recap([first])
        model_properties = stages.schema("recap")["properties"]
        self.assertNotIn("remaining", model_properties)
        self.assertEqual(set(model_properties["steps"]["items"]["properties"]), {"step", "covered"})
        self.overview["route"]["steps"][1]["range"] = "从测量方法读到附录中的补充假设"
        value["steps"][0]["name"] = "错别字"
        value["remaining"] = [{"range": "模型猜的章节", "step": 99}]
        original = deepcopy(value)
        result = self.check(value)
        self.assertEqual(result["steps"][0]["name"], self.route[0]["name"])
        self.assertEqual(result["remaining"], self.overview["route"]["steps"][1:])
        self.assertEqual(value, original)
        result["remaining"][0]["range"] = "修改返回的副本"
        self.assertEqual(self.overview["route"]["steps"][1]["range"], "从测量方法读到附录中的补充假设")
        self.overview["route"]["steps"][1]["range"] = None
        self.invalid(value, "history.overview.route.steps[1].range")

    def test_recap_rejects_invented_points_locations_foundations_and_wrong_step_groups(self):
        base = self.recap([point(), point("结果", 2, "S2.p1")])
        mutations = [
            lambda value: value["steps"][0]["covered"][0].update(point="不存在的讲解"),
            lambda value: value["steps"][0]["covered"][0].update(where=location("S1.p2")),
            lambda value: value["steps"][0]["covered"][0].update(foundations=["只在导读提到的基础"]),
            lambda value: value["steps"][0].update(step=3),
            lambda value: value["steps"].pop(),
            lambda value: value["steps"].append(deepcopy(value["steps"][0])),
            lambda value: value["steps"].reverse(),
            lambda value: value["steps"][0]["covered"].append(covered(point())),
            lambda value: value["glossary"][0].update(first_seen="not-in-paper"),
        ]
        for mutation in mutations:
            value = deepcopy(base)
            mutation(value)
            self.invalid(value)

    def test_recap_html_may_omit_quote_without_changing_point_identity(self):
        actual = point()
        actual["where"]["quote"] = "A passage quoted in the displayed point."
        value = self.recap([actual])
        entry = value["steps"][0]["covered"][0]
        entry["where"]["quote"] = None
        self.assertIsNone(self.check(value)["steps"][0]["covered"][0]["where"]["quote"])
        entry["where"]["quote"] = "A different, unsupported passage."
        self.invalid(value)

    def test_recap_omitted_actual_point_rejected_and_repeated_point_can_merge(self):
        first, second = point(), point("第二点", 1, "S1.p2")
        value = self.recap([first, second])
        value["steps"][0]["covered"].pop()
        self.invalid(value, "each actual displayed point")
        value = self.recap([first])
        self.history.append(deepcopy(first))
        self.check(value)

    def test_recap_off_route_and_legacy_unique_location(self):
        stray = point("附录问题", None, "Appendix")
        value = self.recap([stray])
        self.assertEqual(len(self.check(value)["off_route"]), 1)
        legacy = point(step=None)
        value = self.recap([point()])
        self.history = [self.overview, legacy]
        self.check(value)
        # Ambiguous nested ranges must not be guessed into one step.
        self.overview["route"]["steps"][1]["range"] = "S1.p1"
        self.invalid(value)

    def test_old_pdf_point_without_step_is_off_route_when_prose_cannot_locate_it(self):
        self.overview["route"]["steps"][0]["range"] = "第 1 页引入模型，第 3 页比较参数"
        self.overview["route"]["steps"][1]["range"] = "PDF 第 2 页"
        self.overview["route"]["steps"][2]["range"] = "PDF 第 4 页"
        old_point = point(step=None)
        old_point["where"] = location(page=1)
        value = self.recap([old_point])
        value.pop("remaining")
        value["glossary"][0]["first_seen"] = "PDF 第 1 页"
        result = self.check(value, pages=4)
        self.assertEqual(result["steps"], [])
        self.assertEqual(result["off_route"], value["off_route"])
        self.assertEqual(result["remaining"], self.overview["route"]["steps"])

    def test_outline_requires_three_to_eight_continuous_sections_and_final_title(self):
        self.check(outline())
        for count in (0, 1, 2, 9):
            value = outline()
            value["sections"] = [{"n": n, "title": "结论、证据与边界", "range": "S1"}
                                 for n in range(1, count + 1)]
            self.invalid(value, "sections")
        value = outline()
        value["sections"][1]["n"] = 3
        self.invalid(value, "sequential")
        value = outline()
        value["sections"][0]["n"] = True
        self.invalid(value)
        value = outline()
        value["sections"][-1]["title"] = "总结"
        self.invalid(value, "final title")
        self.invalid(outline(), history=[self.overview, outline()])

    def test_outline_range_requires_real_endpoints_and_pdf_bounds(self):
        for source_range in ("S1", "S1–S3", "S1-S3", "S1 — S2", "S1.p1 至 S2.p1"):
            value = outline()
            value["sections"][0]["range"] = source_range
            self.check(value)
        for source_range in ("S404", "S1–S404", "whole paper"):
            value = outline()
            value["sections"][0]["range"] = source_range
            self.invalid(value, "range")
        for source_range in ("PDF 第 1 页", "PDF 第 1–3 页", "page 1-3", "PDF 第 1 页–PDF 第 3 页"):
            value = outline()
            for item in value["sections"]:
                item["range"] = source_range
            self.check(value, pages=3)
        for source_range in ("PDF 第 4 页", "PDF 第 3–1 页", "page 0", "S1",
                             "PDF 第 1 页 unrelated–PDF 第 3 页"):
            value = outline()
            for item in value["sections"]:
                item["range"] = source_range
            self.invalid(value, "range", pages=3)

    def test_deep_progress_ignores_interleaved_point_and_other_cards(self):
        self.history += [outline()]
        self.check(deep())
        self.history += [deep(), point(), {"type": "position", "items": []}]
        self.assertEqual(stages.deep_progress(self.history)[1], 2)
        self.check(deep(2))
        self.history.append(deep(2))
        self.check(deep(3))
        self.history.append(deep(3))
        self.invalid(deep(3), "已经讲完")
        saved, _ = stages.deep_progress(self.history)
        saved["sections"].clear()
        self.assertEqual(len(self.history[1]["sections"]), 3)

    def test_deep_matches_immutable_outline_and_rejects_skips_or_corrupt_history(self):
        self.invalid(deep(), "目录")
        self.history.append(outline())
        for section in (2, True, 9):
            self.invalid({**deep(), "section": section}, "section")
        expected = deep()
        model = stages.schema("deep")
        self.assertIn("section", model["required"])
        props = model["properties"]
        for field in ("sections_total", "title", "range"):
            self.assertNotIn(field, props)
        self.assertFalse({"status", "explained_at"} & props["assumes"]["items"]["properties"].keys())
        self.assertNotIn("explained_at", props["foundations"]["items"]["properties"])
        legacy = dict(expected, sections_total=4, title="改名", range="S404")
        actual = self.check(legacy)
        for field in ("sections_total", "title", "range"):
            self.assertEqual(actual[field], expected[field])
        self.invalid(deep(), history=[self.overview, outline(), deep(2)])
        self.invalid(deep(2), history=[self.overview, outline(), dict(deep(), title="更改过的标题")])
        self.invalid(deep(), history=[self.overview, outline(), outline()])
        damaged = outline()
        damaged["sections"][0]["range"] = None
        self.invalid(deep(), "history.deep_outline.sections[0].range", history=[self.overview, damaged])

    def test_deep_foundation_boolean_and_both_column_relationships(self):
        self.history.append(outline())
        for taught in (0, 1, "true", None):
            value = deep()
            value["foundations"][0]["taught"] = taught
            self.invalid(value, "taught")
        for itself in (None, ""):
            value = deep()
            value["foundations"][0]["itself"] = itself
            self.invalid(value)
        value = deep()
        value["foundations"][0]["explained_at"] = "S1.p1"
        self.assertIsNone(self.check(value)["foundations"][0]["explained_at"])
        value = deep()
        value["foundations"][0]["name"] = "x" * 81
        self.invalid(value)
        value = deep()
        value["foundations"].append(deepcopy(value["foundations"][0]))
        self.invalid(value, "duplicate")

    def test_deep_reuse_requires_known_or_explained_and_matching_nonnull_record_location(self):
        self.history.append(outline())
        value = deep()
        value["foundations"][0].update(taught=False, definition=None, itself=None, explained_at="S1.p1")
        self.invalid(value)
        for status in ("known", "explained"):
            self.record["concepts"] = []
            self.concept(status=status)
            self.check(value)
        self.record["concepts"][0]["status"] = "unsure"
        self.invalid(value, "known/explained")
        self.check(deep())  # Re-teaching an unsure concept is permitted.
        self.record["concepts"][0].update(status="known", where=None)
        self.invalid(value)
        self.record["concepts"][0]["where"] = "S1.p2"
        self.assertEqual(self.check(value)["foundations"][0]["explained_at"], "S1.p2")
        self.record["concepts"][0]["where"] = "S404"
        self.invalid(value, "explained_at")
        self.record["concepts"][0]["where"] = "S1.p1"
        value["foundations"][0]["definition"] = BASIS_DEFINITION
        self.invalid(value, "definition")
        value["foundations"][0]["definition"] = None
        value["foundations"][0]["itself"] = "不能同时直接沿用和补讲"
        self.invalid(value)

    def test_deep_requires_a_definition_and_assigns_depth_independently_of_model_flags(self):
        self.history.append(outline())
        value = deep()
        item = value["foundations"][0]
        del item["definition"]
        self.invalid(value, "definition")
        for missing in (None, "", "   "):
            item["definition"] = missing
            self.invalid(value, "definition")
        item["definition"] = BASIS_DEFINITION
        self.assertNotIn("brief", stages.schema("deep")["properties"]["foundations"]["items"]["properties"])
        item["brief"] = True
        self.assertIs(self.check(value)["foundations"][0]["brief"], False)
        item.update(brief=False, itself="背景知识，外部来源未核验。可以把基矢想成平面上的两个方向。")
        self.assertIs(self.check(value)["foundations"][0]["brief"], True)
        self.assertIs(item["brief"], False)
        self.concept(status="known")
        item.update(taught=False, definition=None, itself=None, explained_at="S1.p1")
        self.assertNotIn("brief", self.check(value)["foundations"][0])

    def test_deep_assumes_match_record_and_unsure_cannot_be_silently_assumed(self):
        self.history.append(outline())
        self.concept()
        value = deep()
        value["assumes"] = [{"concept": "基矢", "status": "unsure",
                             "explained_at": "S1.p1", "note": "读者反馈。"}]
        self.check(value)
        stale = deepcopy(value)
        stale["assumes"][0].update(status="known", explained_at="S404")
        self.assertEqual(self.check(stale)["assumes"], value["assumes"])
        value["foundations"] = []
        self.invalid(value, "unsure")
        value["assumes"] = [{"concept": "未记录", "status": "new", "explained_at": None, "note": "本轮起点。"}]
        self.check(value)
        value["assumes"][0]["status"] = "explained"
        self.assertEqual(self.check(value)["assumes"][0]["status"], "new")
        value["assumes"] = []
        value["unexpanded"] = ["基矢"]
        self.invalid(value, "unexpanded")

    def test_deep_evidence_only_in_final_and_all_four_fields_required(self):
        self.history.append(outline())
        value = deep()
        value["evidence"] = deep(3)["evidence"]
        self.invalid(value, "evidence")
        self.history += [deep(), deep(2)]
        value = deep(3)
        value["evidence"] = []
        self.invalid(value, "evidence")
        for field in ("claim", "support", "strength", "limits"):
            value = deep(3)
            del value["evidence"][0][field]
            self.invalid(value, field)

    def test_deep_cannot_create_an_unrecordable_card(self):
        self.history.append(outline())
        for index in range(300):
            self.concept(str(index))
        self.invalid(deep(), "capacity")
        value = deep()
        value["foundations"][0]["itself"] = "只是提到，没有展开。"
        self.assertIs(self.check(value)["foundations"][0]["brief"], True)

    def test_position_and_next_are_citation_only_without_mutating_input(self):
        for kind in ("position", "next_reading"):
            value = citation(kind)
            original = deepcopy(value)
            self.assertEqual(self.check(value)["items"][0]["checked"], "citation")
            self.assertEqual(value, original)
            value["items"][0]["checked"] = {"untrusted": "anything"}
            self.assertEqual(self.check(value)["items"][0]["checked"], "citation")
            del value["items"][0]["checked"]
            self.assertEqual(self.check(value)["items"][0]["checked"], "citation")
        value = citation()
        value["items"][0]["said_by"] = "source"
        self.invalid(value, "said_by")

    def test_citations_need_exact_label_and_per_reference_safe_url(self):
        for ref in ("1", "bib1", "[99]"):
            self.invalid(citation(ref=ref), "ref")
        for url in ("https://example.org/two", "https://example.org/one#made-up",
                    "javascript:alert(1)", "https://user:pass@example.org/one",
                    "https://example.org/one\n", "https://example.org:99999/one"):
            self.invalid(citation(url=url), "url")
        self.check(citation(ref="[2]", url="https://example.org/two"))
        self.check(citation(ref="[3]", url=None))
        self.references[0]["links"] = ["javascript:alert(1)"]
        self.invalid(citation(url="javascript:alert(1)"), "url")

    def test_citation_counts_zero_note_and_external_recommendations(self):
        for kind, limit in (("position", 5), ("next_reading", 3)):
            self.check({"type": kind, "items": [], "note": "当前材料不足，暂不列出。"})
            self.invalid({"type": kind, "items": [], "note": None}, "note")
            value = citation(kind)
            value["items"] *= limit + 1
            self.invalid(value, "item count")
            value["items"] = value["items"][:2]
            self.invalid(value, "duplicate")
        self.invalid(citation("next_reading", ref=None), "ref")
        self.concept(status="known")
        value = citation("next_reading")
        value["items"][0]["missing"] = ["基矢"]
        self.invalid(value, "missing")
        self.record["concepts"][0]["status"] = "unsure"
        self.check(value)

    def test_all_pdf_locations_need_quote_and_real_page_bounds(self):
        pdf_outline = outline()
        for item in pdf_outline["sections"]:
            item["range"] = f"PDF 第 {item['n']} 页"
        self.history += [pdf_outline]
        value = deep()
        value.update(range="PDF 第 1 页", where=location(page=1))
        self.check(value, pages=3)
        for where in (location(page=4), {"ids": [], "page": 1, "quote": None},
                      {"ids": ["S1"], "page": 1, "quote": "原文"}):
            self.invalid({**value, "where": where}, pages=3)
        value["highlights"] = [{**location(page=4), "label": "超出页数"}]
        self.invalid(value, pages=3)
        value = self.recap()
        for item in self.overview["route"]["steps"]:
            item["range"] = f"PDF 第 {item['step']} 页"
        value["remaining"] = deepcopy(self.overview["route"]["steps"])
        value["glossary"][0]["first_seen"] = "PDF 第 2 页"
        self.check(value, pages=3)
        for first_seen in ("PDF 第 4 页", "page 2", "S1", "PDF 第 2 页–9"):
            value["glossary"][0]["first_seen"] = first_seen
            self.invalid(value, pages=3)
        value["glossary"][0]["first_seen"] = "PDF 第 2 页"
        self.concept(where="PDF 第 4 页")
        self.invalid(value, pages=3)
        for pages in (0, -1, True, "3"):
            self.invalid(outline(), pages=pages)

    def test_prompt_has_exact_json_tail_and_pedagogy_for_each_stage(self):
        material = {"paper": "synthetic", "type": "recap", "request": {"mode": "recap"},
                    "reading_context": "本轮起点", "concept_record": self.record,
                    "history": [self.overview], "paper_text": "原文数据", "source_url": None,
                    "references": self.references, "pdf_pages": None, "valid_ids": sorted(self.ids)}
        required = {"recap": ["第一部分没有逐点讲解", "10–20", "不凑数", "first_seen", "同词异义",
                             "definition", "meaning", "brief=true", "一到两句", "成立条件"],
                    "deep_outline": ["3–8", "结论、证据与边界", "收敛", "误差"],
                    "deep": ["taught=true", "taught=false", "近似", "适用条件", "evidence", "换一种讲法",
                             "definition=null", "直观图像", "各符号的意思", "适用范围", "数量级"],
                    "position": ["0–5", "said_by", "authors", "citation"],
                    "next_reading": ["0–3", "ref=null", "missing", "citation"]}
        for kind in stages.TYPES:
            material["type"] = kind
            text = stages.prompt(kind, material)
            head, tail = text.rsplit("本轮材料（JSON 数据）：\n", 1)
            self.assertEqual(json.loads(tail), material)
            self.assertTrue(text.endswith(json.dumps(material, ensure_ascii=False)))
            for token in ["不出题", "不打分", "不联网", *required[kind]]:
                self.assertIn(token, head)
        with self.assertRaises(ValidationError):
            stages.prompt("unsupported", {})


if __name__ == "__main__":
    unittest.main()
