#!/usr/bin/env python3
# test_orchestration_revise_failed_plan_step.py
"""
Functional test for the server step that asks the planner to revise a failed plan.
Version: 1.0.145
Implemented in: 1.0.3

This test ensures that the step saves an accepted plan on the failed attempt, saves a
refusal for a plan that is refused or cannot be prepared, records what it did in the
turn's ledger, and never raises (open item 74 of the orchestration loop proposal).
"""
import importlib
import os
import sys

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_harness_routes import modules  # noqa: E402,F401 (fixture)


class _Ledger:
    def __init__(self):
        self.entries = []

    def append(self, *scope, **facts):
        self.entries.append((scope, facts))


class _Successor:
    kept = {"find"}
    # What the checked plan adds to the approved one: nothing, in these cases.
    wider = {}

    def __init__(self, checked):
        self.checked = checked

    def failed_step_count(self):
        return 1

    def check(self, document):
        if isinstance(self.checked, Exception):
            raise self.checked
        return self.checked


def _revise(route, monkeypatch, *, checked, ready=True, save_fails=False, turn_context=None):
    record = {
        "id": "run-1", "conversation_id": "c", "turn_id": "turn-1", "attempt_index": 1,
        "seeds": {}, "plan": {"steps": []},
    }
    saved, ledger = [], _Ledger()

    def update(run_id, user_id, updates, **options):
        if save_fails:
            raise RuntimeError("The run could not be written.")
        saved.append(updates)

    monkeypatch.setattr(route, "revision_basis", lambda record: ([], {"find"}))
    monkeypatch.setattr(route, "PlanRevision", lambda *args, **options: _Successor(checked))
    monkeypatch.setattr(route, "_step_findings", lambda *args: {})
    monkeypatch.setattr(route, "build_plan_edit_outcome", lambda *args, **options: {
        "document": {"steps": []}, **({"turn_context": turn_context} if turn_context else {}),
    })
    for name in (
        "_request_identity", "_conversation_context_for_run", "_authorize_context_conversation",
        "_load_ledger", "_result_alias_facts",
    ):
        monkeypatch.setattr(route, name, lambda *args, **options: {})
    monkeypatch.setattr(route, "_plan_result_options", lambda *args, **options: {})
    monkeypatch.setattr(route, "update_orchestration_run", update)
    monkeypatch.setattr(route, "get_orchestration_run", lambda *args, **options: dict(record))
    monkeypatch.setattr(route, "reconcile_for_reading", lambda saved_record, authorize: saved_record)
    monkeypatch.setattr(
        route, "recovery_projection", lambda saved_record: {"revised_plan_ready": True} if ready else {},
    )
    decision = {"kind": "revise_plan", "recovery": "revise_plan", "round": 1, "round_limit": 2}
    accepted = route._revise_failed_plan(record, decision, "owner", {}, ledger)
    return accepted, saved, ledger.entries


def test_the_server_step_saves_an_accepted_plan_or_a_refusal_and_never_raises(modules, monkeypatch):
    print("Testing the server step that asks the planner for a revised plan...")
    route = modules.route
    schema = importlib.import_module("functions_orchestration_schema")
    plan = {
        "steps": [{"step_id": "find"}, {"step_id": "answer_v2"}], "deliverables": [],
        "final_response": {"step_id": "answer_v2", "output_name": "answer"},
    }

    accepted, saved, entries = _revise(route, monkeypatch, checked=plan)
    assert accepted is True and len(saved) == 1
    assert saved[0]["plan_revision"]["status"] == "accepted" and saved[0]["plan_revision"]["plan"] == plan
    # A plan inside the approved one is saved with nothing to approve.
    assert "wider" not in saved[0]["plan_revision"] and "workflow_planning" not in saved[0]
    # A workflow limit counted again while planning is saved with the plan (from 1.0.377).
    counted = {"limits": {"quota_used": 20, "quota_limit": 20}, "quota_reached": True}
    _accepted, limited, _entries = _revise(
        route, monkeypatch, checked=plan, turn_context={"workflow_planning": counted},
    )
    assert limited[0]["workflow_planning"] == counted
    kinds = [(scope[2], facts.get("outcome")) for scope, facts in entries]
    # The planner is told how the attempt ended, and the outcome of asking is recorded.
    assert kinds == [("observation", None), ("recovery", "accepted")]

    # A plan that is saved and cannot be the next attempt's plan is saved again as refused.
    accepted, saved, entries = _revise(route, monkeypatch, checked=plan, ready=False)
    assert accepted is False and [item["plan_revision"]["status"] for item in saved] == ["accepted", "not_accepted"]
    assert saved[-1]["plan_revision"]["code"] == "revision_not_preparable"
    assert entries[-1][1]["outcome"] == "not_accepted"

    # A plan the check refuses is saved with the check's code and rule.
    refusal = schema.PlanValidationError("Refused.", code="plan_revision_invalid", rule="deliverable_dropped")
    accepted, saved, entries = _revise(route, monkeypatch, checked=refusal)
    assert accepted is False and len(saved) == 1
    assert (saved[0]["plan_revision"]["code"], saved[0]["plan_revision"]["rule"]) == (
        "plan_revision_invalid", "deliverable_dropped",
    )
    assert (entries[-1][1]["code"], entries[-1][1]["rule"]) == ("plan_revision_invalid", "deliverable_dropped")

    # Whatever stops the step, the failed attempt is left as it was and nothing is raised.
    accepted, saved, entries = _revise(route, monkeypatch, checked=ValueError("unexpected"))
    assert accepted is False and saved[0]["plan_revision"]["code"] == "revision_failed"
    accepted, saved, entries = _revise(route, monkeypatch, checked=plan, save_fails=True)
    assert accepted is False and saved == [] and entries[-1][1]["outcome"] == "not_accepted"
    print("Test passed!")
