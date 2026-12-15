#!/usr/bin/env python3
# test_orchestration_typed_choices.py
"""
Functional test for questions whose options carry a typed value the plan is held to.
Version: 1.0.231
Implemented in: 1.0.231

This test ensures that a question whose options name a saved workflow, a new workflow, a merge
layout or a selected source is written by the server, each option with a typed value; that an
accepted answer becomes typed values on the answered record and the planner is given them as
accepted_choices, not as supplemental request text; that a plan contradicting an accepted value is
refused with the value, the field and the failed condition (rule accepted_choice_contradicted), for
every kind; that a declined answer gives no fact and a plan the person edited is not held; and that
every clarification reason is classified, so a new kind of choice cannot be added without its rule.
Run 24, ARMY-10 turn 1: the person chose "Use <their saved workflow>" and the plan proposed a new one.
"""

import importlib
import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from test_orchestration_harness_routes import modules  # noqa: F401
from test_orchestration_workflow_planning_context import OWNER, _build, wf  # noqa: F401
from test_orchestration_workflow_propose_capability import (
    SETTING,
    _blueprint,
    _handle,
    _propose,
)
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


MESSAGE = "Build me a repeatable weekly review of my mail."
WEEKLY = "Weekly mail review"
ANSWER_DELIVERABLE = {
    "id": "answer", "kind": "answer", "requested": "explicit", "status": "planned",
    "description": "This week's review.",
}
WORKFLOW_DELIVERABLE = {
    "id": "weekly_review", "kind": "workflow", "requested": "explicit", "status": "planned",
    "description": "A weekly review.",
}


@pytest.fixture
def typed(modules):  # noqa: F811
    return importlib.import_module("elicitation_typed_choices")


@pytest.fixture
def schema(modules):  # noqa: F811
    return importlib.import_module("functions_orchestration_schema")


@pytest.fixture
def planning(wf):  # noqa: F811
    return _build(wf, [])


def _choice_question(handles):
    return {
        "kind": "elicitation", "message": "A saved workflow already does this.",
        "clarification_context": {"reason": "workflow_choice", "document_ids": [], "workflows": list(handles)},
        # Written by the planner and never used for this reason.
        "requested_schema": {"type": "object", "properties": {"pick": {"type": "string", "enum": ["Use it"]}},
                             "required": ["pick"]},
    }


def _answered(typed, question, spec, content, action="accept"):
    validated = {"action": action, "content": content if action == "accept" else {}}
    record = {
        "elicitation_id": "ask_1", "revision": 0, "question": question["message"], "action": action,
        "answer": validated["content"], "context": {}, "clarification_reason": spec["reason"],
    }
    choices = typed.accepted_choices(spec, validated)
    if choices:
        record[typed.ACCEPTED_CHOICES_FIELD] = choices
    return record


def _new_proposal(planning, **changes):
    """A proposal of a separate new workflow, as ARMY-10's plan made it."""
    step = _propose(_blueprint(planning, **changes))
    step["arguments"]["relation"] = {"kind": "new"}
    return step


def _compose(handles=(), document_ids=()):
    arguments = {"instruction": "Answer.", "knowledge_basis": "sources"}
    if handles:
        arguments["workflows"] = list(handles)
    if document_ids:
        arguments["document_ids"] = list(document_ids)
    return {"step_id": "answer", "capability_id": "compose", "arguments": arguments, "inputs": {},
            "outputs": [{"name": "answer", "kind": "markdown-v1"}]}


def _plan(steps, delivery="now"):
    return {"intent": {"summary": "Review.", "delivery": delivery}, "steps": deepcopy(steps)}


def _refusal(schema, plan, choices, *, seeds=None, planning=None):
    with pytest.raises(schema.PlanValidationError) as caught:
        schema.validate_plan_requirements(
            plan, seeds or {}, workflow_planning=planning, accepted_choices=choices,
        )
    error = caught.value
    assert error.rule == "accepted_choice_contradicted" and error.code == "selected_requirements_missing"
    return error.feedback["accepted_choices_contradicted"]


def test_version_includes_typed_choices():
    assert_app_version_at_least("1.0.231")


# ---------------------------------------------------------------------------
# The question is written by the server, each option typed
# ---------------------------------------------------------------------------

