#!/usr/bin/env python3
# test_workflow_operation_limit_and_catalog.py
"""
Functional test for the per-operation workflow limit and the complete saved-workflow list.
Version: 1.0.377
Implemented in: 1.0.377

This test ensures that the per-user limit on workflows created from chat refuses creating one and
nothing else, that the refusal is one typed finding with its numbers wherever it is shown, and that
the planner is given every saved workflow. Three cases are built from what the application saved
(test_support/orchestration_run27_workflow_limit_and_list_case.json: ids, names and text replaced,
every length, count, time, schedule and flag as saved). Each test states the saved outcome, then
what the same data gives now:

- WF-10 turn 2: the person is at the limit and asks to change the workflow turn 1 created. The
  saved plan had no workflow step.
- WF-05 turn 1: the limit was reached while the turn was being planned. The saved plan proposed the
  workflow, and its step was refused at the limit.
- TRIB-10: 29 workflows, and the one meant was the 27th most recently updated. The saved catalog
  held 20, so it was not listed.

The model's replies are scripted, so these tests show what the server offers, refuses, stores and
says, not what a model chooses.
"""

import importlib
import json
from copy import deepcopy
from pathlib import Path

import pytest

from test_orchestration_elicitation_routes import empty_history_runtime, sse_frames  # noqa: F401
from test_orchestration_harness_routes import modules, real_http_harness  # noqa: F401
from test_orchestration_typed_choices import _choice_question
from test_orchestration_workflow_planning_context import (  # noqa: F401
    AGENT_SETTINGS, OWNER, PRIVATE, _build, _readers, wf,
)
from test_orchestration_workflow_propose_capability import (
    ANSWER, DELIVERABLES, _available, _blueprint, _describe, _handle, _normalize, _plan_request, _propose, _raw_plan,
    _record, _rejection, _step, _workflow_deliverable,
)
from test_orchestration_workflow_proposal_routes import h, listed, login, seed_run  # noqa: F401
from test_orchestration_workflow_run_wait_planner import CONTEXT_ON
from test_support.versioning import assert_app_version_at_least
from test_workflow_revise_saved_turns import HANDLE, _facts, _with_facts
from test_workflow_schedule_question import _question


LIMIT = 20
REASON = "workflow_quota_reached"
FINDING = {
    "kind": "workflow_operation", "operation": "create", "code": REASON,
    "facts": {"quota_used": 20, "quota_limit": 20}, "remedies": ["delete_workflow", "ask_admin"],
}
SENTENCE = (
    "The limit on workflows created from chat is reached: 20 of 20 used. Delete one in Workflows to make "
    "room, or ask an administrator to raise the limit. Saved workflows can still be changed and run."
)
CASES = json.loads(
    (Path(__file__).parent / "test_support" / "orchestration_run27_workflow_limit_and_list_case.json").read_text("utf-8"),
)
CONVERSATION = "conversation-1"
# The most whole definitions one planning pass can read: what the list's budget can describe.
MOST_DEFINITIONS_READ = 210


def _text(label, length):
    """Stand-in text of the saved length."""
    return (f"{label} " + "x" * length)[:length]


def _saved_workflows():
    """The person's 29 saved workflows, in the order the old catalog ranked them."""
    workflows = []
    for index, saved in enumerate(CASES["workflows"]):
        workflows.append({
            "id": f"00000000-0000-4000-8000-{index:012d}", "user_id": OWNER,
            "name": _text(f"Saved workflow {index + 1:02d}", saved["name_length"]),
            "description": _text(f"Description {index + 1:02d}", saved["description_length"]),
            "trigger_type": "interval" if saved["schedule"] else "manual", "schedule": saved["schedule"] or {},
            "is_enabled": saved["is_enabled"], "durable_execution": True,
            "created_at": saved["created_at"], "updated_at": saved["updated_at"],
            "one_time": saved.get("one_time", False), "definition_version": 3 if saved.get("one_time") else 2,
            "file_sync": {"enabled": saved.get("file_sync", False)},
            "reference_document_ids": [f"document-{index}-{number}" for number in range(saved["documents"])],
            "tasks": [{"name": f"Task {number + 1}", "instructions": "Do it."} for number in range(saved["tasks"])],
        })
    return workflows


