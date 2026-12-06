#!/usr/bin/env python3
# test_orchestration_relative_dates_data_range.py
"""
Functional test for relative dates read against the selected data's own date range.
Version: 1.0.58
Implemented in: 1.0.58

Run 17 (FAA-02, 2026-12-06): asked "where were yesterday's exercise flight delays
concentrated" over 300 synthetic flight records all dated 2026-11-15, the planner wrote
"yesterday means 2026-12-05" from today's calendar. Turn 1 asked a hierarchical analysis
for that day; turns 2 and 3 ran native queries with ``local_date == '2026-12-05'``, which
kept 0 of 300 rows and completed as empty results. The zero-match observation from 1.0.46
belonged to the relational calculation only, and even there it went to the answer of a
completed step, so nobody was asked to answer it.

This test ensures that:
- the planner is given, for each selected table, each date column's earliest and latest
  day, measured by the server over every row, and is told how a relative date relates
  to it;
- a native query's row expression is read into the same typed conditions as a
  calculation's filter, with pandas' precedence for ``&`` and ``|``;
- a native query or a calculation that keeps no row because what it asks lies outside
  the data fails with ``filter_outside_data_range`` before any result is published, and
  its observation (each column's range) reaches the planner's revision;
- a step that keeps no row while what it asks lies inside the data still completes with
  its observation.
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

from functions_orchestration_source_context import build_selected_source_context  # noqa: E402
from functions_tabular_csv_query import tabular_csv_query_conditions  # noqa: E402
from functions_tabular_merge import TabularMergeSource, preview_tabular_source  # noqa: E402
from functions_tabular_relational import (  # noqa: E402
    FILTER_MATCHED_NO_ROWS, FILTER_OUTSIDE_DATA_RANGE, RelationalRow, filter_conditions_observation,
)
from test_orchestration_dependency_runtime import (  # noqa: E402
    binding, compose, execute as execute_compiled, runtime, source_input,  # noqa: F401
)
from test_tabular_relational_calculations import field, transform  # noqa: E402
from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401
from test_support.orchestration_harness_execution import decoded_frames, native_step  # noqa: E402

FAA_COLUMNS = ["flight_id", "airport_id", "local_date", "scheduled_arrival_utc", "cancelled", "arrival_delay_min"]


def _flights(count=300):
    """FAA-02's shape: every record on one exercise day, 2026-11-15."""
    lines = [",".join(FAA_COLUMNS)]
    for index in range(count):
        lines.append(
            f"FC{index:04d},A{index % 6},2026-11-15,2026-11-15T{index % 24:02d}:{index % 60:02d}:00Z,"
            f"{'true' if index % 25 == 0 else 'false'},{index % 47}"
        )
    return ("\n".join(lines) + "\n").encode("utf-8")


FLIGHTS = _flights()


def _rows(content=FLIGHTS):
    header, *lines = content.decode("utf-8").strip().split("\n")
    names = header.split(",")
    return tuple(RelationalRow(dict(zip(names, line.split(","))), ()) for line in lines)


# The planner is told which days the data holds -------------------------------------------


def test_each_date_column_extent_is_measured_over_every_row():
    preview = preview_tabular_source(TabularMergeSource("flights", "flights.csv", lambda: FLIGHTS))
    [table] = preview["tables"]
    assert table["columns"] == FAA_COLUMNS
    assert len(table["sample_rows"]) == 3 and table["content_complete"] is False
    assert table["date_columns"] == [
        {"column": "local_date", "earliest_day": "2026-11-15", "latest_day": "2026-11-15", "cells_read": 300},
        {"column": "scheduled_arrival_utc", "earliest_day": "2026-11-15", "latest_day": "2026-11-15",
         "cells_read": 300},
    ]

    # The extent is of every row, not the samples: the earliest and latest days sit past them.
    spread = FLIGHTS.replace(b"FC0150,A0,2026-11-15", b"FC0150,A0,2026-10-01").replace(
        b"FC0299,A5,2026-11-15", b"FC0299,A5,2026-12-31",
    )
    [table] = preview_tabular_source(TabularMergeSource("flights", "flights.csv", lambda: spread))["tables"]
    assert table["date_columns"][0] == {
        "column": "local_date", "earliest_day": "2026-10-01", "latest_day": "2026-12-31", "cells_read": 300,
    }

    # A column with one filled cell that is not a date is not a date column, and a blank
    # cell does not stop one from being one.
    mixed = b"code,day\nX,2026-11-15\n2026-11-16,\nY,2026-11-17\n"
    [table] = preview_tabular_source(TabularMergeSource("mixed", "mixed.csv", lambda: mixed))["tables"]
    assert table["date_columns"] == [
        {"column": "day", "earliest_day": "2026-11-15", "latest_day": "2026-11-17", "cells_read": 2},
    ]


