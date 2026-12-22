#!/usr/bin/env python3
# test_workflow_operation_limit_and_catalog.py
"""
Functional test for the per-operation workflow limit and the complete saved-workflow list.
Version: 1.0.423
Implemented in: 1.0.423

This test ensures that the per-user limit on workflows created from chat refuses creating one and
nothing else, that the refusal is one typed finding with its numbers wherever it is shown, and that
the planner is given every saved workflow. Three saved cases are replayed with their ids, names
and text replaced:

- WF-10 turn 2: the person is at the limit and asks to change the workflow turn 1 created. The
  saved turn was told no workflow could be proposed and changed nothing.
- WF-05 turn 1: the limit was reached while the turn was being planned. The saved turn asked two
  questions and its step then prepared a proposal that could not be created.
- TRIB-10: 29 workflows, and the one meant was the 27th most recently updated. The saved catalog
  held 20, so the turn was told there was no such workflow.
"""

import importlib
import json
from copy import deepcopy

import pytest

from test_orchestration_harness_routes import modules  # noqa: F401
from test_orchestration_typed_choices import _choice_question
from test_orchestration_workflow_planning_context import (  # noqa: F401
    AGENT_SETTINGS, OWNER, PRIVATE, _build, _readers, wf,
)
from test_orchestration_workflow_propose_capability import (
    ANSWER, DELIVERABLES, _available, _blueprint, _describe, _handle, _normalize, _plan_request, _propose, _raw_plan,
    _record, _rejection, _step, _workflow_deliverable,
)
from test_support.versioning import assert_app_version_at_least
from test_workflow_revise_saved_turns import HANDLE, _facts, _revise_step, _turn_one, _with_facts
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
TARGET = "Quarterly intake digest"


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
    return _build(wf, [], quota_count=lambda user_id: LIMIT, **overrides)


def _wf10(wf, ow, *, revisable=True):  # noqa: F811
    """WF-10 turn 2: at the limit, with the workflow turn 1 created in this conversation."""
    base = _at_limit(wf)
    return _with_facts(base, _facts(ow, base, _turn_one(base), revisable=revisable))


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
    assert_app_version_at_least("1.0.423")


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
    planning = _wf10(wf, ow)
    assert planning["quota_reached"] is True
    assert planning["limits"]["quota_used"] == planning["limits"]["quota_limit"] == LIMIT
    ids, unavailable = _available(registry, AGENT_SETTINGS, {"user_roles": ["User"], "workflow_planning": planning})
    assert ids == ["workflow_propose"] and unavailable == {}

    plan = _normalize(schema, planning, [ANSWER, _revise_step(planning)])
    assert _step(plan, "propose")["arguments"]["relation"] == {"kind": "revises", "proposal": HANDLE}

    # Creating is refused in the same turn, before the relation is asked for, with the numbers.
    for relation in ({}, {"relation": {"kind": "new"}}, {"relation": {"kind": "replaces", "proposal": HANDLE}}):
        step = _propose(_blueprint(planning))
        step["arguments"].update(relation)
        rejection = _rejection(schema, planning, [ANSWER, step])
        assert rejection.rule == REASON and "20 of 20 used" in str(rejection)


def test_wf10_the_planner_is_told_what_each_operation_may_do(monkeypatch, wf, ow):  # noqa: F811
    planning = _wf10(wf, ow)
    projection = wf.workflow_planner_projection(planning)
    assert projection["operations"] == {
        "create": {"available": False, "finding": FINDING, "message": SENTENCE}, "revise": {"available": True},
    }
    record = _record()
    kind, plan = _plan_request(
        monkeypatch, planning, [_raw_plan([ANSWER, _revise_step(planning)])], record,
    )
    assert kind == "plan" and len(record.calls) == 1
    assert {step["capability_id"] for step in plan["steps"]} == {"compose", "workflow_propose"}
    prompt = json.dumps(record.calls[0], ensure_ascii=False)
    assert "The workflow limit is reached." in prompt
    # Below the limit, nothing about it is said.
    below = wf.workflow_planner_projection(_build(wf, []))
    assert "operations" not in below


@pytest.mark.parametrize("revisable", [False, None])
def test_with_nothing_to_change_the_limit_is_the_reason(wf, ow, registry, revisable):  # noqa: F811
    planning = _at_limit(wf) if revisable is None else _wf10(wf, ow, revisable=False)
    ids, unavailable = _available(registry, AGENT_SETTINGS, {"user_roles": ["User"], "workflow_planning": planning})
    assert ids == [] and unavailable == {"workflow_propose": REASON}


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


# ---------------------------------------------------------------------------
# WF-05: the limit is reached while the turn is planned
# ---------------------------------------------------------------------------

def test_wf05_the_schedule_is_not_asked_once_the_limit_is_reached(monkeypatch, wf):  # noqa: F811
    planning = _build(wf, [], quota_count=lambda user_id: LIMIT - 1)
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
    planning = _build(wf, [], quota_count=lambda user_id: LIMIT - 1)
    _count_as(monkeypatch, LIMIT)
    reply = _raw_plan([ANSWER, _propose(_blueprint(planning))])
    kind, plan = _plan_request(monkeypatch, planning, [reply] * 6, _record())
    assert kind == "plan" and [step["step_id"] for step in plan["steps"]] == ["answer"]
    workflow = _workflow_deliverable(plan)
    assert (workflow["status"], workflow["unavailable_reason"]) == ("unavailable", REASON)
    assert workflow["unavailable_finding"] == FINDING and workflow["unavailable_message"] == SENTENCE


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
    weekly = _handle(planning, "workflows", "Weekly mail review")
    with pytest.raises(typed.TypedChoiceQuestionError) as caught:
        typed.workflow_choice_question(_choice_question([weekly]), workflow_planning=planning, propose_available=True)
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


