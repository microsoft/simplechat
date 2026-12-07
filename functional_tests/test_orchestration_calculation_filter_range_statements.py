#!/usr/bin/env python3
# test_orchestration_calculation_filter_range_statements.py
"""
Functional test for the zero-match filter observation and the operation statement contracts.
Version: 1.0.58
Implemented in: 1.0.46
Contracts of the semi join and the measures added in 1.0.55 updated in: 1.0.55

This test ensures that a calculation filter which keeps none of the rows it is given carries
a typed observation with a closed code, the values it asked for and the lowest and highest
value its columns hold (dates, times and numbers), and that the observation reaches the
answer step's input and a plan revision through the step record. It also ensures that a
calculation author's statement that the grammar has no operation for what it needs is
answered once with every operation's contract, and that a statement made after that stands.
"""

from copy import deepcopy
import importlib
import json
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from functions_tabular_relational import (  # noqa: E402
    FILTER_MATCHED_NO_ROWS, FILTER_OBSERVATION_CODES, FILTER_OUTSIDE_DATA_RANGE, TabularRelationalError,
    relational_operation_contracts, relational_operation_names, relational_spec_schema,
)
from test_orchestration_dependency_runtime import (  # noqa: E402
    binding, compose, execute as execute_compiled, runtime, source_input,  # noqa: F401
)
from test_tabular_relational_calculations import field, run, transform  # noqa: E402


# A frozen single day, as in run 16 (FAA-02): 300 flights on 2026-11-15, departing from 00:05
# to 23:55. The question asked about "yesterday", which the plan resolved to 2026-12-05.
def _departure(index):
    minutes = 5 + index * (23 * 60 + 50) // 299
    return f"2026-11-15T{minutes // 60:02d}:{minutes % 60:02d}:00"


FLIGHTS = (
    "flight,flight_date,departure,delay\n" + "".join(
        f"FL{index:03d},2026-11-15,{_departure(index)},{index % 60}\n" for index in range(300)
    )
).encode("utf-8")


def _spec(predicate):
    return {
        "version": "tabular-relate-v1",
        "datasets": [{"alias": "flights", "document_id": "flights"}],
        "steps": [{"id": "yesterday", "op": "filter", "input": "flights", "predicate": predicate}],
        "result": "yesterday",
        "output": transform(field("flight", "flights.flight")),
    }


def _observation(predicate, content=FLIGHTS):
    result = run(_spec(predicate), {"flights": content})
    step = result["coverage"]["steps"][0]
    assert step["row_count"] == len(result["records"])
    return step.get("observation"), result


def _on(column, operation, value, value_type=None):
    comparison = {"op": operation, "left": {"source": f"flights.{column}"}, "right": {"value": value}}
    if value_type:
        comparison["value_type"] = value_type
    return comparison


def test_a_day_the_data_does_not_hold_is_outside_the_data_range():
    observation, result = _observation(_on("flight_date", "eq", "2026-12-05", "date"))
    assert result["records"] == [] and result["coverage"]["output_rows"] == 0
    assert observation == {
        "code": FILTER_OUTSIDE_DATA_RANGE, "step": "yesterday", "rows_given": 300, "rows_kept": 0,
        "columns_compared": [{
            "column": "flights.flight_date", "read_as": "date",
            "filter_asks": [
                {"operation": "eq", "value": "2026-12-05", "value_type": "date", "outside_data_range": True},
            ],
            "data_range": {"earliest": "2026-11-15", "latest": "2026-11-15"},
            "cells_read": 300, "empty_cells": 0, "cells_not_read": 0,
        }],
    }
    assert FILTER_OBSERVATION_CODES == (FILTER_OUTSIDE_DATA_RANGE, FILTER_MATCHED_NO_ROWS)


