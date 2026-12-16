#!/usr/bin/env python3
# test_orchestration_run24_records_enumeration.py
"""
Functional test for records outputs that state what they enumerate.
Version: 1.0.254
Implemented in: 1.0.232

This test ensures that a records output a compose step writes declares what its rows are (every
item of named inputs, items a stated condition selects, or rows the step authors); that a new plan
without the declaration, or with a malformed one, is refused with typed feedback; that a csv or
xlsx file of every row of one table, in columns that table holds, is refused and told which table
to render; that the answer step's rows are counted against the declaration and a difference goes
back to its author once and, if it stands, is the step's observation and a note on the reply;
and that a later plan is given the declaration as a fact. Run 24: OIG-10's and FAA-10's
registers changed row count between runs, and nothing stated what either had to cover.
"""

from copy import deepcopy
import json
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from functions_orchestration_composition import (  # noqa: E402
    _enumeration_sentence, _output_shape, _records_enumeration_finding, records_enumeration_differences,
)
from functions_orchestration_deliverables import records_enumeration_note  # noqa: E402
from functions_orchestration_failures import RECORDS_ENUMERATION_DIFFERS  # noqa: E402
from functions_orchestration_result_contracts import RecordColumn  # noqa: E402
from functions_orchestration_results import NamedOutput  # noqa: E402
from functions_orchestration_schema import (  # noqa: E402
    PlanValidationError, _dependency_outputs, _validate_records_enumerations, records_enumeration_problem,
    require_records_enumerations,
)
from functions_orchestration_registry import get_capability  # noqa: E402
from functions_orchestration_services import _result_detail  # noqa: E402
from test_support.orchestration_results import ResultFixture, complete  # noqa: E402
import test_orchestration_dependency_runtime as dependency  # noqa: E402
import test_orchestration_deliverables as deliverables  # noqa: E402
from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401

# The executor runtime fixture, registered in this module for pytest.
runtime = dependency.runtime


def binding(step_id=None, output_name=None, existing=None):
    return {"binding": {
        "version": "orchestration-input-binding-v1", "step_id": step_id, "output_name": output_name,
        "existing_result": existing,
    }, "allow_partial": False}


COLUMNS = [
    {"name": "id", "value_type": "string", "nullable": False},
    {"name": "status", "value_type": "string", "nullable": False},
]


def compose_step(enumerates=None, *, columns=COLUMNS, inputs=None, step_id="register"):
    output = {"name": "register", "kind": "records-v1", "columns": deepcopy(columns)}
    if enumerates is not None:
        output["enumerates"] = enumerates
    return {
        "step_id": step_id, "capability_id": "compose", "enabled": True,
        "arguments": {"instruction": "List the register.", "content_intent": "records"},
        "inputs": inputs if inputs is not None else {"rows": binding("calculate", "records")},
        "outputs": [output],
    }


def calculate_step(columns=COLUMNS):
    return {
        "step_id": "calculate", "capability_id": "compose", "enabled": True, "arguments": {},
        "inputs": {}, "outputs": [{"name": "records", "kind": "records-v1", "columns": deepcopy(columns),
                                    "enumerates": {"rows": "authored"}}],
    }


def render_step(output_format="csv", source=("register", "register")):
    return {
        "step_id": "render", "capability_id": "render_file", "enabled": True,
        "arguments": {"output_format": output_format, "profile": "tabular_records_v1",
                      "file_name": "register." + output_format, "options": {"columns": ["id", "status"]}},
        "inputs": {"source": binding(*source)}, "outputs": [],
    }


@pytest.mark.parametrize("enumerates", [
    {"inputs": ["rows"], "rows": "all"},
    {"inputs": ["rows"], "rows": "selected", "condition": "Open items only."},
    {"rows": "authored"},
])
def test_each_form_is_admitted(enumerates):
    step = compose_step(enumerates)
    assert records_enumeration_problem(enumerates, step) is None
    outputs = _dependency_outputs(step, get_capability("compose", contract_version=2), {}, step["arguments"])
    assert outputs[0]["enumerates"] == enumerates


