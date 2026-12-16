#!/usr/bin/env python3
# test_orchestration_run25_authored_records.py
"""
Functional test for records declared authored by a step that reads records.
Version: 1.0.254
Implemented in: 1.0.254

This test ensures, on the scrubbed saved plan of OIG-10 t3 in run 25 (run25_records_cells.json),
that a records output declared ``authored`` on a step with records inputs is told to the planner
once, naming those inputs; that the planner may then declare what the rows come from or return
the same plan, which stands and is recorded; that a step reading only text is never told; and
that a later plan is given the records inputs and their item count. In the saved run the register
was written from ten record results holding 82 items, and nothing counted its rows.
"""

from copy import deepcopy
import json
import os
import sys
from types import SimpleNamespace

import pytest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(TESTS_DIR)

from functions_orchestration_composition import records_enumeration_differences  # noqa: E402
from functions_orchestration_result_contracts import RecordColumn  # noqa: E402
from functions_orchestration_results import NamedOutput  # noqa: E402
from functions_orchestration_schema import (  # noqa: E402
    RECORDS_AUTHORED_READS_RECORDS, authored_records_observation, authored_records_over_records,
    records_enumeration_problem,
)
from functions_orchestration_services import _enumerates_fact  # noqa: E402
from test_support.orchestration_results import ResultFixture, complete  # noqa: E402
import test_orchestration_deliverables as deliverables  # noqa: E402
from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401

with open(os.path.join(TESTS_DIR, "run25_records_cells.json"), encoding="utf-8") as handle:
    CASES = json.load(handle)
CASE = CASES["oig_10_t3"]
INPUTS = [producer["input"] for producer in CASE["producers"]]
SELECTED = {"inputs": INPUTS, "rows": "selected", "condition": "Items the register cites as evidence."}


def bound(step_id, output_name):
    return {"binding": deliverables.input_binding(step_id, output_name), "allow_partial": False}


def saved_steps():
    """The saved plan: ten steps that make records, the answer step that reads them all, a file."""
    producers = [{
        "step_id": item["step_id"], "capability_id": item["capability_id"], "enabled": True, "arguments": {},
        "inputs": {}, "outputs": [{"name": item["output_name"], "kind": "records-v1"},
                                  {"name": "coverage", "kind": "structured-v1"}],
    } for item in CASE["producers"]]
    return [*producers, {
        "step_id": "prepare_case_deliverables", "capability_id": "compose", "enabled": True, "arguments": {},
        "inputs": {item["input"]: bound(item["step_id"], item["output_name"]) for item in CASE["producers"]},
        "outputs": deepcopy(CASE["outputs"]),
    }]


def test_the_saved_plan_names_all_ten_inputs():
    [found] = authored_records_over_records(saved_steps())
    assert (found["step_id"], found["output"]) == ("prepare_case_deliverables", "evidence_register_records")
    assert found["records_inputs_this_step_reads"] == [
        {"input": item["input"], "step_id": item["step_id"], "output_name": item["output_name"]}
        for item in CASE["producers"]
    ]
    told = authored_records_observation([found])
    assert "It is not a refusal." in told and '"plan_accepted_if_returned_unchanged": true' in told
    assert all(f'"input": "{name}"' in told for name in INPUTS)


def test_all_ten_inputs_can_be_declared_and_are_then_counted():
    steps = saved_steps()
    register = steps[-1]["outputs"][-1]
    register["enumerates"] = deepcopy(SELECTED)
    assert records_enumeration_problem(register["enumerates"], steps[-1]) is None
    assert authored_records_over_records(steps) == []
    readers = {
        item["input"]: SimpleNamespace(reference=SimpleNamespace(item_count=item["item_count"]))
        for item in CASE["producers"]
    }
    rows = [{}] * CASE["rows_written"]
    assert records_enumeration_differences([register], {register["name"]: rows}, readers) == []
    [over] = records_enumeration_differences([register], {register["name"]: rows * 2}, readers)
    assert (over["items_in"], over["rows_out"]) == (82, 102)


def test_only_records_the_step_itself_reads_are_named():
    # FEMA-02 t3's own plan: the step reads a text answer, so authored is true.
    text = SimpleNamespace(kind="markdown-v1", item_count=1, columns=())
    table = SimpleNamespace(kind="records-v1", item_count=4, columns=())
    step = {
        "step_id": "prepare_export", "capability_id": "compose", "enabled": True, "arguments": {},
        "inputs": {"prior_analysis": {"binding": {
            "version": "orchestration-input-binding-v1", "step_id": None, "output_name": None,
            "existing_result": "saved_x",
        }, "allow_partial": False}},
        "outputs": deepcopy(CASES["fema_02_t3"]["outputs"]),
    }
    assert authored_records_over_records([step], {"saved_x": text}) == []
    [found] = authored_records_over_records([step], {"saved_x": table})
    assert found["records_inputs_this_step_reads"] == [
        {"input": "prior_analysis", "existing_result": "saved_x", "item_count": 4},
    ]
    # A step that will not run, and one whose rows are bound to a document's comments.
    assert authored_records_over_records([{**step, "enabled": False}], {"saved_x": table}) == []
    provenance = {**step, "arguments": {"annotation_provenance_input": "prior_analysis"}}
    assert authored_records_over_records([provenance], {"saved_x": table}) == []