def test_times_are_kept_in_a_datetime_range_and_bounds_are_both_listed():
    observation, _result = _observation({"op": "all", "values": [
        _on("departure", "gte", "2026-12-05T00:00:00", "datetime"),
        _on("departure", "lt", "2026-12-06T00:00:00", "datetime"),
    ]})
    assert observation["code"] == FILTER_OUTSIDE_DATA_RANGE
    [column] = observation["columns_compared"]
    assert column["read_as"] == "datetime"
    assert column["data_range"] == {"earliest": "2026-11-15T00:05:00", "latest": "2026-11-15T23:55:00"}
    # The lower bound is past every departure; the upper bound alone would keep them all.
    assert [(item["operation"], item["value"], item["outside_data_range"]) for item in column["filter_asks"]] == [
        ("gte", "2026-12-05T00:00:00", True), ("lt", "2026-12-06T00:00:00", False),
    ]


def test_an_untyped_comparison_states_the_range_its_column_reads_as():
    # Text equality on a date column: the column reads as dates, so its range is stated as
    # instants (a date alone is its midnight), and a day past it is in no row.
    observation, _result = _observation(_on("departure", "eq", "2026-12-05"))
    assert observation["code"] == FILTER_OUTSIDE_DATA_RANGE
    [column] = observation["columns_compared"]
    assert column["read_as"] == "datetime"
    assert column["data_range"] == {"earliest": "2026-11-15T00:05:00", "latest": "2026-11-15T23:55:00"}
    assert column["filter_asks"] == [{"operation": "eq", "value": "2026-12-05", "outside_data_range": True}]
    # A number column read as numbers, with the column written on the right.
    observation, _result = _observation({"op": "lt", "left": {"value": 100}, "right": {"source": "flights.delay"},
                                         "value_type": "number"})
    [column] = observation["columns_compared"]
    assert column["data_range"] == {"lowest": "0", "highest": "59"}
    assert column["filter_asks"] == [
        {"operation": "gt", "value": 100, "value_type": "number", "outside_data_range": True},
    ]


@pytest.mark.parametrize(
    ("predicate", "code"),
    [
        # Every value asked for is past the data: no row could meet it.
        ({"op": "any", "values": [
            _on("flight_date", "eq", "2026-12-05", "date"), _on("flight_date", "eq", "2026-12-06", "date"),
        ]}, FILTER_OUTSIDE_DATA_RANGE),
        ({"op": "in", "value": {"source": "flights.flight_date"}, "values": ["2026-12-05", "2026-12-06"]},
         FILTER_OUTSIDE_DATA_RANGE),
        # A day inside the range, alongside one past it: the range does not say why no row was kept.
        ({"op": "all", "values": [
            _on("flight_date", "eq", "2026-11-15", "date"), _on("flight", "eq", "FL999"),
        ]}, FILTER_MATCHED_NO_ROWS),
        ({"op": "any", "values": [
            _on("flight_date", "eq", "2026-12-05", "date"), _on("flight", "eq", "FL999"),
        ]}, FILTER_MATCHED_NO_ROWS),
        # A comparison under not asks the opposite of what it says, and no range answers it.
        ({"op": "all", "values": [
            {"op": "not", "value": _on("flight_date", "eq", "2026-12-05", "date")}, _on("flight", "eq", "FL999"),
        ]}, FILTER_MATCHED_NO_ROWS),
    ],
)
def test_the_code_follows_what_every_kept_row_must_meet(predicate, code):
    observation, result = _observation(predicate)
    assert result["records"] == [] and observation["code"] == code
    described = {column["column"] for column in observation["columns_compared"]}
    if predicate.get("op") == "all" and predicate["values"][0].get("op") == "not":
        # Only the comparison outside not is described; the column under not is not.
        assert described == {"flights.flight"}