def test_the_workflow_choice_is_written_by_the_server_with_typed_options(typed, planning):
    weekly = _handle(planning, "workflows", WEEKLY)
    question, spec = typed.workflow_choice_question(
        _choice_question([weekly]), workflow_planning=planning, propose_available=True,
    )
    assert list(question["requested_schema"]["properties"]) == ["workflow_choice"]
    field = question["requested_schema"]["properties"]["workflow_choice"]
    assert field["enum"] == [f"saved_workflow:{weekly}", "create_workflow"]
    labels = [choice["label"] for choice in question["ui_hints"]["fields"]["workflow_choice"]["choices"]]
    assert labels == [f"Use {WEEKLY}", "Create a new workflow"]
    assert spec["options"] == {
        f"saved_workflow:{weekly}": {"kind": "saved_workflow", "workflow": weekly},
        "create_workflow": {"kind": "create_workflow"},
    }
    # No record id is written to the question.
    assert planning["handles"]["workflows"][weekly]["id"] not in json.dumps([question, spec])


@pytest.mark.parametrize("handles", [[], ["workflow-invented-abc123"], "not-a-list", None])
def test_a_workflow_choice_without_offered_handles_is_returned(typed, planning, handles):
    question = _choice_question([])
    question["clarification_context"]["workflows"] = handles
    with pytest.raises(typed.TypedChoiceQuestionError) as caught:
        typed.workflow_choice_question(question, workflow_planning=planning, propose_available=True)
    assert caught.value.reason == "workflow_choice_workflows_invalid"


def test_a_workflow_choice_is_asked_only_while_a_workflow_may_be_proposed(typed, planning):
    weekly = _handle(planning, "workflows", WEEKLY)
    for workflow_planning, available in ((planning, False), (None, True)):
        with pytest.raises(typed.TypedChoiceQuestionError) as caught:
            typed.workflow_choice_question(
                _choice_question([weekly]), workflow_planning=workflow_planning, propose_available=available,
            )
        assert caught.value.reason == "workflow_choice_unavailable"


def test_the_merge_layout_is_asked_only_when_either_layout_can_be_made(typed):
    question = {"kind": "elicitation", "message": "Which layout?",
                "clarification_context": {"reason": "merge_layout", "document_ids": []}}
    for available in (["tabular_merge", "document_merge"], ["workflow_propose"]):
        _question, spec = typed.merge_layout_question(question, available_capability_ids=available)
        assert set(spec["options"]) == {"one_sheet", "sheet_per_file"}
    with pytest.raises(typed.TypedChoiceQuestionError):
        typed.merge_layout_question(question, available_capability_ids=["tabular_merge"])


def test_typed_fields_are_shapes_whose_options_may_be_typed(typed, modules):  # noqa: F811
    shapes = importlib.import_module("elicitation_shapes")
    typed_rows = {row["shape"] for row in shapes.ELICITATION_SHAPES if row["typed_options"]}
    assert typed_rows == {"one_of_text", "one_suggested", "several_of_text", "several_suggested"}
    question, spec = typed.merge_layout_question(
        {"message": "Which?", "clarification_context": {"reason": "merge_layout", "document_ids": []}},
        available_capability_ids=["tabular_merge", "document_merge"],
    )
    schema_module = importlib.import_module("functions_orchestration_schema")
    normalized = schema_module.normalize_elicitation(question, run_id=None)
    assert typed.typed_choice_spec_is_admitted(normalized, spec)


# ---------------------------------------------------------------------------
# The answer is typed
# ---------------------------------------------------------------------------

def test_an_accepted_answer_gives_typed_values_and_a_declined_one_none(typed, planning):
    weekly = _handle(planning, "workflows", WEEKLY)
    question, spec = typed.workflow_choice_question(
        _choice_question([weekly]), workflow_planning=planning, propose_available=True,
    )
    record = _answered(typed, question, spec, {"workflow_choice": f"saved_workflow:{weekly}"})
    assert record["accepted_choices"] == {
        "reason": "workflow_choice", "field": "workflow_choice",
        "values": [{"kind": "saved_workflow", "workflow": weekly}],
        "not_chosen": [{"kind": "create_workflow"}],
    }
    declined = _answered(typed, question, spec, {}, action="decline")
    assert "accepted_choices" not in declined
    assert typed.accepted_choices_from([declined]) == []
    with pytest.raises(typed.TypedChoiceAnswerError):
        typed.accepted_choices(spec, {"action": "accept", "content": {"workflow_choice": "Use it anyway"}})
    with pytest.raises(typed.TypedChoiceAnswerError):
        typed.accepted_choices({**spec, "version": 0}, {"action": "accept", "content": {}})
    assert typed.accepted_choices({**spec, "version": 0}, {"action": "decline", "content": {}}) is None


