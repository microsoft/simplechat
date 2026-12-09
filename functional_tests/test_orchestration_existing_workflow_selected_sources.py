#!/usr/bin/env python3
# test_orchestration_existing_workflow_selected_sources.py
"""
Functional test for an answer that names a saved workflow reading the sources that workflow uses.
Version: 1.0.146
Implemented in: 1.0.133
Saved workflows given as the catalog query returns them from: 1.0.146

This test ensures that when the person chooses an existing saved workflow, the plan reads the
selected sources that workflow uses, so the answer gives what the workflow produces from today's
data. In run 20 (FAA-10) the person picked their saved daily briefing on the planner's form. The
planner then wrote one compose step naming the workflow, was told once that its plan read none of
the eight selected sources, returned the same plan, and that plan stood: the answer described the
workflow and said it had read none of the selected sources. The same happened to the follow-up
that asked to keep the day's weather snapshot with each run.

From 1.0.133 the workflow catalog keeps, in its server-side handle record only, the ids of the
documents each saved workflow reads (its shared reference inputs and its tasks' document
actions). A compose step that names a saved workflow must read, itself or through the steps whose
results it is given, the selected documents that workflow reads. A plan that does not is returned
to its planner with the typed finding ``named_workflow_sources_unread``, which lists the step,
the workflow's position in its ``workflows`` argument and the unread document ids. Nothing starts,
creates or changes the workflow. A plan that proposes a new workflow, a compose step that names no
workflow, and a plan the person edits are checked exactly as before.

The planner model is the only stub on the request's path. Storage is in memory.
"""

import importlib
import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from test_orchestration_harness_routes import modules  # noqa: F401
from test_orchestration_workflow_planning_context import (  # noqa: F401
    AGENT_SETTINGS,
    OWNER,
    SETTING,
    WEEKLY_WORKFLOW_ID,
    _build,
    _workflows,
    wf,
)
from test_orchestration_workflow_propose_capability import _handle, _raw_plan, _record
from test_orchestration_workflow_setting_off_golden import (
    ACTIONS,
    AGENTS,
    BASE_SETTINGS,
    CANDIDATES,
    IDENTITY,
    _binding,
    _Completions,
)
from test_support.orchestration_harness_execution import input_binding
from test_support.versioning import assert_app_version_at_least
from test_support.workflow_catalog_query import catalog_rows


MESSAGE = "Turn the weekly review into a repeatable weekly briefing."
SELECTED_ID = "document-record-1"
OTHER_ID = "document-record-unselected"
ANSWER_DELIVERABLES = [
    {"id": "answer", "kind": "answer", "requested": "explicit", "status": "planned",
     "description": "This week's briefing from the saved workflow."},
]


def _saved_workflows(user_id):
    """The fixture's workflows, with the weekly one reading the selected document and another.

    Returned as the catalog query returns them (from 1.0.146). Before, this reader returned the
    whole saved workflows, whose ``reference_inputs`` and ``tasks`` the real query did not select,
    so these tests passed while the app's records held no documents (run 21, FAA-10).
    """
    workflows = deepcopy(_workflows(user_id))
    weekly = next(workflow for workflow in workflows if workflow["id"] == WEEKLY_WORKFLOW_ID)
    weekly["reference_inputs"] = [
        {"id": "reference-1", "document_id": SELECTED_ID, "scope_type": "personal", "scope_id": OWNER},
    ]
    weekly["tasks"] = [{
        "id": "task-1", "type": "instructions", "name": "Weekly focus", "order": 1,
        "instructions": "Brief the week from the selected sources.", "reference_ids": ["reference-1"],
        "document_action": {
            "type": "analyze", "document_ids": [OTHER_ID, SELECTED_ID, "__dynamic_file_sync_document__"],
        },
    }]
    return catalog_rows(workflows)


@pytest.fixture
def schema(modules):  # noqa: F811
    return importlib.import_module("functions_orchestration_schema")


@pytest.fixture
def planning(wf):
    return _build(wf, [], workflows=_saved_workflows)


def _answer_step(handles, inputs=None):
    return {
        "step_id": "answer", "capability_id": "compose",
        "arguments": {
            "instruction": "Give this week's briefing as the saved workflow writes it.",
            "knowledge_basis": "sources", "workflows": list(handles),
        },
        "inputs": deepcopy(inputs or {}), "outputs": [{"name": "answer", "kind": "markdown-v1"}],
    }


def _read_step():
    return {
        "step_id": "read", "capability_id": "document_search",
        "arguments": {"query": "This week's briefing.", "document_ids": [SELECTED_ID]},
    }