@pytest.mark.parametrize("enumerates, rule", [
    ("all", "records_enumeration_invalid"),
    ({"rows": "every"}, "records_enumeration_invalid"),
    ({"rows": "all"}, "records_enumeration_invalid"),
    ({"inputs": "rows", "rows": "all"}, "records_enumeration_invalid"),
    ({"inputs": [], "rows": "all"}, "records_enumeration_invalid"),
    ({"inputs": ["rows", "rows"], "rows": "all"}, "records_enumeration_invalid"),
    ({"inputs": ["rows"], "rows": "selected"}, "records_enumeration_invalid"),
    ({"inputs": ["rows"], "rows": "selected", "condition": " "}, "records_enumeration_invalid"),
    ({"inputs": ["rows"], "rows": "selected", "condition": "x" * 301}, "records_enumeration_invalid"),
    ({"rows": "authored", "inputs": ["rows"]}, "records_enumeration_invalid"),
    ({"inputs": ["missing"], "rows": "all"}, "records_enumeration_input_unknown"),
])
def test_a_malformed_declaration_is_refused_with_its_forms(enumerates, rule):
    step = compose_step(enumerates)
    with pytest.raises(PlanValidationError) as error:
        _dependency_outputs(step, get_capability("compose", contract_version=2), {}, step["arguments"])
    assert error.value.rule == rule
    feedback = error.value.feedback
    assert feedback["output"] == "register" and feedback["inputs_this_step_has"] == ["rows"]
    assert set(feedback["enumerates_forms"]) == {"all", "selected", "authored"}


def test_only_records_declare_it():
    step = compose_step()
    step["outputs"] = [{"name": "answer", "kind": "markdown-v1", "enumerates": {"rows": "authored"}}]
    with pytest.raises(PlanValidationError) as error:
        _dependency_outputs(step, get_capability("compose", contract_version=2), {}, step["arguments"])
    assert error.value.rule == "records_enumeration_not_records"


def test_a_new_plan_states_it_for_every_records_output_the_model_writes():
    with pytest.raises(PlanValidationError) as error:
        require_records_enumerations([compose_step()])
    assert error.value.rule == "records_enumeration_required"
    assert error.value.feedback["output"] == "register"
    # Declared, turned off, Word provenance rows and the server's own evidence are not asked.
    require_records_enumerations([compose_step({"rows": "authored"})])
    off = compose_step()
    off["enabled"] = False
    provenance = compose_step()
    provenance["arguments"]["annotation_provenance_input"] = "comments"
    evidence = compose_step()
    evidence["outputs"] = [{"name": "native_evidence", "kind": "records-v1", "columns": COLUMNS}]
    require_records_enumerations([off, provenance, evidence])


def test_an_input_that_holds_no_rows_is_refused():
    step = compose_step({"inputs": ["answer"], "rows": "all"}, inputs={"answer": binding(existing="saved_a")})
    existing = {"saved_a": SimpleNamespace(kind="markdown-v1", columns=())}
    with pytest.raises(PlanValidationError) as error:
        _validate_records_enumerations([step], existing)
    assert error.value.rule == "records_enumeration_input_not_records"
    assert error.value.feedback["inputs_that_are_not_records"] == {"answer": "markdown-v1"}


def test_a_csv_of_every_row_of_one_table_renders_that_table():
    """FAA-10 run 24: the summary file restated the calculation's 2 records."""
    plan = [calculate_step(), compose_step({"inputs": ["rows"], "rows": "all"}), render_step()]
    with pytest.raises(PlanValidationError) as error:
        _validate_records_enumerations(plan, {})
    assert error.value.rule == "records_render_restates_its_input"
    feedback = error.value.feedback
    assert feedback["bind_the_render_to"]["step_id"] == "calculate"
    assert feedback["bind_the_render_to"]["output_name"] == "records"
    assert feedback["with"] == {"profile": "exact_tabular_records_v1"}


def test_some_columns_of_an_earlier_table_render_with_those_columns():
    existing = {"saved_t": SimpleNamespace(kind="records-v1", columns=(
        RecordColumn("id", "string"), RecordColumn("status", "string"), RecordColumn("amount", "number"),
    ))}
    step = compose_step({"inputs": ["rows"], "rows": "all"}, inputs={"rows": binding(existing="saved_t")})
    with pytest.raises(PlanValidationError) as error:
        _validate_records_enumerations([step, render_step("xlsx")], existing)
    assert error.value.feedback["with"] == {
        "profile": "tabular_workbook_v1", "options": {"columns": ["id", "status"]},
    }
    assert error.value.feedback["bind_the_render_to"]["existing_result"] == "saved_t"


