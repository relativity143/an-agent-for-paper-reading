"""Offline tests for deep concept transitions and pure M5 receipt projections."""

from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from server.records import apply_feedback, empty_record, mark_displayed
from server.stage_receipts import glossary_markdown, log_entry
from m5_fixtures import BASIS_DEFINITION, BASIS_TEACHING


OLD = "2026-11-15T08:30:00Z"
NOW = "2026-11-16T08:41:00Z"
LATER = "2026-11-16T08:42:00Z"
PAPER = "2601.00001v1"


def concept(name, status="explained", source="old-point"):
    return {"name": name, "status": status, "explained_in": source,
            "where": "S1.p1" if source else None, "note": "Reader note", "updated": OLD}


def record(*items):
    return {"version": 4, "concepts": list(items)}


def deep(*taught, used=()):
    return {"id": "deep-2", "paper": PAPER, "type": "deep", "section": 2,
            "sections_total": 3, "title": "Derivation", "range": "S2–S3",
            "where": {"ids": ["S2.p1", "S2.p2"], "page": None, "quote": None},
            "foundations": [dict(name=name, taught=True, brief=False, definition=BASIS_DEFINITION,
                                 itself=BASIS_TEACHING, explained_at=None)
                            for name in taught] +
                           [dict(name=name, taught=False, definition=None, itself=None, explained_at="S1.p1")
                            for name in used],
            "assumes": [{"concept": "Only assumed", "status": "new"}],
            "unexpanded": ["Only mentioned"]}


def feedback(kind, name=None, **extra):
    value = {"explanation": "deep-2", "kind": kind, **extra}
    if name is not None:
        value["concept"] = name
    return value


def by_name(value):
    return {item["name"]: item for item in value["concepts"]}


def recap():
    return {"id": "recap-1", "paper": PAPER, "type": "recap",
            "steps": [{"step": 1, "name": "Setup", "covered": [
                {"point": "One", "foundations": ["Taught", "TAUGHT"]}]}],
            "off_route": [{"point": "Question", "foundations": ["Extra"]}],
            "next": "Read the complete explanation when ready.",
            "glossary": [
                {"term": name, "definition": BASIS_DEFINITION, "meaning": "Its meaning and role", "first_seen": "S1.p1",
                 "explained_at": None if status == "untaught" else "S2.p1", "status": status}
                for name, status in [("Known", "known"), ("Taught", "explained"),
                                     ("Uncertain", "unsure"), ("Future", "untaught")]]}


def field(kind="position", checked="abstract"):
    item = {"name": "Related work", "ref": "[3]", "checked": checked,
            "url": "https://example.org/paper"}
    if kind == "position":
        item.update(role="foundation", said_by="source", what="A result", relation="Builds on this")
    else:
        item.update(kind="foundation", missing=["Needed basis"], why="Prepare for this result")
    return {"id": "field-1", "paper": PAPER, "type": kind, "items": [item], "note": None}