def _saved_proposal(case, planning):
    """The blueprint and task actions the case's turn stored, on this request's handles."""
    saved = CASES[case]["turn_1_proposal" if case == "WF-10" else "proposal"]
    blueprint = deepcopy(saved["blueprint"])
    blueprint["name"] = _text("Proposed workflow", blueprint.pop("name_length"))
    blueprint["description"] = _text("What it does.", blueprint.pop("description_length"))
    agent = _handle(planning, "agents", "Mail helper")
    document = planning["catalog"]["documents"][0]["handle"]
    tasks = []
    for number, task in enumerate(blueprint["tasks"], start=1):
        tasks.append({
            "title": _text(f"Task {number}", task["title_length"]),
            "instructions": _text("Do this.", task["instructions_length"]),
            "runner": {"type": "agent", "agent_ref": agent} if task["runner"] == "agent" else {"type": "model"},
            **({"inputs": [document]} if task["documents"] else {}),
        })
    # The stand-in agent reads mail, which runs with the person's own access.
    return {**blueprint, "tasks": tasks, "run_as": "self"}, deepcopy(saved["task_actions"])


def _saved_step(case, planning, relation=None):
    blueprint, task_actions = _saved_proposal(case, planning)
    step = _propose(blueprint, task_actions=task_actions)
    if relation is not None:
        step["arguments"]["relation"] = relation
    return step


TARGET_INDEX = next(index for index, saved in enumerate(CASES["workflows"]) if saved.get("target") == "TRIB-10")
TARGET = _saved_workflows()[TARGET_INDEX]["name"]


@pytest.fixture
def availability(modules):  # noqa: F811
    return importlib.import_module("functions_orchestration_workflow_availability")


@pytest.fixture
def schema(modules):  # noqa: F811
    return importlib.import_module("functions_orchestration_schema")


@pytest.fixture
def registry(modules):  # noqa: F811
    return importlib.import_module("functions_orchestration_registry")


@pytest.fixture
def ow(modules):  # noqa: F811
    return importlib.import_module("functions_orchestration_workflows")


@pytest.fixture
def deliverables(modules):  # noqa: F811
    return importlib.import_module("functions_orchestration_deliverables")


def _at_limit(wf, **overrides):  # noqa: F811
    return _build(wf, [], **{
        "quota_count": lambda user_id: LIMIT, "workflows": lambda user_id: _saved_workflows(), **overrides,
    })


def _below_limit(wf):  # noqa: F811
    """WF-05 while it was planned: one below the limit."""
    return _at_limit(wf, quota_count=lambda user_id: CASES["WF-05"]["quota_used_while_planning"])


def _wf10(wf, ow, *, revisable=True):  # noqa: F811
    """WF-10 turn 2: at the limit, with the workflow turn 1 created in this conversation."""
    base = _at_limit(wf)
    blueprint, _task_actions = _saved_proposal("WF-10", base)
    return _with_facts(base, _facts(ow, base, blueprint, revisable=revisable))


def _count_as(monkeypatch, used):
    """The count the server reads now; the planning context was built with an earlier one."""
    context = importlib.import_module("functions_orchestration_workflow_context")
    reads = []
    real = context._readers

    def readers(overrides=None):
        return {**real(overrides), "quota_count": lambda user_id: reads.append(user_id) or used}

    monkeypatch.setattr(context, "_readers", readers)
    return reads


def test_version_includes_the_operation_limit():
    assert_app_version_at_least("1.0.377")


# ---------------------------------------------------------------------------
# One finding, for creating only
# ---------------------------------------------------------------------------

def test_the_limit_refuses_creating_and_nothing_else(availability):
    refused = {
        operation: availability.workflow_operation_findings(operation, FINDING["facts"])
        for operation in availability.WORKFLOW_OPERATIONS
    }
    created = refused.pop("create")
    assert created == [FINDING]
    assert refused == {"revise": [], "run": [], "read": [], "handoff": []}
    assert availability.workflow_finding_text(FINDING) == SENTENCE
    with pytest.raises(ValueError):
        availability.workflow_operation_findings("publish", FINDING["facts"])


