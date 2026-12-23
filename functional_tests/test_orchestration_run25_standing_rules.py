#!/usr/bin/env python3
# test_orchestration_run25_standing_rules.py
"""
Functional test for plan rules whose refusal never ends a turn.
Version: 1.0.262
Implemented in: 1.0.262

This test ensures, through the real planner loop with the model as the only stub, that a plan
which does not read an earlier output the request is about is asked about once and then stands;
that a plan which does not make a changed output again, or draws a chart without the records
behind the answer it reads, is refused until the planner repeats itself and then stands; that
the reply says which earlier output was not changed; that each plan that stood is recorded in the
turn's ledger; and that a plan that stands is still held to every other rule.
"""

import json
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.earlier_outputs import CONVERSATION_ID, USER_ID, build_runs  # noqa: E402

import functions_orchestration_acts_on as acts_on  # noqa: E402
import functions_orchestration_deliverables as deliverables  # noqa: E402
import functions_orchestration_schema as schema  # noqa: E402
import functions_orchestration_services as services  # noqa: E402
import functions_orchestration_shown_outputs as shown  # noqa: E402
from functions_orchestration_turn_ledger import TurnLedger  # noqa: E402
from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401 (fixtures)


class Results:
    """The result reader's admission: opens every result."""

    access = SimpleNamespace(user_id=USER_ID, conversation_id=CONVERSATION_ID)

    def open_result(self, reference, **_options):
        return SimpleNamespace(recheck=lambda: None)


def _earlier_turn():
    """One earlier turn: records, the answer written from them and the spreadsheet saved of it."""
    runs, references = build_runs([{"turn": 1, "final": "write.answer", "steps": [
        {"step_id": "read", "capability_id": "document_analyze", "arguments": {}, "inputs": {},
         "outputs": [["findings", "records-v1", 7]]},
        {"step_id": "write", "capability_id": "compose", "arguments": {}, "inputs": {"rows": "read.findings"},
         "outputs": [["answer", "markdown-v1"]]},
    ]}], prefix="standing")
    return runs, {name: shown.result_alias(references[(1, *name.split("."))]) for name in ("read.findings", "write.answer")}


def _answer_plan(existing=(), *, text="Write it.", **arguments):
    return {
        "kind": "plan", "intent": {"summary": "An answer.", "complexity": "simple"}, "assumptions": [],
        "steps": [{
            "step_id": "reply", "capability_id": "compose", "title": "Write the reply",
            "arguments": {"instruction": text, "knowledge_basis": "sources_and_general_knowledge", **arguments},
            "inputs": {f"input_{index}": {"binding": {
                "version": "orchestration-input-binding-v1", "existing_result": alias, "step_id": None, "output_name": None,
            }, "allow_partial": False} for index, alias in enumerate(existing, 1)},
            "outputs": [{"name": "answer", "kind": "markdown-v1"}],
        }],
        "final_response": None,
    }


def _plan_turn(harness, replies, *, entries=()):  # noqa: F811
    """One planning exchange with the real loop; returns the plan, what was asked and the ledger."""
    runs, _names = _earlier_turn()
    found = services.discover_result_aliases(runs, Results())
    harness.replies = [json.dumps(reply) for reply in replies]
    ledger = TurnLedger()
    kind, plan = harness.planner.plan_request(
        "Please change it.", {
            "request_resolution": {"relationship": "follow_up", "acts_on": list(entries)},
            "retained_result_details": found["details"],
        }, "conversation-1", "owner", settings=harness.settings, seeds={}, contract_version=2,
        request_context=harness.services().capability_request_bindings(), existing_results=found["aliases"],
        ledger=ledger, export_catalog=harness.services().export_catalog(),
        composition_profiles=harness.service_bindings.composition_profiles(),
    )
    stood = [
        entry["code"] for entry in ledger.entries(kind="observation") if entry.get("outcome") == "stands"
    ]
    told = [call["messages"][-1]["content"] for call in harness.model_calls[1:]]
    return kind, plan, told, stood