def test_the_planning_context_keeps_date_columns_when_samples_are_left_out():
    notes = [f"note_{index:02d}" for index in range(40)]
    wide = "flight_id,local_date," + ",".join(notes) + "\n" + "".join(
        f"FC{index:04d},2026-11-15," + ",".join("x" * 200 for _ in notes) + "\n" for index in range(5)
    )
    sources = [
        {"document_id": f"flights-{index}", "file_name": f"flights-{index}.csv", "source_kind": "tabular",
         "authorization_status": "authorized", "scope": "personal", "scope_id": "owner"}
        for index in range(4)
    ]
    projected = build_selected_source_context(sources, read_bytes=lambda source, max_bytes: wide.encode("utf-8"))
    assert all(entry["inspection"].get("samples_omitted") is True for entry in projected)
    for entry in projected:
        [table] = entry["inspection"]["tables"]
        assert table["sample_rows"] == []
        assert table["date_columns"] == [
            {"column": "local_date", "earliest_day": "2026-11-15", "latest_day": "2026-11-15", "cells_read": 5},
        ]


def test_the_planner_contract_states_the_date_extent_next_to_the_request_calendar():
    planner = importlib.import_module("functions_orchestration_planner")
    prompt = planner.PLANNER_SYSTEM_PROMPT
    calendar = prompt.index('Use "request_calendar" when interpreting relative dates')
    extent = prompt.index("date_columns", calendar)
    # Stated as a fact about the data, with the two answers the person approved: ask which
    # day, or read the relative date from the data's latest day and say so.
    rule = prompt[extent - 200:extent + 700]
    assert "earliest_day and latest_day" in rule
    assert 'clarification reason "user_intent"' in rule
    assert "latest day the data holds" in rule and "state that reading in assumptions" in rule


# A native query's row expression, read as typed conditions ----------------------------------


@pytest.mark.parametrize(("expression", "expected"), [
    ("local_date == '2026-12-05'",
     ("compare", {"column": "local_date", "operation": "eq", "values": ["2026-12-05"], "value_type": ""})),
    ('"2026-12-05" == local_date',
     ("compare", {"column": "local_date", "operation": "eq", "values": ["2026-12-05"], "value_type": ""})),
    ("`local_date` in ['2026-12-05', '2026-12-06']",
     ("compare", {"column": "local_date", "operation": "in", "values": ["2026-12-05", "2026-12-06"],
                  "value_type": ""})),
    # pandas reads & and | as and and or, more loosely than a comparison.
    ("arrival_delay_min > 30 | airport_id == 'A1'", ("any", [
        ("compare", {"column": "arrival_delay_min", "operation": "gt", "values": [30], "value_type": ""}),
        ("compare", {"column": "airport_id", "operation": "eq", "values": ["A1"], "value_type": ""}),
    ])),
    ("'2026-12-01' <= local_date <= '2026-12-07'", ("all", [
        ("compare", {"column": "local_date", "operation": "gte", "values": ["2026-12-01"], "value_type": ""}),
        ("compare", {"column": "local_date", "operation": "lte", "values": ["2026-12-07"], "value_type": ""}),
    ])),
    ("airport_id == 'A|B'",
     ("compare", {"column": "airport_id", "operation": "eq", "values": ["A|B"], "value_type": ""})),
    # What no range answers: the whole table, a negation, a name that is not a column.
    ("index == index", ("other", None)),
    ("~(local_date == '2026-12-05')", ("other", None)),
    ("flight_date == '2026-12-05'", ("other", None)),
])
def test_a_row_expression_reads_as_the_conditions_a_filter_reads_as(expression, expected):
    assert tabular_csv_query_conditions(expression, FAA_COLUMNS) == expected