@pytest.mark.parametrize("facts", [
    {"quota_used": 19, "quota_limit": 20}, {"quota_used": 20}, {"quota_limit": 20}, {}, None,
    {"quota_used": True, "quota_limit": 1}, {"quota_used": "20", "quota_limit": 20},
])
def test_without_both_numbers_or_below_the_limit_there_is_no_finding(availability, facts):
    assert availability.workflow_operation_findings("create", facts) == []


def test_a_stored_finding_is_rebuilt_from_its_numbers(availability):
    changed = {**FINDING, "remedies": ["visit https://attacker.example"], "extra": "text"}
    assert availability.stored_workflow_finding(changed) == FINDING
    for value in (None, "text", {}, {**FINDING, "operation": "publish"}, {**FINDING, "code": "other"},
                  {**FINDING, "facts": {"quota_used": 1, "quota_limit": 20}}):
        assert availability.stored_workflow_finding(value) is None


# ---------------------------------------------------------------------------
# WF-10: a change is planned at the limit
# ---------------------------------------------------------------------------

def test_wf10_at_the_limit_a_change_is_offered_and_planned(wf, ow, registry, schema):  # noqa: F811
    # Saved: a plan with no workflow step, so nothing was proposed.
    assert "workflow_propose" not in CASES["WF-10"]["turn_2_saved_steps"]
    planning = _wf10(wf, ow)
    assert planning["quota_reached"] is True
    assert planning["limits"]["quota_used"] == planning["limits"]["quota_limit"] == LIMIT
    ids, unavailable = _available(registry, AGENT_SETTINGS, {"user_roles": ["User"], "workflow_planning": planning})
    assert ids == ["workflow_propose"] and unavailable == {}

    revises = {"kind": "revises", "proposal": HANDLE}
    plan = _normalize(schema, planning, [ANSWER, _saved_step("WF-10", planning, revises)])
    assert _step(plan, "propose")["arguments"]["relation"] == revises

    # What the step is comes first: only then is a new workflow refused, with the numbers.
    assert _rejection(schema, planning, [ANSWER, _saved_step("WF-10", planning)]).rule == "workflow_relation_required"
    rejection = _rejection(schema, planning, [ANSWER, _saved_step("WF-10", planning, {"kind": "new"})])
    assert rejection.rule == REASON and "20 of 20 used" in str(rejection)
    # The refusal states the limit; it does not suggest calling the workflow a change instead.
    assert "revises" not in str(rejection)


def test_a_workflow_planned_as_new_is_not_accepted_later_as_a_change(monkeypatch, wf, ow):  # noqa: F811
    """Applying it would overwrite the saved workflow, so the planner's first word stands."""
    planning = _wf10(wf, ow)
    new = _raw_plan([ANSWER, _saved_step("WF-10", planning, {"kind": "new"})])
    relabelled = _raw_plan([ANSWER, _saved_step("WF-10", planning, {"kind": "revises", "proposal": HANDLE})])
    kind, plan = _plan_request(monkeypatch, planning, [new, *[relabelled] * 6], _record())
    assert kind == "plan" and [step["step_id"] for step in plan["steps"]] == ["answer"]
    assert _workflow_deliverable(plan)["unavailable_finding"] == FINDING
    # It holds for that request alone: nothing of it is stored with the turn.
    assert "new_workflow_refused" not in planning


def test_wf10_the_planner_is_told_what_each_operation_may_do(monkeypatch, wf, ow):  # noqa: F811
    planning = _wf10(wf, ow)
    projection = wf.workflow_planner_projection(planning)
    assert projection["operations"] == {
        "create": {"available": False, "finding": FINDING, "message": SENTENCE}, "revise": {"available": True},
    }
    record = _record()
    kind, plan = _plan_request(
        monkeypatch, planning, [_raw_plan([
            ANSWER, _saved_step("WF-10", planning, {"kind": "revises", "proposal": HANDLE}),
        ])], record,
    )
    assert kind == "plan" and len(record.calls) == 1
    assert {step["capability_id"] for step in plan["steps"]} == {"compose", "workflow_propose"}
    prompt = json.dumps(record.calls[0], ensure_ascii=False)
    assert "workflow_planning.operations says" in prompt and "20 of 20 used" in prompt
    # Below the limit, nothing about it is said.
    below = wf.workflow_planner_projection(_build(wf, []))
    assert "operations" not in below


