#!/usr/bin/env python3
# test_tabular_relational_operations.py
"""
Functional test for the calculation engine's analysis operations, output limits and missing rules.
Version: 1.0.161
Implemented in: 1.0.55
A missing rule stated again after it was refuted as declarable no longer stands, in: 1.0.88
A rule statement stands only for an author that holds no program, under any name, in: 1.0.161

This test ensures that each calculation operation added in 1.0.55 (sort, rank, top_n,
distinct, window, unpivot, pivot, allocate_sequential and resolve_chain, with semi joins,
key normalization and the new aggregate measures) has a contract read from the schema,
is checked with typed findings, evaluates deterministically and stops on a cancel or a
work limit. It also covers the new expression functions and date units, the output's carried
columns and field limit, an output field that is declared never empty but holds no value, and
a business rule the sources do not define: stated in the program as a gap, or by the author
as its own failure, which is not retried automatically.

Run 17 regressions: TRIB-04 and TRE-14 (supersession chains), TRE-14 (ranking), FEMA-05
(capped sequential allocation), TRE-05 (output width) and TRE-10 (non-null output field).
"""

from copy import deepcopy
from datetime import date, timedelta
import importlib
import json
import os
import sys

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from functions_tabular_merge import TabularMergeLimits  # noqa: E402
from functions_tabular_relational import (  # noqa: E402
    CALCULATION_OBSERVATION_CODES, MAX_RELATIONAL_STEPS, RELATIONAL_COLUMN_RULES, RELATIONAL_OUTPUT_FIELD_LIST_BYTES,
    RELATIONAL_OUTPUT_FIELD_NAME_BYTES, RELATIONAL_OUTPUT_FIELDS_MAX, RELATIONAL_OUTPUT_WRITTEN_FIELDS_MAX,
    RELATIONAL_SCHEMA_REPORTED_NAMES, RELATIONAL_STATUS_VALUES, RULES_NOT_DEFINED_OBSERVATION, V2_OPERATIONS,
    RelationalRow,
    RelationalTable, TabularRelationalError, _Budget, _STEP_EVALUATORS, _ntile,
    normalize_relational_spec, relational_operation_contracts, relational_operation_names,
    relational_program_findings, relational_spec_schema, with_operation_version,
)
from functions_tabular_transformations import (  # noqa: E402
    TabularTransformationEvaluationError, TabularTransformationSpecError, evaluate_tabular_transformation_row,
    normalize_tabular_transformation_spec,
)
from test_tabular_relational_calculations import field, run, transform  # noqa: E402

ADDED_OPERATIONS = (
    "sort", "rank", "top_n", "distinct", "window", "unpivot", "pivot", "allocate_sequential", "resolve_chain",
)


def program(datasets, steps, result, *fields, carry=None, rules=None):
    """A program over the named datasets, at the version its operations determine."""
    spec = {
        "version": "tabular-relate-v1",
        "datasets": [{"alias": alias, "document_id": alias} for alias in datasets],
        "steps": steps, "result": result, "output": transform(*fields),
    }
    if carry:
        spec["output"]["carry"] = list(carry)
    if rules:
        spec["rules_not_defined"] = rules
    return with_operation_version(spec)[0]


def order(column, direction="asc", value_type="number"):
    return {"column": column, "direction": direction, "value_type": value_type}


def refused(spec, sources):
    with pytest.raises(TabularRelationalError) as error:
        run(spec, sources)
    return error.value


def findings_of(spec, headers=None):
    return [(error.code, error.detail.get("check")) for error in relational_program_findings(spec, headers=headers)]


def step_coverage(result, step_id):
    return next(item for item in result["coverage"]["steps"] if item["step_id"] == step_id)


# --- Contracts and versions ------------------------------------------------------------------

def test_each_added_operation_has_a_described_contract_and_makes_a_program_v2():
    names = relational_operation_names()
    assert len(names) == 18
    assert set(ADDED_OPERATIONS) <= set(names) and set(ADDED_OPERATIONS) <= set(V2_OPERATIONS)
    contracts = {contract["operation"]: contract for contract in relational_operation_contracts()}
    for name in ADDED_OPERATIONS:
        assert contracts[name]["description"], name
    assert contracts["join"]["parameters"]["how"]["enum"] == ["left", "inner", "anti", "semi", "full"]
    assert contracts["join"]["parameters"]["normalization"]["enum"] == [
        "exact", "trim_casefold", "alphanumeric_casefold",
    ]
    assert contracts["aggregate"]["parameters"]["measures"]["items"]["properties"]["operation"]["enum"] == [
        "count", "sum", "min", "max", "distinct_count", "average", "median", "percentile", "stddev", "list",
    ]
    # Each operation's outputs are stated in the column rules the planner reads.
    for name in ADDED_OPERATIONS:
        assert name in RELATIONAL_COLUMN_RULES
    # The schema the author is given stays well under the program size it may write.
    assert len(json.dumps(relational_spec_schema())) < 40000
    # A step that names no operation is told every one. Schema findings listed 12 names, so
    # six of the 18 operations were never shown to an author that misnamed one.
    assert len(names) <= RELATIONAL_SCHEMA_REPORTED_NAMES
    spec = program(["t"], [{"id": "s", "op": "sort", "input": "t", "order_by": [order("t.x")]}], "s",
                   field("x", "t.x"))
    spec["steps"][0]["op"] = "rank_rows"
    (error,) = relational_program_findings(spec)
    (problem,) = error.feedback["schema_problems"]
    assert (problem["argument_path"], problem["argument_keyword"]) == ("steps_0_op", "const")
    assert sorted(problem["allowed_values"]) == sorted(names)


@pytest.mark.parametrize("change", [
    "semi_join", "alphanumeric_key", "average", "median", "percentile", "stddev", "list", "where", "carry", "rules",
])
def test_a_program_using_a_second_format_part_is_the_second_format(change):
    spec = {
        "version": "tabular-relate-v1",
        "datasets": [{"alias": "a", "document_id": "a"}, {"alias": "b", "document_id": "b"}],
        "steps": [
            {"id": "j", "op": "join", "left": "a", "right": "b", "how": "inner", "cardinality": "one_to_one",
             "on": [{"left": "a.id", "right": "b.id"}]},
            {"id": "g", "op": "aggregate", "input": "j", "by": [{"name": "id", "column": "a.id"}],
             "measures": [{"name": "n", "operation": "count"}]},
        ],
        "result": "g", "output": transform(field("id", "g.id"), field("n", "g.n", value_type="integer")),
    }
    measure = spec["steps"][1]["measures"]
    if change == "semi_join":
        spec["steps"][0]["how"] = "semi"
    elif change == "alphanumeric_key":
        spec["steps"][0]["normalization"] = "alphanumeric_casefold"
    elif change in ("average", "stddev"):
        measure.append({"name": "m", "operation": change, "column": "a.v", "scale": 2})
    elif change == "percentile":
        measure.append({"name": "m", "operation": "percentile", "column": "a.v", "percentile": 90})
    elif change in ("median", "list"):
        measure.append({"name": "m", "operation": change, "column": "a.v"})
    elif change == "where":
        measure[0]["where"] = {"op": "eq", "left": {"source": "a.kind"}, "right": {"value": "x"}}
    elif change == "carry":
        spec["output"]["carry"] = ["g"]
        spec["output"]["fields"] = [field("count", "g.n", value_type="integer")]
    else:
        spec["rules_not_defined"] = [{"name": "threshold", "reason": "No source states it.", "fields": []}]
    assert with_operation_version(spec)[0]["version"] == "tabular-relate-v2"
    # Written as the first format, it is a finding: the version is derived, not chosen.
    assert ("relational_spec_invalid", "version_operations") in findings_of(spec)
    assert not [item for item in findings_of(with_operation_version(spec)[0]) if item[1] == "version_operations"]


# --- sort, rank, top_n, distinct -------------------------------------------------------------

