#!/usr/bin/env python3
# test_orchestration_calculation_stack_dates_readings.py
"""
Functional test for stacking same-shaped tables, declared date formats and enforced column readings.
Version: 1.0.11
Implemented in: 1.0.11

This test ensures that a calculation can append tables that hold the same columns into one
dataset and keep which input each row came from, and that inputs whose columns differ are a
finding naming them and the columns each lacks or reads differently. It ensures that a dataset
may declare a column's date format from a closed set of elements, that the engine reads that
column under the format everywhere it reads a date, that a cell the format does not read is a
finding with the column, the format and the counts, and that the preparation reports which
formats read every cell without choosing one. It ensures that a reading a program declares for
a column (a decimal comma, a measure's value_type or its default, a comparison's value_type)
that contradicts how the column reads is a finding with the column and both readings, while a
column that reads correctly either way stays the program's to declare. Each new finding goes
back to its author with detail, and its codes and counts reach the log as values.
"""

import importlib
import os
import sys

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from functions_tabular_date_formats import (  # noqa: E402
    CANDIDATE_DATE_FORMATS, DATE_FORMAT_ELEMENTS, DATE_FORMAT_GRAMMAR, DATE_FORMAT_SEPARATORS,
    DateFormatError, compile_date_format, date_formats_reading_every_cell, read_date_with_format,
)
from functions_tabular_merge import (  # noqa: E402
    TabularMergeLimits, TabularMergeSource, prepare_tabular_source_context, read_tabular_source_records,
)
from functions_tabular_relational import (  # noqa: E402
    RELATIONAL_COLUMN_RULES, RELATIONAL_EXPRESSION_GRAMMAR, RELATIONAL_VERSION_V2, V2_OPERATIONS,
    TabularRelationalError, calculate_relational_sources, native_error_diagnostics,
    relational_operation_names, relational_program_findings, relational_spec_schema, with_operation_version,
)
from functions_tabular_transformations import TabularTransformationEvaluationError  # noqa: E402


def _field(name, source=None, *, expression=None, value_type="string", nullable=True):
    return {
        "name": name, "type": value_type, "nullable": nullable,
        "expression": {"source": source} if expression is None else expression,
    }


def _transform(*fields):
    return {"version": "tabular-transform-v2", "fields": list(fields)}


def _run(spec, sources, *, findings=None):
    limits = TabularMergeLimits()
    data = {}
    for selected in spec["datasets"]:
        raw = sources[selected["document_id"]]
        source = TabularMergeSource(selected["document_id"], "source.csv", lambda raw=raw: raw)
        data[selected["alias"]] = lambda source=source: read_tabular_source_records(source, limits=limits)
    return calculate_relational_sources(spec, data, limits=limits, findings=findings)


def _raised(spec, sources, kind=TabularRelationalError):
    with pytest.raises(kind) as error:
        _run(spec, sources)
    return error.value


# --- Stacking same-shaped tables --------------------------------------------------------------

Q1 = b"Date,Region,Amount\n2026-01-15,East,10.50\n2026-02-20,West,4\n"
# The same columns in another order: a stack matches them by name.
Q2 = b"Amount,Date,Region\n7,2026-04-01,East\n1.25,2026-05-02,\n"


def _stack_spec(*steps, result="year", output=None, datasets=None):
    return {
        "version": RELATIONAL_VERSION_V2,
        "datasets": datasets or [{"alias": "q1", "document_id": "q1"}, {"alias": "q2", "document_id": "q2"}],
        "steps": [{"id": "year", "op": "stack", "inputs": ["q1", "q2"], "name": "quarter"}, *steps],
        "result": result,
        "output": output or _transform(
            _field("quarter", "year.quarter"), _field("date", "year.Date"),
            _field("region", "year.Region"), _field("amount", "year.Amount"),
        ),
    }