@pytest.mark.parametrize("revisable", [False, None])
def test_a_change_chat_cannot_make_is_answered_the_same_at_the_limit_as_below_it(
    monkeypatch, wf, ow, registry, schema, revisable,  # noqa: F811
):
    """A saved workflow of another conversation, or one edited since, is changed in the editor."""
    planning = _at_limit(wf) if revisable is None else _wf10(wf, ow, revisable=False)
    ids, unavailable = _available(registry, AGENT_SETTINGS, {"user_roles": ["User"], "workflow_planning": planning})
    assert ids == ["workflow_propose"] and unavailable == {}
    projection = wf.workflow_planner_projection(planning)
    assert projection["operations"]["revise"] == {"available": False}
    assert projection["operations"]["create"]["finding"] == FINDING

    # The planner has the pointer to the workflow editor, as below the limit, and its answer stands.
    prompts = []
    for context in (planning, _below_limit(wf)):
        record = _record()
        kind, plan = _plan_request(
            monkeypatch, context, [_raw_plan([ANSWER], deliverables=[DELIVERABLES[0]])], record,
        )
        assert kind == "plan" and len(record.calls) == 1
        assert not any("unavailable_reason" in deliverable for deliverable in plan["deliverables"])
        prompts.append(json.dumps(record.calls[0], ensure_ascii=False))
    assert all("in the workflow editor, and propose a separate workflow" in prompt for prompt in prompts)
    # A new workflow is still refused, at once: there is none to change.
    assert _rejection(schema, planning, [ANSWER, _saved_step("WF-10", planning)]).rule == REASON


def test_a_plan_at_the_limit_states_the_workflow_as_not_available_with_its_numbers(
    monkeypatch, wf, ow, deliverables,  # noqa: F811
):
    planning = _wf10(wf, ow)
    wanted = deepcopy(DELIVERABLES)
    wanted[1].update(status="unavailable", unavailable_reason=REASON)
    kind, plan = _plan_request(monkeypatch, planning, [_raw_plan([ANSWER], deliverables=wanted)], _record())
    assert kind == "plan"
    workflow = _workflow_deliverable(plan)
    assert workflow["unavailable_reason"] == REASON
    assert workflow["unavailable_finding"] == FINDING and workflow["unavailable_message"] == SENTENCE
    # The note under the answer is the server's, from the finding's numbers.
    note = deliverables.delivery_notes(plan, {"answer": "completed"})
    assert f"- Not available: {workflow['description'].rstrip('.')}. {SENTENCE}" in note


# ---------------------------------------------------------------------------
# WF-05: the limit is reached while the turn is planned
# ---------------------------------------------------------------------------

def test_wf05_the_schedule_is_not_asked_once_the_limit_is_reached(monkeypatch, wf):  # noqa: F811
    # Saved: the proposal was planned and its step was then refused at the limit.
    assert CASES["WF-05"]["saved_step_reason"] == "quota_reached"
    planning = _below_limit(wf)
    assert planning["quota_reached"] is False
    reads = _count_as(monkeypatch, LIMIT)
    wanted = deepcopy(DELIVERABLES)
    wanted[1].update(status="unavailable", unavailable_reason=REASON)
    record = _record()
    kind, plan = _plan_request(
        monkeypatch, planning, [_question({"frequency": "weekly"}), _raw_plan([ANSWER], deliverables=wanted)], record,
    )
    # No question reaches the person: the planner is told the numbers and answers the rest.
    assert kind == "plan" and len(record.calls) == 2 and reads == [OWNER]
    assert "20 of 20 used" in json.dumps(record.calls[1], ensure_ascii=False)
    assert [step["capability_id"] for step in plan["steps"]] == ["compose"]
    assert _workflow_deliverable(plan)["unavailable_finding"] == FINDING