def test_a_refused_row_expression_is_refused_here_too():
    with pytest.raises(ValueError):
        tabular_csv_query_conditions("local_date == @yesterday", FAA_COLUMNS)


def test_the_faa_02_expression_lies_outside_the_data_range():
    observation = filter_conditions_observation(
        tabular_csv_query_conditions("local_date == '2026-12-05'", FAA_COLUMNS), _rows(), "query_yesterday_flights",
    )
    assert observation == {
        "code": FILTER_OUTSIDE_DATA_RANGE, "step": "query_yesterday_flights", "rows_given": 300, "rows_kept": 0,
        "columns_compared": [{
            "column": "local_date", "read_as": "datetime",
            "filter_asks": [{"operation": "eq", "value": "2026-12-05", "outside_data_range": True}],
            "data_range": {"earliest": "2026-11-15", "latest": "2026-11-15"},
            "cells_read": 300, "empty_cells": 0, "cells_not_read": 0,
        }],
    }
    # A day the data holds, with a value no row has: inside the range, so an answer.
    inside = filter_conditions_observation(
        tabular_csv_query_conditions("local_date == '2026-11-15' and airport_id == 'Z9'", FAA_COLUMNS),
        _rows(), "query",
    )
    assert inside["code"] == FILTER_MATCHED_NO_ROWS


# The step that keeps no row because of it fails, and its planner is told ------------------


def _native():
    return importlib.import_module("functions_orchestration_native_results")


def test_the_query_observer_reads_the_table_only_for_a_row_expression(monkeypatch):
    native = _native()
    step = {"step_id": "query_yesterday_flights", "capability_id": "tabular_analyze", "arguments": {
        "native_operation": "query", "query_expression": "local_date == '2026-12-05'",
        "columns": FAA_COLUMNS, "document_ids": ["flights"],
    }}
    manifest = [{"document_id": "flights", "file_name": "flights.csv", "source_kind": "tabular"}]
    reads = []
    context = SimpleNamespace(
        run_id="run-1", conversation_id="conversation-1",
        merge_source_reader=lambda source, user_id, group_id, public_workspace_id, purpose: (
            reads.append(source["document_id"]) or ({"id": source["document_id"]}, FLIGHTS)
        ),
    )
    producer = SimpleNamespace(user_id="owner")
    zero_rows = native._zero_rows_observer(
        step, context, manifest, {}, producer, SimpleNamespace(native_operation="query"), None,
    )
    assert zero_rows[0] is step and reads == []
    observation = zero_rows[1]()
    assert reads == ["flights"]
    assert observation["code"] == FILTER_OUTSIDE_DATA_RANGE and observation["records_returned"] == 0
    [found] = observation["filters"]
    assert found["columns_compared"][0]["data_range"] == {"earliest": "2026-11-15", "latest": "2026-11-15"}
    with pytest.raises(native.FilterOutsideDataRangeError) as raised:
        native._refuse_outside_data_range(observation, 0)
    assert raised.value.observation == observation
    # Kept rows, or an observation inside the range, are not refused.
    native._refuse_outside_data_range(observation, 3)
    native._refuse_outside_data_range({**observation, "code": FILTER_MATCHED_NO_ROWS}, 0)
    # A hierarchical analysis has no row expression to observe.
    assert native._zero_rows_observer(
        step, context, manifest, {}, producer, SimpleNamespace(native_operation="analysis"), None,
    ) is None


def test_a_table_the_calculation_reader_cannot_read_is_logged_and_not_observed(monkeypatch):
    native = _native()
    logged = []
    monkeypatch.setattr(native, "log_event", lambda message, extra=None, **_kwargs: logged.append((message, extra)))
    step = {"step_id": "query", "arguments": {"native_operation": "query", "query_expression": "a == 1"}}
    context = SimpleNamespace(
        run_id="run-1", conversation_id="conversation-1",
        merge_source_reader=lambda *args, **kwargs: ({"id": "x"}, b"\x00\x01 not a table"),
    )
    _step, observe = native._zero_rows_observer(
        step, context, [{"document_id": "x", "file_name": "x.xlsx", "source_kind": "tabular"}], {},
        SimpleNamespace(user_id="owner"), SimpleNamespace(native_operation="query"), None,
    )
    assert observe() is None
    [(message, extra)] = logged
    assert "could not be observed" in message and extra["stage"] == "tabular_query_observation"