def test_a_stack_appends_tables_with_the_same_columns_and_keeps_each_rows_input():
    print("Testing a stack of two tables...")
    calculated = _run(_stack_spec(), {"q1": Q1, "q2": Q2})
    assert calculated["records"] == [
        {"quarter": "q1", "date": "2026-01-15", "region": "East", "amount": "10.50"},
        {"quarter": "q1", "date": "2026-02-20", "region": "West", "amount": "4"},
        {"quarter": "q2", "date": "2026-04-01", "region": "East", "amount": "7"},
        {"quarter": "q2", "date": "2026-05-02", "region": "", "amount": "1.25"},
    ]
    # Each row keeps the lineage of the table it came from.
    assert [item["sources"][0]["dataset"] for item in calculated["lineage"]] == ["q1", "q1", "q2", "q2"]
    step = calculated["coverage"]["steps"][0]
    assert step == {
        "step_id": "year", "operation": "stack", "row_count": 4, "rows_from_each_input": {"q1": 2, "q2": 2},
    }
    # Its author reads the rows from each input when it reviews the result.
    native = importlib.import_module("functions_orchestration_native_results")
    profile = native._result_profile(calculated)
    assert profile["rows_after_each_step"][0]["rows_from_each_input"] == {"q1": 2, "q2": 2}
    # Later steps read the stacked columns by the step's own name.
    totals = _run(_stack_spec({
        "id": "totals", "op": "aggregate", "input": "year", "by": [{"name": "quarter", "column": "year.quarter"}],
        "measures": [{"name": "amount", "operation": "sum", "column": "year.Amount"}],
    }, result="totals", output=_transform(_field("quarter", "totals.quarter"), _field("amount", "totals.amount"))),
        {"q1": Q1, "q2": Q2})
    assert totals["records"] == [{"quarter": "q1", "amount": "14.50"}, {"quarter": "q2", "amount": "8.25"}]
    print("Test passed!")


def test_a_stack_reads_steps_as_well_as_datasets_and_is_a_second_format_operation():
    print("Testing a stack over a step...")
    spec = _stack_spec()
    spec["steps"] = [
        {"id": "east", "op": "filter", "input": "q1", "predicate": {
            "op": "eq", "left": {"source": "q1.Region"}, "right": "East",
        }},
        {"id": "year", "op": "stack", "inputs": ["east", "q2"], "name": "quarter"},
    ]
    calculated = _run(spec, {"q1": Q1, "q2": Q2})
    assert [record["quarter"] for record in calculated["records"]] == ["east", "q2", "q2"]
    assert "stack" in V2_OPERATIONS and "stack" in relational_operation_names()
    program, _authored = with_operation_version({**spec, "version": "tabular-relate-v1"})
    assert program["version"] == RELATIONAL_VERSION_V2
    stacking = next(
        item for item in relational_spec_schema()["properties"]["steps"]["items"]["oneOf"]
        if item["properties"]["op"]["const"] == "stack"
    )
    assert stacking["required"] == ["id", "op", "inputs", "name"]
    assert stacking["properties"]["inputs"]["minItems"] == 2
    for phrase in ("A stack step appends", "stepid.name, which holds the input", "number, date and boolean"):
        assert phrase in RELATIONAL_COLUMN_RULES
    print("Test passed!")


def test_the_author_cannot_say_the_stack_operation_is_missing():
    """1.0.2 checks an author's statement against the schema's operations: stack is one."""
    print("Testing the author's statement against the stack operation...")
    native = importlib.import_module("functions_orchestration_native_results")
    with pytest.raises(TabularRelationalError) as refuted:
        native._judge_author_statement(
            {"cannot_be_written": {"missing": "operation", "name": "stack", "reason": "No way to append."}}, {}, [],
        )
    assert refuted.value.detail["check"] == "statement_operation_exists"
    assert "stack" in refuted.value.feedback["operations"]
    print("Test passed!")


def test_inputs_whose_columns_differ_are_one_finding_that_names_them_before_any_file_is_read():
    print("Testing stack inputs that lack columns or repeat names...")
    spec = _stack_spec()
    findings = relational_program_findings(spec, headers={
        "q1": ["Date", "Region", "Amount"], "q2": ["Date", "Amount"],
    })
    assert [(item.code, item.detail["check"], item.detail["category"]) for item in findings] == [
        ("relational_columns_differ", "stack_columns", "lacks_columns"),
    ]
    finding = findings[0]
    assert (finding.detail["step_index"], finding.detail["step_op"]) == (0, "stack")
    assert (finding.detail["missing_count"], finding.detail["value_count"]) == (1, 2)
    assert finding.feedback["inputs_that_differ"] == [{"input": "q2", "lacks": ["Region"]}]
    assert finding.feedback["inputs_that_do_not_differ"] == ["q1"]
    assert finding.feedback["columns_every_input_has"] == ["Date", "Amount"]
    # A source column named like a data column, and an input that holds one name twice.
    taken = _stack_spec()
    taken["steps"][0]["name"] = "Region"
    assert relational_program_findings(taken, headers={
        "q1": ["Date", "Region", "Amount"], "q2": ["Date", "Region", "Amount"],
    })[0].feedback["inputs_that_differ"][0]["holds_a_column_named_like_the_source_column"] == "Region"
    paired = {
        "version": RELATIONAL_VERSION_V2,
        "datasets": [
            {"alias": "a", "document_id": "a"}, {"alias": "b", "document_id": "b"}, {"alias": "c", "document_id": "c"},
        ],
        "steps": [
            {"id": "both", "op": "join", "left": "a", "right": "b", "how": "inner", "cardinality": "one_to_one",
             "on": [{"left": "a.Key", "right": "b.Key2"}]},
            {"id": "all", "op": "stack", "inputs": ["both", "c"], "name": "origin"},
        ],
        "result": "all", "output": _transform(_field("key", "all.Key")),
    }
    found = relational_program_findings(paired, headers={
        "a": ["Key", "Amount"], "b": ["Key2", "Amount"], "c": ["Key", "Key2", "Amount"],
    })
    assert found[0].detail["category"] == "names_repeat"
    assert found[0].feedback["inputs_that_differ"][0]["names_held_more_than_once"] == ["Amount"]
    print("Test passed!")