SCORES = b"team,player,pts\nA,p1,30\nA,p2,20\nA,p3,30\nA,p4,10\nB,p5,5\nB,p6,7\n"


def test_sort_orders_by_each_key_with_empty_cells_last_and_ties_kept_in_input_order():
    data = b"id,amt,day\n1,10,2026-01-03\n2,,2026-01-01\n3,5,2026-01-02\n4,10,\n5,10,2026-01-03\n"
    spec = program(["t"], [{
        "id": "s", "op": "sort", "input": "t",
        "order_by": [order("t.amt", "desc"), order("t.day", "asc", "date")],
    }], "s", field("id", "t.id"))
    assert [record["id"] for record in run(spec, {"t": data})["records"]] == ["1", "5", "4", "3", "2"]
    # Ascending, empty cells still come last.
    spec["steps"][0]["order_by"] = [order("t.amt")]
    assert [record["id"] for record in run(spec, {"t": data})["records"]] == ["3", "1", "4", "5", "2"]
    # Text orders by the text a cell writes.
    spec["steps"][0]["order_by"] = [order("t.amt", value_type="text")]
    assert [record["id"] for record in run(spec, {"t": data})["records"]] == ["1", "4", "5", "3", "2"]


def test_an_order_value_its_type_does_not_read_is_one_counted_finding():
    spec = program(["t"], [{"id": "s", "op": "sort", "input": "t", "order_by": [order("t.amt")]}], "s",
                   field("id", "t.id"))
    error = refused(spec, {"t": b"id,amt\n1,10\n2,ten\n3,eleven\n4,\n"})
    assert error.code == "relational_order_unreadable"
    assert error.detail["check"] == "order_value" and error.detail["role"] == "sort_order"
    assert (error.detail["unreadable_value_count"], error.detail["value_count"]) == (2, 4)
    assert error.feedback["kinds_of_the_cells_not_read"] == {"text": 2}
    assert error.feedback["column"] == "t.amt"
    # Instants with and without a time zone offset cannot be ordered together.
    spec["steps"][0]["order_by"] = [order("t.amt", value_type="datetime")]
    error = refused(spec, {"t": b"id,amt\n1,2026-01-01T10:00:00+02:00\n2,2026-01-01T09:00:00\n"})
    assert (error.code, error.detail.get("category")) == ("relational_order_unreadable", "mixed_time_zone_offsets")


@pytest.mark.parametrize("method,buckets,expected", [
    ("row_number", None, [1, 3, 2, 4, 2, 1]),
    ("rank", None, [1, 3, 1, 4, 2, 1]),
    ("dense_rank", None, [1, 2, 1, 3, 2, 1]),
    ("ntile", 2, [1, 2, 1, 2, 2, 1]),
])
def test_rank_numbers_rows_within_each_partition_and_keeps_input_order(method, buckets, expected):
    step = {
        "id": "r", "op": "rank", "input": "s", "partition_by": ["s.team"],
        "order_by": [order("s.pts", "desc")], "method": method, "name": "place",
    }
    if buckets:
        step["buckets"] = buckets
    result = run(program(["s"], [step], "r", field("player", "s.player"),
                         field("place", "r.place", value_type="integer")), {"s": SCORES})
    assert [record["player"] for record in result["records"]] == ["p1", "p2", "p3", "p4", "p5", "p6"]
    assert [record["place"] for record in result["records"]] == expected
    assert step_coverage(result, "r")["partitions"] == 2


def test_ntile_gives_earlier_groups_the_extra_rows():
    assert [_ntile(position, 5, 3) for position in range(1, 6)] == [1, 1, 2, 2, 3]
    assert [_ntile(position, 7, 3) for position in range(1, 8)] == [1, 1, 1, 2, 2, 3, 3]
    assert [_ntile(position, 2, 3) for position in range(1, 3)] == [1, 2]
    assert [_ntile(position, 6, 2) for position in range(1, 7)] == [1, 1, 1, 2, 2, 2]


def test_rank_states_buckets_for_ntile_and_only_for_it():
    step = {"id": "r", "op": "rank", "input": "s", "partition_by": [], "order_by": [order("s.pts")],
            "method": "ntile", "name": "tile"}
    spec = program(["s"], [step], "r", field("player", "s.player"))
    assert ("relational_spec_invalid", "rank_buckets") in findings_of(spec)
    spec["steps"][0].update({"method": "rank", "buckets": 4})
    assert ("relational_spec_invalid", "rank_buckets") in findings_of(spec)


def test_top_n_takes_the_first_rows_of_each_partition_in_order():
    step = {"id": "t", "op": "top_n", "input": "s", "partition_by": ["s.team"],
            "order_by": [order("s.pts", "desc")], "n": 2}
    result = run(program(["s"], [step], "t", field("player", "s.player")), {"s": SCORES})
    # Output in order_by order; rows equal on every key in input order.
    assert [record["player"] for record in result["records"]] == ["p1", "p3", "p6", "p5"]
    coverage = step_coverage(result, "t")
    assert (coverage["rows_in"], coverage["rows_out"], coverage["partitions"]) == (6, 4, 2)
    step.update({"partition_by": [], "n": 3})
    result = run(program(["s"], [step], "t", field("player", "s.player")), {"s": SCORES})
    assert [record["player"] for record in result["records"]] == ["p1", "p3", "p2"]


def test_distinct_keeps_the_first_or_last_row_of_each_combination():
    data = b"id,ver,amt\nX,1,10\nX,2,11\nY,1,5\nX,3,9\n"
    step = {"id": "d", "op": "distinct", "input": "t", "columns": ["t.id"], "keep": "last",
            "order_by": [order("t.ver")]}
    spec = program(["t"], [step], "d", field("id", "t.id"), field("ver", "t.ver"))
    result = run(spec, {"t": data})
    # The latest version of each id, in input order.
    assert result["records"] == [{"id": "Y", "ver": "1"}, {"id": "X", "ver": "3"}]
    coverage = step_coverage(result, "d")
    assert (coverage["rows_in"], coverage["rows_out"], coverage["rows_left_out"]) == (4, 2, 2)
    del spec["steps"][0]["order_by"]
    spec["steps"][0]["keep"] = "first"
    assert run(spec, {"t": data})["records"] == [{"id": "X", "ver": "1"}, {"id": "Y", "ver": "1"}]


# --- window ------------------------------------------------------------------------------

LEDGER = (
    b"acct,day,amt,status\nA,2026-01-01,10,open\nA,2026-01-02,,\nA,2026-01-03,30,closed\n"
    b"B,2026-01-01,5,open\nA,2026-01-04,40,\n"
)


def test_window_functions_over_each_partition_in_order():
    functions = [
        {"name": "prev", "function": "lag", "column": "t.amt"},
        {"name": "next2", "function": "lead", "column": "t.day", "offset": 2},
        {"name": "running", "function": "sum", "column": "t.amt"},
        {"name": "avg2", "function": "average", "column": "t.amt", "preceding": 1, "scale": 1},
        {"name": "total", "function": "sum", "column": "t.amt", "whole_partition": True},
        {"name": "status", "function": "last_value", "column": "t.status"},
        {"name": "rows", "function": "count", "whole_partition": True},
        {"name": "first", "function": "first_value", "column": "t.amt", "preceding": 1},
        {"name": "high", "function": "max", "column": "t.amt", "preceding": 1, "following": 1},
    ]
    step = {"id": "w", "op": "window", "input": "t", "partition_by": ["t.acct"],
            "order_by": [order("t.day", value_type="date")], "functions": functions}
    result = run(program(["t"], [step], "w", field("acct", "t.acct"), carry=["w"]), {"t": LEDGER})
    columns = ["w.prev", "w.next2", "w.running", "w.avg2", "w.total", "w.status", "w.rows", "w.first", "w.high"]
    assert [[record[column] for column in columns] for record in result["records"]] == [
        [None, "2026-01-03", "10", "10.0", "80", "open", "4", "10", "10"],
        ["10", "2026-01-04", "10", "10.0", "80", "open", "4", "10", "30"],
        [None, None, "40", "30.0", "80", "closed", "4", "30", "40"],
        [None, None, "5", "5.0", "5", "open", "1", "5", "5"],
        ["30", None, "80", "35.0", "80", "closed", "4", "30", "40"],
    ]
    assert step_coverage(result, "w")["partitions"] == 2
    # Where an empty cell was left out of a function, it is counted with the step.
    empty = {item["field"]: item["rows"] for item in step_coverage(result, "w")["empty_values"]}
    assert empty["running"] == 1 and empty["status"] == 2