def _read_answer(handle):
    return [_read_step(), _answer_step([handle], {
        "evidence": {"binding": input_binding("read", "prepared"), "allow_partial": False},
    })]


def _plan_request(monkeypatch, planning, replies, record, *, seeds):
    """Plan one request through the real planner with scripted planner replies and selections."""
    context_module = importlib.import_module("functions_orchestration_context")
    planner = importlib.import_module("functions_orchestration_planner")
    services = importlib.import_module("functions_orchestration_services")
    request_context = context_module.build_capability_request_context(
        OWNER, deepcopy(IDENTITY), MESSAGE, deepcopy(AGENTS), deepcopy(ACTIONS), allowed_user_urls=[],
        native_bridge_for_step=_binding, external_source_admission=_binding,
        external_source_authorizer=_binding, external_source_preflight=_binding,
        capture_external_source_configuration=_binding,
    )
    request_context["workflow_planning"] = planning
    planner_context = context_module.build_planner_context(
        MESSAGE, candidates=deepcopy(CANDIDATES), seeds=deepcopy(seeds), ledger=None,
        signals=context_module.build_conversation_signals([], MESSAGE), agents=deepcopy(AGENTS),
        original_message=MESSAGE,
        request_resolution={"relationship": "new_topic", "resolved_message": MESSAGE},
        actions=deepcopy(ACTIONS), answered_questions=[], memory_context=None,
    )
    planner_context["export_catalog"] = []
    client = SimpleNamespace(chat=SimpleNamespace(completions=_Completions(deepcopy(replies), record.calls)))
    monkeypatch.setattr(planner, "resolve_planner_client", lambda _settings: (client, "deployment"))
    monkeypatch.setattr(
        planner, "log_event",
        lambda message, *args, **kwargs: record.logs.append((message, deepcopy(kwargs.get("extra")))),
    )
    return planner.plan_request(
        MESSAGE, planner_context, "conversation", OWNER, settings={**BASE_SETTINGS, SETTING: True},
        authorized_document_ids=[SELECTED_ID], revision=0, allow_elicitation=True, turn_id="turn",
        seeds=deepcopy(seeds), document_labels={SELECTED_ID: "Weekly priorities.docx"},
        request_context=request_context, planner_model=None, existing_results={},
        composition_profiles=services.composition_profiles(), export_catalog=[],
    )


def _plan(raw_steps):
    """A normalized-shape plan for the requirement check: enabled steps with their dependencies."""
    steps = []
    for raw in raw_steps:
        step = {"enabled": True, **deepcopy(raw)}
        step["depends_on"] = [
            named["binding"]["step_id"] for named in (step.get("inputs") or {}).values()
            if isinstance(named.get("binding"), dict) and named["binding"].get("step_id")
        ]
        steps.append(step)
    return {"steps": steps}


def test_version_includes_the_existing_workflow_sources():
    assert_app_version_at_least("1.0.133")


def test_the_handle_record_keeps_the_documents_a_workflow_reads(wf, planning):
    handle = _handle(planning, "workflows", "Weekly mail review")
    # Its reference inputs, then its task's document action, once each and without the placeholder.
    assert planning["handles"]["workflows"][handle] == {
        "id": WEEKLY_WORKFLOW_ID, "document_ids": [SELECTED_ID, OTHER_ID],
    }
    # The planner never sees the record, so a workflow's document ids stay server-side.
    projection = json.dumps(wf.workflow_planner_projection(planning), ensure_ascii=False)
    assert SELECTED_ID not in projection and OTHER_ID not in projection


def test_an_answer_naming_the_workflow_must_read_its_selected_sources(schema, planning):
    handle = _handle(planning, "workflows", "Weekly mail review")
    seeds = {"document_ids": [SELECTED_ID]}

    unread = _plan([_answer_step([handle])])
    assert schema.named_workflow_unread_sources(unread, seeds, planning) == [
        # The other document the workflow reads was not selected, so it is not asked for.
        {"step": "answer", "workflow": 0, "document_ids": [SELECTED_ID]},
    ]
    with pytest.raises(schema.PlanValidationError) as caught:
        # Unused sources standing does not excuse the sources the named workflow reads.
        schema.validate_plan_requirements(unread, seeds, unused_sources_stand=True, workflow_planning=planning)
    error = caught.value
    assert (error.code, error.rule) == ("selected_requirements_missing", "named_workflow_sources_unread")
    assert error.feedback["answer_steps_missing_workflow_sources"] == [
        {"step": "answer", "workflows_position": 0, "unread_selected_document_ids": [SELECTED_ID]},
    ]
    # Neither the message nor the finding repeats the handle, which carries the workflow's name.
    assert handle not in json.dumps([str(error), error.feedback], ensure_ascii=False)

    # Read through the step whose result the answer is given: accepted.
    read = _plan(_read_answer(handle))
    assert schema.named_workflow_unread_sources(read, seeds, planning) == []
    schema.validate_plan_requirements(read, seeds, workflow_planning=planning)

    # A search with no document ids reads every selected source.
    whole = _plan([
        {"step_id": "read", "capability_id": "document_search", "arguments": {"query": "This week."}},
        _answer_step([handle], {"evidence": {"binding": input_binding("read", "prepared")}}),
    ])
    assert schema.named_workflow_unread_sources(whole, seeds, planning) == []

    # A read the answer is not given does not count: the answer would still not show the data.
    detached = _plan([_read_step(), _answer_step([handle])])
    assert schema.named_workflow_unread_sources(detached, seeds, planning)[0]["document_ids"] == [SELECTED_ID]