def test_a_later_plan_is_told_the_records_an_authored_table_read():
    fixture, columns = ResultFixture(), (RecordColumn("id", "string"),)
    tasks = {}
    for item in CASE["producers"]:
        rows = [{"id": str(index)} for index in range(item["item_count"])]
        tasks[item["step_id"]] = fixture.save(outputs=[
            NamedOutput(item["output_name"], "records-v1", rows, complete(len(rows)), columns),
        ]).to_dict()
    step = saved_steps()[-1]
    fact = _enumerates_fact({"task_results": tasks}, step, "evidence_register_records")
    assert fact == {"rows": "authored", "records_inputs": INPUTS, "items_in": 82}
    step["outputs"][-1]["enumerates"] = deepcopy(SELECTED)
    selected = _enumerates_fact({"task_results": tasks}, step, "evidence_register_records")
    assert selected["inputs"] == INPUTS and selected["items_in"] == 82


STATE = {"name": "State", "value_type": "string", "nullable": False}


def _plan(register_rows, *, tables=3):
    """A register over several tables, as a plan the real planner loop checks."""
    names = [f"table_{index}" for index in range(1, tables + 1)]
    return {
        "kind": "plan", "intent": {"summary": "A register of states.", "complexity": "simple"},
        "assumptions": [], "deliverables": [deliverables._deliverable("csv", "file", "A CSV", format="csv")],
        "steps": [
            *({"step_id": name, "capability_id": "compose", "title": "List states",
               "arguments": {"instruction": "List U.S. states.", "knowledge_basis": "general_knowledge"},
               "inputs": {}, "outputs": [{"name": "rows", "kind": "records-v1", "columns": [STATE],
                                          "enumerates": {"rows": "authored"}}]} for name in names),
            {"step_id": "register", "capability_id": "compose", "title": "Write the register",
             "arguments": {"instruction": "Write the register.", "knowledge_basis": "general_knowledge"},
             "inputs": {name: bound(name, "rows") for name in names},
             "outputs": [{"name": "register", "kind": "records-v1",
                          "columns": [STATE, {"name": "Note", "value_type": "string", "nullable": True}],
                          "enumerates": register_rows}]},
            {"step_id": "save", "capability_id": "render_file", "title": "Save the CSV",
             "arguments": {"file_name": "register.csv", "output_format": "csv", "profile": "tabular_records_v1",
                           "options": {"columns": ["State", "Note"]}},
             "inputs": {"source": bound("register", "register")}, "outputs": [], "delivers": ["csv"]},
        ],
        "final_response": None,
    }


def _told(harness):  # noqa: F811
    return [
        call["messages"][-1]["content"] for call in harness.model_calls
        if RECORDS_AUTHORED_READS_RECORDS in str(call["messages"][-1]["content"])
    ]


def _register(plan):
    return next(step for step in plan["steps"] if step["step_id"] == "register")["outputs"][0]["enumerates"]


def test_the_planner_is_told_once_and_the_same_plan_stands(harness):  # noqa: F811
    plan = _plan({"rows": "authored"})
    kind, accepted = deliverables._plan_request(harness, [plan, deepcopy(plan)], message="make a register csv")
    assert kind == "plan" and _register(accepted) == {"rows": "authored"}
    [told] = _told(harness)
    assert all(f'"input": "table_{index}"' in told for index in (1, 2, 3))
    # The three tables read nothing, so their own authored rows are not mentioned.
    assert told.count('"output": ') == 1 and harness.replies == []


def test_the_planner_may_say_what_the_rows_come_from(harness):  # noqa: F811
    declared = {"inputs": ["table_1", "table_2", "table_3"], "rows": "all"}
    kind, accepted = deliverables._plan_request(
        harness, [_plan({"rows": "authored"}), _plan(declared)], message="make a register csv",
    )
    assert kind == "plan" and _register(accepted) == declared
    assert len(_told(harness)) == 1


def test_a_plan_that_counts_its_rows_is_not_told(harness):  # noqa: F811
    declared = {"inputs": ["table_1", "table_2", "table_3"], "rows": "all"}
    kind, _accepted = deliverables._plan_request(harness, [_plan(declared)], message="make a register csv")
    assert kind == "plan" and _told(harness) == []


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
