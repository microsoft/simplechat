#!/usr/bin/env python3
# test_orchestration_selection_is_scope.py
"""
Functional test for the selection as the answer to a which-source question.
Version: 1.0.115
Implemented in: 1.0.115

This test ensures that when a person selected several sources, the planner's question about
which of them to use stands only when the request singles some out without naming them, as
the resolver states it in a typed reference (run 20: TRIB-08 t1 and ARMY-10 t1 asked; FEMA-11
still asks). A question that stands lets the person choose several of the sources it offers.
"""

import importlib
import json
import os
import sys

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_selected_source_planning import source_context  # noqa: E402,F401
from test_orchestration_source_kind_planning import (  # noqa: E402,F401
    modules, real_http_harness, source_runtime,
)
from test_support.orchestration_harness_execution import compose_step, input_binding  # noqa: E402


__all__ = ["modules", "real_http_harness", "source_runtime", "source_context"]


def manifest_source(identifier, file_name, *, title=None):
    return {
        "document_id": identifier, "file_name": file_name, "source_kind": "narrative",
        "title": title, "source_version": 1, "source_revision": "revision-1",
        "scope": "personal", "scope_id": "owner", "authorization_status": "authorized",
    }


def selected(source_context, *files):
    return source_context.build_selected_source_context(
        [manifest_source(identifier, name, title=title) for identifier, name, title in files],
        read_bytes=lambda *args, **kwargs: pytest.fail("Narrative sources are not downloaded."),
    )


PROJECT = [
    ("project-charter", "project-charter.md", "Project charter"),
    ("project-budget", "project-budget.md", "Project budget"),
    ("project-schedule", "project-schedule.md", "Project schedule"),
]
SITE = [(f"site-{index}", f"site-preparation-{index}.md", f"Training site preparation {index}") for index in range(5)]
COMMS = [("comms-manual", "handset-manual.md", "Handset manual")]
BRIEFINGS = [
    ("briefing-tagged", "briefing-tagged.pdf", "Operational briefing"),
    ("briefing-untagged", "briefing-untagged.pdf", "Operational briefing"),
    ("resource-totals", "resource-totals.csv", None),
]


def which_source_question(document_ids, *, field="source", array=False):
    rules = {"type": "string", "title": "Which source should I use?"}
    if array:
        rules = {"type": "array", "title": "Which sources should I use?", "items": {"type": "string"}}
    question = {
        "kind": "elicitation", "message": "I need to know which source to use.",
        "clarification_context": {"reason": "source_selection", "document_ids": list(document_ids)},
        "requested_schema": {"type": "object", "properties": {"source": rules}, "required": ["source"]},
        "ui_hints": {"fields": {"source": {
            "input": "choices", "allow_custom": True,
            "choices": [{"value": "All selected project materials"}],
        }}},
    }
    if field:
        question["clarification_context"]["field"] = field
    return question


def plan_over(document_ids):
    answer = compose_step("draft", inputs={
        "evidence": {"binding": input_binding("gather", "prepared"), "allow_partial": False},
    })
    answer["arguments"]["knowledge_basis"] = "sources"
    answer["delivers"] = ["answer"]
    return {
        "kind": "plan",
        "deliverables": [{
            "id": "answer", "kind": "answer", "requested": "explicit",
            "description": "An answer grounded in the selected sources.", "status": "planned",
        }],
        "steps": [
            {"step_id": "gather", "capability_id": "document_search",
             "arguments": {"query": "Summarize the selected sources.", "document_ids": list(document_ids)}},
            answer,
        ],
        "final_response": input_binding("draft"),
    }


def plan_request(source_runtime, sources, message, replies):
    harness = source_runtime.harness
    identifiers = [source["document_id"] for source in sources]
    context = source_runtime.context.build_planner_context(
        message, seeds={"document_ids": identifiers}, selected_sources=sources,
    )
    harness.replies = [json.dumps(reply) for reply in replies]
    return harness.planner.plan_request(
        message, context, "conversation-1", "owner",
        settings=harness.settings, seeds={"document_ids": identifiers},
        authorized_document_ids=identifiers,
        request_context=harness.services().capability_request_bindings(),
    )


# --- the typed reference ------------------------------------------------------------------

@pytest.mark.parametrize("value, reason", [
    (None, "selection_scope_required"),
    ({"scope": "most"}, "selection_scope_required"),
    ({"scope": "named", "document_ids": "project-budget"}, "selection_reference_invalid"),
    ({"scope": "named", "document_ids": ["unknown"]}, "selection_reference_invalid"),
    ({"scope": "named", "document_ids": ["project-budget", "project-budget"]}, "selection_reference_invalid"),
    ({"scope": "named", "document_ids": []}, "selection_reference_mismatch"),
    ({"scope": "unnamed", "document_ids": ["project-budget"]}, "selection_reference_mismatch"),
    ({"scope": "whole_selection", "document_ids": ["project-budget"]}, "selection_reference_mismatch"),
    ({"scope": "other", "document_ids": ["project-budget"]}, "selection_reference_mismatch"),
])
def test_reference_refusals_are_typed(source_context, value, reason):
    with pytest.raises(source_context.SourceClarificationError) as refusal:
        source_context.normalize_selection_reference(value, selected(source_context, *PROJECT))
    assert refusal.value.reason == reason


