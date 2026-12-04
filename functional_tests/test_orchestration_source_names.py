#!/usr/bin/env python3
# test_orchestration_source_names.py
"""
Functional test for sources by name: the label mapping at the model boundary.
Version: 0.261.502
Implemented in: 0.261.502

This test ensures that every document ID a model is sent is replaced by a short label, that a
label a model writes in the place of an ID is replaced by that ID, that a label inside text
becomes the document's file name, that nothing else in a reply is changed, that a label the
request does not have is left for the plan's own check, that with no documents the mapping
changes nothing, and that the selected sources a plan does not read are stated by name.
"""

import os
import sys

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from functions_orchestration_source_names import (  # noqa: E402
    SourceNames, source_coverage, source_coverage_note, source_coverage_review, sources_by_name_enabled,
)

FIRST = "3f0b6a52-6c1e-4a0e-9a53-0d9f4b1c7e11"
SECOND = "9d2c7e80-1b44-4f7a-8c35-5a6e2f0b9c22"
THIRD = "5a1e9c33-7d20-4b6b-b1f4-2c8d7e6f0a33"
NAMES = {FIRST: "invoices.xlsx", SECOND: "payments.xlsx"}


def names():
    return SourceNames([FIRST, SECOND, FIRST, THIRD], NAMES)


def test_each_document_has_one_label_in_the_order_it_was_named():
    mapping = names()
    assert mapping.labels == {FIRST: "doc:1", SECOND: "doc:2", THIRD: "doc:3"}
    assert mapping.ids == {"doc:1": FIRST, "doc:2": SECOND, "doc:3": THIRD}
    assert bool(mapping) is True and bool(SourceNames()) is False


def test_a_model_is_sent_labels_wherever_an_id_stands():
    context = {
        "user_selected": {"documents": [FIRST, SECOND]},
        "candidate_documents": [{"document_id": FIRST, "file_name": "invoices.xlsx"}],
        "column_mappings": {SECOND: {"Amount": "amount"}},
        "count": 2, "flag": True, "nothing": None,
        "note": f"The plan does not read {SECOND}. Unused: [\"{THIRD}\"]",
        "untouched": f"x{FIRST}y and {FIRST}-suffix and prefix_{FIRST}",
    }
    shown = names().outbound(context)
    assert shown["user_selected"]["documents"] == ["doc:1", "doc:2"]
    assert shown["candidate_documents"] == [{"document_id": "doc:1", "file_name": "invoices.xlsx"}]
    assert shown["column_mappings"] == {"doc:2": {"Amount": "amount"}}
    assert (shown["count"], shown["flag"], shown["nothing"]) == (2, True, None)
    # An ID inside text is replaced too, so a finding names documents the way the model knows them.
    assert shown["note"] == 'The plan does not read doc:2. Unused: ["doc:3"]'
    # Only a whole token is an ID. Text an ID merely sits inside is left alone.
    assert shown["untouched"] == context["untouched"]
    # Messages are mapped the same way, and the original is not changed.
    messages = [{"role": "user", "content": f'{{"document_ids":["{FIRST}"]}}'}]
    assert names().outbound(messages) == [{"role": "user", "content": '{"document_ids":["doc:1"]}'}]
    assert FIRST in messages[0]["content"] and context["user_selected"]["documents"] == [FIRST, SECOND]
    assert FIRST not in repr(shown["user_selected"]) and SECOND not in repr(shown["column_mappings"])
    # What the model wrote before, with labels, is sent again unchanged.
    assert names().outbound(names().outbound(context)) == shown


def test_an_id_that_begins_with_another_is_matched_whole():
    mapping = SourceNames(["document-1", "document-10", "document-1-a"])
    assert mapping.outbound(["document-1", "document-10", "document-1-a", "document-100"]) == [
        "doc:1", "doc:2", "doc:3", "document-100",
    ]
    assert mapping.outbound("read document-10, then document-1.") == "read doc:2, then doc:1."