def test_wf05_a_planned_new_workflow_is_dropped_with_the_limit_as_its_reason(monkeypatch, wf):  # noqa: F811
    planning = _below_limit(wf)
    _count_as(monkeypatch, LIMIT)
    reply = _raw_plan([ANSWER, _saved_step("WF-05", planning)])
    kind, plan = _plan_request(monkeypatch, planning, [reply] * 6, _record())
    assert kind == "plan" and [step["step_id"] for step in plan["steps"]] == ["answer"]
    workflow = _workflow_deliverable(plan)
    assert (workflow["status"], workflow["unavailable_reason"]) == ("unavailable", REASON)
    assert workflow["unavailable_finding"] == FINDING and workflow["unavailable_message"] == SENTENCE


@pytest.mark.parametrize("answered_schedule", [False, True])
def test_wf05_the_plan_route_reads_the_facts_first_and_stores_the_new_count(
    empty_history_runtime, modules, monkeypatch, wf, ow, schema, answered_schedule,  # noqa: F811
):
    """The real route: this conversation's proposals are read before the capability is resolved, and
    the count the planner made again is stored with the plan, for its later edits and recovery."""
    runtime = empty_history_runtime
    runtime.harness.settings.update(deepcopy(AGENT_SETTINGS))
    planning = _below_limit(wf)
    blueprint, _task_actions = _saved_proposal("WF-10", planning)
    facts = _facts(ow, planning, blueprint, revisable=True)
    monkeypatch.setattr(modules.route, "resolve_agent_catalog", lambda *args, **kwargs: [])
    monkeypatch.setattr(modules.route, "build_workflow_planning_context", lambda *args, **kwargs: planning)
    monkeypatch.setattr(modules.route._workflow_proposals(), "conversation_proposal_facts", lambda *args, **kwargs: facts)
    if answered_schedule:
        # An answered schedule question plans on a copy of the stored context.
        real_facts = modules.route._planning_with_turn_facts
        monkeypatch.setattr(modules.route, "_planning_with_turn_facts", lambda *args, **kwargs: {
            **real_facts(*args, **kwargs), "schedule_answer": {"target": "trigger", "value": {"type": "manual"}},
        })
    _count_as(monkeypatch, LIMIT)
    seen, real_plan = [], modules.route.plan_request

    def planned(*args, **kwargs):
        seen.append(deepcopy(kwargs["request_context"]["workflow_planning"]))
        return real_plan(*args, **kwargs)

    monkeypatch.setattr(modules.route, "plan_request", planned)
    wanted = deepcopy(DELIVERABLES)
    wanted[1].update(status="unavailable", unavailable_reason=REASON)
    runtime.harness.replies.extend(json.dumps(reply) for reply in (
        _raw_plan([ANSWER, _saved_step("WF-05", planning, {"kind": "new"})]),
        _raw_plan([ANSWER], deliverables=wanted),
    ))
    response = runtime.client.post("/api/v2/orchestration/plan", json={
        "conversation_id": CONVERSATION, "turn_id": "turn-limit", "message": "Set this up every month.",
        "approval_mode": "manual", "planning_submission_id": "submission-limit",
    }, buffered=True)
    frames = sse_frames(response)
    assert seen and seen[0]["conversation_proposals"] == facts, frames
    assert seen[0]["limits"]["quota_used"] == CASES["WF-05"]["quota_used_while_planning"]

    record = next(item for item in runtime.harness.runs.items.values() if item.get("turn_id") == "turn-limit")
    stored = record["workflow_planning"]
    assert stored["limits"]["quota_used"] == LIMIT and stored["quota_reached"] is True
    assert "schedule_answer" not in stored
    # A later edit or recovery of this plan is checked against the stored count.
    again = _normalize(schema, stored, [ANSWER, _saved_step("WF-10", stored, {"kind": "revises", "proposal": HANDLE})])
    assert _step(again, "propose")
    assert _rejection(schema, stored, [ANSWER, _saved_step("WF-05", stored, {"kind": "new"})]).rule == REASON
    kind, edited = _plan_request(monkeypatch, stored, [_raw_plan([ANSWER], deliverables=wanted)], _record())
    assert kind == "plan" and _workflow_deliverable(edited)["unavailable_finding"] == FINDING


def test_a_reply_about_no_workflow_is_not_counted_again(monkeypatch, wf):  # noqa: F811
    planning = _build(wf, [])
    reads = _count_as(monkeypatch, LIMIT)
    kind, _plan = _plan_request(
        monkeypatch, planning, [_raw_plan([ANSWER], deliverables=[DELIVERABLES[0]])], _record(),
    )
    assert kind == "plan" and reads == []