def test_a_column_two_inputs_read_as_different_kinds_is_a_finding_and_text_stacks_with_any():
    print("Testing stack inputs that read a column differently...")
    dated = b"Date,Region,Amount\n2026-04-01,East,2026-01-01\n"
    finding = _raised(_stack_spec(), {"q1": Q1, "q2": dated})
    assert (finding.code, finding.detail["category"]) == ("relational_columns_differ", "reads_differently")
    assert finding.feedback["inputs_that_differ"] == [
        {"input": "q1", "reads_differently": [{"column": "Amount", "reads_as": "number"}]},
        {"input": "q2", "reads_differently": [{"column": "Amount", "reads_as": "date"}]},
    ]
    # A code written with digits in one table and with letters in another is one column.
    coded = _run(_stack_spec(), {
        "q1": b"Date,Region,Amount\n2026-01-15,A1,1\n", "q2": b"Date,Region,Amount\n2026-04-01,22,2\n",
    })
    assert [record["region"] for record in coded["records"]] == ["A1", "22"]
    print("Test passed!")


# --- Declared date formats --------------------------------------------------------------------

def test_a_date_format_is_built_from_a_closed_set_of_elements():
    print("Testing the date format grammar...")
    for text, elements, has_time in (
        ("MM/DD/YYYY", ("MM", "DD", "YYYY"), False),
        ("D MMM YYYY h:mm A", ("D", "MMM", "YYYY", "h", "mm", "A"), True),
        ("YYYYMMDD", ("YYYY", "MM", "DD"), False),
        ("DD.MM.YYYY HH:mm:ss", ("DD", "MM", "YYYY", "HH", "mm", "ss"), True),
        ("MMMM D, YYYY", ("MMMM", "D", "YYYY"), False),
    ):
        compiled = compile_date_format(text)
        assert (compiled.elements, compiled.has_time) == (elements, has_time)
    for text, rule in (
        ("YYYYMD", "elements_adjacent"), ("DD/MM/YY", "unknown_character"), ("MM/DD", "date_part_missing"),
        ("MM/DD/YYYY/MM", "element_repeated"), ("MM/DD/YYYY HH", "time_incomplete"),
        ("MM/DD/YYYY H:mm A", "meridiem_mismatch"), ("MM/DD/YYYY h:mm", "meridiem_mismatch"),
        ("MM/DD/YYYY mm:HH", "time_out_of_order"), ("", "format_length"),
    ):
        with pytest.raises(DateFormatError) as refused:
            compile_date_format(text)
        assert refused.value.rule == rule, text
    assert all(name in DATE_FORMAT_GRAMMAR for name in DATE_FORMAT_ELEMENTS)
    assert all(mark in DATE_FORMAT_GRAMMAR for mark in DATE_FORMAT_SEPARATORS if mark != " ")
    selector = relational_spec_schema()["properties"]["datasets"]["items"]["properties"]
    assert DATE_FORMAT_GRAMMAR in selector["date_formats"]["description"]
    assert "column_values[].date_formats" in RELATIONAL_EXPRESSION_GRAMMAR
    print("Test passed!")


