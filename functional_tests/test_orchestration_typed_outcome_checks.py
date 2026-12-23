#!/usr/bin/env python3
# test_orchestration_typed_outcome_checks.py
"""
Functional test for the answer check reading what each step of a run committed.
Version: 1.0.391
Implemented in: 1.0.391

This test ensures, with statements and plans that turns of test run 27 saved
(fixtures/orchestration_typed_outcome_cases.json), that:

- a statement that a saved workflow is on, with its schedule, is confirmed by the outcome of the
  step that started it. WF-01, WF-06 and WF-07 told the person it could not be confirmed;
- "nothing is created until you approve" is confirmed by the proposal step's outcome. WF-05 turn 1
  reported it as different from a record that showed only that the step completed;
- a statement an outcome contradicts is still stated, in the application's own words;
- a request the run refused before it had a step, and what the person decided on an earlier
  proposal's card, are typed facts of the turn;
- a file's outcome is its committed name, format and number of rows;
- a plan whose steps commit no typed outcome has the record it had, and the same verdicts.

The check's model is the only stub: it answers each statement from the pieces the call gives it.
"""

import importlib
import json
import os
import re
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_harness_routes import modules  # noqa: F401,E402
from test_orchestration_workflow_run_adapter import (  # noqa: F401,E402
    _harness,
    _run_to_end,
    _signed_in,
    world,
    wr,
)
from test_orchestration_workflow_run_capability import (  # noqa: F401,E402
    _handle,
    _run,
    planning,
)
from test_orchestration_workflow_run_planning_context import _workflows, wf  # noqa: F401,E402
from test_support.orchestration_harness_execution import compose_step  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402

claims = importlib.import_module("functions_claim_check")
run_records = importlib.import_module("functions_orchestration_run_record")

CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "orchestration_typed_outcome_cases.json").read_text(encoding="utf-8"),
)
AT_THE_LIMIT = {"quota_used": 20, "quota_limit": 20}


@pytest.fixture
def composition(modules):  # noqa: F811
    return importlib.import_module("functions_orchestration_composition")


def _check(statement, verdict, *, record, turn=None, evidence=None, basis="mixed", kind=claims.WORK):
    """The check of an answer that is ``statement``, judged by ``verdict(payload)``."""
    calls = []

    def invoke(messages, stage, *, response_format=None, **_options):
        payload = json.loads(messages[-1]["content"])
        calls.append((stage, payload))
        if stage == "completeness_claim_items":
            return json.dumps({"items": [{
                "what": "A status", "request_parts": re.findall(r"⟦(r\d+)⟧", payload["request"]),
                "deliverables": [],
            }]})
        if stage == "completeness_claim_labels":
            return json.dumps({"labels": {
                unit: {"role": kind, "addresses": [payload["items"][0]["id"]], "rests_on": []}
                for unit in payload["label"]
            }, "person_only": []})
        return json.dumps({"verdicts": {claim["id"]: verdict(payload) for claim in payload["claims"]}})

    requirements, _saved = claims.assess_claims(
        statement, instruction={"approved_request": "Tell me the status."}, contract={"knowledge_basis": basis},
        evidence={**(evidence or {}), **({claims.TURN_PIECE: turn} if turn else {})},
        invoke=invoke, stated_gaps=True, run_record=record,
    )
    held = [entry for entry in requirements if entry["id"] in ("claims_hold", "supported_claims")]
    return held, calls


def _supports(piece):
    return {"verdict": "supports", "piece": piece, "wording": "", "record_step": "", "record_field": ""}


def _silent():
    return {"verdict": "silent", "piece": "", "wording": "", "record_step": "", "record_field": ""}


def _contradicts(step_id, field):
    return {
        "verdict": "contradicts", "piece": claims.RUN_RECORD_PIECE, "wording": "", "record_step": step_id,
        "record_field": field,
    }