def test_the_failure_carries_its_observation_to_the_step_record_and_the_planner(monkeypatch):
    native = _native()
    successor = importlib.import_module("functions_orchestration_plan_successor")
    schema = importlib.import_module("functions_orchestration_schema")
    ledger = importlib.import_module("functions_orchestration_turn_ledger")
    logged = []
    monkeypatch.setattr(native, "log_event", lambda message, extra=None, **_kwargs: logged.append((message, extra)))
    found = filter_conditions_observation(
        tabular_csv_query_conditions("local_date == '2026-12-05'", FAA_COLUMNS), _rows(), "query_yesterday_flights",
    )
    observation = native._calculation_observation({"steps": [{"observation": found}], "output_rows": 0})
    step = {"step_id": "query_yesterday_flights", "capability_id": "tabular_analyze"}
    context = SimpleNamespace(run_id="run-1", conversation_id="conversation-1", turn_ledger=ledger.TurnLedger())
    result = native._failure(step, native.FilterOutsideDataRangeError(observation), "retention", context)
    assert result["status"] == "failed" and "task_result" not in result
    assert result["failure"]["code"] == "filter_outside_data_range"
    assert result["failure"]["native_code"] == "native_filter_outside_data_range"
    assert result["failure"]["repeats_on_retry"] is True
    assert result["failure"]["message"] == schema.FAILURE_MESSAGES["filter_outside_data_range"]
    assert schema.failure_repeats_on_retry(result["failure"]) is False  # a person may still ask again
    assert result["observation"] == observation

    # Codes and counts only in the log and the ledger.
    for _message, extra in logged:
        assert "2026" not in json.dumps(extra) and "local_date" not in json.dumps(extra)
    assert any(extra.get("observation_code") == FILTER_OUTSIDE_DATA_RANGE for _message, extra in logged)
    [entry] = [
        item for item in context.turn_ledger.entries(kind="observation")
        if item.get("code") == FILTER_OUTSIDE_DATA_RANGE
    ]
    assert entry["count"] == 1

    # The plan revision is shown the failure and the observation with the column's range.
    plan = {"steps": [
        {"step_id": "query_yesterday_flights", "capability_id": "tabular_analyze", "outputs": []},
        {"step_id": "answer", "capability_id": "compose", "outputs": []},
    ], "deliverables": []}
    rows = [
        {"step_id": "query_yesterday_flights", "status": "failed", "failure": result["failure"],
         "observation": result["observation"]},
        {"step_id": "answer", "status": "failed", "failure": {"code": "dependency_unavailable"}},
    ]
    context_shown = successor.PlanRevision({"plan": plan}, rows, set()).context()
    [failed] = context_shown["failed_steps"]
    assert failed["failure"]["code"] == "filter_outside_data_range"
    assert failed["failure"]["repeats_on_retry"] is True
    assert failed["observation"] == observation
    assert failed["observation"]["filters"][0]["columns_compared"][0]["data_range"] == {
        "earliest": "2026-11-15", "latest": "2026-11-15",
    }