def test_text_is_listed_without_a_range_and_a_filter_that_keeps_a_row_says_nothing():
    observation, _result = _observation(_on("flight", "eq", "FL999"))
    assert observation["code"] == FILTER_MATCHED_NO_ROWS
    assert observation["columns_compared"] == [
        {"column": "flights.flight", "read_as": "text", "filter_asks": [{"operation": "eq", "value": "FL999"}]},
    ]
    observation, result = _observation(_on("flight_date", "eq", "2026-11-15", "date"))
    assert observation is None and len(result["records"]) == 300


def test_the_observation_reaches_the_answer_input_and_a_plan_revision(runtime, monkeypatch):
    # From 1.0.58 a calculation that keeps no row because what it asks lies outside the data
    # fails instead (test_orchestration_relative_dates_data_range.py). A filter that keeps no
    # row while what it asks lies inside the data still completes with its observation.
    native = importlib.import_module("functions_orchestration_native_results")
    successor = importlib.import_module("functions_orchestration_plan_successor")
    runs = importlib.import_module("functions_orchestration_runs")
    ledger = importlib.import_module("functions_orchestration_turn_ledger")
    calculation = {
        "step_id": "calculate", "capability_id": "tabular_analyze",
        "arguments": {
            "question": "How many flights left late yesterday?",
            "native_operation": "relate", "document_ids": ["flights"],
            "relational_spec": _spec({"op": "all", "values": [
                _on("flight_date", "eq", "2026-11-15", "date"), _on("flight", "eq", "FL999"),
            ]}),
        },
    }
    answer = compose("answer", inputs={
        output: source_input("calculate", output) for output in ("records", "lineage", "coverage")
    })
    monkeypatch.setattr(runtime.schema, "validate_generated_plan_tabular_admission", lambda _plan: None)
    case = runtime.make(
        [calculation, answer], ["The flights data holds 2026-11-15 only."],
        final_response=binding("answer"), available=["tabular_analyze", "compose"],
    )
    case.fixture.sources["flights"] = {
        "document_id": "flights", "scope": "personal", "scope_id": "owner",
        "source_version": 1, "source_revision": "flights-revision",
        "source_kind": "tabular", "file_name": "flights.csv",
        "storage_locator": {"container": "private", "blob_path": "owner/flights.csv"},
    }
    case.context.native_bridge_for_step = lambda step, context: native.build_native_orchestration_bridge(
        native_operation=step["arguments"]["native_operation"],
    )
    case.context.merge_source_reader = lambda source, user_id, group_id, public_workspace_id, purpose: (
        {"id": source["document_id"]}, FLIGHTS,
    )
    logged = []
    monkeypatch.setattr(native, "log_event", lambda message, extra=None, **_kwargs: logged.append((message, extra)))
    case.context.turn_ledger = ledger.TurnLedger()
    result = execute_compiled(runtime, case)
    assert result["status"] == "completed", result

    # The answer step read the calculation's coverage whole, with the observation in it.
    payload = json.loads(case.model.calls[0][0][-1]["content"])
    assert payload["inputs"]["records"]["value"] == []
    answered = payload["inputs"]["coverage"]["value"]["steps"][0]["observation"]
    assert answered["code"] == FILTER_MATCHED_NO_ROWS
    assert answered["columns_compared"][0]["data_range"] == {"earliest": "2026-11-15", "latest": "2026-11-15"}

    # The step record carries it, and a plan revision reads it there. It is server-only.
    record = next(row for row in result["steps"] if row["step_id"] == "calculate")
    assert record["observation"] == {
        "code": FILTER_MATCHED_NO_ROWS, "records_returned": 0, "filters": [answered],
    }
    assert "observation" not in runs.public_step_record(record)
    revision = successor.PlanRevision({"plan": case.plan}, result["steps"], {"calculate", "answer"})
    completed = {item["step_id"]: item for item in revision.context()["completed_steps"]}
    assert completed["calculate"]["observation"] == record["observation"]
    assert "observation" not in completed["answer"]
    # Not kept: the step runs again, and its observation is still shown.
    revision = successor.PlanRevision({"plan": case.plan}, result["steps"], set())
    not_run = {item["step_id"]: item for item in revision.context()["steps_not_run"]}
    assert not_run["calculate"]["observation"] == record["observation"]

    # Codes and counts only in the log and the ledger: no column, value or range.
    [(message, extra)] = [item for item in logged if "kept none of the rows" in item[0]]
    assert extra["observation_code"] == FILTER_MATCHED_NO_ROWS
    assert extra["filter_count"] == 1 and extra["record_count"] == 0 and extra["observation_complete"] is True
    assert "2026" not in json.dumps(extra) and "flight_date" not in json.dumps(extra)
    entries = [
        entry for entry in case.context.turn_ledger.entries(kind="observation")
        if entry.get("code") == FILTER_MATCHED_NO_ROWS
    ]
    assert len(entries) == 1 and entries[0]["author"] == "server" and entries[0]["count"] == 1