def test_a_count_that_cannot_be_read_changes_nothing(wf):  # noqa: F811
    planning = _build(wf, [])

    def fail(user_id):
        raise RuntimeError("storage failed")

    readers = _readers([], quota_count=fail)
    assert wf.recount_workflow_limit(planning, settings=AGENT_SETTINGS, user_id=OWNER, readers=readers) is planning
    lowered = wf.recount_workflow_limit(
        _at_limit(wf), settings=AGENT_SETTINGS, user_id=OWNER, readers=_readers([], quota_count=lambda user_id: 3),
    )
    assert lowered["quota_reached"] is False and lowered["limits"]["quota_used"] == 3


def test_the_schedule_of_a_change_is_asked_at_the_limit(modules, wf, ow):  # noqa: F811
    schedule = importlib.import_module("functions_orchestration_workflow_schedule")
    planning = _wf10(wf, ow)
    asked = _question({"frequency": "monthly"})
    with pytest.raises(schedule.WorkflowScheduleQuestionError) as caught:
        schedule.workflow_schedule_question(asked, workflow_planning=planning)
    assert caught.value.reason == REASON and "20 of 20 used" in caught.value.guidance
    asked["clarification_context"]["relation"] = {"kind": "revises", "proposal": HANDLE}
    question, _spec = schedule.workflow_schedule_question(asked, workflow_planning=planning)
    assert list(question["requested_schema"]["properties"]) == ["day_of_month", "time_of_day"]


def test_whether_to_create_a_workflow_is_not_asked_at_the_limit(modules, wf, ow):  # noqa: F811
    typed = importlib.import_module("elicitation_typed_choices")
    planning = _wf10(wf, ow)
    saved = _handle(planning, "workflows", TARGET)
    with pytest.raises(typed.TypedChoiceQuestionError) as caught:
        typed.workflow_choice_question(_choice_question([saved]), workflow_planning=planning, propose_available=True)
    assert caught.value.reason == REASON and "20 of 20 used" in caught.value.guidance


# ---------------------------------------------------------------------------
# The limit reached when the step runs: a card with the finding, nothing planned again
# ---------------------------------------------------------------------------

def test_a_proposal_refused_when_its_step_runs_carries_the_finding(monkeypatch, wf, ow):  # noqa: F811
    planning = _build(wf, [])
    refused = {"ok": False, "workflow": None, "errors": [
        {"code": "quota_exceeded", "path": "", "message": SENTENCE, "finding": FINDING},
    ]}
    sidecar, card, _calls = _describe(ow, planning, monkeypatch, _blueprint(planning), outcome=refused)
    assert (sidecar["status"], sidecar["reason"], sidecar["finding"]) == ("unavailable", "quota_reached", FINDING)
    assert card["status"] == "unavailable"
    assert ow.proposal_limit_finding(sidecar) == FINDING
    assert ow.proposal_limit_finding({**sidecar, "reason": "agent_unavailable"}) is None


def test_the_card_payload_carries_the_sentence_and_the_finding(h):  # noqa: F811
    seed_run(h, sidecar_changes={"status": "unavailable", "reason": "quota_reached", "finding": FINDING})
    login(h)
    card, = listed(h)
    assert (card["state"], card["reason"]) == ("unavailable", "quota_reached")
    assert card["reason_text"] == SENTENCE and card["finding"] == FINDING


def test_the_draft_service_gives_the_count_with_its_refusal(modules, monkeypatch):  # noqa: F811
    drafts = importlib.import_module("functions_workflow_drafts")
    monkeypatch.setattr(drafts, "count_personal_orchestration_workflows", lambda user_id, source: LIMIT)
    error = drafts.check_orchestration_workflow_quota(OWNER, {"chat_orchestration_max_workflows_per_user": LIMIT})
    assert error["code"] == "quota_exceeded" and error["message"] == SENTENCE and error["finding"] == FINDING


# ---------------------------------------------------------------------------
# TRIB-10: every saved workflow is listed
# ---------------------------------------------------------------------------