def _entry(kind, relation, results, **maker):
    return {"kind": kind, "name": "Register", "relation": relation, "run_id": "standing-run-1", "results": results,
            **({"maker": maker} if maker else {})}


def test_an_output_no_step_reads_is_asked_about_once_and_the_plan_then_stands(harness):  # noqa: F811
    _runs, names = _earlier_turn()
    entry = _entry("answer", "read", [names["write.answer"]])
    # The second plan is another plan: it is not asked again, because the planner was told.
    kind, plan, told, stood = _plan_turn(
        harness, [_answer_plan(), _answer_plan(text="Write it again.")], entries=[entry],
    )
    assert kind == "plan" and plan["steps"][0]["arguments"]["instruction"] == "Write it again."
    assert len(told) == 1 and "It is not a refusal" in told[0] and names["write.answer"] in told[0]
    assert stood == [acts_on.RULE_ACTS_ON_NOT_READ]
    assert "earlier_output_notes" not in plan


def test_a_plan_that_then_reads_it_is_accepted_with_nothing_recorded(harness):  # noqa: F811
    _runs, names = _earlier_turn()
    entry = _entry("answer", "read", [names["write.answer"]])
    kind, _plan, told, stood = _plan_turn(
        harness, [_answer_plan(), _answer_plan([names["write.answer"]])], entries=[entry],
    )
    assert kind == "plan" and len(told) == 1 and stood == []


def test_a_change_no_step_makes_is_refused_until_the_planner_repeats_itself(harness):  # noqa: F811
    _runs, names = _earlier_turn()
    entry = _entry("file", "change", [names["read.findings"]], capability_id="render_file", output_format="csv")
    plan = _answer_plan([names["read.findings"]])
    kind, accepted, told, stood = _plan_turn(harness, [plan, plan], entries=[entry])
    assert kind == "plan" and len(told) == 1
    assert acts_on.RULE_CHANGED_OUTPUT_NOT_REMADE in told[0]
    assert stood == [acts_on.RULE_CHANGED_OUTPUT_NOT_REMADE]
    note = deliverables.delivery_notes(accepted, {})
    assert note == f"Delivery notes:\n- Not changed: Register. {acts_on.NOT_REMADE_REASON}"


def test_a_chart_without_its_records_is_refused_until_the_planner_repeats_itself(harness):  # noqa: F811
    _runs, names = _earlier_turn()
    plan = _answer_plan([names["write.answer"]], visuals=["chart"])
    kind, _accepted, told, stood = _plan_turn(harness, [plan, plan])
    assert kind == "plan" and len(told) == 1
    assert acts_on.RULE_CHART_VALUES_NOT_BOUND in told[0] and names["read.findings"] in told[0]
    assert stood == [acts_on.RULE_CHART_VALUES_NOT_BOUND]


def test_a_plan_that_stands_is_still_held_to_every_other_rule(harness):  # noqa: F811
    _runs, names = _earlier_turn()
    entry = _entry("answer", "read", [names["write.answer"]])
    chart = _answer_plan([names["write.answer"]], visuals=["chart"])
    unread = _answer_plan()
    # One rule standing does not carry the next plan past another.
    kind, _accepted, told, stood = _plan_turn(harness, [unread, chart, chart], entries=[entry])
    assert kind == "plan" and len(told) == 2
    assert acts_on.RULE_CHART_VALUES_NOT_BOUND in told[1]
    assert stood == [acts_on.RULE_CHART_VALUES_NOT_BOUND]
    # A rule outside the three is never waived.
    plan = {"steps": [{"step_id": "a", "capability_id": "compose", "arguments": {}, "inputs": {}}]}
    with pytest.raises(schema.PlanValidationError) as refused:
        schema.validate_plan_requirements(
            plan, {"document_ids": ["doc-1"]}, standing_rules=acts_on.STANDING_RULES,
        )
    assert refused.value.rule == "selected_documents_missing"


if __name__ == "__main__":
    sys.exit(pytest.main([os.path.abspath(__file__), "-q"]))