def test_window_functions_state_what_each_needs():
    def finding(**function):
        step = {"id": "w", "op": "window", "input": "t", "partition_by": [],
                "order_by": [order("t.day", value_type="date")], "functions": [{"name": "f", **function}]}
        found = [error for error in relational_program_findings(program(["t"], [step], "w", field("acct", "t.acct")))
                 if error.detail.get("check") == "window_function"]
        return found[0].feedback["problems"] if found else []

    assert finding(function="lag", column="t.amt", preceding=2) == ["lag and lead take an offset, not a frame"]
    assert finding(function="average", column="t.amt") == ["scale is given for average and only for it"]
    assert finding(function="sum") == ["column is required"]
    assert finding(function="sum", column="t.amt", whole_partition=True, preceding=1) == [
        "whole_partition is the whole frame: no preceding or following with it",
    ]
    assert finding(function="sum", column="t.amt", offset=1) == ["offset is for lag and lead only"]
    assert finding(function="count") == [] and finding(function="lead", column="t.amt", offset=3) == []


# --- unpivot and pivot -------------------------------------------------------------------

def test_unpivot_turns_columns_into_rows():
    step = {"id": "u", "op": "unpivot", "input": "w", "columns": ["w.jan", "w.feb"],
            "name_column": "month", "value_column": "value"}
    result = run(program(["w"], [step], "u", field("id", "w.id"), field("month", "u.month"),
                         field("value", "u.value", nullable=True)), {"w": b"id,jan,feb\n1,3,4\n2,,5\n"})
    assert result["records"] == [
        {"id": "1", "month": "jan", "value": "3"}, {"id": "1", "month": "feb", "value": "4"},
        {"id": "2", "month": "jan", "value": ""}, {"id": "2", "month": "feb", "value": "5"},
    ]
    assert step_coverage(result, "u")["rows_out"] == 4
    step["value_column"] = "month"
    assert ("relational_spec_invalid", "duplicate_output_name") in findings_of(
        program(["w"], [step], "u", field("id", "w.id")),
    )


SALES = b"region,q,amt\nN,Q1,10\nN,Q2,20\nS,Q1,5\nS,Q3,7\nS,,1\nN,Q1,2.5\n"


def _pivot(**changes):
    step = {
        "id": "p", "op": "pivot", "input": "s", "by": [{"name": "region", "column": "s.region"}],
        "column": "s.q", "values": [{"value": "Q1", "name": "q1"}, {"value": "Q2", "name": "q2"}],
        "measure": {"operation": "sum", "column": "s.amt"}, "undeclared_values": "leave_out", **changes,
    }
    return program(["s"], [step], "p", field("region", "p.region"), field("q1", "p.q1", nullable=True),
                   field("q2", "p.q2", nullable=True))


def test_pivot_gives_one_row_per_group_and_one_column_per_declared_value():
    result = run(_pivot(), {"s": SALES})
    assert result["records"] == [{"region": "N", "q1": "12.5", "q2": "20"}, {"region": "S", "q1": "5", "q2": None}]
    coverage = step_coverage(result, "p")
    assert (coverage["groups"], coverage["rows_with_a_value_not_declared"], coverage["rows_with_no_value_to_pivot"]) == (
        2, 1, 1,
    )
    counted = run(_pivot(measure={"operation": "count"}), {"s": SALES})["records"]
    assert counted == [{"region": "N", "q1": "2", "q2": "1"}, {"region": "S", "q1": "1", "q2": "0"}]
    # A number value matches the number a cell writes.
    years = b"region,year,amt\nN,2025,1\nN,2025.0,2\nN,2026,4\n"
    spec = _pivot(column="s.year", values=[{"value": 2025, "name": "q1"}, {"value": 2026, "name": "q2"}])
    assert run(spec, {"s": years})["records"] == [{"region": "N", "q1": "3", "q2": "4"}]


def test_pivot_findings():
    error = refused(_pivot(undeclared_values="error"), {"s": SALES})
    assert error.code == "relational_pivot_value_undeclared" and error.detail["check"] == "pivot_values"
    assert (error.feedback["rows_holding_a_value_not_declared"], error.feedback["rows_with_no_value"]) == (1, 1)
    assert ("relational_spec_invalid", "duplicate_output_name") in findings_of(
        _pivot(values=[{"value": "Q1", "name": "region"}]),
    )
    assert ("relational_spec_invalid", "duplicate_output_name") in findings_of(
        _pivot(values=[{"value": "Q1", "name": "a"}, {"value": "Q1", "name": "b"}]),
    )
    assert ("relational_spec_invalid", "measure_column_required") in findings_of(_pivot(measure={"operation": "sum"}))


# --- allocate_sequential (run 17, FEMA-05) ------------------------------------------------

TICKETS = b"ticket,accepted\nT1,25\nT2,4\nT3,\nT4,10\nT5,\nT6,50\n"
LINES = b"ticket,line,billed\nT1,10,8\nT1,2,10\nT1,4,12\nT2,1,\nT2,2,3\nT5,1,6\nT6,1,20.50\nT6,2,5\n"


def _sequential(tickets=TICKETS, lines=LINES, **changes):
    step = {
        "id": "a", "op": "allocate_sequential", "left": "tickets", "right": "lines",
        "on": [{"left": "tickets.ticket", "right": "lines.ticket"}], "amount": "tickets.accepted",
        "capacity": "lines.billed", "detail_order": [order("lines.line")], **changes,
    }
    spec = program(["tickets", "lines"], [step], "a", field("ticket", "tickets.ticket"), carry=["lines", "a"])
    return spec, {"tickets": tickets, "lines": lines}


def test_allocate_sequential_fills_each_line_up_to_its_capacity_in_line_order():
    spec, sources = _sequential()
    result = run(spec, sources)
    columns = ["lines.line", "a.allocated_amount", "a.remaining_after", "a.event_remainder", "a.allocation_status"]
    assert [[record["ticket"], *[record[column] for column in columns]] for record in result["records"]] == [
        # Lines in numeric order (2, 4, 10), each taking up to what it billed.
        ["T1", "2", "10", "15", "0", "complete"],
        ["T1", "4", "12", "3", "0", "complete"],
        ["T1", "10", "3", "0", "0", "complete"],
        # A line whose capacity is unknown makes it and every later line unknown.
        ["T2", "1", None, None, None, "unknown_capacity"],
        ["T2", "2", None, None, None, "unknown_capacity"],
        ["T3", None, None, None, None, "unknown_no_detail"],
        ["T4", None, None, None, "10", "unknown_no_detail"],
        ["T5", "1", None, None, None, "unknown_missing_amount"],
        # What no line could take is the event's remainder, exactly.
        ["T6", "1", "20.50", "29.50", "24.50", "complete"],
        ["T6", "2", "5", "24.50", "24.50", "complete"],
    ]
    coverage = step_coverage(result, "a")
    assert (coverage["events"], coverage["detail_rows"]) == (6, 8)
    # The status values written are exactly those the column rules state.
    assert {record["a.allocation_status"] for record in result["records"]} == set(
        RELATIONAL_STATUS_VALUES["allocate_sequential"][1]
    )