def _without_outcomes(record):
    """The record as it was built before 1.0.391."""
    record = deepcopy(record)
    for step in record["steps"]:
        step.pop("outcome", None)
    return record


def _statuses(held):
    return {entry["status"] for entry in held}


def _started_turn(case):
    """The context of a turn whose plan started a saved workflow and then answered."""
    step = {"step_id": "status", "capability_id": "compose", "title": "Prepare workflow status", "enabled": True}
    return SimpleNamespace(
        plan_steps=[{"step_id": "start", "capability_id": "workflow_run", "title": "Start the workflow",
                     "enabled": True, "arguments": {"workflow": "wf-1"}}, step],
        task_results={"start": object()}, failures=[], artifacts=[], user_request="Run it now.",
        workflow_run_outcomes={"start": {
            "workflow": case["workflow"], "saved": True, "enabled": True, "schedule": case["schedule"],
            "started": True, "result": "posted_to_this_chat_when_it_finishes",
        }},
    ), step


def _proposed_turn(case, outcome):
    step = {"step_id": "explain", "capability_id": "compose", "title": "Explain the proposal", "enabled": True}
    return SimpleNamespace(
        plan_steps=[{"step_id": "propose", "capability_id": "workflow_propose", "title": case["step_title"],
                     "enabled": True, "arguments": {}}, step],
        task_results={"propose": object()}, failures=[], artifacts=[], user_request="Set it up.",
        workflow_proposal_outcomes={"propose": outcome},
    ), step


def test_version_is_at_least_the_implementation():
    assert_app_version_at_least("1.0.391")


@pytest.mark.parametrize("case", CASES["started"], ids=lambda case: case["case"])
def test_a_started_workflow_is_confirmed_by_its_steps_outcome(composition, case):
    print(f"Testing {case['case']}...")
    context, step = _started_turn(case)
    record = composition._run_record(step, context)

    def verdict(payload):
        # Supported only by a typed fact of the record that says what the statement says.
        outcomes = [entry.get("outcome") or {} for entry in payload["evidence"][claims.RUN_RECORD_PIECE]["steps"]]
        stated = any(
            entry.get("workflow") == case["workflow"] and entry.get("enabled") is True
            and entry.get("schedule") == case["schedule"] for entry in outcomes
        )
        return _supports(claims.RUN_RECORD_PIECE) if stated else _silent()

    before, _calls = _check(case["statement"], verdict, record=_without_outcomes(record))
    after, calls = _check(case["statement"], verdict, record=record)
    assert case["saved_requirement"]["status"] in _statuses(before), before
    assert after and _statuses(after) == {"satisfied"}, after
    # The statement is still asked of the run's record alone, not of the evidence.
    asked = [payload for stage, payload in calls if stage == "completeness_claim_evidence"]
    assert [set(payload["evidence"]) for payload in asked] == [{claims.RUN_RECORD_PIECE}]


def test_an_unapproved_proposal_is_what_the_record_shows(composition):
    """WF-05 turn 1: the record's "completed" was read as the workflow having been created."""
    case = CASES["proposed"]
    context, step = _proposed_turn(
        case, {"status": "ready", "reason": None, "reason_text": None, "missing_actions": []},
    )
    record = composition._run_record(step, context)

    def verdict(payload):
        outcome = payload["evidence"][claims.RUN_RECORD_PIECE]["steps"][0].get("outcome")
        if outcome is None:
            return _contradicts("propose", claims.RECORD_STATE)
        return _supports(claims.RUN_RECORD_PIECE) if outcome["status"] == "ready" else _silent()

    before, _calls = _check(case["statement"], verdict, record=_without_outcomes(record))
    after, _calls = _check(case["statement"], verdict, record=record)
    conflicting = next(entry for entry in before if entry["status"] == "conflicting")
    assert conflicting["differences"] == case["saved_requirement"]["differences"]
    assert after and _statuses(after) == {"satisfied"}, after