def test_a_cell_is_read_only_as_its_format_writes_it():
    print("Testing cells read under a format...")
    twelve = compile_date_format("D MMM YYYY h:mm A")
    assert read_date_with_format("15 Mar 2026 2:30 PM", twelve).isoformat() == "2026-03-15T14:30:00"
    assert read_date_with_format("15 mar 2026 12:05 am", twelve).isoformat() == "2026-03-15T00:05:00"
    assert read_date_with_format("15 Mar 2026 12:05 PM", twelve).isoformat() == "2026-03-15T12:05:00"
    for unread in ("31 Feb 2026 1:00 PM", "15 March 2026 2:30 PM", "15 Mar 2026 13:00 PM", "2026-03-15"):
        assert read_date_with_format(unread, twelve) is None, unread
    assert read_date_with_format("March 5, 2026", compile_date_format("MMMM D, YYYY")).isoformat() == "2026-03-05"
    assert read_date_with_format("20260115", compile_date_format("YYYYMMDD")).isoformat() == "2026-01-15"
    print("Test passed!")


def test_the_formats_that_read_every_cell_are_reported_and_none_is_chosen():
    print("Testing the candidate formats...")
    assert date_formats_reading_every_cell(["03/15/2026", "12/01/2026", "", None]) == ["MM/DD/YYYY"]
    # Every cell reads both ways: both are reported and the program declares one.
    assert date_formats_reading_every_cell(["01/02/2026", "03/04/2026"]) == ["MM/DD/YYYY", "DD/MM/YYYY"]
    assert date_formats_reading_every_cell(["1/2/2026", "11/12/2026"]) == ["M/D/YYYY", "D/M/YYYY"]
    assert date_formats_reading_every_cell(["15-Mar-2026", "01-Jan-2026"]) == ["DD-MMM-YYYY"]
    assert date_formats_reading_every_cell(["March 5, 2026", "May 12, 2026"]) == ["MMMM D, YYYY"]
    assert date_formats_reading_every_cell(["3/15/2026 2:30 PM", "3/16/2026 11:05 AM"]) == ["M/DD/YYYY h:mm A"]
    assert date_formats_reading_every_cell(["20260115", "20261231"]) == ["YYYYMMDD"]
    assert date_formats_reading_every_cell(["12.5", "13"]) == []
    assert date_formats_reading_every_cell(["03/15/2026", "soon"]) == []
    assert date_formats_reading_every_cell(["", None]) == []
    # Every candidate is a format the grammar accepts.
    assert all(compile_date_format(text) for text in CANDIDATE_DATE_FORMATS)
    print("Test passed!")


def test_the_preparation_reports_date_formats_as_it_reports_the_decimal_mark():
    print("Testing the preparation's date formats...")
    content = (
        b"Placed,Ambiguous,Iso,Amount,Stamp\n"
        b"03/15/2026 2:30 PM,01/02/2026,2026-01-01,12.5,20260115\n"
        b"03/16/2026 11:05 AM,03/04/2026,2026-01-02,13,20261231\n"
    )
    source = TabularMergeSource("doc", "source.csv", lambda: content)
    prepared = prepare_tabular_source_context(source, {"alias": "t", "document_id": "doc"})
    columns = {item["column"]: item for item in prepared["column_values"]}
    assert columns["Placed"]["date_formats"] == ["MM/DD/YYYY h:mm A"]
    assert columns["Ambiguous"]["date_formats"] == ["MM/DD/YYYY", "DD/MM/YYYY"]
    assert columns["Stamp"]["date_formats"] == ["YYYYMMDD"]
    # A column of ISO 8601 dates needs no format, and a column of numbers has none.
    assert "date_formats" not in columns["Iso"] and columns["Iso"]["reads_as"] == "date"
    assert "date_formats" not in columns["Amount"]
    print("Test passed!")


ORDERS_DECLARED = (
    b"order,customer,placed,due,amount\n"
    b"o1,c1,03/15/2026 2:30 PM,03/20/2026,10.50\n"
    b"o2,c1,03/16/2026 9:05 AM,03/18/2026,4\n"
    b"o3,c2,03/14/2026 11:59 PM,04/01/2026,7.25\n"
)
ORDERS_ISO = (
    b"order,customer,placed,due,amount\n"
    b"o1,c1,2026-03-15T14:30:00,2026-03-20,10.50\n"
    b"o2,c1,2026-03-16T09:05:00,2026-03-18,4\n"
    b"o3,c2,2026-03-14T23:59:00,2026-04-01,7.25\n"
)
RATES_DECLARED = b"customer,start,end,rate\nc1,01.03.2026,31.03.2026,0.1\nc2,01.03.2026,,0.2\n"
RATES_ISO = b"customer,start,end,rate\nc1,2026-03-01,2026-03-31,0.1\nc2,2026-03-01,,0.2\n"