def test_reference_keeps_selection_order(source_context):
    reference = source_context.normalize_selection_reference(
        {"scope": "unnamed", "document_ids": ["project-schedule", "project-charter"]},
        selected(source_context, *PROJECT),
    )
    assert reference == {"scope": "unnamed", "document_ids": ["project-charter", "project-schedule"]}
    assert source_context.normalize_selection_reference(
        {"scope": "whole_selection"}, selected(source_context, *PROJECT),
    ) == {"scope": "whole_selection", "document_ids": []}


@pytest.mark.parametrize("scope, document_ids, reason", [
    ("whole_selection", ["project-charter"], "selection_is_scope"),
    ("whole_selection", [], "selection_is_scope"),
    ("named", ["project-charter"], "selected_sources_named"),
    ("unnamed", [], "selection_question_not_about_selection"),
    ("other", ["project-charter"], "selection_question_about_selection"),
])
def test_questions_the_selection_answers_are_refused(source_context, scope, document_ids, reason):
    with pytest.raises(source_context.SourceClarificationError) as refusal:
        source_context.check_selection_question(
            {"reason": "source_selection", "document_ids": document_ids},
            {"scope": scope, "document_ids": []},
        )
    assert refusal.value.reason == reason
    assert reason in source_context.SELECTION_QUESTION_CORRECTIONS


def test_questions_that_stand(source_context):
    source_context.check_selection_question(
        {"reason": "source_selection", "document_ids": ["briefing-tagged"]},
        {"scope": "unnamed", "document_ids": ["briefing-tagged", "briefing-untagged"]},
    )
    source_context.check_selection_question(
        {"reason": "source_selection", "document_ids": []}, {"scope": "other", "document_ids": []},
    )


def test_only_a_source_selection_among_several_sources_is_checked(source_context):
    several = selected(source_context, *PROJECT)
    assert source_context.is_selection_question({"reason": "source_selection"}, several)
    assert not source_context.is_selection_question({"reason": "user_intent"}, several)
    assert not source_context.is_selection_question({"reason": "conversation_target"}, several)
    assert not source_context.is_selection_question({"reason": "source_selection"}, several[:1])
    assert not source_context.is_selection_question(None, several)


def test_a_standing_question_lets_the_person_choose_several(source_context):
    sources = selected(source_context, *SITE)
    reference = {"scope": "unnamed", "document_ids": [source["document_id"] for source in sources]}
    question = which_source_question(["site-0"])
    revised = source_context.offer_selection_choices(question, reference, sources)
    rules = revised["requested_schema"]["properties"]["source"]
    assert rules["type"] == "array" and rules["title"] == "Which source should I use?"
    assert rules["items"]["enum"] == reference["document_ids"]
    hint = revised["ui_hints"]["fields"]["source"]
    assert hint["allow_custom"] is False
    assert [choice["label"] for choice in hint["choices"]] == [title for _, _, title in SITE]
    assert revised["clarification_context"]["document_ids"] == reference["document_ids"]
    assert question["requested_schema"]["properties"]["source"]["type"] == "string"  # Input unchanged.
    schema = importlib.import_module("functions_orchestration_schema")
    normalized = schema.normalize_elicitation(revised, run_id=None)
    choices = importlib.import_module("elicitation_choices")
    assert choices.choice_answer_errors(normalized, {"source": ["site-1", "site-3"]}) == []
    assert choices.choice_answer_errors(normalized, {"source": ["somewhere else"]})
    with pytest.raises(source_context.SourceClarificationError) as refusal:
        source_context.offer_selection_choices(which_source_question(["site-0"], field=None), reference, sources)
    assert refusal.value.reason == "which_source_field_required"


# --- the planner ---------------------------------------------------------------------------

def test_trib08_selection_is_the_answer(source_runtime, source_context):
    sources = selected(source_context, *PROJECT)
    identifiers = [identifier for identifier, _, _ in PROJECT]
    kind, plan = plan_request(source_runtime, sources, "Prepare the project briefing.", [
        which_source_question(identifiers),
        {"scope": "whole_selection", "document_ids": []},
        plan_over(identifiers),
    ])
    harness = source_runtime.harness
    assert kind == "plan"
    assert len(harness.model_calls) == 3
    # The resolver is asked about the request and the selection, never shown the question.
    resolver = harness.model_calls[1]["messages"]
    assert resolver[0]["content"] == source_context.SELECTION_REFERENCE_PROMPT
    payload = json.loads(resolver[1]["content"])
    assert payload["original_message"] == "Prepare the project briefing."
    assert "Which source should I use?" not in resolver[1]["content"]
    correction = harness.model_calls[2]["messages"][-1]["content"]
    assert "selection_is_scope" in correction and "every selected source" in correction