def test_a_statement_the_outcome_contradicts_is_stated_in_the_applications_words(composition):
    context, step = _proposed_turn(
        CASES["proposed"], {"status": "ready", "reason": None, "reason_text": None, "missing_actions": []},
    )
    record = composition._run_record(step, context)
    held, _calls = _check(
        "The workflow is now created and scheduled.",
        lambda _payload: _contradicts("propose", claims.RECORD_OUTCOME), record=record,
    )
    [difference] = next(entry for entry in held if entry["status"] == "conflicting")["differences"]
    assert "nothing is created or scheduled until it is approved" in difference
    assert CASES["proposed"]["step_title"] in difference


def test_a_step_without_an_outcome_cannot_be_named_for_one():
    record = run_records.run_record("The record.", [run_records.record_step("one", "completed", title="One")])
    assert claims.record_shows(record, "one", claims.RECORD_OUTCOME) is None
    assert record["record"] == "The record.", "The record explains outcomes only when a step has one."


def test_the_limit_is_confirmed_with_its_numbers(composition):
    case = CASES["limit"]
    availability = importlib.import_module("functions_orchestration_workflow_availability")
    [finding] = availability.workflow_operation_findings("create", AT_THE_LIMIT)
    text = availability.workflow_finding_text(finding)
    context, step = _proposed_turn(case, {
        "status": "unavailable", "reason": "workflow_quota_reached", "reason_text": text, "missing_actions": [],
        "finding": finding,
    })
    record = composition._run_record(step, context)

    def verdict(payload):
        outcome = payload["evidence"][claims.RUN_RECORD_PIECE]["steps"][0].get("outcome") or {}
        return _supports(claims.RUN_RECORD_PIECE) if outcome.get("reason") == "workflow_quota_reached" else _silent()

    before, _calls = _check(case["statement"], verdict, record=_without_outcomes(record))
    after, _calls = _check(case["statement"], verdict, record=record)
    assert case["saved_requirement"]["status"] in _statuses(before)
    assert _statuses(after) == {"satisfied"}
    outcome = record["steps"][0]["outcome"]
    assert outcome["finding"]["facts"] == {"quota_used": 20, "quota_limit": 20}
    assert text in claims.record_shows(record, "propose", claims.RECORD_OUTCOME)


def test_a_refusal_with_no_step_and_a_card_decision_are_facts_of_the_turn(composition):
    workflow_planning = {"conversation_proposals": {"entries": [
        {"handle": "p1", "name": "Weekly digest", "state": "denied", "turn_index": 1},
        {"handle": "p2", "name": "Daily digest", "state": "created_enabled", "turn_index": 2},
    ]}, "limits": dict(AT_THE_LIMIT)}
    step = {"step_id": "answer", "capability_id": "compose", "deliverable_context": [
        {"relation": "unavailable", "id": "w", "kind": "workflow", "description": "A new workflow",
         "reason": "workflow_quota_reached", "message": "It cannot be created."},
        {"relation": "unavailable", "id": "v", "kind": "file", "description": "A video",
         "reason": "unsupported_kind", "message": "Videos cannot be made."},
        {"relation": "delivers", "id": "a", "kind": "answer", "description": "An answer"},
    ]}
    turn = composition._turn_context_piece(SimpleNamespace(workflow_planning=workflow_planning), step)
    assert turn["earlier_proposals"] == [
        {"workflow": "Weekly digest", "state": "denied"}, {"workflow": "Daily digest", "state": "created_enabled"},
    ]
    # The limit is said once, by the finding, which has its numbers.
    assert [entry["code"] for entry in turn["refused"]] == ["unsupported_kind", "workflow_quota_reached"]
    assert turn["refused"][-1]["facts"] == AT_THE_LIMIT and "20 of 20 used" in turn["refused"][-1]["reason"]
    assert "p1" not in json.dumps(turn)

    held, calls = _check(
        "You turned down the Weekly digest.",
        lambda payload: _supports(claims.TURN_PIECE)
        if payload["evidence"].get(claims.TURN_PIECE, {}).get("earlier_proposals") else _silent(),
        record=run_records.run_record("The record.", [run_records.record_step("answer", "this_step")]), turn=turn,
    )
    assert _statuses(held) == {"satisfied"}
    asked = [payload for stage, payload in calls if stage == "completeness_claim_evidence"]
    assert all(claims.TURN_PIECE in payload["evidence"] for payload in asked)