def _orders_program(declared):
    orders = {"alias": "orders", "document_id": "orders"}
    rates = {"alias": "rates", "document_id": "rates"}
    if declared:
        orders["date_formats"] = [
            {"column": "placed", "format": "MM/DD/YYYY h:mm A"}, {"column": "due", "format": "MM/DD/YYYY"},
        ]
        rates["date_formats"] = [
            {"column": "start", "format": "DD.MM.YYYY"}, {"column": "end", "format": "DD.MM.YYYY"},
        ]
    return {
        "version": RELATIONAL_VERSION_V2, "datasets": [orders, rates],
        "steps": [
            {"id": "rated", "op": "join", "left": "orders", "right": "rates", "how": "left",
             "cardinality": "many_to_one", "on": [{"left": "orders.customer", "right": "rates.customer"}],
             "effective": {"value": "orders.placed", "start": "rates.start", "end": "rates.end",
                           "end_inclusive": True}},
            {"id": "open", "op": "filter", "input": "rated", "predicate": {
                "op": "gte", "left": {"source": "orders.due"}, "right": "2026-03-19", "value_type": "date",
            }},
            {"id": "timed", "op": "derive", "input": "open", "transform": _transform(
                _field("days", expression={
                    "op": "date_diff", "start": {"source": "orders.placed"}, "end": {"source": "orders.due"},
                    "unit": "days",
                }, value_type="integer"),
                _field("follow_up", expression={
                    "op": "date_add", "value": {"source": "orders.placed"}, "amount": 1, "unit": "days",
                }),
                _field("evening", expression={
                    "op": "gte", "left": {"source": "orders.placed"}, "right": "2026-03-14T18:00:00",
                    "value_type": "datetime",
                }, value_type="boolean"),
            )},
            {"id": "running", "op": "cumulative_sum", "input": "timed", "partition_by": [],
             "order_by": "orders.placed", "value": "orders.amount", "include_when": {"value": True},
             "frame": "unbounded_preceding_through_date_peers"},
        ],
        "result": "running",
        "output": _transform(
            _field("order", "orders.order"), _field("rate", "rates.rate"),
            _field("days", "timed.days", value_type="integer"),
            _field("follow_up", "timed.follow_up"), _field("evening", "timed.evening", value_type="boolean"),
            _field("running", "running.cumulative_value"),
        ),
    }


def test_a_declared_format_is_read_everywhere_a_date_is_read():
    """Effective-date joins, comparisons, date_diff, date_add, measures and running totals."""
    print("Testing a declared date format against the same program over ISO 8601 dates...")
    declared = _run(_orders_program(True), {"orders": ORDERS_DECLARED, "rates": RATES_DECLARED})
    iso = _run(_orders_program(False), {"orders": ORDERS_ISO, "rates": RATES_ISO})
    assert declared["records"] == iso["records"]
    assert declared["records"] == [
        {"order": "o1", "rate": "0.1", "days": 5, "follow_up": "2026-03-16T14:30:00", "evening": True,
         "running": "17.75"},
        {"order": "o3", "rate": "0.2", "days": 18, "follow_up": "2026-03-15T23:59:00", "evening": True,
         "running": "7.25"},
    ]
    sources = declared["coverage"]["sources"]
    assert sources[0]["date_formats"] == [
        {"column": "placed", "format": "MM/DD/YYYY h:mm A"}, {"column": "due", "format": "MM/DD/YYYY"},
    ]
    # Minimum and maximum measures read the declared column as dates.
    measured = {
        "version": "tabular-relate-v1",
        "datasets": [{"alias": "orders", "document_id": "orders", "date_formats": [
            {"column": "placed", "format": "MM/DD/YYYY h:mm A"}, {"column": "due", "format": "MM/DD/YYYY"},
        ]}],
        "steps": [{"id": "span", "op": "aggregate", "input": "orders", "by": [], "measures": [
            {"name": "first", "operation": "min", "column": "orders.placed", "value_type": "datetime"},
            {"name": "last_due", "operation": "max", "column": "orders.due", "value_type": "date"},
        ]}],
        "result": "span",
        "output": _transform(_field("first", "span.first"), _field("last_due", "span.last_due")),
    }
    assert _run(measured, {"orders": ORDERS_DECLARED})["records"] == [
        {"first": "2026-03-14T23:59:00", "last_due": "2026-04-01"},
    ]
    print("Test passed!")


