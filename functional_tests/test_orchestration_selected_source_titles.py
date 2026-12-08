#!/usr/bin/env python3
# test_orchestration_selected_source_titles.py
"""
Functional test for selected sources described by their stored titles, and offered as choices.
Version: 1.0.100
Implemented in: 1.0.100

This test ensures that the request resolver and the planner see each selected source's own
stored title and abstract (not only its file name), that descriptions and then titles are the first
thing left out when the planning context is full, and that a "which item did you mean"
question (conversation_target) offers the selected sources it names as choices, written by
the server, beside the conversation items its author wrote (run 19, FEMA-08).
"""

import importlib
import json
import os
import sys
from unittest.mock import patch

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_selected_source_planning import source_context  # noqa: E402,F401
from test_orchestration_source_kind_planning import (  # noqa: E402,F401
    modules, real_http_harness, source_runtime,
)


__all__ = ["modules", "real_http_harness", "source_runtime", "source_context"]

BRIEFING = "briefing-doc"
REPORT = "report-doc"


def manifest_source(identifier, file_name, *, title=None, abstract=None):
    return {
        "document_id": identifier, "file_name": file_name, "source_kind": "narrative",
        "title": title, "abstract": abstract,
        "source_version": 1, "source_revision": "revision-1",
        "scope": "personal", "scope_id": "owner", "authorization_status": "authorized",
    }


def selected(source_context):
    return source_context.build_selected_source_context(
        [
            manifest_source(
                BRIEFING, "fc1-ics-201.pdf", title="ICS 201 Incident Briefing",
                abstract="The initial incident briefing form: situation, objectives and resources.",
            ),
            manifest_source(REPORT, "notes.pdf"),
        ],
        read_bytes=lambda *args, **kwargs: pytest.fail("Narrative sources are not downloaded."),
    )


def which_item_question(**context):
    return {
        "kind": "elicitation", "message": "Which item should I take the structure from?",
        "clarification_context": {"reason": "conversation_target", "document_ids": [BRIEFING], **context},
        "requested_schema": {
            "type": "object",
            "properties": {"item": {"type": "string", "title": "Which item do you mean?"}},
            "required": ["item"],
        },
        "ui_hints": {"fields": {"item": {
            "input": "choices", "allow_custom": True,
            "choices": [{"value": "The situation report from earlier", "label": "Earlier situation report"}],
        }}},
    }


def test_planning_entry_carries_stored_title_and_description(source_context):
    briefing, report = selected(source_context)
    assert briefing["title"] == "ICS 201 Incident Briefing"
    assert briefing["description"].startswith("The initial incident briefing form")
    # A record with no stored title or abstract adds nothing, rather than an empty field.
    assert "title" not in report and "description" not in report
    # The planning revision fence is unchanged by the description.
    assert briefing["revision"] == source_context.source_planning_revision(
        manifest_source(BRIEFING, "fc1-ics-201.pdf"),
    )


def test_resolver_sees_title_and_description(source_runtime, source_context):
    planner = source_runtime.harness.planner
    snapshot = source_runtime.context.build_conversation_snapshot([{
        "id": "u1", "role": "user", "content": "Write a situation report for the flood.",
        "timestamp": "2026-12-07T00:00:00+00:00",
    }])
    reply = {
        "relationship": "follow_up", "resolved_message": "Use the ICS 201 briefing's structure.",
        "message_ids": ["u1"], "requires_retrieval": True, "clarification": "",
    }
    with patch.object(planner, "resolve_planner_client", return_value=(object(), "offline")), \
            patch.object(planner, "_call_planner", return_value=(json.dumps(reply), None)) as call:
        planner.resolve_conversation_request(
            "Use the structure from the reference briefing.", snapshot,
            seeds={"document_ids": [BRIEFING, REPORT]}, selected_sources=selected(source_context),
        )
    payload = json.loads(call.call_args.args[2][1]["content"])
    by_id = {item["document_id"]: item for item in payload["selected_sources"]}
    assert by_id[BRIEFING]["title"] == "ICS 201 Incident Briefing"
    assert "incident briefing form" in by_id[BRIEFING]["description"]
    assert set(by_id[REPORT]) == {"document_id", "file_name", "source_kind", "availability"}
    assert "stored title and abstract" in call.call_args.args[2][0]["content"]