def test_trib10_every_workflow_is_listed_with_its_description(wf):  # noqa: F811
    # Saved: the 20 most recently updated were listed, and the one meant was the 27th.
    saved = CASES["TRIB-10"]
    ranked = sorted(_saved_workflows(), key=lambda workflow: workflow["updated_at"], reverse=True)
    assert [workflow["id"] for workflow in ranked] == [workflow["id"] for workflow in _saved_workflows()]
    assert TARGET_INDEX + 1 == saved["target_rank"] > saved["old_catalog_limit"]

    planning = _build(wf, [], workflows=lambda user_id: _saved_workflows())
    listed_workflows = planning["catalog"]["workflows"]
    assert len(listed_workflows) == 29 and planning["workflow_counts"] == {"listed": 29, "total": 29}
    # The descriptions depend on the character budget, not on a place in the list: here all fit.
    assert all(entry["description"] for entry in listed_workflows)
    assert len(json.dumps(listed_workflows)) < wf.CATALOG_WORKFLOWS_MAX_CHARACTERS
    # Each handle resolves on the server, so a listed workflow can be started or read.
    target = next(entry for entry in listed_workflows if entry["name"] == TARGET)
    assert listed_workflows.index(target) >= saved["old_catalog_limit"]
    assert planning["handles"]["workflows"][target["handle"]]["id"] == _saved_workflows()[TARGET_INDEX]["id"]
    assert wf.workflow_planner_projection(planning)["workflow_counts"] == {"listed": 29, "total": 29}
    assert wf.workflow_list_line(planning) == ""


def test_a_quick_workflow_can_be_waited_for_wherever_it_stands_in_the_list(wf):  # noqa: F811
    waits = importlib.import_module("functions_orchestration_workflow_run_wait")
    read = []

    def definitions(user_id, ids):
        read.append(list(ids))
        return [workflow for workflow in _saved_workflows() if workflow["id"] in ids]

    planning = _build(
        wf, [], CONTEXT_ON, workflows=lambda user_id: _saved_workflows(), wait_workflows=definitions,
    )
    entries = planning["catalog"]["workflows"]
    by_id = {workflow["id"]: workflow for workflow in _saved_workflows()}
    for entry in entries:
        workflow = by_id[planning["handles"]["workflows"][entry["handle"]]["id"]]
        quick = waits.quick_run_eligibility(workflow, CONTEXT_ON)[0]
        assert (entry.get("waitable") is True) is quick, entry["name"]
    target = next(entry for entry in entries if entry["name"] == TARGET)
    assert target["waitable"] is True and entries.index(target) >= CASES["TRIB-10"]["old_catalog_limit"]
    # One read, without the two one-time workflows the list already shows are not quick.
    assert len(read) == 1 and len(read[0]) == 27


def test_the_wait_read_is_bounded_by_what_the_budget_describes(wf):  # noqa: F811
    """Whole definitions are read for the first 20 entries and any other that keeps its description."""
    read = []

    def many(count, description, name=None):
        return [{
            "id": f"00000000-0000-4000-8000-{index:012d}", "user_id": OWNER, "name": name or f"{index:03d}",
            "description": description, "trigger_type": "manual", "is_enabled": True, "durable_execution": True,
            "created_at": f"2026-01-01T00:{index // 60:02d}:{index % 60:02d}+00:00", "tasks": [{"name": "Task"}],
        } for index in range(count)]

    def reading(workflows):
        read.clear()
        planning = _build(
            wf, [], CONTEXT_ON, workflows=lambda user_id: deepcopy(workflows),
            wait_workflows=lambda user_id, ids: read.append(list(ids)) or [
                workflow for workflow in workflows if workflow["id"] in ids
            ],
        )
        entries = planning["catalog"]["workflows"]
        looked_at = [
            entry for position, entry in enumerate(entries)
            if position < wf.WAIT_CATALOG_WORKFLOWS_MIN or "description" in entry
        ]
        handles = planning["handles"]["workflows"]
        assert [sorted(handles[entry["handle"]]["id"] for entry in looked_at)] == read
        # An entry in its short form is listed and can be started; no plan waits for it.
        assert all((entry.get("waitable") is True) is (entry in looked_at) for entry in entries)
        return len(entries), len(read[0])

    # Some descriptions fit: those are read.
    listed_count, definitions = reading(many(100, "d" * 400))
    assert listed_count == 100 and wf.WAIT_CATALOG_WORKFLOWS_MIN < definitions < 100
    # None fits: the first 20 are still read, and one the request names is first in the list.
    listed_count, definitions = reading(many(500, "d" * 400))
    assert definitions == wf.WAIT_CATALOG_WORKFLOWS_MIN < listed_count < 500
    # The most one pass can read: the shortest names and no descriptions at all.
    _listed_count, definitions = reading(many(MOST_DEFINITIONS_READ, "", name="-"))
    assert definitions == MOST_DEFINITIONS_READ
    _listed_count, definitions = reading(many(MOST_DEFINITIONS_READ + 1, "", name="-"))
    assert definitions <= MOST_DEFINITIONS_READ