def test_the_answer_route_records_typed_values_or_a_field_error(modules, typed, planning):  # noqa: F811
    context_module = importlib.import_module("functions_orchestration_context")
    weekly = _handle(planning, "workflows", WEEKLY)
    _question, spec = typed.workflow_choice_question(
        _choice_question([weekly]), workflow_planning=planning, propose_available=True,
    )
    fields = modules.route._typed_choice_answer_fields(
        spec, {"action": "accept", "content": {"workflow_choice": "create_workflow"}},
    )
    assert fields["accepted_choices"]["values"] == [{"kind": "create_workflow"}]
    assert modules.route._typed_choice_answer_fields(spec, {"action": "decline", "content": {}}) == {}
    with pytest.raises(context_module.ElicitationContextError) as caught:
        modules.route._typed_choice_answer_fields(
            spec, {"action": "accept", "content": {"workflow_choice": "Use it anyway"}},
        )
    assert caught.value.field == "workflow_choice" and caught.value.reason == "typed_choice_invalid"


def test_the_planner_is_given_the_choice_as_a_fact_not_as_supplemental_text(typed, planning, modules):  # noqa: F811
    context_module = importlib.import_module("functions_orchestration_context")
    weekly = _handle(planning, "workflows", WEEKLY)
    question, spec = typed.workflow_choice_question(
        _choice_question([weekly]), workflow_planning=planning, propose_available=True,
    )
    record = _answered(typed, question, spec, {"workflow_choice": f"saved_workflow:{weekly}"})
    context = context_module.build_planner_context(MESSAGE, answered_questions=[record])
    assert context["accepted_choices"] == [{"elicitation_id": "ask_1", **record["accepted_choices"]}]
    assert context["user_request"] == MESSAGE
    # A turn without typed answers is shown the context it always was.
    assert "accepted_choices" not in context_module.build_planner_context(MESSAGE, answered_questions=[])


# ---------------------------------------------------------------------------
# The plan rule, one row per kind
# ---------------------------------------------------------------------------

def _saved_workflow_choice(handle):
    return [{"elicitation_id": "ask_1", "reason": "workflow_choice", "field": "workflow_choice",
             "values": [{"kind": "saved_workflow", "workflow": handle}], "not_chosen": [{"kind": "create_workflow"}]}]


def test_a_chosen_saved_workflow_refuses_a_proposal_later_delivery_and_an_unnamed_answer(schema, planning):
    weekly = _handle(planning, "workflows", WEEKLY)
    propose = _new_proposal(planning)
    findings = _refusal(
        schema, _plan([propose, _compose()], delivery="later_or_unattended"), _saved_workflow_choice(weekly),
        planning=planning,
    )
    conditions = {finding["condition"]: finding for finding in findings}
    assert set(conditions) == {
        "work_run_later_or_unattended", "delivery_later_or_unattended", "chosen_workflow_not_named",
    }
    assert conditions["work_run_later_or_unattended"]["steps"] == ["propose"]
    for finding in findings:
        assert finding["accepted"] == {"kind": "saved_workflow", "workflow": weekly}
        assert finding["field"] == "workflow_choice" and finding["elicitation_id"] == "ask_1"
        assert finding["correction"]
    run = {"step_id": "run", "capability_id": "workflow_run", "arguments": {"workflow": weekly}, "inputs": {}}
    findings = _refusal(schema, _plan([run, _compose([weekly])]), _saved_workflow_choice(weekly), planning=planning)
    assert [(finding["condition"], finding["steps"]) for finding in findings] == [
        ("work_run_later_or_unattended", ["run"]),
    ]
    # Answered now, in chat, naming the workflow: admitted.
    plan = _plan([_compose([weekly])])
    assert schema.validate_plan_requirements(
        plan, {}, workflow_planning=planning, accepted_choices=_saved_workflow_choice(weekly),
    ) is plan


def test_a_chosen_new_workflow_refuses_a_plan_that_proposes_none(schema, planning):
    choice = [{"elicitation_id": "ask_1", "reason": "workflow_choice", "field": "workflow_choice",
               "values": [{"kind": "create_workflow"}], "not_chosen": []}]
    findings = _refusal(schema, _plan([_compose()]), choice, planning=planning)
    assert [finding["condition"] for finding in findings] == ["new_workflow_not_proposed"]
    propose = _propose(_blueprint(planning))
    schema.validate_plan_requirements(
        _plan([propose, _compose()], delivery="later_or_unattended"), {}, workflow_planning=planning,
        accepted_choices=choice,
    )