def test_the_draft_service_gives_the_count_with_its_refusal(modules, monkeypatch):  # noqa: F811
    drafts = importlib.import_module("functions_workflow_drafts")
    monkeypatch.setattr(drafts, "count_personal_orchestration_workflows", lambda user_id, source: LIMIT)
    error = drafts.check_orchestration_workflow_quota(OWNER, {"chat_orchestration_max_workflows_per_user": LIMIT})
    assert error["code"] == "quota_exceeded" and error["message"] == SENTENCE and error["finding"] == FINDING


# ---------------------------------------------------------------------------
# TRIB-10: every saved workflow is listed
# ---------------------------------------------------------------------------

def _twenty_nine(target_rank=26):
    """TRIB-10's saved workflows: the one meant is the 27th most recently updated, and never ran."""
    workflows = []
    for index in range(29):
        workflows.append({
            "id": f"00000000-0000-4000-8000-{index:012d}",
            "name": TARGET if index == target_rank else f"Workflow {index:02d}",
            "description": f"Does task {index}.", "trigger_type": "manual", "durable_execution": index % 2 == 0,
            "is_enabled": True,
            "created_at": f"2026-12-{20 - index // 2:02d}T{index % 2:02d}:00:00+00:00",
            "updated_at": f"2026-12-{21 - index // 3:02d}T{23 - index % 3:02d}:00:00+00:00",
        })
    return workflows


def test_trib10_every_workflow_is_listed_the_first_twenty_in_detail(wf):  # noqa: F811
    planning = _build(wf, [], workflows=lambda user_id: _twenty_nine())
    listed = planning["catalog"]["workflows"]
    assert len(listed) == 29 and planning["workflow_counts"] == {"listed": 29, "total": 29}
    assert TARGET in [entry["name"] for entry in listed]
    assert [("description" in entry) for entry in listed] == [True] * 20 + [False] * 9
    for entry in listed:
        assert {"handle", "name", "trigger_summary", "enabled", "durable"} <= set(entry)
    # Each handle resolves on the server, so a listed workflow can be started or read.
    target = next(entry for entry in listed if entry["name"] == TARGET)
    assert planning["handles"]["workflows"][target["handle"]]["id"].endswith("000000000026")
    assert wf.workflow_planner_projection(planning)["workflow_counts"] == {"listed": 29, "total": 29}


def test_a_run_of_a_workflow_does_not_move_the_others(wf):  # noqa: F811
    before = [entry["name"] for entry in _build(
        wf, [], workflows=lambda user_id: _twenty_nine())["catalog"]["workflows"]]
    ran = _twenty_nine()
    ran[28]["updated_at"] = "2026-12-22T00:00:00+00:00"
    assert [entry["name"] for entry in _build(
        wf, [], workflows=lambda user_id: ran)["catalog"]["workflows"]] == before


def test_a_named_workflow_comes_first(wf):  # noqa: F811
    context = wf.build_workflow_planning_context(
        deepcopy(AGENT_SETTINGS), user_id=OWNER, user_info={"userId": OWNER, "roles": ["User"]},
        conversation=deepcopy(PRIVATE), time_zone="America/New_York", documents=[],
        request_text=f"Change the {TARGET} to run monthly.",
        readers=_readers([], workflows=lambda user_id: _twenty_nine()),
    )
    first = context["catalog"]["workflows"][0]
    assert first["name"] == TARGET and first["description"] == "Does task 26."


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
    assert detailed == sorted(detailed, reverse=True) and sum(detailed) <= wf.CATALOG_DETAILED_WORKFLOWS

    planning = _build(wf, [], workflows=lambda user_id: many(400))
    listed, counts = planning["catalog"]["workflows"], planning["workflow_counts"]
    assert counts["total"] == 400 and counts["listed"] == len(listed) < 400
    assert not any("description" in entry for entry in listed)
    assert len(json.dumps(listed, ensure_ascii=False, separators=(",", ":"))) <= wf.CATALOG_WORKFLOWS_MAX_CHARACTERS
    assert set(planning["handles"]["workflows"]) == {entry["handle"] for entry in listed}
    # The other catalogs keep their own budget: a long workflow list costs them nothing.
    few = _build(wf, [], workflows=lambda user_id: many(1))
    for kind in ("agents", "sources", "documents"):
        assert planning["catalog"][kind] == few["catalog"][kind]


def test_the_planner_is_told_how_many_are_listed(monkeypatch, wf):  # noqa: F811
    planning = _build(wf, [], workflows=lambda user_id: _twenty_nine())
    record = _record()
    _plan_request(monkeypatch, planning, [_raw_plan([ANSWER], deliverables=[DELIVERABLES[0]])], record)
    prompt = json.dumps(record.calls[0], ensure_ascii=False)
    assert "never that it does not exist" in prompt and TARGET in prompt


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