def test_create_new_and_other_plans_are_checked_as_before(schema, planning):
    handle = _handle(planning, "workflows", "Weekly mail review")
    seeds = {"document_ids": [SELECTED_ID]}
    # Choosing "create new": a proposal and an answer that names no saved workflow.
    proposal = _plan([
        {"step_id": "propose", "capability_id": "workflow_propose", "arguments": {}},
        {"step_id": "answer", "capability_id": "compose",
         "arguments": {"instruction": "Describe the proposal.", "knowledge_basis": "general_knowledge"}},
    ])
    assert schema.named_workflow_unread_sources(proposal, seeds, planning) == []
    with pytest.raises(schema.PlanValidationError) as caught:
        schema.validate_plan_requirements(proposal, seeds, workflow_planning=planning)
    # The same coverage refusal as before 1.0.133.
    assert caught.value.rule == "selected_documents_missing"
    schema.validate_plan_requirements(proposal, seeds, unused_sources_stand=True, workflow_planning=planning)

    unread = _plan([_answer_step([handle])])
    # No selection, no planning context, or a plan the person edited: nothing new is required.
    assert schema.named_workflow_unread_sources(unread, {}, planning) == []
    assert schema.named_workflow_unread_sources(unread, seeds, None) == []
    schema.validate_plan_requirements(unread, seeds, allow_changes=True, workflow_planning=planning)
    # A workflow that reads none of the selected sources asks for none.
    schema.validate_plan_requirements(
        unread, {"document_ids": ["document-record-elsewhere"]}, unused_sources_stand=True,
        workflow_planning=planning,
    )


def test_the_planner_is_told_and_its_plan_reads_the_workflow_sources(monkeypatch, planning):
    handle = _handle(planning, "workflows", "Weekly mail review")
    record = _record()
    kind, plan = _plan_request(monkeypatch, planning, [
        _raw_plan([_answer_step([handle])], deliverables=ANSWER_DELIVERABLES),
        _raw_plan(_read_answer(handle), deliverables=ANSWER_DELIVERABLES),
    ], record, seeds={"document_ids": [SELECTED_ID]})
    assert kind == "plan" and len(record.calls) == 2
    correction = json.dumps(record.calls[1], ensure_ascii=False)
    assert "named_workflow_sources_unread" in correction and SELECTED_ID in correction
    steps = {step["step_id"]: step for step in plan["steps"]}
    assert steps["read"]["arguments"]["document_ids"] == [SELECTED_ID]
    assert steps["answer"]["arguments"]["workflows"] == [handle]
    assert "read" in steps["answer"]["depends_on"]
    assert not plan.get("source_coverage")
    # Nothing in the plan starts, proposes or changes a workflow.
    assert not {step["capability_id"] for step in plan["steps"]} & {
        "workflow_run", "workflow_propose", "workflow_handoff",
    }


def test_a_planner_that_keeps_the_unread_plan_gets_no_plan(monkeypatch, planning):
    handle = _handle(planning, "workflows", "Weekly mail review")
    record = _record()
    unread = _raw_plan([_answer_step([handle])], deliverables=ANSWER_DELIVERABLES)
    planner = importlib.import_module("functions_orchestration_planner")
    with pytest.raises(planner.PlannerError):
        _plan_request(
            monkeypatch, planning, [deepcopy(unread) for _ in range(4)], record,
            seeds={"document_ids": [SELECTED_ID]},
        )
    # Told once; the same plan again is the same finding, so planning ends instead of answering
    # without the sources the chosen workflow uses.
    assert len(record.calls) == 2
    assert sum("named_workflow_sources_unread" in json.dumps(call) for call in record.calls) == 1