def test_a_cell_the_declared_format_does_not_read_is_a_finding_with_the_column_the_format_and_counts():
    print("Testing a cell the declared format does not read...")
    content = b"order,placed\no1,03/15/2026\no2,2026-03-16\no3,\no4,16/03/2026\n"
    spec = {
        "version": "tabular-relate-v1",
        "datasets": [{"alias": "orders", "document_id": "orders", "date_formats": [
            {"column": "placed", "format": "MM/DD/YYYY"},
        ]}],
        "steps": [{"id": "kept", "op": "filter", "input": "orders", "predicate": {"value": True}}],
        "result": "kept", "output": _transform(_field("order", "orders.order")),
    }
    finding = _raised(spec, {"orders": content})
    assert finding.code == "relational_date_format_unread"
    assert finding.detail == {
        "check": "date_format", "role": "date_format_column", "category": "declared_date_format",
        "missing_count": 1, "value_index": 1, "unreadable_value_count": 2, "value_count": 4,
    }
    told = finding.feedback["columns_whose_cells_the_declared_format_does_not_read"]
    assert told == [{
        "column": "placed", "format": "MM/DD/YYYY", "rows": 4, "filled_cells": 3, "cells_not_read": 2,
        "empty_cells": 1, "kinds_of_the_cells_not_read": {"date_text": 1, "text": 1}, "reads_as": "text",
        "formats_that_read_every_cell": [],
    }]
    assert finding.feedback["a_date_format_is"] == DATE_FORMAT_GRAMMAR
    # No cell is carried in what is logged.
    assert "03/15" not in repr(finding.detail) and "2026" not in repr(native_error_diagnostics(finding))
    print("Test passed!")


def test_a_declared_format_the_grammar_refuses_or_a_column_declared_twice_is_a_program_finding():
    print("Testing declared formats the program check refuses...")
    spec = {
        "version": "tabular-relate-v1",
        "datasets": [{
            "alias": "orders", "document_id": "orders", "comma_decimal_columns": ["amount"],
            "date_formats": [
                {"column": "placed", "format": "MM/DD/YY"}, {"column": "placed", "format": "MM/DD/YYYY"},
                {"column": "amount", "format": "YYYYMMDD"},
            ],
        }],
        "steps": [{"id": "kept", "op": "filter", "input": "orders", "predicate": {"value": True}}],
        "result": "kept", "output": _transform(_field("order", "orders.order")),
    }
    findings = relational_program_findings(spec)
    assert [(item.code, item.detail["check"]) for item in findings] == [
        ("relational_spec_invalid", "date_format_column_repeated"),
        ("relational_spec_invalid", "date_format_comma_decimal"),
        ("relational_spec_invalid", "date_format"),
    ]
    assert findings[0].feedback["columns_declared_more_than_once"] == ["placed"]
    assert findings[1].feedback["columns_declared_both_ways"] == ["amount"]
    assert findings[2].detail["category"] == "unknown_character"
    assert findings[2].feedback["format"] == "MM/DD/YY"
    assert findings[2].feedback["elements"] == list(DATE_FORMAT_ELEMENTS)
    # A declared column the table does not hold is named, as a declared comma column is.
    missing = {
        "version": "tabular-relate-v1",
        "datasets": [{"alias": "orders", "document_id": "orders", "date_formats": [
            {"column": "shipped", "format": "MM/DD/YYYY"},
        ]}],
        "steps": [{"id": "kept", "op": "filter", "input": "orders", "predicate": {"value": True}}],
        "result": "kept", "output": _transform(_field("order", "orders.order")),
    }
    finding = _raised(missing, {"orders": b"order,placed\no1,03/15/2026\n"})
    assert (finding.code, finding.detail["role"]) == ("relational_column_missing", "date_format_column")
    assert finding.feedback["missing_columns"] == ["orders.shipped"]
    print("Test passed!")


# --- A column's reading enforced --------------------------------------------------------------

def _filter_spec(predicate, datasets=None):
    return {
        "version": "tabular-relate-v1",
        "datasets": datasets or [{"alias": "t", "document_id": "t"}],
        "steps": [{"id": "kept", "op": "filter", "input": "t", "predicate": predicate}],
        "result": "kept", "output": _transform(_field("when", "t.When")),
    }