def test_a_step_record_keeps_the_calculation_observation_within_its_bound():
    native = importlib.import_module("functions_orchestration_native_results")
    executor = importlib.import_module("functions_orchestration_executor")
    filtered = {
        "code": FILTER_OUTSIDE_DATA_RANGE, "step": "s1", "rows_given": 300, "rows_kept": 0,
        "columns_compared": [{
            "column": "flights.flight", "read_as": "number",
            "filter_asks": [{"operation": "in", "values": [f"{'9' * 40}{index}" for index in range(200)]}],
            "data_range": {"lowest": "1", "highest": "9"}, "cells_read": 300, "empty_cells": 0, "cells_not_read": 0,
        }],
    }
    coverage = {"output_rows": 0, "steps": [{"step_id": "s1", "operation": "filter", "row_count": 0,
                                             "observation": filtered}]}
    # Larger than a step record carries: each column's range is kept, the values asked for are not.
    kept = native._calculation_observation(coverage)
    assert kept["values_asked_not_kept"] == "larger_than_a_step_record_carries"
    assert kept["filters"][0]["columns_compared"][0]["data_range"] == {"lowest": "1", "highest": "9"}
    assert "filter_asks" not in kept["filters"][0]["columns_compared"][0]
    assert native._observation_chars(kept) <= native.CALCULATION_OBSERVATION_MAX_CHARS
    # Past that, codes and counts.
    many = {"output_rows": 0, "steps": [
        {"step_id": f"s{index}", "observation": {**deepcopy(filtered), "step": f"s{index}",
                                                  "columns_compared": [{
                                                      "column": f"flights.c{column}", "read_as": "number",
                                                      "data_range": {"lowest": "1", "highest": "9"},
                                                  } for column in range(40)]}}
        for index in range(64)
    ]}
    assert native._calculation_observation(many) == {
        "code": FILTER_OUTSIDE_DATA_RANGE, "records_returned": 0, "filter_count": 64,
        "outside_data_range_count": 64, "detail_not_kept": "larger_than_a_step_record_carries",
    }
    assert native._calculation_observation({"steps": [{"step_id": "s1", "row_count": 3}]}) is None

    # The executor keeps a calculation observation in the step record, and no other code.
    def record(observation):
        return executor._step_record(
            SimpleNamespace(run_id="run-1"), {"step_id": "calculate", "capability_id": "tabular_analyze",
                                              "role": "reason"},
            0, "completed", {"summary": "", "observation": observation}, None, None, 0,
        )

    assert record(kept)["observation"] == kept
    assert "observation" not in record({"code": "something_else"})


# Part 2: what an author states the grammar cannot do.
def _statement(name, missing="operation", reason="The grammar cannot do this."):
    return {"cannot_be_written": {"missing": missing, "name": name, "reason": reason}}


def _refuted(program, told=()):
    native = importlib.import_module("functions_orchestration_native_results")
    with pytest.raises(TabularRelationalError) as error:
        native._judge_author_statement(program, {"flights": ["flight", "flight_date"]}, list(told))
    assert error.value.code == native.STATEMENT_REFUTED
    return error.value


