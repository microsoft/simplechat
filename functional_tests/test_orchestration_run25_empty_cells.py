#!/usr/bin/env python3
# test_orchestration_run25_empty_cells.py
"""
Functional test for records an answer step writes with empty cells.
Version: 1.0.254
Implemented in: 1.0.254

This test ensures, on the scrubbed saved step of FEMA-02 t3 in run 25 (run25_records_cells.json),
that an answer step may leave any cell of its records empty whatever the plan declares; that a
value it does write still has its column's type; that a column the plan declared not nullable and
that has empty cells is told to the author once, stated in the reply's note and given to a later
plan; and that the saved table and its file hold the cell as empty. In the saved run the step
wrote 0 in two integer columns because it might not write null.
"""

from copy import deepcopy
import json
import os
import sys

import pytest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(TESTS_DIR)

from functions_orchestration_composition import (  # noqa: E402
    _output_shape, _records_columns_finding, _records_finding, _retained_columns, records_columns_not_filled,
    validate_prepared_output,
)
from functions_orchestration_deliverables import records_enumeration_note  # noqa: E402
from functions_orchestration_failures import (  # noqa: E402
    RECORDS_COLUMNS_NOT_FILLED, RECORDS_ENUMERATION_DIFFERS,
)
from functions_orchestration_result_contracts import (  # noqa: E402
    RecordColumn, ResultContractError, validate_record,
)
from functions_orchestration_results import NamedOutput  # noqa: E402
from functions_orchestration_services import _result_detail  # noqa: E402
from test_support.orchestration_results import ResultFixture, complete  # noqa: E402
import test_orchestration_dependency_runtime as dependency  # noqa: E402
import test_orchestration_deliverables as deliverables  # noqa: E402
from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401

# The executor runtime fixture, registered in this module for pytest.
runtime = dependency.runtime

with open(os.path.join(TESTS_DIR, "run25_records_cells.json"), encoding="utf-8") as handle:
    CASE = json.load(handle)["fema_02_t3"]

SPEC = CASE["outputs"][0]
NAMES = [column["name"] for column in SPEC["columns"]]
NOT_FILLED = [{"output": "planning_records", "rows": 4, "columns": [
    {"column": "gross_beds", "rows_with_a_value": 3}, {"column": "unavailable_beds", "rows_with_a_value": 3},
]}]
NOTE_LINES = (
    '- "planning_records": 3 of 4 rows have a value in "gross_beds".\n'
    '- "planning_records": 3 of 4 rows have a value in "unavailable_beds".'
)


def empty_rows():
    return deepcopy(CASE["rows"])


def zero_rows():
    """The rows as run 25 wrote them: 0 where the step's input held no figure."""
    rows = empty_rows()
    for shelter, name in CASE["cells_written_as_zero"]:
        next(row for row in rows if row["shelter_id"] == shelter)[name] = 0
    return rows


def test_the_saved_rows_pass_with_the_two_cells_empty():
    declared = tuple(RecordColumn.from_dict(item) for item in SPEC["columns"])
    # The declared columns alone refuse the row, which is what sent the step back to write 0.
    with pytest.raises(ResultContractError):
        for row in empty_rows():
            validate_record(row, declared)
    validate_prepared_output(SPEC, empty_rows())


@pytest.mark.parametrize("value", ["n/a", 1.5, True, []])
def test_a_value_still_has_its_columns_type(value):
    rows = empty_rows()
    rows[1]["gross_beds"] = value
    with pytest.raises(ResultContractError):
        validate_prepared_output(SPEC, rows)


def test_a_row_still_has_exactly_the_declared_keys():
    rows = empty_rows()
    del rows[1]["gross_beds"]
    with pytest.raises(ResultContractError):
        validate_prepared_output(SPEC, rows)


def test_each_expected_column_with_an_empty_cell_is_counted():
    assert records_columns_not_filled([SPEC], {"planning_records": empty_rows()}) == NOT_FILLED
    # The rows as the saved run wrote them read as complete: nothing could tell.
    assert records_columns_not_filled([SPEC], {"planning_records": zero_rows()}) == []
    # A column declared nullable is expected to have empty cells; no rows leave nothing to fill.
    assert "usable_beds" not in json.dumps(NOT_FILLED)
    assert records_columns_not_filled([SPEC], {"planning_records": []}) == []
    # An empty string holds no value, by the rule the retained table's counts use.
    rows = zero_rows()
    rows[0]["planning_note"] = ""
    assert records_columns_not_filled([SPEC], {"planning_records": rows})[0]["columns"] == [
        {"column": "planning_note", "rows_with_a_value": 3},
    ]


def test_the_saved_table_says_which_columns_hold_empty_cells():
    rows = empty_rows()
    columns = _retained_columns(SPEC, rows)
    assert [column.name for column in columns if column.nullable] == [
        "gross_beds", "unavailable_beds", "latest_approved_occupancy", "report_time_utc", "usable_beds",
    ]
    assert _retained_columns(SPEC, zero_rows()) == tuple(RecordColumn.from_dict(item) for item in SPEC["columns"])
    saved = ResultFixture().save(outputs=[
        NamedOutput("planning_records", "records-v1", rows, complete(4), columns),
    ]).output("planning_records")
    assert saved.column_value_counts == (4, 3, 3, 3, 4, 4, 2, 4)
    before = ResultFixture().save(outputs=[
        NamedOutput("planning_records", "records-v1", zero_rows(), complete(4), _retained_columns(SPEC, zero_rows())),
    ]).output("planning_records")
    assert list(before.column_value_counts) == CASE["saved_column_value_counts"]


def test_the_author_is_told_every_cell_may_be_null():
    shape = _output_shape(SPEC)
    assert '"gross_beds" (integer or null)' in shape and '"shelter_id" (string or null)' in shape
    assert "A cell is null where the supplied inputs hold no value for it." in shape