def test_a_declared_reading_that_contradicts_the_column_is_a_finding_with_both_readings():
    print("Testing a comparison that reads a column another way...")
    content = b"When,Amount\n01/03/2026,1\n01/05/2026,2\n"
    spec = _filter_spec({"op": "gte", "left": {"source": "t.When"}, "right": "2026-01-04", "value_type": "date"})
    finding = _raised(spec, {"t": content})
    assert finding.code == "relational_reading_contradicted"
    assert finding.detail == {
        "check": "declared_reading", "step_op": "filter", "step_index": 0, "role": "filter_predicate",
        "category": "text", "expected_type": "date", "missing_count": 1, "value_count": 2,
        "unreadable_value_count": 2,
    }
    told = finding.feedback["declarations_that_contradict_the_column_reading"]
    assert told == [{
        "column": "t.When", "declared_reading": "date", "declared_by": {"part": "predicate", "operation": "gte"},
        "established_reading": {"reads_as": "text", "cells": {"text": 2}},
        "filled_cells": 2, "cells_the_declared_reading_reads": 0,
        "date_formats_that_read_every_cell": ["MM/DD/YYYY", "DD/MM/YYYY"],
        "declare_a_format_in": {"dataset": "t", "column": "When"},
    }]
    # Declaring the format the table uses makes the same comparison read the column.
    declared = _filter_spec(spec["steps"][0]["predicate"], [{"alias": "t", "document_id": "t", "date_formats": [
        {"column": "When", "format": "MM/DD/YYYY"},
    ]}])
    assert _run(declared, {"t": content})["records"] == [{"when": "2026-01-05"}]
    # A number read as a date, and a date read as a number, in a derived field.
    derived = {
        "version": "tabular-relate-v1", "datasets": [{"alias": "t", "document_id": "t"}],
        "steps": [{"id": "d", "op": "derive", "input": "t", "transform": _transform(_field("big", expression={
            "op": "gt", "left": {"source": "t.When"}, "right": 5, "value_type": "number",
        }, value_type="boolean"))}],
        "result": "d", "output": _transform(_field("big", "d.big", value_type="boolean")),
    }
    finding = _raised(derived, {"t": b"When\n2026-01-03\n2026-01-05\n"})
    assert (finding.detail["role"], finding.detail["category"], finding.detail["field_index"]) == (
        "derive_expression", "date", 0,
    )
    assert finding.feedback["declarations_that_contradict_the_column_reading"][0]["declared_by"] == {
        "field": "big", "operation": "gt",
    }
    print("Test passed!")


def test_a_column_that_reads_correctly_either_way_stays_the_programs_to_declare():
    print("Testing a column that reads correctly either way...")
    spec = {
        "version": "tabular-relate-v1", "datasets": [{"alias": "t", "document_id": "t"}],
        "steps": [{"id": "g", "op": "aggregate", "input": "t", "by": [], "measures": [
            {"name": "latest", "operation": "max", "column": "t.When", "value_type": "date"},
            {"name": "highest", "operation": "max", "column": "t.When"},
        ]}],
        "result": "g", "output": _transform(_field("latest", "g.latest"), _field("highest", "g.highest")),
    }
    # The cells write numbers, and every one of them also reads as a date.
    assert _run(spec, {"t": b"When\n20260101\n20260105\n"})["records"] == [
        {"latest": "2026-01-05", "highest": "20260105"},
    ]
    # A column with no one reading (a stray cell) has nothing to contradict: the cell is the
    # measure's own finding, with its kind, as before.
    with pytest.raises(TabularTransformationEvaluationError) as stopped:
        _run(spec, {"t": b"When\n20260101\nsoon\n"})
    assert stopped.value.detail["role"] == "aggregate_measure"
    print("Test passed!")


def test_an_output_comparison_and_a_cumulative_condition_are_declarations_too():
    print("Testing declared readings in the output and a running total's condition...")
    output = {
        "version": "tabular-relate-v1", "datasets": [{"alias": "t", "document_id": "t"}],
        "steps": [{"id": "kept", "op": "filter", "input": "t", "predicate": {"value": True}}],
        "result": "kept", "output": _transform(_field("late", expression={
            "op": "gt", "left": {"source": "t.Due"}, "right": 3, "value_type": "number",
        }, value_type="boolean")),
    }
    finding = _raised(output, {"t": b"Due,Amount\n2026-01-03,1\n"})
    assert (finding.code, finding.detail["role"], finding.detail["step_op"]) == (
        "relational_reading_contradicted", "output_expression", "output",
    )
    running = {
        "version": RELATIONAL_VERSION_V2, "datasets": [{"alias": "t", "document_id": "t"}],
        "steps": [{"id": "r", "op": "cumulative_sum", "input": "t", "partition_by": [], "order_by": "t.Due",
                   "value": "t.Amount", "include_when": {
                       "op": "gt", "left": {"source": "t.Label"}, "right": 0, "value_type": "number"},
                   "frame": "unbounded_preceding_through_date_peers"}],
        "result": "r", "output": _transform(_field("total", "r.cumulative_value")),
    }
    finding = _raised(running, {"t": b"Due,Amount,Label\n2026-01-03,1,high\n"})
    assert (finding.detail["role"], finding.detail["category"]) == ("cumulative_include", "text")
    print("Test passed!")