def test_allocate_sequential_findings():
    spec, sources = _sequential(tickets=b"ticket,accepted\nT1,25\nT1,5\n")
    error = refused(spec, sources)
    assert (error.code, error.detail["check"]) == ("relational_identity_ambiguous", "allocate_sequential_event")
    assert error.feedback["left_rows_repeating_a_key"] == 1
    spec, sources = _sequential(lines=b"ticket,line,billed\nT1,first,8\n")
    error = refused(spec, sources)
    assert (error.code, error.detail["role"]) == ("relational_order_unreadable", "allocate_sequential_order")
    spec, sources = _sequential(capacity="lines.missing")
    error = refused(spec, sources)
    assert (error.code, error.detail["role"]) == ("relational_column_missing", "allocate_right")


# --- resolve_chain (run 17, TRIB-04 and TRE-14) ------------------------------------------

DOCUMENTS = (
    b"doc,replaces,status,effective\n"
    b"R1,,approved,2025-01-01\nR2,R1,approved,2025-06-01\nR3,R2,draft,2025-09-01\nR4,R3,approved,2027-01-01\n"
    b"S1,,approved,2025-02-01\nS2,s-1,approved,2025-03-01\n"
    b"C1,C2,approved,2025-01-01\nC2,C1,approved,2025-01-01\n"
    b"B1,,approved,2025-01-01\nB2,B1,approved,2025-01-01\nB3,B1,approved,2025-01-01\n"
    b"X1,ZZ,approved,2025-01-01\nD1,,draft,2025-01-01\n"
)
APPLIES = {"op": "all", "values": [
    {"op": "eq", "left": {"source": "d.status"}, "right": {"value": "approved"}},
    {"op": "lte", "left": {"source": "d.effective"}, "right": {"value": "2026-12-06"}, "value_type": "date"},
]}


def _chain(**changes):
    step = {"id": "c", "op": "resolve_chain", "input": "d", "key": "d.doc", "supersedes": "d.replaces",
            "eligible": APPLIES, "normalization": "alphanumeric_casefold", **changes}
    return program(["d"], [step], "c", field("doc", "d.doc"), field("root", "c.chain_root", nullable=True),
                   field("depth", "c.chain_depth", value_type="integer", nullable=True),
                   field("path", "c.chain_path", nullable=True), field("latest", "c.chain_latest", nullable=True),
                   field("is_latest", "c.is_latest", value_type="boolean"), field("status", "c.chain_status"))


def test_resolve_chain_follows_any_depth_to_the_latest_applicable_member():
    result = run(_chain(), {"d": DOCUMENTS})
    assert [tuple(record.values()) for record in result["records"]] == [
        # A draft and a member not yet effective do not replace the one before them.
        ("R1", "R1", 0, "R1", "R2", False, "complete"),
        ("R2", "R1", 1, "R1 > R2", "R2", True, "complete"),
        ("R3", "R1", 2, "R1 > R2 > R3", "R2", False, "complete"),
        ("R4", "R1", 3, "R1 > R2 > R3 > R4", "R2", False, "complete"),
        # Keys compared by their letters and digits: s-1 is S1.
        ("S1", "S1", 0, "S1", "S2", False, "complete"),
        ("S2", "S1", 1, "S1 > S2", "S2", True, "complete"),
        ("C1", None, None, None, None, False, "cycle"),
        ("C2", None, None, None, None, False, "cycle"),
        ("B1", "B1", 0, "B1", None, False, "branched"),
        ("B2", "B1", 1, "B1 > B2", None, False, "branched"),
        ("B3", "B1", 1, "B1 > B3", None, False, "branched"),
        ("X1", "X1", 0, "X1", "X1", True, "complete"),
        ("D1", "D1", 0, "D1", None, False, "no_eligible_member"),
    ]
    coverage = step_coverage(result, "c")
    assert {key: coverage[key] for key in (
        "chains", "longest_chain_depth", "chains_branched", "chains_without_an_eligible_member",
        "members_in_cycles", "members_naming_an_absent_predecessor",
    )} == {
        "chains": 5, "longest_chain_depth": 3, "chains_branched": 1, "chains_without_an_eligible_member": 1,
        "members_in_cycles": 2, "members_naming_an_absent_predecessor": 1,
    }
    # The status values written are exactly those the column rules state.
    assert {record["status"] for record in result["records"]} == set(RELATIONAL_STATUS_VALUES["resolve_chain"][1])
    # Compared exactly, s-1 names no member: S2 is a chain of its own.
    exact = {record["doc"]: record for record in run(_chain(normalization="exact"), {"d": DOCUMENTS})["records"]}
    assert (exact["S2"]["root"], exact["S1"]["latest"]) == ("S2", "S1")


def test_resolve_chain_findings():
    error = refused(_chain(), {"d": b"doc,replaces,status,effective\nR1,,approved,2025-01-01\nr-1,,approved,2025-01-01\n"})
    assert (error.code, error.detail["check"]) == ("relational_identity_ambiguous", "chain_key")
    assert error.feedback["rows_repeating_a_key"] == 1
    # The eligibility condition is checked as an expression, and its columns against the input.
    assert ("relational_spec_invalid", "eligible") in findings_of(_chain(eligible={"op": "nope"}))
    headers = {"d": ["doc", "replaces", "status", "effective"]}
    missing = relational_program_findings(_chain(supersedes="d.previous"), headers=headers)
    assert [(error.code, error.detail["role"]) for error in missing] == [("relational_column_missing", "chain_input")]


# --- joins and aggregate measures --------------------------------------------------------

INVOICES = b"inv,amt\nINV-001,10\ninv 002,20\nINV-003,30\n"
PAYMENTS = b"ref\ninv001\nINV-002\nINV-002\n"


def _match(how, payments=PAYMENTS):
    step = {"id": "j", "op": "join", "left": "i", "right": "p", "how": how, "cardinality": "one_to_many",
            "on": [{"left": "i.inv", "right": "p.ref"}], "normalization": "alphanumeric_casefold"}
    return run(program(["i", "p"], [step], "j", field("inv", "i.inv")), {"i": INVOICES, "p": payments})


def test_semi_and_anti_joins_keep_each_left_row_once_with_its_own_columns():
    assert _match("semi")["records"] == [{"inv": "INV-001"}, {"inv": "inv 002"}]
    assert _match("anti")["records"] == [{"inv": "INV-003"}]
    # A semi join that matches nothing at all is said, as an inner join's is.
    assert "matched_no_rows" in step_coverage(_match("semi", b"ref\nX\n"), "j")
    # On a branch of its own left input: the rows of a table whose key a filtered copy holds.
    steps = [
        {"id": "big", "op": "filter", "input": "i",
         "predicate": {"op": "gt", "left": {"source": "i.amt"}, "right": {"value": 15}, "value_type": "number"}},
        {"id": "j", "op": "join", "left": "i", "right": "big", "how": "semi", "cardinality": "one_to_one",
         "on": [{"left": "i.inv", "right": "i.inv"}]},
    ]
    assert run(program(["i"], steps, "j", field("inv", "i.inv")), {"i": INVOICES})["records"] == [
        {"inv": "inv 002"}, {"inv": "INV-003"},
    ]


GROUPS = b"grp,v,flag\nA,1,y\nA,2,n\nA,3,y\nA,4,y\nB,10,y\nB,,y\nB,10,n\n"


def test_aggregate_measures_average_median_percentile_stddev_list_and_where():
    flagged = {"op": "eq", "left": {"source": "g.flag"}, "right": {"value": "y"}}
    step = {"id": "a", "op": "aggregate", "input": "g", "by": [{"name": "grp", "column": "g.grp"}], "measures": [
        {"name": "avg", "operation": "average", "column": "g.v", "scale": 2},
        {"name": "med", "operation": "median", "column": "g.v"},
        {"name": "p75", "operation": "percentile", "column": "g.v", "percentile": 75},
        {"name": "sd", "operation": "stddev", "column": "g.v", "scale": 3},
        {"name": "flags", "operation": "list", "column": "g.flag"},
        {"name": "values", "operation": "list", "column": "g.v", "separator": " | "},
        {"name": "yes", "operation": "count", "where": flagged},
        {"name": "yes_sum", "operation": "sum", "column": "g.v", "where": flagged},
    ]}
    result = run(program(["g"], [step], "a", field("grp", "a.grp"), carry=["a"]), {"g": GROUPS})
    names = ["avg", "med", "p75", "sd", "flags", "values", "yes", "yes_sum"]
    assert [[record[f"a.{name}"] for name in names] for record in result["records"]] == [
        ["2.50", "2.5", "3", "1.291", "y; n", "1 | 2 | 3 | 4", "3", "8"],
        ["10.00", "10", "10", "0.000", "y; n", "10", "2", "10"],
    ]
    empty = {item["measure"]: item["rows"] for item in step_coverage(result, "a")["empty_values"]}
    assert empty["avg"] == 1 and empty["values"] == 1