def test_the_operation_contracts_are_read_from_the_schema():
    contracts = {contract["operation"]: contract for contract in relational_operation_contracts()}
    assert tuple(sorted(contracts)) == relational_operation_names()
    schema = {
        item["properties"]["op"]["const"]: item
        for item in relational_spec_schema()["properties"]["steps"]["items"]["oneOf"]
    }
    for name, contract in contracts.items():
        assert set(contract["parameters"]) == set(schema[name]["properties"]) - {"id", "op"}
        assert contract["required"] == [item for item in schema[name]["required"] if item not in ("id", "op")]
    assert contracts["join"]["parameters"]["how"]["enum"] == ["left", "inner", "anti", "semi", "full"]
    assert contracts["stack"]["required"] == ["inputs", "name"]
    assert contracts["stack"]["parameters"]["inputs"]["minItems"] == 2
    assert contracts["aggregate"]["parameters"]["measures"]["items"]["properties"]["operation"]["enum"] == [
        "count", "sum", "min", "max", "distinct_count", "average", "median", "percentile", "stddev", "list",
    ]
    # Text patterns and lengths are left out; what a parameter is and the values it takes are not.
    assert "pattern" not in json.dumps(contracts) and "maxLength" not in json.dumps(contracts)


@pytest.mark.parametrize("name", ["union / row stacking", "full outer join"])
def test_a_paraphrased_operation_is_given_the_contracts_once_and_a_repeat_stands(name):
    native = importlib.import_module("functions_orchestration_native_results")
    error = _refuted(_statement(name))
    assert error.detail == {"check": "statement_operation_unknown"}
    assert error.feedback["operation"] == name
    assert error.feedback["statement_stands_when_made_again"] is True
    contracts = {item["operation"]: item for item in error.feedback["operation_contracts"]}
    # The operations it could mean are among them: no word is mapped to an operation.
    assert set(contracts) == set(relational_operation_names())
    assert contracts["stack"]["parameters"]["inputs"]["type"] == "array"
    assert "full" in contracts["join"]["parameters"]["how"]["enum"]
    # What the author was told, as the step keeps it. The statement made again stands, also
    # in other words.
    told = [native._told({**native._safe_program_correction(error), "program": {}})]
    assert native._judge_author_statement(_statement(name), {}, told) == {"missing": "operation", "name": name}
    # pivot is an operation from 1.0.55, so a statement naming it is refuted with its contract.
    assert native._judge_author_statement(_statement("fuzzy match"), {}, told) == {
        "missing": "operation", "name": "fuzzy match",
    }


def test_an_operation_the_schema_names_is_refuted_with_its_contract_and_other_kinds_are_unchanged():
    native = importlib.import_module("functions_orchestration_native_results")
    told = [{"category": native.STATEMENT_REFUTED, "check": "statement_operation_unknown"}]
    for given in ((), told):
        error = _refuted(_statement("join"), given)
        assert error.detail == {"check": "statement_operation_exists"}
        assert error.feedback["contract"]["operation"] == "join"
        assert "full" in error.feedback["contract"]["parameters"]["how"]["enum"]
        assert "join" in error.feedback["operations"]
    assert _refuted(_statement("flight_date", "column")).detail["check"] == "statement_column_exists"
    assert _refuted(_statement("flights", "dataset")).detail["check"] == "statement_dataset_exists"
    assert _refuted(_statement("steps", "limit")).detail["check"] == "statement_limit_not_reached"
    assert _refuted({"cannot_be_written": {"reason": "No."}}).detail["check"] == "statement_names_nothing"
    assert native._judge_author_statement(_statement("gate", "column"), {"flights": ["flight"]}, []) == {
        "missing": "column", "name": "gate",
    }


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