class DeepRecordTests(unittest.TestCase):
    def test_display_records_only_actually_taught_and_deduplicates(self):
        value = deep(" Taught ", "TAUGHT", used=["Only used"])
        before = deepcopy(value)
        result = mark_displayed(empty_record(), value, NOW)
        self.assertEqual(result["version"], 1)
        self.assertEqual(set(by_name(result)), {"Taught"})
        item = result["concepts"][0]
        self.assertEqual((item["status"], item["explained_in"], item["where"]),
                         ("explained", "deep-2", "S2.p1"))
        self.assertEqual(mark_displayed(result, value, LATER), result)
        self.assertEqual(value, before)

    def test_display_refreshes_sources_without_promoting_known_or_unsure(self):
        current = record(concept("Known", "known"), concept("Uncertain", "unsure"), concept("Used"))
        before = deepcopy(current)
        result = mark_displayed(current, deep("KNOWN", "Uncertain", used=["Used"]), NOW)
        self.assertEqual(result["version"], 5)
        for name, status in [("Known", "known"), ("Uncertain", "unsure")]:
            item = by_name(result)[name]
            self.assertEqual(item["status"], status)
            self.assertEqual(item["note"], "Reader note")
            self.assertEqual((item["explained_in"], item["where"], item["updated"]),
                             ("deep-2", "S2.p1", NOW))
        self.assertEqual(by_name(result)["Used"], by_name(current)["Used"])
        self.assertEqual(current, before)

    def test_brief_deep_foundations_preserve_status_and_stay_out_of_the_log(self):
        current = record(concept("Known", "known"), concept("Previously taught"), concept("Uncertain", "unsure"))
        value = deep("Known", "Previously taught", "Uncertain", "New")
        for item in value["foundations"]:
            item.update(brief=True, itself="只简单提到。")
        self.assertEqual(mark_displayed(current, value, NOW), current)
        self.assertEqual(log_entry(value)["explained"], [])

    def test_legacy_pending_deep_keeps_original_display_and_log_behavior(self):
        value = deep("Old")
        item = value["foundations"][0]
        del item["brief"], item["definition"]
        item["itself"] = "Old short explanation."
        before = deepcopy(value)
        self.assertEqual(by_name(mark_displayed(empty_record(), value, NOW))["Old"]["status"], "explained")
        self.assertEqual(log_entry(value)["explained"], ["Old"])
        self.assertEqual(value, before)

    def test_pdf_uses_real_page_label_for_taught_concepts(self):
        value = deep("Taught")
        value["where"] = {"ids": [], "page": 12, "quote": "Source excerpt"}
        result = mark_displayed(empty_record(), value, NOW)
        self.assertEqual(result["concepts"][0]["where"], "PDF 第 12 页")

    def test_no_taught_foundations_and_other_stages_leave_record_unchanged(self):
        current = record(concept("Known", "known"))
        for value in [deep(used=["Known"]), recap(),
                      {"id": "outline", "type": "deep_outline"}, field(), field("next_reading")]:
            with self.subTest(kind=value["type"]):
                self.assertEqual(mark_displayed(current, value, NOW), current)

    def test_unclear_only_marks_taught_unknowns_and_keeps_known_untouched(self):
        current = record(concept("Known", "known"), concept("Taught"), concept("Used"))
        result = apply_feedback(current, deep("Known", "Taught", "New", used=["Used"]),
                                feedback("unclear", note="Still unclear"), NOW)
        self.assertEqual(result["version"], 5)
        for name in ("Known", "Used"):
            self.assertEqual(by_name(result)[name], by_name(current)[name])
        for name in ("Taught", "New"):
            self.assertEqual(by_name(result)[name]["status"], "unsure")
            self.assertEqual(by_name(result)[name]["note"], "Still unclear")
        self.assertEqual(by_name(result)["New"]["explained_in"], "deep-2")
        self.assertEqual(by_name(result)["Taught"]["explained_in"], "old-point")
        self.assertEqual(apply_feedback(result, deep("Known", "Taught", "New", used=["Used"]),
                                        feedback("unclear", note="Still unclear"), LATER), result)

    def test_named_feedback_sources_only_what_this_segment_taught(self):
        value = deep("Taught", used=["Used"])
        for kind, status in [("stuck", "unsure"), ("known", "known")]:
            for name in ("Taught", "Used", "Manual"):
                with self.subTest(kind=kind, name=name):
                    result = apply_feedback(empty_record(), value, feedback(kind, name), NOW)
                    item = result["concepts"][0]
                    self.assertEqual(item["status"], status)
                    self.assertEqual(item["explained_in"], "deep-2" if name == "Taught" else None)

    def test_feedback_preserves_existing_source_and_omitted_note(self):
        current = record(concept("Known", "known"))
        result = apply_feedback(current, deep("Known"), feedback("stuck", "Known"), NOW)
        item = result["concepts"][0]
        self.assertEqual((item["explained_in"], item["note"]), ("old-point", "Reader note"))
        self.assertEqual(item["status"], "unsure")

    def test_invalid_deep_names_boolean_and_capacity_fail_atomically(self):
        current = record(*(concept(str(i)) for i in range(300)))
        before = deepcopy(current)
        invalid = [deep("new"), deep(" "), deep("n" * 81), deep(None)]
        for taught in (1, "true", None):
            value = deep("0")
            value["foundations"][0]["taught"] = taught
            invalid.append(value)
        invalid.extend([dict(deep(), foundations=None), dict(deep(), foundations=[None])])
        for value in invalid:
            with self.subTest(value=str(value)[:80]), self.assertRaises(ValueError):
                mark_displayed(current, value, NOW)
        self.assertEqual(current, before)


class GlossaryTests(unittest.TestCase):
    def test_exact_columns_labels_heading_date_and_missing_location(self):
        text = glossary_markdown(recap(), title="Synthetic paper", generated_at=NOW)
        self.assertIn("# 术语表：Synthetic paper（2601.00001v1）", text)
        self.assertIn("生成于 2026-11-16。", text)
        self.assertIn("以本篇概念记录为准", text)
        self.assertIn("| 术语或符号 | 定义 | 本文中的意思 | 首次出现 | 讲过的位置 | 状态 |", text)
        for status in ("确认懂了", "讲过", "仍不确定", "未讲"):
            self.assertIn(" | " + status + " |", text)
        self.assertIn(f"| Future | {BASIS_DEFINITION} | Its meaning and role | S1.p1 | — | 未讲 |", text)

    def test_legacy_snapshot_keeps_its_original_columns(self):
        value = recap()
        for item in value["glossary"]:
            del item["definition"]
        text = glossary_markdown(value)
        self.assertIn("| 术语或符号 | 本文中的意思 | 首次出现 | 讲过的位置 | 状态 |", text)
        self.assertIn("| Future | Its meaning and role | S1.p1 | — | 未讲 |", text)

    def test_cells_escape_pipes_newlines_and_raw_html_preserving_math(self):
        value = recap()
        value["glossary"] = [{"term": r"$|x\rangle$", "definition": "vector | basis\n<state>",
                              "meaning": "one|two\nnext\r\nlast<script>",
                              "first_seen": "PDF 第 2 页", "explained_at": None, "status": "untaught"}]
        text = glossary_markdown(value)
        row = text.splitlines()[-1]
        self.assertEqual(row.count("|"), 7)
        self.assertIn("vector &#124; basis<br>&lt;state&gt;", row)
        self.assertIn(r"$&#124;x\rangle$", row)
        self.assertIn("one&#124;two<br>next<br>last&lt;script&gt;", row)
        self.assertTrue(text.endswith("\n"))

    def test_empty_snapshot_is_full_document_and_has_no_invented_date(self):
        value = recap()
        value["glossary"] = []
        text = glossary_markdown(value)
        self.assertIn("# 术语表：" + PAPER, text)
        self.assertNotIn("生成于", text)
        self.assertEqual(len([line for line in text.splitlines() if line.startswith("|")]), 2)

    def test_projection_does_not_read_files_or_mutate_snapshot(self):
        value = recap()
        original = deepcopy(value)
        with patch("builtins.open", side_effect=AssertionError("Unexpected file read")), \
                patch.object(Path, "read_text", side_effect=AssertionError("Unexpected file read")):
            first = glossary_markdown(value)
            self.assertEqual(glossary_markdown(value), first)
            log_entry(value)
        self.assertEqual(value, original)