@pytest.mark.parametrize("layout,other,kept", [
    ("one_sheet",
     {"step_id": "merge", "capability_id": "document_merge", "arguments": {"kind": "workbook"}},
     {"step_id": "merge", "capability_id": "tabular_merge", "arguments": {}}),
    ("sheet_per_file",
     {"step_id": "merge", "capability_id": "tabular_merge", "arguments": {}},
     {"step_id": "merge", "capability_id": "document_merge", "arguments": {"kind": "workbook"}}),
])
def test_a_chosen_merge_layout_refuses_the_other_layout(schema, layout, other, kept):
    choice = [{"elicitation_id": "ask_2", "reason": "merge_layout", "field": "merge_layout",
               "values": [{"kind": "merge_layout", "layout": layout}], "not_chosen": []}]
    findings = _refusal(schema, _plan([other]), choice)
    assert [(finding["condition"], finding["steps"]) for finding in findings] == [("merged_other_layout", ["merge"])]
    schema.validate_plan_requirements(_plan([kept]), {}, accepted_choices=choice)


def test_a_chosen_merge_layout_holds_a_proposed_merge_task(schema, planning):
    choice = [{"elicitation_id": "ask_2", "reason": "merge_layout", "field": "merge_layout",
               "values": [{"kind": "merge_layout", "layout": "sheet_per_file"}], "not_chosen": []}]
    task = {"title": "Merge", "instructions": "Merge.", "runner": {"type": "model"},
            "merge": {"files": "inputs"}}
    propose = _propose(_blueprint(planning, tasks=[task]))
    findings = _refusal(schema, _plan([propose]), choice)
    assert [(finding["condition"], finding["steps"]) for finding in findings] == [("merged_other_layout", ["propose"])]
    task["merge"]["kind"] = "workbook"
    schema.validate_plan_requirements(_plan([_propose(_blueprint(planning, tasks=[task]))]), {}, accepted_choices=choice)


def test_chosen_sources_are_read_and_unchosen_ones_are_not(schema):
    seeds = {"document_ids": ["doc-1", "doc-2", "doc-3"]}
    choice = [{"elicitation_id": "ask_3", "reason": "source_selection", "field": "which",
               "values": [{"kind": "selected_source", "document_id": "doc-1"}],
               "not_chosen": [{"kind": "selected_source", "document_id": "doc-2"}]}]
    findings = _refusal(schema, _plan([_compose(document_ids=["doc-1", "doc-2", "doc-3"])]), choice, seeds=seeds)
    assert [(finding["condition"], finding["unchosen_document_ids"]) for finding in findings] == [
        ("unchosen_source_read", ["doc-2"]),
    ]
    findings = _refusal(schema, _plan([_compose(document_ids=["doc-3"])]), choice, seeds=seeds)
    assert [finding["condition"] for finding in findings] == ["chosen_source_unread"]
    # The source the person did not choose is not required reading for the coverage rule either.
    plan = _plan([_compose(document_ids=["doc-1", "doc-3"])])
    assert schema.validate_plan_requirements(plan, seeds, accepted_choices=choice) is plan


def test_a_plan_the_person_edited_is_not_held(schema, planning):
    weekly = _handle(planning, "workflows", WEEKLY)
    plan = _plan([_propose(_blueprint(planning)), _compose()], delivery="later_or_unattended")
    schema.validate_plan_requirements(
        plan, {}, allow_changes=True, workflow_planning=planning, accepted_choices=_saved_workflow_choice(weekly),
    )


# ---------------------------------------------------------------------------
# Every reason is classified, and every typed kind has its check
# ---------------------------------------------------------------------------

# How each clarification reason's answer reaches the plan. A new reason fails here until it is
# placed: typed (a row of TYPED_CHOICES), held by its own typed spec, or free (the planner's words).
HELD_BY_OWN_SPEC = {"workflow_schedule"}
FREE_ANSWER = {"source_content", "worksheet_selection", "user_intent", "business_rule"}
# Server-written choices not yet typed: the follow-up named in the fix document.
NOT_YET_TYPED = {"conversation_target"}


def test_every_clarification_reason_is_classified(typed, modules):  # noqa: F811
    reasons = importlib.import_module("functions_orchestration_source_context").CLARIFICATION_REASONS
    classified = set(typed.TYPED_CHOICES) | HELD_BY_OWN_SPEC | FREE_ANSWER | NOT_YET_TYPED
    assert set(reasons) == classified
    assert not (set(typed.TYPED_CHOICES) & (HELD_BY_OWN_SPEC | FREE_ANSWER | NOT_YET_TYPED))