def test_aggregate_measure_parameters_and_list_length_are_findings():
    def measures_finding(**measure):
        step = {"id": "a", "op": "aggregate", "input": "g", "by": [],
                "measures": [{"name": "m", "column": "g.v", **measure}]}
        return ("relational_spec_invalid", "measure_parameters") in findings_of(
            program(["g"], [step], "a", field("m", "a.m", nullable=True)),
        )

    assert measures_finding(operation="average")
    assert measures_finding(operation="percentile")
    assert measures_finding(operation="sum", separator=",")
    assert measures_finding(operation="median", scale=2)
    assert not measures_finding(operation="stddev", scale=2)
    long = "grp,v\n" + "".join(f"A,{index:04d}{'x' * 996}\n" for index in range(34))
    step = {"id": "a", "op": "aggregate", "input": "g", "by": [{"name": "grp", "column": "g.grp"}],
            "measures": [{"name": "all", "operation": "list", "column": "g.v"}]}
    error = refused(program(["g"], [step], "a", field("grp", "a.grp")), {"g": long.encode()})
    assert (error.code, error.detail["check"]) == ("relational_list_too_long", "list_measure")
    assert error.feedback["different_values"] == 34


# --- Every operation: deterministic, cancelled and bounded -------------------------------

def _rows(columns, *rows):
    return RelationalTable(tuple(columns), tuple(
        RelationalRow(dict(zip(columns, row)), (("t", "t", "", index + 2),)) for index, row in enumerate(rows)
    ))


TABLE = _rows(("t.k", "t.n", "t.p"), *[(f"k{index % 7}", str(index), "k1" if index % 7 else "") for index in range(60)])
DETAIL = _rows(("d.k", "d.line", "d.cap"), *[(f"k{index % 7}", str(index), "3") for index in range(60)])
EVENTS = _rows(("t.k", "t.n"), *[(f"k{index}", "10") for index in range(7)])
STEPS = {
    "sort": {"id": "s", "op": "sort", "input": "t", "order_by": [order("t.n")]},
    "rank": {"id": "s", "op": "rank", "input": "t", "partition_by": ["t.k"], "order_by": [order("t.n")],
             "method": "dense_rank", "name": "r"},
    "top_n": {"id": "s", "op": "top_n", "input": "t", "partition_by": ["t.k"], "order_by": [order("t.n")], "n": 2},
    "distinct": {"id": "s", "op": "distinct", "input": "t", "columns": ["t.k"], "keep": "first"},
    "window": {"id": "s", "op": "window", "input": "t", "partition_by": ["t.k"], "order_by": [order("t.n")],
               "functions": [{"name": "w", "function": "sum", "column": "t.n", "preceding": 3}]},
    "unpivot": {"id": "s", "op": "unpivot", "input": "t", "columns": ["t.n", "t.p"], "name_column": "c",
                "value_column": "v"},
    "pivot": {"id": "s", "op": "pivot", "input": "t", "by": [{"name": "k", "column": "t.k"}], "column": "t.p",
              "values": [{"value": "k1", "name": "one"}], "measure": {"operation": "sum", "column": "t.n"},
              "undeclared_values": "leave_out"},
    "allocate_sequential": {"id": "s", "op": "allocate_sequential", "left": "t", "right": "d",
                            "on": [{"left": "t.k", "right": "d.k"}], "amount": "t.n", "capacity": "d.cap",
                            "detail_order": [order("d.line")]},
    "resolve_chain": {"id": "s", "op": "resolve_chain", "input": "t", "key": "t.n", "supersedes": "t.p",
                      "eligible": True},
}


def _evaluate(name, budget):
    step = deepcopy(STEPS[name])
    tables = (EVENTS, DETAIL) if name == "allocate_sequential" else (TABLE,)
    return _STEP_EVALUATORS[name](step, *tables, budget)


@pytest.mark.parametrize("name", ADDED_OPERATIONS)
def test_every_added_operation_is_deterministic_and_stops_on_a_cancel_or_its_work_limit(name):
    first, second = _Budget(TabularMergeLimits(), None), _Budget(TabularMergeLimits(), None)
    table, _details = (lambda value: value if isinstance(value, tuple) else (value, {}))(_evaluate(name, first))
    again, _ = (lambda value: value if isinstance(value, tuple) else (value, {}))(_evaluate(name, second))
    assert table == again and table.rows
    # Every row it reads is counted against the program's work.
    assert first.work >= len(EVENTS.rows if name == "allocate_sequential" else TABLE.rows)
    with pytest.raises(TabularRelationalError) as error:
        _evaluate(name, _Budget(TabularMergeLimits(), lambda: True))
    assert error.value.code == "relational_cancelled"
    spent = _Budget(TabularMergeLimits(), None)
    spent.work = spent.limits.max_total_rows * MAX_RELATIONAL_STEPS * 3
    with pytest.raises(TabularRelationalError) as error:
        _evaluate(name, spent)
    assert error.value.code == "relational_work_limit"


def test_a_program_of_added_operations_stops_when_its_run_is_stopped():
    spec = program(["s"], [
        {"id": "t", "op": "top_n", "input": "s", "partition_by": [], "order_by": [order("s.pts")], "n": 1},
        {"id": "r", "op": "rank", "input": "t", "partition_by": [], "order_by": [order("s.pts")],
         "method": "rank", "name": "place"},
    ], "r", field("player", "s.player"))
    assert run(spec, {"s": SCORES})["records"] == [{"player": "p5"}]
    with pytest.raises(TabularRelationalError) as error:
        run(spec, {"s": SCORES}, cancel_requested=lambda: True)
    assert error.value.code == "relational_cancelled"


# --- Expression functions and date units ---------------------------------------------------

def evaluate(expression, row, value_type="string"):
    spec = transform(field("x", expression=expression, value_type=value_type, nullable=True))
    return evaluate_tabular_transformation_row(spec, row, empty_is_no_value=True)["x"]


