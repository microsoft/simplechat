#!/usr/bin/env python3
# test_orchestration_proposal_source_coverage.py
"""
Functional test for selected sources a plan gives a workflow to read.
Version: 1.0.315
Implemented in: 1.0.315

This test ensures that a selected source a plan's workflow proposal names as a task input, or a
saved workflow its run step starts reads, is accounted for: the planner is not told the plan
leaves it unread, the plan card does not say so, and the reply does not end with "This answer
did not read any of the N selected sources". It is recorded on the plan as a workflow input,
not as read, so the earlier-turn facts still count it as not read by that turn. The documents
come from the server-side handle records only.

Run 26 (build 1.0.300), WF-05, WF-06 and WF-10: each first turn was a workflow proposal and a
compose step that explained it. WF-06 and WF-10 proposed a workflow whose tasks read both
selected sources, WF-05 one whose task reads two of the eight; every reply ended "This answer did
not read any of the N selected sources." The three saved plans are in
``test_support/orchestration_run26_proposal_source_coverage_case.json``, with ids, handles,
names and text replaced.
"""

import importlib
import json
from copy import deepcopy
from pathlib import Path

import pytest

from test_orchestration_harness_routes import modules  # noqa: F401
from test_orchestration_workflow_planning_context import OWN_DOCUMENT_ID, wf  # noqa: F401
from test_orchestration_workflow_propose_capability import (
    ANSWER,
    _blueprint,
    _handle,
    _propose,
    _raw_plan,
    _record,
    planning,
)
from test_orchestration_workflow_propose_capability import _plan_request as _propose_plan_request
from test_support.versioning import assert_app_version_at_least

__all__ = ["modules", "planning", "wf"]
CASE = json.loads(
    (Path(__file__).parent / "test_support" / "orchestration_run26_proposal_source_coverage_case.json")
    .read_text(encoding="utf-8")
)
SOURCES_BY_NAME = "enable_chat_orchestration_sources_by_name"


@pytest.fixture
def schema(modules):  # noqa: F811
    return importlib.import_module("functions_orchestration_schema")


@pytest.fixture
def source_names(modules):  # noqa: F811
    return importlib.import_module("functions_orchestration_source_names")


@pytest.fixture
def context(modules):  # noqa: F811
    return importlib.import_module("functions_orchestration_context")


def _case(name):
    case = deepcopy(CASE[name])
    workflow_planning = {"handles": {"documents": case["document_handles"], "workflows": {}}}
    return case, {"steps": case["steps"]}, workflow_planning


def _validate(schema, case, plan, workflow_planning, **options):
    schema.validate_plan_requirements(
        plan, {"document_ids": case["selected_document_ids"]}, coverage_names=case["file_names"],
        workflow_planning=workflow_planning, **options,
    )
    return plan


def test_version_includes_workflow_inputs_in_source_coverage():
    assert_app_version_at_least("1.0.315")


@pytest.mark.parametrize("name", ["WF-06", "WF-10"])
def test_a_proposal_that_reads_every_selected_source_is_accepted_without_a_note(schema, source_names, name):
    case, plan, workflow_planning = _case(name)
    # Before: the plan carried every selected source as unused.
    assert case["run26_source_coverage"]["unused"] == case["selected_document_ids"]

    _validate(schema, case, plan, workflow_planning)
    assert plan["source_coverage"] == {
        "selected_count": 2,
        "unused": [],
        "workflow_inputs": [
            {"document_id": document_id, "file_name": case["file_names"][document_id]}
            for document_id in case["selected_document_ids"]
        ],
    }
    assert "validation" not in plan
    assert source_names.source_coverage_note(plan) == ""
    assert source_names.source_coverage_review(plan["source_coverage"]) == ""


def test_a_proposal_that_reads_some_selected_sources_names_only_the_rest(schema, source_names):
    case, plan, workflow_planning = _case("WF-05")
    # Its new plan is still told once about the six sources nothing uses.
    with pytest.raises(schema.PlanValidationError) as refused:
        _validate(schema, case, deepcopy(plan), workflow_planning)
    assert refused.value.rule == "selected_documents_missing"
    unused = ["document-2", "document-3", "document-4", "document-5", "document-6", "document-7"]
    assert refused.value.feedback["unused_selected_document_ids"] == unused

    _validate(schema, case, plan, workflow_planning, unused_sources_stand=True)
    coverage = plan["source_coverage"]
    assert coverage["selected_count"] == 8
    assert [row["document_id"] for row in coverage["unused"]] == unused
    assert [row["document_id"] for row in coverage["workflow_inputs"]] == ["document-1", "document-8"]
    note = source_names.source_coverage_note(plan)
    assert "did not read any" not in note
    assert note == "Selected sources this answer did not use: " + ", ".join(
        f"`{case['file_names'][document_id]}`" for document_id in unused
    ) + "."
    assert plan["validation"]["repairs"] == [
        "The plan does not read these selected sources: "
        + ", ".join(case["file_names"][document_id] for document_id in unused)
        + ". Review this before running.",
    ]