# --- Every new finding goes back with detail and reaches the log as values ---------------------

def _new_findings():
    findings = [
        relational_program_findings(_stack_spec(), headers={"q1": ["Date", "Region", "Amount"], "q2": ["Date"]})[0],
        _raised(_stack_spec(), {"q1": Q1, "q2": b"Date,Region,Amount\n2026-04-01,East,2026-01-01\n"}),
        _raised({
            "version": "tabular-relate-v1",
            "datasets": [{"alias": "t", "document_id": "t", "date_formats": [{"column": "When", "format": "MM/DD/YYYY"}]}],
            "steps": [{"id": "kept", "op": "filter", "input": "t", "predicate": {"value": True}}],
            "result": "kept", "output": _transform(_field("when", "t.When")),
        }, {"t": b"When\n2026-01-03\n"}),
        _raised({
            "version": "tabular-relate-v1",
            "datasets": [{"alias": "t", "document_id": "t", "comma_decimal_columns": ["Amount"]}],
            "steps": [{"id": "kept", "op": "filter", "input": "t", "predicate": {"value": True}}],
            "result": "kept", "output": _transform(_field("amount", "t.Amount")),
        }, {"t": b'Amount\n"1,5"\n2.5\n'}),
        _raised(_filter_spec({"op": "lt", "left": {"source": "t.When"}, "right": 3, "value_type": "number"}),
                {"t": b"When\n2026-01-03\n"}),
        relational_program_findings({
            "version": "tabular-relate-v1",
            "datasets": [{"alias": "t", "document_id": "t", "date_formats": [{"column": "When", "format": "DD/MM"}]}],
            "steps": [{"id": "kept", "op": "filter", "input": "t", "predicate": {"value": True}}],
            "result": "kept", "output": _transform(_field("when", "t.When")),
        })[0],
    ]
    return findings


def test_every_new_finding_goes_back_to_its_author_with_detail():
    print("Testing that each new finding is returned with detail...")
    native = importlib.import_module("functions_orchestration_native_results")
    ledger = importlib.import_module("functions_orchestration_turn_ledger")
    findings = _new_findings()
    assert [(item.code, item.detail["check"]) for item in findings] == [
        ("relational_columns_differ", "stack_columns"), ("relational_columns_differ", "stack_columns"),
        ("relational_date_format_unread", "date_format"), ("relational_reading_contradicted", "declared_reading"),
        ("relational_reading_contradicted", "declared_reading"), ("relational_spec_invalid", "date_format"),
    ]
    for error in findings:
        correction = native._safe_program_correction(error)
        assert correction is not None, error.code
        assert ledger.finding_has_detail(correction) is True, error.code
        assert native._saved_correction_admissible(correction), error.code
        # A finding the author is given leaves the attempt revisable, with the program's own cause.
        failure = native._failure({"step_id": "calculate"}, error, "execution")["failure"]
        assert (failure["native_code"], failure["calculation_cause"], failure["calculation_revisable"]) == (
            "native_relational_invalid", "calculation_program_invalid", True,
        )
    print("Test passed!")


def test_the_new_findings_codes_and_counts_reach_the_log_as_values():
    """Item 73: a field reaches telemetry as its value, never as a length."""
    print("Testing the new findings' log fields...")
    telemetry = importlib.import_module("functions_appinsights")
    for error in _new_findings():
        diagnostics = native_error_diagnostics(error)
        extra = telemetry._build_logger_extra("A record.", {
            "correction_category": error.code, "correction_check": error.detail["check"],
            "execution_code": error.code, **diagnostics,
        })
        assert extra["sc_correction_category"] == error.code
        assert extra["sc_correction_check"] == error.detail["check"]
        assert extra["sc_execution_code"] == error.code
        for name, value in diagnostics.items():
            assert extra[f"sc_{name}"] == value, (error.code, name)
    print("Test passed!")


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