@pytest.mark.parametrize("expression,value_type,expected", [
    ({"op": "date_add", "value": {"source": "d"}, "amount": 1, "unit": "months"}, "string", "2026-02-28"),
    ({"op": "date_add", "value": {"source": "d"}, "amount": 13, "unit": "months"}, "string", "2027-02-28"),
    ({"op": "date_add", "value": {"value": "2024-01-31"}, "amount": 1, "unit": "months"}, "string", "2024-02-29"),
    ({"op": "date_add", "value": {"value": "2026-03-31"}, "amount": -1, "unit": "months"}, "string", "2026-02-28"),
    ({"op": "date_diff", "start": {"source": "d"}, "end": {"value": "2026-02-28"}, "unit": "months"}, "integer", 0),
    ({"op": "date_diff", "start": {"value": "2026-01-15"}, "end": {"value": "2026-02-15"}, "unit": "months"}, "integer", 1),
    ({"op": "date_diff", "start": {"value": "2026-03-31"}, "end": {"source": "d"}, "unit": "months"}, "integer", -2),
    # 2026-12-04 is a Friday.
    ({"op": "date_add", "value": {"value": "2026-12-04"}, "amount": 1, "unit": "weekdays"}, "string", "2026-12-07"),
    ({"op": "date_add", "value": {"value": "2026-12-05"}, "amount": 1, "unit": "weekdays"}, "string", "2026-12-07"),
    ({"op": "date_add", "value": {"value": "2026-12-06"}, "amount": 5, "unit": "weekdays"}, "string", "2026-12-11"),
    ({"op": "date_add", "value": {"value": "2026-12-07"}, "amount": -1, "unit": "weekdays"}, "string", "2026-12-04"),
    ({"op": "date_add", "value": {"value": "2026-12-05"}, "amount": -1, "unit": "weekdays"}, "string", "2026-12-04"),
    ({"op": "date_add", "value": {"value": "2026-12-09"}, "amount": 10, "unit": "weekdays"}, "string", "2026-12-23"),
    ({"op": "date_diff", "start": {"value": "2026-12-04"}, "end": {"value": "2026-12-07"}, "unit": "weekdays"}, "integer", 1),
    ({"op": "date_diff", "start": {"value": "2026-12-05"}, "end": {"value": "2026-12-06"}, "unit": "weekdays"}, "integer", 0),
    ({"op": "date_diff", "start": {"value": "2026-12-11"}, "end": {"value": "2026-12-07"}, "unit": "weekdays"}, "integer", -4),
    ({"op": "date_trunc", "value": {"value": "2026-12-06T23:30:00"}, "unit": "week"}, "string", "2026-11-30"),
    ({"op": "date_trunc", "value": {"value": "2026-12-06"}, "unit": "month"}, "string", "2026-12-01"),
    ({"op": "date_trunc", "value": {"value": "2026-12-06"}, "unit": "quarter"}, "string", "2026-10-01"),
    ({"op": "date_trunc", "value": {"value": "2026-12-06"}, "unit": "year"}, "string", "2026-01-01"),
    ({"op": "date_trunc", "value": {"value": "2026-12-06T08:00:00"}, "unit": "day"}, "string", "2026-12-06"),
    ({"op": "date_part", "value": {"value": "2026-12-06"}, "part": "quarter"}, "integer", 4),
    ({"op": "date_part", "value": {"value": "2026-12-06"}, "part": "iso_week"}, "integer", date(2026, 12, 6).isocalendar()[1]),
    ({"op": "date_part", "value": {"value": "2026-12-06"}, "part": "weekday"}, "integer", 7),
    ({"op": "date_part", "value": {"source": "d"}, "part": "day"}, "integer", 31),
    ({"op": "concat", "values": [{"source": "code"}, "-", {"source": "n"}]}, "string", "INV-7"),
    ({"op": "lower", "value": {"source": "code"}}, "string", "inv"),
    ({"op": "upper", "value": {"value": "abc"}}, "string", "ABC"),
    ({"op": "trim", "value": {"value": "  a b  "}}, "string", "a b"),
    ({"op": "length", "value": {"value": "  a b  "}}, "integer", 7),
    ({"op": "substring", "value": {"value": "ABC-123"}, "start": 5}, "string", "123"),
    ({"op": "substring", "value": {"value": "ABC-123"}, "start": 1, "length": 3}, "string", "ABC"),
    ({"op": "substring", "value": {"value": "ABC"}, "start": 10}, "string", ""),
    ({"op": "contains", "value": {"value": "Invoice 42"}, "text": "voice"}, "boolean", True),
    ({"op": "contains", "value": {"value": "Invoice 42"}, "text": "VOICE"}, "boolean", False),
    ({"op": "contains", "value": {"value": "Invoice 42"}, "text": "VOICE", "case_sensitive": False}, "boolean", True),
    ({"op": "starts_with", "value": {"source": "code"}, "text": "IN"}, "boolean", True),
    ({"op": "ends_with", "value": {"source": "code"}, "text": "N"}, "boolean", False),
    ({"op": "contains", "value": {"source": "empty"}, "text": "a"}, "boolean", False),
    ({"op": "abs", "value": {"value": "-12.50"}}, "string", "12.50"),
    ({"op": "least", "values": ["3", "10", "2.5"]}, "string", "2.5"),
    ({"op": "greatest", "values": ["3", "10", "2.5"]}, "string", "10"),
    # Any operand with no value gives no value.
    ({"op": "least", "values": ["3", {"source": "empty"}]}, "string", None),
    ({"op": "upper", "value": {"source": "empty"}}, "string", None),
    ({"op": "date_trunc", "value": {"source": "empty"}, "unit": "month"}, "string", None),
    ({"op": "date_add", "value": {"source": "empty"}, "amount": 2, "unit": "weekdays"}, "string", None),
])
def test_expression_functions_and_date_units(expression, value_type, expected):
    row = {"d": "2026-01-31", "code": "INV", "n": "7", "empty": ""}
    assert evaluate(expression, row, value_type) == expected


def test_weekday_arithmetic_agrees_with_counting_each_day():
    start = date(2026, 11, 1)
    for offset in range(21):
        first = start + timedelta(days=offset)
        for amount in range(-12, 13):
            moved = evaluate({"op": "date_add", "value": {"value": first.isoformat()}, "amount": amount,
                              "unit": "weekdays"}, {})
            if amount == 0:
                assert moved == first.isoformat()
                continue
            day, left = first, abs(amount)
            while left:
                day += timedelta(days=1 if amount > 0 else -1)
                left -= day.weekday() < 5
            assert moved == day.isoformat(), (first, amount)
        for span in range(-15, 16):
            # Monday to Friday days after the earlier date through the later one.
            end = first + timedelta(days=span)
            low, high = (first, end) if span >= 0 else (end, first)
            counted = sum(
                1 for days in range(1, (high - low).days + 1) if (low + timedelta(days=days)).weekday() < 5
            )
            assert evaluate({"op": "date_diff", "start": {"value": first.isoformat()},
                             "end": {"value": end.isoformat()}, "unit": "weekdays"}, {}, "integer") == (
                counted if span >= 0 else -counted
            ), (first, span)


@pytest.mark.parametrize("expression", [
    {"op": "date_trunc", "value": {"value": "2026-01-01"}, "unit": "fortnight"},
    {"op": "date_part", "value": {"value": "2026-01-01"}, "part": "hour"},
    {"op": "substring", "value": "abc", "start": 0},
    {"op": "substring", "value": "abc", "start": 1, "length": -1},
    {"op": "concat", "values": []},
    {"op": "lower", "value": "A", "values": ["B"]},
    {"op": "contains", "value": "abc"},
    {"op": "date_add", "value": {"value": "2026-01-01"}, "amount": 1, "unit": "years"},
])
def test_expression_functions_outside_the_grammar_are_rejected(expression):
    with pytest.raises(TabularTransformationSpecError):
        normalize_tabular_transformation_spec(transform(field("x", expression=expression)))


def test_a_function_that_reads_no_number_is_an_evaluation_finding():
    with pytest.raises(TabularTransformationEvaluationError):
        evaluate({"op": "least", "values": ["3", "three"]}, {})
    with pytest.raises(TabularTransformationEvaluationError) as error:
        evaluate({"op": "date_add", "value": {"value": "9999-12-31"}, "amount": 1, "unit": "months"}, {})
    assert error.value.code == "date_result_is_out_of_range"


@pytest.mark.parametrize("unit", ["days", "seconds", "months", "weekdays"])
def test_a_date_operand_that_is_not_a_date_keeps_its_own_finding(unit):
    """While the month units were added, a date operation caught every ValueError as a date out
    of range; an operand's own finding, which is one, lost its code and where it was read."""
    with pytest.raises(TabularTransformationEvaluationError) as error:
        evaluate({"op": "date_diff", "start": {"value": "soon"}, "end": {"value": "2026-01-31"}, "unit": unit},
                 {}, "integer")
    assert error.value.code == "date_value_is_not_iso_formatted"
    assert (error.value.detail["role"], error.value.detail["value_index"]) == ("date_operand", 0)


# --- Output: carried columns, width and empty values (TRE-05, TRE-10) ---------------------