@pytest.mark.parametrize("change", [
    "selected", "two_inputs", "new_column", "pdf", "columns_unknown", "authored",
])
def test_a_register_that_adds_to_its_table_is_admitted(change):
    columns, render = COLUMNS, render_step()
    enumerates = {"inputs": ["rows"], "rows": "all"}
    inputs = {"rows": binding("calculate", "records")}
    calculate = calculate_step()
    before = []
    if change == "selected":
        enumerates = {"inputs": ["rows"], "rows": "selected", "condition": "Open items."}
    elif change == "two_inputs":
        other = calculate_step()
        other["step_id"] = "other"
        inputs["more"] = binding("other", "records")
        enumerates = {"inputs": ["rows", "more"], "rows": "all"}
        before = [other]
    elif change == "new_column":
        columns = [*COLUMNS, {"name": "next_action", "value_type": "string", "nullable": False}]
    elif change == "pdf":
        render = render_step("pdf")
    elif change == "columns_unknown":
        calculate["outputs"][0].pop("columns")
    else:
        enumerates = {"rows": "authored"}
    plan = [*before, calculate, compose_step(enumerates, columns=columns, inputs=inputs), render]
    _validate_records_enumerations(plan, {})


class _Reader:
    def __init__(self, count):
        self.reference = SimpleNamespace(item_count=count)


def _spec(enumerates):
    return {"name": "register", "kind": "records-v1", "columns": COLUMNS, "enumerates": enumerates}


def test_rows_are_counted_against_the_declaration():
    rows = [{"id": str(index), "status": "open"} for index in range(13)]
    readers = {"rows": _Reader(27), "more": _Reader(10)}
    # all: rows out must be items in.
    assert records_enumeration_differences(
        [_spec({"inputs": ["rows"], "rows": "all"})], {"register": rows}, readers,
    ) == [{"output": "register", "inputs": ["rows"], "rows": "all", "items_in": 27, "rows_out": 13}]
    assert records_enumeration_differences(
        [_spec({"inputs": ["rows"], "rows": "all"})], {"register": rows}, {"rows": _Reader(13)},
    ) == []
    # Two inputs count together.
    assert records_enumeration_differences(
        [_spec({"inputs": ["rows", "more"], "rows": "all"})], {"register": rows * 3}, readers,
    )[0]["items_in"] == 37
    # selected: at most items in.
    assert records_enumeration_differences(
        [_spec({"inputs": ["rows"], "rows": "selected", "condition": "Open."})], {"register": rows}, readers,
    ) == []
    assert records_enumeration_differences(
        [_spec({"inputs": ["rows"], "rows": "selected", "condition": "Open."})], {"register": rows * 3}, readers,
    )[0]["rows_out"] == 39
    # authored, and a plan saved before (no declaration), are not counted.
    assert records_enumeration_differences([_spec({"rows": "authored"})], {"register": rows}, readers) == []
    plain = _spec(None)
    plain.pop("enumerates")
    assert records_enumeration_differences([plain], {"register": rows}, readers) == []


def test_the_author_is_told_the_difference_and_its_declaration():
    finding = _records_enumeration_finding([
        {"output": "register", "inputs": ["rows"], "rows": "all", "items_in": 27, "rows_out": 13},
    ])
    payload = json.loads(finding[finding.index("{"):finding.index("}]}") + 3])
    assert payload["records_outputs_that_differ"][0]["items_in"] == 27
    assert _enumeration_sentence(_spec({"inputs": ["rows"], "rows": "all"})) == (
        ' Its rows: one for each item of input "rows".'
    )
    assert _enumeration_sentence(_spec({"rows": "authored"})) == ""
    assert _output_shape(_spec({"inputs": ["rows"], "rows": "all"})).endswith(
        'Its rows: one for each item of input "rows".'
    )