def test_manifest_and_candidates_take_title_and_abstract_from_the_record(source_runtime, source_context):
    runtime = source_runtime
    documents = runtime.harness.config.cosmos_user_documents_container
    record = documents.read_item("narrative-doc", "narrative-doc")
    documents.upsert_item({
        **record, "title": "ICS 201 Incident Briefing",
        "abstract": "The initial incident briefing form.\n  Situation and objectives.",
    })
    seeds = {"document_ids": ["narrative-doc"], "doc_scope": "all",
             "document_labels": {"narrative-doc": "Composer label"}}
    candidates, _ = runtime.context.resolve_candidate_documents("Use the briefing.", "owner", seeds=seeds)
    enriched = runtime.context.enrich_planner_candidates(
        candidates, "owner", conversation_id="conversation-1", seeds=seeds,
        selected_source_context_reader=lambda sources: source_context.build_selected_source_context(
            sources, read_bytes=lambda *args, **kwargs: pytest.fail("No narrative download."),
        ),
    )
    assert enriched[0]["title"] == "ICS 201 Incident Briefing"
    planning = enriched[0]["planning_source"]
    assert planning["title"] == "ICS 201 Incident Briefing"
    # Whitespace in the stored abstract is collapsed; the text is the record's own.
    assert planning["description"] == "The initial incident briefing form. Situation and objectives."


def test_descriptions_then_titles_are_left_out_before_any_identity(source_context):
    sources = [
        manifest_source(f"document-{index}", f"file-{index}.pdf", title=f"Title {index}", abstract="x" * 400)
        for index in range(100)
    ]
    projected = source_context.build_selected_source_context(
        sources, read_bytes=lambda *args, **kwargs: pytest.fail("No narrative download."),
    )
    assert len(projected) == 100
    assert [entry["document_id"] for entry in projected] == [f"document-{index}" for index in range(100)]
    for field in ("description", "title"):
        kept = [field in entry for entry in projected]
        # The last sources lose theirs first.
        assert kept == sorted(kept, reverse=True)
    # Every description goes before any title.
    assert not any("description" in entry for entry in projected) or all("title" in entry for entry in projected)
    assert "description" not in projected[-1] and "title" in projected[0]
    assert len(json.dumps(projected, ensure_ascii=False, separators=(",", ":"))) <= source_context.MAX_CONTEXT_BYTES

    # A smaller selection keeps every title and description.
    few = source_context.build_selected_source_context(
        sources[:5], read_bytes=lambda *args, **kwargs: pytest.fail("No narrative download."),
    )
    assert all(entry["title"] and entry["description"] for entry in few)


def test_which_item_question_offers_the_named_sources(source_context):
    question = which_item_question(field="item")
    revised = source_context.offer_selected_sources(question, selected(source_context))
    choices = revised["ui_hints"]["fields"]["item"]["choices"]
    assert choices[0]["value"] == "The situation report from earlier"
    assert choices[1] == {
        "value": BRIEFING, "label": "ICS 201 Incident Briefing",
        "description": "fc1-ics-201.pdf — The initial incident briefing form: situation, objectives and resources.",
    }
    assert revised["ui_hints"]["fields"]["item"]["allow_custom"] is True
    assert question["ui_hints"]["fields"]["item"]["choices"] != choices  # The input is not changed.
    schema = importlib.import_module("functions_orchestration_schema")
    normalized = schema.normalize_elicitation(revised, run_id=None)
    assert [choice["value"] for choice in normalized["ui_hints"]["fields"]["item"]["choices"]] == [
        "The situation report from earlier", BRIEFING,
    ]