def test_an_output_carries_named_inputs_whole_as_text():
    steps = [{"id": "j", "op": "join", "left": "a", "right": "b", "how": "left", "cardinality": "one_to_one",
              "on": [{"left": "a.id", "right": "b.id"}]}]
    spec = program(["a", "b"], steps, "j", field("key", "a.id"), carry=["b"])
    result = run(spec, {"a": b"id,x\n1,p\n2,q\n", "b": b"id,amount,flag\n1,12.50,true\n"})
    assert result["records"] == [
        {"key": "1", "b.id": "1", "b.amount": "12.50", "b.flag": "true"},
        {"key": "2", "b.id": None, "b.amount": None, "b.flag": None},
    ]
    assert [(column["name"], column["value_type"], column["nullable"]) for column in result["columns"]] == [
        ("key", "string", False), ("b.id", "string", True), ("b.amount", "string", True), ("b.flag", "string", True),
    ]
    # Carrying what the result does not hold, or writing a carried name, is a finding before any file is read.
    headers = {"a": ["id", "x"], "b": ["id", "amount", "flag"]}
    absent = relational_program_findings(program(["a", "b"], steps, "j", field("key", "a.id"), carry=["c", "b"]),
                                         headers=headers)
    assert [(error.code, error.detail["check"]) for error in absent] == [("relational_column_missing", "output_carry")]
    assert absent[0].feedback["carried_names_the_result_does_not_hold"] == ["c"]
    both = relational_program_findings(program(["a", "b"], steps, "j", field("b.amount", "a.id"), carry=["b"]),
                                       headers=headers)
    assert [(error.code, error.detail["check"]) for error in both] == [("relational_spec_invalid", "duplicate_output_name")]


def test_written_fields_and_carried_columns_have_one_limit_that_says_why():
    assert (RELATIONAL_OUTPUT_WRITTEN_FIELDS_MAX, RELATIONAL_OUTPUT_FIELDS_MAX) == (200, 500)
    schema = relational_spec_schema()["properties"]["output"]["properties"]
    assert schema["fields"]["maxItems"] == RELATIONAL_OUTPUT_WRITTEN_FIELDS_MAX
    written = [field(f"f{index}", "w.c0") for index in range(200)]
    wide = {"w": [f"c{index}" for index in range(301)]}
    spec = program(["w"], [{"id": "s", "op": "sort", "input": "w", "order_by": [order("w.c0")]}], "s", *written,
                   carry=["w"])
    error = relational_program_findings(spec, headers=wide)[0]
    assert (error.code, error.detail["check"], error.detail["value_count"]) == (
        "relational_output_too_wide", "output_fields", 501,
    )
    assert error.feedback["columns_carried"] == {"w": 301} and error.feedback["most_fields_in_a_record"] == 500
    assert "not shortened" in error.feedback["constraint"]
    # The same output with one carried column fewer is within the limit, and runs.
    narrow = {"w": wide["w"][:300]}
    assert relational_program_findings(spec, headers=narrow) == []
    content = (",".join(narrow["w"]) + "\n" + ",".join(str(index) for index in range(300)) + "\n").encode()
    result = run(spec, {"w": content})
    assert len(result["records"][0]) == 500 and len(result["columns"]) == 500
    # 201 written fields depart from the schema.
    spec["output"]["fields"].append(field("f200", "w.c0"))
    with pytest.raises(TabularRelationalError) as departed:
        normalize_relational_spec(spec)
    assert departed.value.detail["check"] == "schema"


def _carrying(headers):
    """A program that writes one field and carries every column of a table with these headers."""
    return program(["w"], [{"id": "s", "op": "sort", "input": "w", "order_by": [order("w.c000")]}], "s",
                   field("key", "w.c000"), carry=["w"])


def test_the_result_store_keeps_the_widest_output_a_calculation_may_write():
    """Up to 1.0.54 a records result held 256 columns: a wider output was refused when it was
    retained, after the calculation had run, with nothing its author could act on."""
    from functions_orchestration_result_contracts import (
        MAX_COLUMNS, MAX_DESCRIPTOR_BYTES, RecordColumn, canonical_bytes, validate_columns,
    )

    assert MAX_COLUMNS >= RELATIONAL_OUTPUT_FIELDS_MAX
    # Two outputs this wide fit in the descriptor of a step that reads both, beside its own.
    assert 2 * RELATIONAL_OUTPUT_FIELD_LIST_BYTES + 32 * 1024 <= MAX_DESCRIPTOR_BYTES
    assert RELATIONAL_OUTPUT_FIELD_NAME_BYTES == 256
    headers = [f"c{index:03d}" for index in range(499)]
    content = (",".join(headers) + "\n" + ",".join(str(index) for index in range(499)) + "\n").encode()
    result = run(_carrying(headers), {"w": content})
    columns = tuple(RecordColumn.from_dict(column) for column in result["columns"])
    assert len(columns) == 500
    validate_columns(columns, "records-v1")
    assert len(canonical_bytes([column.to_dict() for column in columns])) <= RELATIONAL_OUTPUT_FIELD_LIST_BYTES


