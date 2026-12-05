#!/usr/bin/env python3
# test_orchestration_plan_shape_logging.py
"""
Functional test for the one record of each accepted plan.
Version: 1.0.12
Implemented in: 1.0.12

This test ensures that each plan the planner accepts is recorded once, step by step, as each
step's capability and the kinds of its sources as counts: the documents it reads, how many are
tables, the earlier results it reads, the actions it invokes and its inputs from other steps
(item 45 of ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md). It checks that a search naming no
document counts the selected documents, that totals count each source once, that a disabled
step is left out, that only codes, counts and hashes are logged, that every field reaches
telemetry as its value, that a plan that cannot be described never stops the planner, and that
the planner writes the record once, for the plan it returns.
"""

import importlib
import os
import sys

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

shape = importlib.import_module("functions_orchestration_plan_shape")
telemetry = importlib.import_module("functions_appinsights")

SEEDS = {"document_ids": ["doc-selected-a", "doc-selected-b"]}
KINDS = {"doc-table": "tabular", "doc-selected-a": "document", "doc-text": "document"}
PLAN = {
    "run_id": "run-private-1",
    "steps": [
        {"step_id": "find", "capability_id": "document_search",
         "arguments": {"query": "PRIVATE question", "document_ids": ["doc-text", "doc-table"]}},
        # A search that names no document reads the selected ones.
        {"step_id": "selected", "capability_id": "document_search", "arguments": {"query": "PRIVATE"}},
        {"step_id": "count", "capability_id": "tabular_analyze",
         "arguments": {"document_ids": ["doc-table"]},
         "inputs": {
             "earlier": {"binding": {"existing_result": "result_earlier_turn", "output_name": "rows"}},
             "found": {"binding": {"step_id": "find", "output_name": "evidence"}},
         }},
        {"step_id": "act", "capability_id": "action_invoke",
         "arguments": {"action_ref": "action-private", "task": "PRIVATE task"}},
        {"step_id": "off", "capability_id": "document_search", "enabled": False,
         "arguments": {"document_ids": ["doc-disabled"]}},
        {"step_id": "odd", "capability_id": "Not A Capability!"},
    ],
}
TOKENS = (
    "document_search_d2_t1_r0_a0_s0,document_search_d2_t0_r0_a0_s0,"
    "tabular_analyze_d1_t1_r1_a0_s1,action_invoke_d0_t0_r0_a1_s0,unknown_capability_d0_t0_r0_a0_s0"
)


def test_each_step_is_recorded_as_its_capability_and_source_counts():
    print("Testing the shape of an accepted plan...")
    facts = shape.accepted_plan_facts(PLAN, seeds=SEEDS, document_source_kinds=KINDS)
    assert facts == {
        "step_count": 5, "disabled_step_count": 1,
        # doc-text, doc-table, doc-selected-a and doc-selected-b, each once.
        "document_count": 4, "table_count": 1, "earlier_result_count": 1,
        "action_count": 1, "step_input_count": 1, "step_shapes": TOKENS,
    }
    # Without the sources' kinds nothing is counted as a table; without seeds the search that
    # names no document reads none.
    bare = shape.accepted_plan_facts(PLAN)
    assert bare["table_count"] == 0 and bare["document_count"] == 2
    assert bare["step_shapes"].split(",")[1] == "document_search_d0_t0_r0_a0_s0"
    # An action step that names no action invokes none.
    assert shape.shape_token(shape.step_shape({"capability_id": "action_invoke", "arguments": {}})) == (
        "action_invoke_d0_t0_r0_a0_s0"
    )
    print("Test passed!")


def test_the_record_holds_codes_counts_and_hashes_and_reaches_telemetry_as_values(monkeypatch):
    print("Testing the record of an accepted plan...")
    logged = []
    monkeypatch.setattr(shape, "log_event", lambda message, **kwargs: logged.append((message, kwargs)))
    shape.log_accepted_plan(
        PLAN, conversation_id="conversation-private", turn_id="turn-private", revision=2, attempt=1,
        seeds=SEEDS, document_source_kinds=KINDS,
    )
    ((message, kwargs),) = logged
    assert message == "[ORCHESTRATION_PLANNER] A plan was accepted."
    extra = kwargs["extra"]
    assert extra["stage"] == "plan_accepted" and extra["revision"] == 2 and extra["attempt"] == 1
    for private in ("PRIVATE", "doc-", "action-private", "result_earlier_turn", "run-private-1",
                    "conversation-private", "turn-private"):
        assert private not in str(extra), private
    properties = telemetry._build_logger_extra(message, extra)
    for key in (
        "step_count", "disabled_step_count", "document_count", "table_count", "earlier_result_count",
        "action_count", "step_input_count", "step_shapes", "revision", "attempt", "stage",
    ):
        assert properties.get(f"sc_{key}") == extra[key], key
    for key in ("conversation_id_hash", "turn_id_hash", "run_id_hash"):
        assert len(properties[f"sc_{key}"]) == 64, key
    print("Test passed!")


def test_a_long_plan_is_capped_and_a_plan_that_cannot_be_described_never_stops_the_planner(monkeypatch):
    print("Testing the limits of the record...")
    many = {"steps": [
        {"step_id": f"s{index}", "capability_id": "document_search", "arguments": {"document_ids": [f"d{index}"]}}
        for index in range(40)
    ]}
    facts = shape.accepted_plan_facts(many)
    assert facts["step_count"] == 40 and len(facts["step_shapes"].split(",")) == 32
    assert telemetry._build_logger_extra("A record.", {"step_shapes": facts["step_shapes"]})["sc_step_shapes"] == (
        facts["step_shapes"]
    )
    logged = []
    monkeypatch.setattr(shape, "log_event", lambda message, **kwargs: logged.append((message, kwargs)))
    monkeypatch.setattr(shape, "accepted_plan_facts", lambda *_args, **_kwargs: 1 / 0)
    assert shape.log_accepted_plan({"steps": []}, revision="not a number") is None
    ((message, kwargs),) = logged
    assert message == "[ORCHESTRATION_PLANNER] An accepted plan could not be described."
    assert kwargs["extra"] == {"stage": "plan_accepted", "error_type": "ZeroDivisionError"}
    print("Test passed!")


def test_the_planner_records_the_plan_it_returns_once():
    print("Testing where the planner records an accepted plan...")
    with open(os.path.join(str(APP_ROOT), "functions_orchestration_planner.py"), encoding="utf-8") as handle:
        planner = handle.read()
    assert planner.count("log_accepted_plan(") == 1
    assert "from functions_orchestration_plan_shape import log_accepted_plan" in planner
    tail = planner[planner.index("def plan_request("):]
    record = tail.index("log_accepted_plan(")
    # After every check of the plan, just before it is returned.
    assert record < tail.index("_ended('plan')") < tail.index("return 'plan', plan")
    assert tail.count("return 'plan', plan") == 1
    print("Test passed!")


if __name__ == "__main__":
    import pytest

    sys.exit(pytest.main([__file__, "-q"]))