def test_a_calculation_outside_the_data_range_fails_before_publishing(runtime, monkeypatch):
    native = _native()
    successor = importlib.import_module("functions_orchestration_plan_successor")
    ledger = importlib.import_module("functions_orchestration_turn_ledger")
    flights = FLIGHTS
    calculation = {
        "step_id": "calculate", "capability_id": "tabular_analyze",
        "arguments": {
            "question": "Where were yesterday's exercise flight delays concentrated?",
            "native_operation": "relate", "document_ids": ["flights"],
            "relational_spec": {
                "version": "tabular-relate-v1",
                "datasets": [{"alias": "flights", "document_id": "flights"}],
                "steps": [{"id": "yesterday", "op": "filter", "input": "flights", "predicate": {
                    "op": "eq", "left": {"source": "flights.local_date"}, "right": {"value": "2026-12-05"},
                    "value_type": "date",
                }}],
                "result": "yesterday",
                "output": transform(field("flight_id", "flights.flight_id")),
            },
        },
    }
    answer = compose("answer", inputs={
        output: source_input("calculate", output) for output in ("records", "lineage", "coverage")
    })
    monkeypatch.setattr(runtime.schema, "validate_generated_plan_tabular_admission", lambda _plan: None)
    case = runtime.make(
        [calculation, answer], ["Never written."],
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
        {"id": source["document_id"]}, flights,
    )
    case.context.turn_ledger = ledger.TurnLedger()
    result = execute_compiled(runtime, case)

    assert result["status"] == "failed", result
    assert case.model.calls == []  # the answer was never asked to write from an empty result
    record = next(row for row in result["steps"] if row["step_id"] == "calculate")
    assert record["status"] == "failed"
    assert record["failure"]["code"] == "filter_outside_data_range"
    assert record["failure"]["repeats_on_retry"] is True
    assert "calculate" not in (result.get("task_results") or {})
    assert record["observation"]["code"] == FILTER_OUTSIDE_DATA_RANGE
    [found] = record["observation"]["filters"]
    assert found["columns_compared"][0]["data_range"] == {"earliest": "2026-11-15", "latest": "2026-11-15"}
    revision = successor.PlanRevision({"plan": case.plan}, result["steps"], set())
    [failed] = revision.context()["failed_steps"]
    assert failed["step_id"] == "calculate" and failed["observation"] == record["observation"]


# The native query of turns 2 and 3, end to end through the real native engine --------------


def _native_query(expression):
    step = native_step()
    step["step_id"] = "compute"
    step["arguments"].update(
        native_operation="query", question="Retrieve yesterday's exercise flights.",
        columns=["flight_id", "airport_id", "local_date", "arrival_delay_min"], query_expression=expression,
    )
    step["arguments"].pop("transformation_spec")
    return step


@pytest.mark.parametrize(("expression", "status"), [
    ("local_date == '2026-12-05'", "failed"),
    ("local_date == '2026-11-15' and airport_id == 'Z9'", "completed"),
    ("local_date == '2026-11-15' and airport_id == 'A1'", "completed"),
])
def test_a_native_query_outside_the_data_range_fails_with_its_observation(
    harness, monkeypatch, expression, status,
):
    harness.settings.update({
        "enable_tabular_generation_plan": False,
        "enable_tabular_completion_driven_checkpointing": False,
        "tabular_generated_output_inline_max_rows": 1000,
    })
    # The observation reads the table through the calculation's own access boundary, which
    # this harness does not double (the native query reads it through the blob plugin).
    merge = importlib.import_module("functions_orchestration_merge")
    observed = []

    def read_bytes(source, user_id, group_id, public_workspace_id, purpose):
        observed.append(source["document_id"])
        return {"id": source["document_id"]}, FLIGHTS

    monkeypatch.setattr(merge, "read_available_document_bytes", read_bytes)
    with harness.native_io() as native:
        source_key = ("harness-documents", native.document["blob_path"])
        native.blobs.values[source_key] = {**native.blobs.values[source_key], "bytes": FLIGHTS}
        harness.create(
            [_native_query(expression)], seeds={"document_ids": ["document-1"], "doc_scope": "personal"},
            original_seeds={"document_ids": ["document-1"], "doc_scope": "personal"},
        )
        execution = harness.prepare()
        done = decoded_frames(execution.execute())[-1]
        saved = harness.read()
    [row] = [item for item in saved["execution_steps"] if item.get("step_id") == "compute"]
    assert row["status"] == status, row
    if status == "failed":
        assert row["failure"]["code"] == "filter_outside_data_range"
        assert row["failure"]["repeats_on_retry"] is True
        assert "compute" not in (saved.get("task_results") or {})
        assert row["observation"]["code"] == FILTER_OUTSIDE_DATA_RANGE
        [found] = row["observation"]["filters"]
        [column] = found["columns_compared"]
        assert column["column"] == "local_date" and found["rows_given"] == 300
        assert column["data_range"] == {"earliest": "2026-11-15", "latest": "2026-11-15"}
        assert column["filter_asks"] == [{"operation": "eq", "value": "2026-12-05", "outside_data_range": True}]
    elif "Z9" in expression:
        assert row["observation"]["code"] == FILTER_MATCHED_NO_ROWS
    else:
        # A query that keeps rows reads the table once and is not observed.
        assert "observation" not in row and observed == []
    assert done["status"] in ("completed", "failed")