def test_a_turn_with_neither_has_the_piece_it_had(composition):
    assert composition._turn_context_piece(SimpleNamespace(), {}) == {}
    assert composition._turn_context_piece(SimpleNamespace(workflow_planning={"limits": {}}), {}) == {}


def test_a_made_file_says_its_rows(composition):
    case = CASES["file"]
    context = SimpleNamespace(
        plan_steps=deepcopy(case["plan"]), failures=[], artifacts=deepcopy(case["files"]), user_request="Export it.",
        task_results={step["step_id"]: object() for step in case["plan"][:3]},
    )
    record = composition._run_record(context.plan_steps[-1], context)
    outcomes = {step["step_id"]: step["outcome"] for step in record["steps"] if "outcome" in step}
    assert outcomes == {"render_csv": {
        "file_name": "capacity_utilization.csv", "output_format": "csv", "row_count": 4,
        "statement": 'the file "capacity_utilization.csv" was made with 4 rows',
    }}
    # A file that is not made of records has no rows to state.
    assert run_records.file_outcome({"file_name": "brief.docx", "output_format": "docx", "row_count": 0}) == {
        "file_name": "brief.docx", "output_format": "docx", "statement": 'the file "brief.docx" was made',
    }


def test_guard_a_passing_table_turn_keeps_its_record_and_its_verdicts(composition):
    case = CASES["guard"]
    context = SimpleNamespace(
        plan_steps=deepcopy(case["plan"]), failures=[], artifacts=[], user_request="Report the variances.",
        task_results={"prepare_context": object(), "calculate_variances": object()},
    )
    record = composition._run_record(context.plan_steps[-1], context)
    assert record == _without_outcomes(record), "No step of this plan commits a typed outcome."
    assert "outcome" not in record["record"]
    assert [(step["step_id"], step["state"]) for step in record["steps"]] == [
        ("prepare_context", "completed"), ("calculate_variances", "completed"), ("compose_report", "this_step"),
    ]
    work, _calls = _check(case["statement"], lambda _payload: _supports(claims.RUN_RECORD_PIECE), record=record)
    source, _calls = _check(
        case["finding"], lambda _payload: _supports("calculation_records"), record=record, kind="source",
        evidence={"calculation_records": case["records"]}, basis="sources",
    )
    assert case["saved_status"] == "complete"
    assert _statuses(work) == _statuses(source) == {"satisfied"}


def test_the_executors_own_facts_reach_the_record(world, wr, planning, composition, monkeypatch):  # noqa: F811
    """Through a plan's execution: the run step's fact is the outcome the answer's record holds."""
    records = []
    given = composition._started_workflows

    def recording(step, context):
        records.append(composition._run_record(step, context))
        return given(step, context)

    monkeypatch.setattr(composition, "_started_workflows", recording)
    harness = _harness(monkeypatch, planning, [_run(_handle(planning, "Weekly digest")), compose_step("answer")],
                       ["It was started."])
    _run_to_end(harness, _signed_in(harness.prepare()))
    assert len(world.runs.items) == 1
    outcome = next(step["outcome"] for step in records[-1]["steps"] if step["capability_id"] == "workflow_run")
    assert outcome["workflow"] == "Weekly digest" and outcome["started"] is True
    assert "it was started" in outcome["statement"] and outcome["schedule"] in outcome["statement"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