def test_an_output_whose_field_list_does_not_fit_the_saved_descriptor_is_a_finding():
    # 399 carried columns of 102-character names: within 500 fields, past 48 KB of names and types.
    long = ["c000"] + [f"c{index:03d}" + "x" * 96 for index in range(1, 400)]
    error = relational_program_findings(_carrying(long), headers={"w": long})[0]
    assert (error.code, error.detail["check"]) == ("relational_output_too_wide", "output_field_list")
    assert error.feedback["fields_written"] == 1 and error.feedback["columns_carried"] == {"w": 400}
    assert error.feedback["field_list_bytes"] > error.feedback["most_field_list_bytes"] == 48 * 1024
    assert error.feedback["longest_field_names"][0] == "w." + long[1]
    assert "128 KB" in error.feedback["constraint"]
    # 300 of them fit, and the run's own list is no larger than the bound the check used.
    content = (",".join(long[:300]) + "\n" + ",".join(str(index) for index in range(300)) + "\n").encode()
    assert relational_program_findings(_carrying(long[:300]), headers={"w": long[:300]}) == []
    result = run(_carrying(long[:300]), {"w": content})
    listed = json.dumps(result["columns"], ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    assert len(listed) <= RELATIONAL_OUTPUT_FIELD_LIST_BYTES


def test_an_output_field_name_longer_than_a_result_column_holds_is_a_finding():
    # A header of 85 characters of three bytes each (255 bytes) is one the reader holds; with its
    # dataset's name before it, the carried field's name takes 257 bytes, past a result column's.
    character = chr(0x540D)
    headers = ["c000", character * 85]
    content = (",".join(headers) + "\n1,2\n").encode("utf-8")
    error = refused(_carrying(headers), {"w": content})
    assert (error.code, error.detail["check"]) == ("relational_spec_invalid", "output_field_name")
    assert error.feedback["fields_whose_names_are_too_long"] == [
        {"name_starts_with": ("w." + character * 85)[:48], "name_bytes": 257},
    ]
    assert findings_of(_carrying(headers), {"w": headers}) == [("relational_spec_invalid", "output_field_name")]
    # 84 of them (254 bytes with the dataset's name) are a name the result store holds.
    short = ["c000", character * 84]
    result = run(_carrying(short), {"w": (",".join(short) + "\n1,2\n").encode("utf-8")})
    assert [column["name"] for column in result["columns"]] == ["key", "w.c000", "w." + character * 84]


def test_a_field_declared_never_empty_that_holds_no_value_is_counted_for_its_author():
    steps = [{"id": "j", "op": "join", "left": "e", "right": "a", "how": "left", "cardinality": "one_to_one",
              "on": [{"left": "e.id", "right": "a.evidence"}]}]
    spec = program(["e", "a"], steps, "j", field("evidence", "e.id"), field("allocation", "a.allocation_id"),
                   field("amount", "a.amount", value_type="number"))
    sources = {"e": b"id\nE1\nE2\nE3\n", "a": b"evidence,allocation_id,amount\nE1,A1,5\n"}
    error = refused(spec, sources)
    assert (error.code, error.detail["check"]) == ("relational_output_null", "output_nullable")
    assert error.feedback["fields_declared_nullable_false_that_hold_no_value"] == [
        {"field": "allocation", "records_without_a_value": 2, "records": 3, "columns_the_field_reads": ["a.allocation_id"]},
        {"field": "amount", "records_without_a_value": 2, "records": 3, "columns_the_field_reads": ["a.amount"]},
    ]
    assert error.feedback["declared_by"].startswith("output.fields[].nullable")
    # Declared nullable, the same program runs and its columns say so.
    for item in spec["output"]["fields"][1:]:
        item["nullable"] = True
    result = run(spec, sources)
    assert [record["allocation"] for record in result["records"]] == ["A1", None, None]
    assert [column["nullable"] for column in result["columns"]] == [False, True, True]


# --- A business rule the sources do not define --------------------------------------------

RULE = {"name": "valuation of accepted goods", "reason": "No source states a price basis.", "fields": ["value"]}


def _valued(rules=(RULE,)):
    return program(
        ["g"], [{"id": "f", "op": "filter", "input": "g", "predicate": True}], "f",
        field("item", "g.item"), field("value", expression={"value": None}, nullable=True), rules=list(rules),
    )


def test_a_program_states_a_rule_the_sources_do_not_define_and_computes_the_rest():
    result = run(_valued(), {"g": b"item\nwidget\ngear\n"})
    assert result["records"] == [{"item": "widget", "value": None}, {"item": "gear", "value": None}]
    assert result["rules_not_defined"] == [RULE] and result["coverage"]["rules_not_defined"] == [RULE]
    native = importlib.import_module("functions_orchestration_native_results")
    observation = native._calculation_observation(result["coverage"])
    assert observation == {
        "code": RULES_NOT_DEFINED_OBSERVATION, "records_returned": 2,
        "rules_not_defined": [{"rule": RULE["name"], "reason": RULE["reason"], "fields": ["value"]}],
    }
    assert native._result_profile(result)["rules_not_defined"] == [RULE]
    executor = importlib.import_module("functions_orchestration_executor")
    assert RULES_NOT_DEFINED_OBSERVATION in CALCULATION_OBSERVATION_CODES
    assert RULES_NOT_DEFINED_OBSERVATION in executor._recorded_observation_codes()


def test_a_stated_rule_names_fields_the_output_writes_and_leaves_empty():
    found = relational_program_findings(_valued([{**RULE, "fields": ["value", "item", "price"]}]))
    assert [(error.code, error.detail["check"]) for error in found] == [("relational_spec_invalid", "rule_fields")]
    assert found[0].feedback["fields_the_output_does_not_write"] == ["price"]
    assert found[0].feedback["fields_declared_nullable_false"] == ["item"]


def _statement(name, missing="rule"):
    return {"cannot_be_written": {"missing": missing, "name": name, "reason": "No source states it."}}


def test_an_author_stating_a_missing_rule_is_given_the_program_part_and_then_taken_at_its_word():
    native = importlib.import_module("functions_orchestration_native_results")
    assert "rule" in native.STATEMENT_KINDS
    with pytest.raises(TabularRelationalError) as error:
        native._judge_author_statement(_statement("materiality threshold"), {"g": ["item"]}, [])
    error = error.value
    assert (error.code, error.detail) == (native.STATEMENT_REFUTED, {"check": "statement_rule_declarable"})
    assert error.feedback["rule"] == "materiality threshold"
    # 1.0.161: an author that holds no program is taken at its word the next time.
    assert error.feedback["statement_stands_when_made_again"] is True
    assert error.feedback["rules_not_defined"]["items"]["required"] == ["name", "reason", "fields"]
    assert error.feedback["last_program"] == {"written": False}
    told = [native._told({**native._safe_program_correction(error), "program": {}})]
    # The same rule, or another, after the author was given the program part, stands.
    for name in ("materiality threshold", "valuation of accepted goods"):
        assert native._judge_author_statement(_statement(name), {}, told) == {"missing": "rule", "name": name}
    # An author that holds a program is refused whatever the name (from 1.0.161; 1.0.88 for the same name).
    with pytest.raises(TabularRelationalError) as again:
        native._judge_author_statement(_statement("materiality threshold"), {}, told, last_program={"steps": []})
    assert again.value.detail == {"check": "statement_rule_declarable"}
    assert again.value.feedback["statement_made_again"] is True
    assert again.value.feedback["statement_stands_when_made_again"] is False


def test_a_standing_missing_rule_is_its_own_outcome_and_is_not_retried():
    native = importlib.import_module("functions_orchestration_native_results")
    schema = importlib.import_module("functions_orchestration_schema")
    stated = TabularRelationalError(native.PROGRAM_NOT_EXPRESSIBLE, detail={"check": "author_statement"}, feedback={
        "author_reason": "No source states it.", "missing": "rule", "name": "materiality threshold",
    })
    failure = native._failure({"step_id": "calculate"}, stated, "execution")["failure"]
    assert failure["calculation_cause"] == "calculation_rule_undefined"
    assert "calculation_revisable" not in failure
    saved = schema.safe_failure(failure)
    assert saved["code"] == "calculation_rule_undefined"
    assert saved["message"] == schema.FAILURE_MESSAGES["calculation_rule_undefined"]
    assert schema.failure_repeats_on_retry(saved) is True
    assert "calculation_rule_undefined" in schema.CALCULATION_CAUSES
    # Any other standing statement is still a program that could not be written.
    other = TabularRelationalError(native.PROGRAM_NOT_EXPRESSIBLE, detail={"check": "author_statement"}, feedback={
        "author_reason": "No.", "missing": "operation", "name": "fuzzy match",
    })
    assert native._failure({"step_id": "calculate"}, other, "execution")["failure"]["calculation_cause"] == (
        "calculation_program_invalid"
    )


def test_findings_of_the_added_operations_go_back_to_the_author():
    native = importlib.import_module("functions_orchestration_native_results")
    errors = [
        refused(program(["t"], [{"id": "s", "op": "sort", "input": "t", "order_by": [order("t.amt")]}], "s",
                        field("id", "t.id")), {"t": b"id,amt\n1,ten\n"}),
        refused(_pivot(undeclared_values="error"), {"s": SALES}),
        refused(*_sequential(tickets=b"ticket,accepted\nT1,25\nT1,5\n")),
        refused(_chain(), {"d": b"doc,replaces,status,effective\nR1,,approved,2025-01-01\nR1,,draft,2025-01-01\n"}),
        refused(program(["e", "a"], [{"id": "j", "op": "join", "left": "e", "right": "a", "how": "left",
                                      "cardinality": "one_to_one", "on": [{"left": "e.id", "right": "a.id"}]}],
                        "j", field("x", "a.id")), {"e": b"id\n1\n2\n", "a": b"id\n1\n"}),
        relational_program_findings(_valued([{**RULE, "fields": ["price"]}]))[0],
    ]
    wide = program(["w"], [{"id": "s", "op": "sort", "input": "w", "order_by": [order("w.c0")]}], "s",
                   *[field(f"f{index}", "w.c0") for index in range(200)], carry=["w"])
    errors.append(relational_program_findings(wide, headers={"w": [f"c{index}" for index in range(301)]})[0])
    long = ["c000"] + [f"c{index:03d}" + "x" * 96 for index in range(1, 400)]
    errors.append(relational_program_findings(_carrying(long), headers={"w": long})[0])
    errors.append(relational_program_findings(_carrying(["c000", chr(0x540D) * 85]),
                                              headers={"w": ["c000", chr(0x540D) * 85]})[0])
    for error in errors:
        correction = native._safe_program_correction(error)
        assert correction is not None, error.code
        assert correction["category"] == error.code


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