def test_a_standing_difference_is_a_note_on_the_reply():
    differences = [{"output": "register", "inputs": ["rows"], "rows": "all", "items_in": 27, "rows_out": 13}]
    steps = [
        {"step_id": "register", "observation": {"code": RECORDS_ENUMERATION_DIFFERS, "outputs": differences}},
        {"step_id": "other", "observation": {"code": "calculation_inputs_left_out",
                                             RECORDS_ENUMERATION_DIFFERS: [{**differences[0], "rows": "selected",
                                                                            "rows_out": 30}]}},
        {"step_id": "plain"},
    ]
    assert records_enumeration_note(steps) == (
        "Record notes:\n"
        '- "register" has 13 rows. Its plan declares one row for each of the 27 items of "rows".\n'
        '- "register" has 30 rows. Its plan declares rows selected from the 27 items of "rows".'
    )
    assert records_enumeration_note([{"step_id": "plain"}]) == ""


def test_the_executor_keeps_the_observation():
    from functions_orchestration_executor import _recorded_observation_codes

    assert RECORDS_ENUMERATION_DIFFERS in _recorded_observation_codes()


def test_a_later_plan_is_given_the_declaration():
    fixture = ResultFixture()
    columns = tuple(RecordColumn.from_dict(item) for item in COLUMNS)
    rows = [{"id": str(index), "status": "open"} for index in range(4)]
    table = fixture.save(outputs=[NamedOutput("records", "records-v1", rows, complete(4), columns)])
    register = fixture.save(outputs=[NamedOutput("register", "records-v1", rows[:2], complete(2), columns)])
    step = compose_step(
        {"inputs": ["rows"], "rows": "selected", "condition": "Open items."},
        inputs={"rows": binding("analyze", "records")},
    )
    step["step_id"] = register.producer.step_id
    run = {"plan": {"steps": [step]}, "task_results": {"analyze": table.to_dict()}}
    detail = _result_detail(run, register.output("register"), [])
    assert detail["enumerates"]["rows"] == "selected"
    assert detail["enumerates"]["inputs"] == ["rows"]
    assert detail["enumerates"]["condition"] == "Open items."
    assert detail["enumerates"]["items_in"] == 4
    assert detail["enumerates"]["results"][0].startswith("saved_")
    # An earlier result read by alias, and one that cannot be read back.
    alias_run = {"plan": {"steps": [compose_step({"inputs": ["rows"], "rows": "all"},
                                                 inputs={"rows": binding(existing="saved_x")})]},
                 "result_aliases": {"saved_x": table.output("records").to_dict()}}
    alias_run["plan"]["steps"][0]["step_id"] = register.producer.step_id
    assert _result_detail(alias_run, register.output("register"), [])["enumerates"]["items_in"] == 4
    alias_run["result_aliases"] = {}
    fact = _result_detail(alias_run, register.output("register"), [])["enumerates"]
    assert fact == {"rows": "all", "inputs": ["rows"]}
    # Authored, with the records its step read all the same (from 1.0.254), and a step saved
    # before with no declaration.
    step["outputs"][0]["enumerates"] = {"rows": "authored"}
    assert _result_detail(run, register.output("register"), [])["enumerates"] == {
        "rows": "authored", "records_inputs": ["rows"], "items_in": 4,
    }
    step["inputs"] = {}
    assert _result_detail(run, register.output("register"), [])["enumerates"] == {"rows": "authored"}
    step["outputs"][0].pop("enumerates")
    assert "enumerates" not in _result_detail(run, register.output("register"), [])


def _register_run(runtime, register_replies):  # noqa: F811
    """A table of 3 rows, a register that declares one row for each of them, and an answer."""
    columns = [{"name": "id", "value_type": "string", "nullable": False}]
    steps = [
        dependency.compose("table", outputs=[{"name": "rows", "kind": "records-v1", "columns": columns,
                                              "enumerates": {"rows": "authored"}}]),
        dependency.compose("register", inputs={"rows": dependency.source_input("table", "rows")}, outputs=[
            {"name": "register", "kind": "records-v1", "columns": columns,
             "enumerates": {"inputs": ["rows"], "rows": "all"}},
        ]),
        dependency.compose("answer", inputs={"register": dependency.source_input("register", "register")}),
    ]
    table = json.dumps({"rows": [{"id": "a"}, {"id": "b"}, {"id": "c"}]})
    case = runtime.make(steps, [table, *register_replies, "The register is ready."],
                        final_response=dependency.binding("answer"))
    return case, dependency.execute(runtime, case)