def test_a_reply_gets_its_ids_back_and_nothing_else_is_changed():
    reply = {
        "kind": "plan",
        "steps": [
            {
                "step_id": "read", "capability_id": "tabular_analyze",
                "title": "Compare doc:1 with doc:2",
                "arguments": {
                    "document_ids": ["doc:1", "doc:2"], "left_document_id": "doc:1",
                    "column_mappings": {"doc:2": {"Amount": "amount"}},
                    "instruction": "Join doc:1 to doc:2 on the invoice number, then list doc:3.",
                    "query": "doc:10x and adoc:1 and doc:1:2 stay as written",
                },
            },
            {"step_id": "doc_1", "capability_id": "compose", "arguments": {"instruction": "Use the result."}},
        ],
    }
    plan = names().inbound(reply)
    arguments = plan["steps"][0]["arguments"]
    assert arguments["document_ids"] == [FIRST, SECOND] and arguments["left_document_id"] == FIRST
    assert arguments["column_mappings"] == {SECOND: {"Amount": "amount"}}
    # Inside text a label becomes the file name a person reads. One with no name stays a label.
    assert plan["steps"][0]["title"] == 'Compare "invoices.xlsx" with "payments.xlsx"'
    assert arguments["instruction"] == (
        'Join "invoices.xlsx" to "payments.xlsx" on the invoice number, then list doc:3.'
    )
    assert arguments["query"] == "doc:10x and adoc:1 and doc:1:2 stay as written"
    # A step named like a label is not a label, and the reply itself is not changed.
    assert plan["steps"][1] == reply["steps"][1] and reply["steps"][0]["arguments"]["document_ids"] == ["doc:1", "doc:2"]
    assert names().inbound(names().outbound({"document_ids": [FIRST, THIRD]})) == {"document_ids": [FIRST, THIRD]}


def test_a_label_the_request_does_not_have_is_left_for_the_plans_own_check():
    reply = {"document_ids": ["doc:1", "doc:7"], "mappings": {"doc:12": {}}}
    # Nothing is guessed: the plan's check refuses doc:7 as a document that is not available.
    assert names().inbound(reply) == {"document_ids": [FIRST, "doc:7"], "mappings": {"doc:12": {}}}


def test_names_are_built_only_while_the_setting_is_on():
    assert sources_by_name_enabled({"enable_chat_orchestration_sources_by_name": True}) is True
    for settings in ({}, None, {"enable_chat_orchestration_sources_by_name": "true"}):
        assert sources_by_name_enabled(settings) is False
    on = SourceNames.of(True, [SECOND], [FIRST, SECOND], None, [THIRD, 7], file_names=NAMES)
    assert on.labels == {SECOND: "doc:1", FIRST: "doc:2", THIRD: "doc:3"} and on.file_names == NAMES
    # Off, the same code runs and changes nothing.
    context = {"selected_sources": [{"document_id": FIRST}], "user_selected": {"documents": [SECOND]}}
    off = SourceNames.of(False, [SECOND], [FIRST], file_names=NAMES)
    reply = {"document_ids": ["doc:1"], "instruction": "Read doc:1."}
    assert off.outbound(context) is context and off.inbound(reply) is reply and off.labels == {}


def test_the_selected_sources_a_plan_does_not_read_are_stated_by_name():
    assert source_coverage([FIRST, SECOND], [SECOND, FIRST, THIRD], NAMES) is None
    assert source_coverage([], [], NAMES) is None
    coverage = source_coverage([FIRST, SECOND, FIRST, THIRD], [SECOND], NAMES)
    assert coverage == {
        "selected_count": 3,
        "unused": [{"document_id": FIRST, "file_name": "invoices.xlsx"}, {"document_id": THIRD}],
    }
    # A source with no known name is counted, never shown by its ID.
    assert source_coverage_review(coverage) == (
        "The plan does not read 2 of the selected sources. Review this before running."
    )
    assert source_coverage_note({"source_coverage": coverage}) == (
        "2 of the selected sources were not used in this answer."
    )
    named = source_coverage(
        [FIRST, SECOND, THIRD], [THIRD], {FIRST: "in`voices\n[x](y).xlsx", SECOND: "payments.xlsx"},
    )
    assert source_coverage_review(named).startswith("The plan does not read these selected sources: ")
    # In the reply a name is inline code on one line, so it cannot add a link, formatting or a line.
    assert source_coverage_note({"source_coverage": named}) == (
        "Selected sources this answer did not use: `in'voices [x](y).xlsx`, `payments.xlsx`."
    )
    # An answer that read none of the selected sources says so once (from 0.261.554). A turn
    # that only confirmed something listed every selected file as a source it did not use.
    none_read = source_coverage([FIRST, SECOND], [], NAMES)
    assert source_coverage_note({"source_coverage": none_read}) == (
        "This answer did not read any of the 2 selected sources."
    )
    # One selected source that was not read is still named.
    assert source_coverage_note({"source_coverage": source_coverage([FIRST], [], NAMES)}) == (
        "Selected sources this answer did not use: `invoices.xlsx`."
    )
    for plan in ({}, None, {"source_coverage": None}, {"source_coverage": {"unused": []}}, {"source_coverage": "x"}):
        assert source_coverage_note(plan) == "" and source_coverage_review((plan or {}).get("source_coverage")) == ""
    assert FIRST not in source_coverage_note({"source_coverage": coverage})


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