def test_closed_and_plain_which_item_fields(source_context):
    closed = which_item_question(field="item")
    closed["requested_schema"]["properties"]["item"]["enum"] = ["The situation report from earlier"]
    closed["ui_hints"]["fields"]["item"]["allow_custom"] = False
    revised = source_context.offer_selected_sources(closed, selected(source_context))
    assert revised["requested_schema"]["properties"]["item"]["enum"] == [
        "The situation report from earlier", BRIEFING,
    ]
    schema = importlib.import_module("functions_orchestration_schema")
    schema.normalize_elicitation(revised, run_id=None)

    plain = which_item_question(field="item", document_ids=[REPORT, BRIEFING])
    plain.pop("ui_hints")
    revised = source_context.offer_selected_sources(plain, selected(source_context))
    hint = revised["ui_hints"]["fields"]["item"]
    # A source with no stored title is labelled by its file name.
    assert [(choice["value"], choice["label"]) for choice in hint["choices"]] == [
        (REPORT, "notes.pdf"), (BRIEFING, "ICS 201 Incident Briefing"),
    ]
    assert hint["allow_custom"] is True
    schema.normalize_elicitation(revised, run_id=None)


def test_other_questions_are_unchanged(source_context):
    sources = selected(source_context)
    for context in (
        {"reason": "conversation_target", "document_ids": []},
        {"reason": "user_intent", "document_ids": [BRIEFING]},
    ):
        question = {**which_item_question(), "clarification_context": context}
        assert source_context.offer_selected_sources(question, sources) is question
    assert source_context.offer_selected_sources(which_item_question(), []) is not None


@pytest.mark.parametrize("change, reason", [
    (lambda question: None, "which_item_field_required"),
    (lambda question: question["clarification_context"].update(field="missing"), "which_item_field_required"),
    (lambda question: question["clarification_context"].update(field="item")
     or question["ui_hints"]["fields"]["item"].update(input="files"), "which_item_field_not_choices"),
    (lambda question: question["clarification_context"].update(field="item")
     or question["requested_schema"]["properties"]["item"].update(type="number"), "which_item_field_not_choices"),
    (lambda question: question["clarification_context"].update(field="item")
     or question["ui_hints"]["fields"]["item"].update(
         choices=[{"value": f"item {index}"} for index in range(40)]), "which_item_choices_over_limit"),
])
def test_which_item_refusals_are_typed(source_context, change, reason):
    question = which_item_question()
    change(question)
    with pytest.raises(source_context.SourceClarificationError) as refusal:
        source_context.offer_selected_sources(question, selected(source_context))
    assert refusal.value.reason == reason
    assert reason in source_context.WHICH_ITEM_CORRECTIONS


def test_planner_corrects_a_missing_field_then_offers_the_source(source_runtime, source_context):
    harness = source_runtime.harness
    sources = selected(source_context)
    context = source_runtime.context.build_planner_context(
        "Use the structure from the reference briefing.",
        seeds={"document_ids": [BRIEFING, REPORT]}, selected_sources=sources,
    )
    assert context["selected_sources"][0]["title"] == "ICS 201 Incident Briefing"
    harness.replies = [
        json.dumps(which_item_question()),
        json.dumps(which_item_question(field="item")),
    ]
    kind, question = harness.planner.plan_request(
        "Use the structure from the reference briefing.", context, "conversation-1", "owner",
        settings=harness.settings, seeds={"document_ids": [BRIEFING, REPORT]},
        authorized_document_ids=[BRIEFING, REPORT],
        request_context=harness.services().capability_request_bindings(),
    )
    assert kind == "elicitation"
    assert len(harness.model_calls) == 2
    correction = harness.model_calls[1]["messages"][-1]["content"]
    assert "which_item_field_required" in correction and "clarification_context.field" in correction
    choices = question["ui_hints"]["fields"]["item"]["choices"]
    assert [choice["value"] for choice in choices] == ["The situation report from earlier", BRIEFING]
    assert choices[1]["label"] == "ICS 201 Incident Briefing"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