def test_without_the_fix_inputs_the_note_is_what_run_26_said(schema, source_names):
    # The same plan with no handle records: nothing resolves, every source is unused, and the
    # reply says what the run 26 replies said.
    case, plan, _workflow_planning = _case("WF-10")
    _validate(schema, case, plan, {"handles": {"documents": {}, "workflows": {}}}, unused_sources_stand=True)
    assert source_names.source_coverage_note(plan) == "This answer did not read any of the 2 selected sources."


def test_only_server_side_handle_records_name_a_workflow_input(schema):
    case, plan, workflow_planning = _case("WF-10")
    blueprint = plan["steps"][0]["arguments"]["blueprint"]
    # A handle the request did not offer, and a document id written in place of a handle, name nothing.
    blueprint["tasks"][0]["inputs"] = ["doc-handle-invented", case["selected_document_ids"][0]]
    assert schema.workflow_input_document_ids(plan, workflow_planning) == []
    # A disabled proposal names nothing either.
    _case_again, disabled, _ = _case("WF-10")
    disabled["steps"][0]["enabled"] = False
    assert schema.workflow_input_document_ids(disabled, workflow_planning) == []
    assert schema.workflow_input_document_ids(_case("WF-10")[1], None) == []


def test_a_saved_workflow_the_plan_starts_names_the_documents_its_record_lists(schema):
    planning_context = {
        "catalog": {"workflows": [{"handle": "workflow-briefing", "name": "Briefing"}]},
        "handles": {"documents": {}, "workflows": {
            "workflow-briefing": {"id": "workflow-record-1", "document_ids": ["document-1", "document-2"]},
            "workflow-not-offered": {"id": "workflow-record-2", "document_ids": ["document-3"]},
        }},
    }
    plan = {"steps": [
        {"step_id": "run", "capability_id": "workflow_run", "enabled": True,
         "arguments": {"workflow": "workflow-briefing"}},
        {"step_id": "other", "capability_id": "workflow_run", "enabled": True,
         "arguments": {"workflow": "workflow-not-offered"}},
    ]}
    assert schema.workflow_input_document_ids(plan, planning_context) == ["document-1", "document-2"]


def test_an_earlier_turn_that_handed_its_sources_to_a_workflow_read_none_of_them(schema, context):
    case, plan, workflow_planning = _case("WF-10")
    _validate(schema, case, plan, workflow_planning)
    run = {"plan": plan, "seeds": {"document_ids": case["selected_document_ids"]}}
    assert context._outcome_sources(run) == {"selected": 2, "read": 0}


def test_a_plan_edit_states_the_same_coverage(schema, source_names):
    case, plan, workflow_planning = _case("WF-06")
    _validate(schema, case, plan, workflow_planning, allow_changes=True)
    assert plan["source_coverage"]["unused"] == []
    assert "validation" not in plan and source_names.source_coverage_note(plan) == ""


def test_the_planner_is_not_told_a_proposal_leaves_its_input_unread(monkeypatch, planning, schema):
    """Through the real planner: a proposal whose task reads the selected document is accepted on
    its first call, with no coverage observation."""
    planner = importlib.import_module("functions_orchestration_planner")
    document_handle = _handle(planning, "documents", "Weekly priorities.docx")
    blueprint = _blueprint(planning)
    blueprint["tasks"][0]["inputs"] = [document_handle]
    record = _record()
    original = planner.plan_request

    def plan_request(message, planner_context, *args, **kwargs):
        # The capability harness plans with nothing selected; this request selects the document.
        kwargs["seeds"] = {"document_ids": [OWN_DOCUMENT_ID]}
        kwargs["authorized_document_ids"] = [OWN_DOCUMENT_ID]
        kwargs["document_labels"] = {OWN_DOCUMENT_ID: "Weekly priorities.docx"}
        kwargs["settings"] = {**kwargs["settings"], SOURCES_BY_NAME: True}
        return original(message, planner_context, *args, **kwargs)

    monkeypatch.setattr(planner, "plan_request", plan_request)
    kind, plan = _propose_plan_request(monkeypatch, planning, [_raw_plan([ANSWER, _propose(blueprint)])], record)

    assert kind == "plan" and len(record.calls) == 1
    assert "selected_sources_unused" not in json.dumps(record.calls, ensure_ascii=False)
    assert plan["source_coverage"]["unused"] == []
    assert [row["document_id"] for row in plan["source_coverage"]["workflow_inputs"]] == [OWN_DOCUMENT_ID]
    assert not (plan.get("validation") or {}).get("repairs")