def test_every_typed_kind_has_a_plan_check_and_every_condition_a_correction(typed):
    kinds = {typed.KIND_SAVED_WORKFLOW, typed.KIND_CREATE_WORKFLOW, typed.KIND_MERGE_LAYOUT, typed.KIND_SELECTED_SOURCE}
    checked = {kind for row in typed.TYPED_CHOICES.values() for kind in row["checks"]}
    assert checked == kinds
    for row in typed.TYPED_CHOICES.values():
        assert callable(getattr(typed, row["builder"]))
    conditions = {value for name, value in vars(typed).items() if name.startswith("CONDITION_") and isinstance(value, str)}
    assert conditions == set(typed.CONDITION_CORRECTIONS)


# ---------------------------------------------------------------------------
# Through the real planner
# ---------------------------------------------------------------------------

def _plan_request(monkeypatch, planning, replies, record, answered):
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
        MESSAGE, candidates=deepcopy(CANDIDATES), seeds={}, ledger=None,
        signals=context_module.build_conversation_signals([], MESSAGE), agents=deepcopy(AGENTS),
        original_message=MESSAGE, request_resolution={"relationship": "new_topic", "resolved_message": MESSAGE},
        actions=deepcopy(ACTIONS), answered_questions=deepcopy(answered), memory_context=None,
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
        authorized_document_ids=["document-record-1"], revision=0, allow_elicitation=True, turn_id="turn",
        seeds={}, document_labels={"document-record-1": "Weekly priorities.docx"},
        request_context=request_context, planner_model=None, existing_results={},
        composition_profiles=services.composition_profiles(), export_catalog=[], edit_context=None,
    )


def _raw(steps, deliverables, delivery="now"):
    return {
        "kind": "plan", "intent": {"summary": "Weekly review.", "delivery": delivery},
        "deliverables": deepcopy(deliverables), "steps": deepcopy(steps),
        "final_response": input_binding("answer"),
    }


def test_the_planner_question_comes_back_server_written(monkeypatch, typed, planning):
    weekly = _handle(planning, "workflows", WEEKLY)
    record = SimpleNamespace(calls=[], logs=[])
    kind, question = _plan_request(monkeypatch, planning, [_choice_question([weekly])], record, [])
    assert kind == "elicitation"
    assert question["clarification_reason"] == "workflow_choice"
    assert question["requested_schema"]["properties"]["workflow_choice"]["enum"] == [
        f"saved_workflow:{weekly}", "create_workflow",
    ]
    assert question["typed_choice"]["options"][f"saved_workflow:{weekly}"] == {
        "kind": "saved_workflow", "workflow": weekly,
    }


def test_a_plan_that_overrides_the_chosen_workflow_is_returned_with_the_finding(monkeypatch, typed, planning):
    weekly = _handle(planning, "workflows", WEEKLY)
    question, spec = typed.workflow_choice_question(
        _choice_question([weekly]), workflow_planning=planning, propose_available=True,
    )
    answered = [_answered(typed, question, spec, {"workflow_choice": f"saved_workflow:{weekly}"})]
    overriding = _raw(
        [_new_proposal(planning),
         {**_compose(), "arguments": {"instruction": "Say a workflow is proposed.", "knowledge_basis": "general_knowledge"}}],
        [ANSWER_DELIVERABLE, WORKFLOW_DELIVERABLE], delivery="later_or_unattended",
    )
    kept = _raw(
        [{**_compose([weekly]), "arguments": {"instruction": "Say the saved workflow does this.",
                                              "knowledge_basis": "sources", "workflows": [weekly]}}],
        [ANSWER_DELIVERABLE],
    )
    record = SimpleNamespace(calls=[], logs=[])
    kind, plan = _plan_request(monkeypatch, planning, [overriding, kept], record, answered)
    assert kind == "plan" and len(record.calls) == 2
    first = json.loads(next(message["content"] for message in record.calls[0] if message["role"] == "user"))
    assert first["accepted_choices"][0]["values"] == [{"kind": "saved_workflow", "workflow": weekly}]
    correction = json.dumps(record.calls[1], ensure_ascii=False)
    assert "accepted_choice_contradicted" in correction
    for condition in ("work_run_later_or_unattended", "delivery_later_or_unattended", "chosen_workflow_not_named"):
        assert condition in correction
    assert [step["capability_id"] for step in plan["steps"]] == ["compose"]
    assert plan["steps"][0]["arguments"]["workflows"] == [weekly]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