def test_reference_is_resolved_once_per_request(source_runtime, source_context):
    sources = selected(source_context, *BRIEFINGS)
    pdfs = ["briefing-tagged", "briefing-untagged"]
    kind, question = plan_request(source_runtime, sources, "Check the one we're about to circulate.", [
        which_source_question(pdfs, field=None),
        {"scope": "unnamed", "document_ids": pdfs},
        which_source_question(pdfs),
    ])
    harness = source_runtime.harness
    resolver_calls = [
        call for call in harness.model_calls
        if call["messages"][0]["content"] == source_context.SELECTION_REFERENCE_PROMPT
    ]
    assert kind == "elicitation" and len(resolver_calls) == 1 and len(harness.model_calls) == 3
    assert "which_source_field_required" in harness.model_calls[2]["messages"][-1]["content"]
    assert question["requested_schema"]["properties"]["source"]["items"]["enum"] == pdfs


def test_army10_several_site_files_are_the_scope(source_runtime, source_context):
    sources = selected(source_context, *COMMS, *SITE)
    identifiers = [source["document_id"] for source in sources]
    kind, _plan = plan_request(
        source_runtime, sources,
        "Plan the communications setup and the training-site preparation.", [
            which_source_question([identifier for identifier, _, _ in SITE]),
            {"scope": "whole_selection", "document_ids": []},
            plan_over(identifiers),
        ],
    )
    assert kind == "plan"


def test_army10_a_standing_question_allows_several_site_files(source_runtime, source_context):
    sources = selected(source_context, *COMMS, *SITE)
    site_ids = [identifier for identifier, _, _ in SITE]
    kind, question = plan_request(
        source_runtime, sources,
        "Plan the communications setup and the training-site preparation.", [
            which_source_question(site_ids[:1]),
            {"scope": "unnamed", "document_ids": site_ids},
        ],
    )
    assert kind == "elicitation"
    rules = question["requested_schema"]["properties"]["source"]
    assert rules["type"] == "array" and rules["items"]["enum"] == site_ids
    assert [choice["value"] for choice in question["ui_hints"]["fields"]["source"]["choices"]] == site_ids


def test_fema11_the_one_about_to_circulate_is_still_asked(source_runtime, source_context):
    sources = selected(source_context, *BRIEFINGS)
    pdfs = ["briefing-tagged", "briefing-untagged"]
    kind, question = plan_request(
        source_runtime, sources,
        "These two PDF briefings look the same. Does the one we're about to circulate have usable structure?",
        [which_source_question(pdfs), {"scope": "unnamed", "document_ids": pdfs}],
    )
    assert kind == "elicitation"
    assert question["requested_schema"]["properties"]["source"]["items"]["enum"] == pdfs
    hint = question["ui_hints"]["fields"]["source"]
    assert [choice["value"] for choice in hint["choices"]] == pdfs
    assert [choice["description"] for choice in hint["choices"]] == ["briefing-tagged.pdf", "briefing-untagged.pdf"]
    assert len(source_runtime.harness.model_calls) == 2


def test_other_questions_do_not_ask_the_resolver(source_runtime, source_context):
    """The existing-workflow and export-format questions (FAA-10, FEMA-02) are unchanged."""
    sources = selected(source_context, *PROJECT)
    question = {
        "kind": "elicitation", "message": "Which format should the export use?",
        "clarification_context": {"reason": "user_intent", "document_ids": []},
        "requested_schema": {"type": "object", "properties": {"format": {
            "type": "string", "title": "Export format", "enum": ["Excel workbook", "PDF"],
        }}, "required": ["format"]},
    }
    kind, asked = plan_request(source_runtime, sources, "Export the planning table.", [question])
    assert kind == "elicitation" and asked["requested_schema"]["properties"]["format"]["enum"] == [
        "Excel workbook", "PDF",
    ]
    assert len(source_runtime.harness.model_calls) == 1


def test_an_unreadable_reference_ends_planning_with_its_reason(source_runtime, source_context):
    sources = selected(source_context, *PROJECT)
    identifiers = [identifier for identifier, _, _ in PROJECT]
    harness = source_runtime.harness
    with pytest.raises(harness.planner.PlannerError) as failure:
        plan_request(source_runtime, sources, "Prepare the project briefing.", [
            which_source_question(identifiers),
            {"scope": "most"}, {"scope": "most"},
        ])
    assert failure.value.reason == "selection_scope_required"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