def test_rows_and_empty_cells_go_back_in_one_message():
    class Reader:
        class reference:
            item_count = 6

    spec = {**deepcopy(SPEC), "enumerates": {"inputs": ["shelters"], "rows": "all"}}
    values, readers = {"planning_records": empty_rows()}, {"shelters": Reader}
    finding = _records_finding([spec], values, readers)
    assert '"items_in": 6' in finding and _records_columns_finding(NOT_FILLED) in finding
    assert _records_finding([SPEC], {"planning_records": zero_rows()}, {}) == ""


def test_the_note_states_the_columns_beside_any_other_observation():
    difference = {"output": "register", "inputs": ["rows"], "rows": "all", "items_in": 27, "rows_out": 13}
    assert records_enumeration_note([
        {"observation": {"code": RECORDS_COLUMNS_NOT_FILLED, "outputs": NOT_FILLED}},
    ]) == f"Record notes:\n{NOTE_LINES}"
    assert records_enumeration_note([{"observation": {
        "code": RECORDS_ENUMERATION_DIFFERS, "outputs": [difference], RECORDS_COLUMNS_NOT_FILLED: NOT_FILLED,
    }}]) == (
        'Record notes:\n- "register" has 13 rows. Its plan declares one row for each of the 27 items of "rows".\n'
        + NOTE_LINES
    )


def test_a_later_plan_is_told_which_columns_were_expected_filled():
    saved = ResultFixture().save(outputs=[
        NamedOutput("planning_records", "records-v1", empty_rows(), complete(4), _retained_columns(SPEC, empty_rows())),
    ])
    reference = saved.output("planning_records")
    run = {"plan": {"steps": [{
        "step_id": reference.producer.step_id, "capability_id": "compose", "inputs": {}, "outputs": CASE["outputs"],
    }]}}
    columns = {item["name"]: item for item in _result_detail(run, reference, [])["columns"]}
    for name in ("gross_beds", "unavailable_beds"):
        assert columns[name] == {
            "name": name, "type": "integer", "rows_with_a_value": 3, "expected_in_every_row": True,
        }
    assert "expected_in_every_row" not in columns["usable_beds"]
    assert "expected_in_every_row" not in columns["shelter_id"]


def _run_case(runtime, replies):  # noqa: F811
    """The saved step, reading a text answer, and its last reply."""
    steps = [
        dependency.compose("prior"),
        dependency.compose("prepare_export", inputs={"prior_analysis": dependency.source_input("prior", "answer")},
                           outputs=deepcopy(CASE["outputs"])),
    ]
    case = runtime.make(steps, ["The earlier analysis.", *replies],
                        final_response=dependency.binding("prepare_export", "answer"))
    return case, dependency.execute(runtime, case)


def _reply(rows):
    return json.dumps({"planning_records": rows, "answer": "The planning table is ready."})


def test_the_author_is_told_once_and_its_empty_cells_stand(runtime):  # noqa: F811
    case, result = _run_case(runtime, [_reply(empty_rows())] * 2)
    assert result["status"] == "completed", result
    [step] = [step for step in result["steps"] if step["step_id"] == "prepare_export"]
    assert step["observation"] == {"code": RECORDS_COLUMNS_NOT_FILLED, "outputs": NOT_FILLED}
    told = [call for call in case.model.calls if "columns_with_empty_cells" in json.dumps(call, default=str)]
    assert len(told) == 1
    assert records_enumeration_note(result["steps"]) == f"Record notes:\n{NOTE_LINES}"


def test_an_author_that_finds_the_values_leaves_nothing_to_state(runtime):  # noqa: F811
    found = empty_rows()
    found[1].update(gross_beds=60, unavailable_beds=5)
    _case, result = _run_case(runtime, [_reply(empty_rows()), _reply(found)])
    [step] = [step for step in result["steps"] if step["step_id"] == "prepare_export"]
    assert result["status"] == "completed" and "observation" not in step


def _file_plan():
    return {
        "kind": "plan", "intent": {"summary": "A planning table as a CSV file.", "complexity": "simple"},
        "assumptions": [],
        "deliverables": [deliverables._deliverable("planning_csv", "file", "A planning CSV", format="csv")],
        "steps": [
            {"step_id": "prepare_export", "capability_id": "compose", "title": "Prepare the table",
             "arguments": {"instruction": "List each shelter.", "knowledge_basis": "general_knowledge"},
             "inputs": {}, "outputs": [deepcopy(SPEC)]},
            {"step_id": "render_csv", "capability_id": "render_file", "title": "Save the CSV",
             "arguments": {"file_name": "planning.csv", "output_format": "csv", "profile": "tabular_records_v1",
                           "options": {"columns": NAMES}},
             "inputs": {"source": {"binding": deliverables.input_binding("prepare_export", "planning_records"),
                                   "allow_partial": False}},
             "outputs": [], "delivers": ["planning_csv"]},
        ],
        "final_response": None,
    }


def test_the_file_leaves_the_cells_blank_and_the_reply_says_so(harness):  # noqa: F811
    kind, plan = deliverables._plan_request(harness, [_file_plan()], message="make a shelter planning csv")
    assert kind == "plan", plan
    rows = json.dumps({"planning_records": empty_rows()})
    deliverables._store(harness, plan, replies=[rows] * 4)
    harness.prepare().execute()
    saved = harness.read()
    assert saved["status"] == "completed", saved.get("failure")
    assert f"Record notes:\n{NOTE_LINES}" in saved["message"]
    lines = deliverables._file_bytes(harness, ".csv").decode("utf-8-sig").splitlines()
    assert lines[0].split(",") == NAMES
    assert lines[2].startswith("S-2,,,30,")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