def test_a_run_of_a_workflow_does_not_move_the_others(wf):  # noqa: F811
    before = [entry["name"] for entry in _build(
        wf, [], workflows=lambda user_id: _saved_workflows())["catalog"]["workflows"]]
    ran = _saved_workflows()
    ran[28]["updated_at"] = "2026-12-22T23:00:00+00:00"
    assert [entry["name"] for entry in _build(
        wf, [], workflows=lambda user_id: ran)["catalog"]["workflows"]] == before


def test_a_named_workflow_comes_first(wf):  # noqa: F811
    context = wf.build_workflow_planning_context(
        deepcopy(AGENT_SETTINGS), user_id=OWNER, user_info={"userId": OWNER, "roles": ["User"]},
        conversation=deepcopy(PRIVATE), time_zone="America/New_York", documents=[],
        request_text=f"Change the {TARGET} to run monthly.",
        readers=_readers([], workflows=lambda user_id: _saved_workflows()),
    )
    first = context["catalog"]["workflows"][0]
    assert first["name"] == TARGET and first["description"]


def test_a_list_over_its_budget_loses_descriptions_first_and_says_what_is_listed(wf):  # noqa: F811
    def many(count):
        return [{
            "id": f"00000000-0000-4000-8000-{index:012d}", "name": f"Workflow {index:03d} " + "n" * 60,
            "description": "d" * 400, "trigger_type": "manual", "created_at": f"2026-01-01T00:00:{index % 60:02d}+00:00",
        } for index in range(count)]

    planning = _build(wf, [], workflows=lambda user_id: many(80))
    listed, counts = planning["catalog"]["workflows"], planning["workflow_counts"]
    assert counts == {"listed": 80, "total": 80}
    detailed = ["description" in entry for entry in listed]
    assert detailed == sorted(detailed, reverse=True) and 0 < sum(detailed) < 80

    planning = _build(wf, [], workflows=lambda user_id: many(400))
    listed, counts = planning["catalog"]["workflows"], planning["workflow_counts"]
    assert counts["total"] == 400 and counts["listed"] == len(listed) < 400
    assert not any("description" in entry for entry in listed)
    assert len(json.dumps(listed, ensure_ascii=False, separators=(",", ":"))) <= wf.CATALOG_WORKFLOWS_MAX_CHARACTERS
    assert set(planning["handles"]["workflows"]) == {entry["handle"] for entry in listed}
    # The server states what is missing, to the planner and to the step that writes the answer.
    line = f"{counts['listed']} of 400 saved workflows are listed for this request. The others were not checked."
    assert wf.workflow_list_line(planning) == line
    assert wf.workflow_planner_projection(planning)["workflow_counts"] == {**counts, "message": line}
    # The other catalogs keep their own budget: a long workflow list costs them nothing.
    few = _build(wf, [], workflows=lambda user_id: many(1))
    for kind in ("agents", "sources", "documents"):
        assert planning["catalog"][kind] == few["catalog"][kind]


def test_the_planner_is_told_how_many_are_listed(monkeypatch, wf):  # noqa: F811
    planning = _build(wf, [], workflows=lambda user_id: _saved_workflows())
    record = _record()
    _plan_request(monkeypatch, planning, [_raw_plan([ANSWER], deliverables=[DELIVERABLES[0]])], record)
    prompt = json.dumps(record.calls[0], ensure_ascii=False)
    assert "workflow_planning.workflow_counts says" in prompt and TARGET in prompt


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