class StageLogTests(unittest.TestCase):
    def test_recap_collects_only_actual_covered_foundations_and_glossary_terms(self):
        value = recap()
        result = log_entry(value)
        self.assertEqual(result["type"], "recap")
        self.assertIsNone(result["where"])
        self.assertEqual(result["covered"], ["Taught", "Extra"])
        self.assertEqual(result["terms"], [item["term"] for item in value["glossary"]])
        self.assertNotIn("time", result)
        self.assertNotIn("segment", result)
        self.assertNotIn("step", result)
        self.assertNotIn("explained", result)

    def test_deep_log_separates_teaching_from_reuse_and_has_real_segment_range(self):
        value = deep("Taught", "TAUGHT", used=["Used"])
        result = log_entry(value)
        self.assertEqual((result["type"], result["segment"], result["where"]), ("deep", 2, "S2–S3"))
        self.assertEqual(result["explained"], ["Taught"])
        self.assertEqual(result["uses"], ["Used"])
        self.assertEqual(result["unexpanded_terms"], ["Only mentioned"])
        self.assertEqual(result["explanation_id"], "deep-2")
        result["unexpanded_terms"].append("Changed")
        self.assertEqual(value["unexpanded"], ["Only mentioned"])

    def test_directory_has_no_fictitious_taught_segment_log(self):
        self.assertIsNone(log_entry({"type": "deep_outline", "id": "outline"}))

    def test_field_logs_map_verified_roles_names_and_next_missing(self):
        for kind in ("position", "next_reading"):
            with self.subTest(kind=kind):
                value = field(kind)
                before = deepcopy(value)
                result = log_entry(value)
                self.assertEqual((result["type"], result["kind"]),
                                 ("field", "position" if kind == "position" else "next"))
                self.assertIsNone(result["where"])
                self.assertEqual(result["items"][0]["role"], "foundational")
                self.assertEqual(result["items"][0]["label"], "[3]")
                self.assertEqual(result["items"][0]["title"], "Related work")
                self.assertEqual(result["items"][0]["checked"], "abstract")
                if kind == "next_reading":
                    self.assertEqual(result["items"][0]["missing"], ["Needed basis"])
                    result["items"][0]["missing"].append("Changed")
                self.assertEqual(value, before)

    def test_citation_empty_or_unlinked_lists_do_not_claim_verified_field_log(self):
        for kind in ("position", "next_reading"):
            citation = field(kind, "citation")
            empty = dict(field(kind), items=[])
            for url in (None, "ftp://example.org/paper", "https://example.org/has space", "http://["):
                invalid_link = field(kind)
                invalid_link["items"][0]["url"] = url
                with self.subTest(kind=kind, url=url):
                    self.assertIsNone(log_entry(invalid_link))
            self.assertIsNone(log_entry(citation))
            self.assertIsNone(log_entry(empty))
            combined = field(kind, "fulltext")
            combined["items"] += citation["items"]
            result = log_entry(combined)
            self.assertEqual(len(result["items"]), 1)
            self.assertEqual(result["items"][0]["checked"], "fulltext")

    def test_outputs_pass_existing_store_validator_without_profile_changes(self):
        # The shared core is exercised unchanged, using only this isolated paper.
        from server.service import core
        with tempfile.TemporaryDirectory(prefix="paperread-stage-records-") as home:
            store = core.Store(home)
            path = Path(home) / "papers" / PAPER
            core.write_json(path / "paper.json", {})
            profile = Path(home) / "profile.json"
            profile.write_text('{"sentinel":"do not touch"}', encoding="utf-8")
            before = profile.read_bytes()
            values = [recap(), deep("Taught", used=["Used"]), field(), field("next_reading")]
            for value in values:
                entry = store.log_add(PAPER, log_entry(value))
                self.assertIn("time", entry)
            self.assertEqual([entry["type"] for entry in store.log_show(PAPER, last=0)],
                             ["recap", "deep", "field", "field"])
            self.assertEqual(profile.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