def test_the_answer_step_is_told_once_and_a_standing_difference_is_noted(runtime):  # noqa: F811
    two = json.dumps({"register": [{"id": "a"}, {"id": "b"}]})
    case, result = _register_run(runtime, [two, two])
    assert result["status"] == "completed", result
    [register] = [step for step in result["steps"] if step["step_id"] == "register"]
    assert register["observation"] == {"code": RECORDS_ENUMERATION_DIFFERS, "outputs": [
        {"output": "register", "inputs": ["rows"], "rows": "all", "items_in": 3, "rows_out": 2},
    ]}
    told = [call for call in case.model.calls if "records_outputs_that_differ" in json.dumps(call, default=str)]
    assert len(told) == 1
    # The reply's note is added where the run is finished; it reads the step records.
    assert records_enumeration_note(result["steps"]) == (
        'Record notes:\n- "register" has 2 rows. Its plan declares one row for each of the 3 items of "rows".'
    )


def _register_file_plan():
    state = {"name": "State", "value_type": "string", "nullable": False}
    note = {"name": "Note", "value_type": "string", "nullable": False}
    return {
        "kind": "plan", "intent": {"summary": "A register of the states as a CSV file.", "complexity": "simple"},
        "assumptions": [],
        "deliverables": [deliverables._deliverable("register_csv", "file", "A register CSV", format="csv")],
        "steps": [
            {"step_id": "states", "capability_id": "compose", "title": "List states",
             "arguments": {"instruction": "List three U.S. states.", "knowledge_basis": "general_knowledge"},
             "inputs": {}, "outputs": [{"name": "rows", "kind": "records-v1", "columns": [state],
                                        "enumerates": {"rows": "authored"}}]},
            {"step_id": "register", "capability_id": "compose", "title": "Write the register",
             "arguments": {"instruction": "One register row for each state, with a note.",
                           "knowledge_basis": "general_knowledge"},
             "inputs": {"states": {"binding": deliverables.input_binding("states", "rows"), "allow_partial": False}},
             "outputs": [{"name": "register", "kind": "records-v1", "columns": [state, note],
                          "enumerates": {"inputs": ["states"], "rows": "all"}}]},
            {"step_id": "save", "capability_id": "render_file", "title": "Save the CSV",
             "arguments": {"file_name": "register.csv", "output_format": "csv", "profile": "tabular_records_v1",
                           "options": {"columns": ["State", "Note"]}},
             "inputs": {"source": {"binding": deliverables.input_binding("register", "register"),
                                   "allow_partial": False}},
             "outputs": [], "delivers": ["register_csv"]},
        ],
        "final_response": None,
    }


def test_the_reply_carries_the_record_note(harness):  # noqa: F811
    kind, plan = deliverables._plan_request(harness, [_register_file_plan()], message="make a register csv")
    assert kind == "plan", plan
    states = json.dumps({"rows": [{"State": "Alabama"}, {"State": "Alaska"}, {"State": "Arizona"}]})
    short = json.dumps({"register": [{"State": "Alabama", "Note": "First."}, {"State": "Alaska", "Note": "Second."}]})
    deliverables._store(harness, plan, replies=[states, short, short, short, short])
    harness.prepare().execute()
    saved = harness.read()
    assert saved["status"] == "completed", saved.get("failure")
    assert (
        'Record notes:\n- "register" has 2 rows. Its plan declares one row for each of the 3 items of "states".'
    ) in saved["message"]


def test_a_corrected_register_has_no_note(runtime):  # noqa: F811
    two = json.dumps({"register": [{"id": "a"}, {"id": "b"}]})
    three = json.dumps({"register": [{"id": "a"}, {"id": "b"}, {"id": "c"}]})
    case, result = _register_run(runtime, [two, three])
    [register] = [step for step in result["steps"] if step["step_id"] == "register"]
    assert "observation" not in register
    assert "Record notes" not in result["message"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
