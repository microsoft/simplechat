#!/usr/bin/env python3
# test_orchestration_run24_register_replays.py
"""
Functional test for the records declaration on run 23's and run 24's saved register plans.
Version: 1.0.232
Implemented in: 1.0.232

This test ensures that the register steps OIG-10 turn 3 and FAA-10 turn 2 saved (fixture
orchestration_run24_register_plans.json) get, under the declaration, the facts and counts the
fix doc states: run 24's OIG-10 register read only earlier answers, so it can only be
authored; run 23's read findings and reconciled records, so 27 rows is a difference for "all"
and admitted for "selected"; run 24's FAA-10 register listed the calculation's 2 records, and a
file of exactly those columns renders the calculation.
"""

import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from functions_orchestration_composition import records_enumeration_differences  # noqa: E402
from functions_orchestration_result_contracts import RecordColumn  # noqa: E402
from functions_orchestration_schema import PlanValidationError, _validate_records_enumerations  # noqa: E402

SAVED = json.loads((Path(__file__).parent / "fixtures" / "orchestration_run24_register_plans.json").read_text(
    encoding="utf-8",
))["cases"]


def _alias(source):
    return "saved_" + "".join(character if character.isalnum() else "_" for character in source)[:40]


def _plan(case, enumerates, *, input_columns=None, output_columns=None):
    """The saved register step and its csv render, with every input bound to its earlier result."""
    saved = SAVED[case]
    register = saved["register"]
    earlier = saved["earlier_results"]
    existing, inputs = {}, {}
    for name, source in register["inputs"].items():
        kind = earlier.get(source, {}).get("kind", "records-v1")
        existing[_alias(source)] = SimpleNamespace(
            kind=kind, columns=tuple(RecordColumn(column, "string") for column in (input_columns or {}).get(name, ())),
        )
        inputs[name] = {"binding": {
            "version": "orchestration-input-binding-v1", "step_id": None, "output_name": None,
            "existing_result": _alias(source),
        }, "allow_partial": False}
    columns = output_columns or [f"column_{index}" for index in range(register["column_count"])]
    step = {
        "step_id": register["step"], "capability_id": "compose", "enabled": True, "arguments": {},
        "inputs": inputs, "outputs": [{
            "name": register["output"], "kind": "records-v1", "enumerates": enumerates,
            "columns": [{"name": name, "value_type": "string", "nullable": False} for name in columns],
        }],
    }
    render = {
        "step_id": "render_register", "capability_id": "render_file", "enabled": True,
        "arguments": {"output_format": "csv", "profile": register["render_profile"], "file_name": "register.csv"},
        "inputs": {"source": {"binding": {
            "version": "orchestration-input-binding-v1", "step_id": register["step"],
            "output_name": register["output"], "existing_result": None,
        }, "allow_partial": False}},
        "outputs": [],
    }
    return [step, render], existing


def _count(case, enumerates):
    saved = SAVED[case]
    readers = {
        name: SimpleNamespace(reference=SimpleNamespace(
            item_count=saved["earlier_results"].get(source, {}).get("items", 0),
        ))
        for name, source in saved["register"]["inputs"].items()
    }
    spec = {"name": saved["register"]["output"], "kind": "records-v1", "enumerates": enumerates}
    rows = [{}] * saved["register"]["rows_written"]
    return records_enumeration_differences([spec], {spec["name"]: rows}, readers)


def test_oig10_run24_read_only_earlier_answers_so_it_is_authored():
    for name in SAVED["OIG-10 run 24"]["register"]["inputs"]:
        plan, existing = _plan("OIG-10 run 24", {"inputs": [name], "rows": "all"})
        with pytest.raises(PlanValidationError) as error:
            _validate_records_enumerations(plan, existing)
        assert error.value.rule == "records_enumeration_input_not_records"
        assert error.value.feedback["inputs_that_are_not_records"] == {name: "markdown-v1"}
    plan, existing = _plan("OIG-10 run 24", {"rows": "authored"})
    _validate_records_enumerations(plan, existing)
    assert _count("OIG-10 run 24", {"rows": "authored"}) == []


def test_oig10_run23_lists_rows_of_two_tables():
    tables = ["case_evidence", "reconciliation_records"]
    plan, existing = _plan("OIG-10 run 23", {"inputs": tables, "rows": "all"})
    _validate_records_enumerations(plan, existing)
    assert _count("OIG-10 run 23", {"inputs": tables, "rows": "all"}) == [{
        "output": "evidence_register_records", "inputs": tables, "rows": "all", "items_in": 53, "rows_out": 27,
    }]
    selected = {"inputs": tables, "rows": "selected", "condition": "Entries the case review relies on."}
    assert _count("OIG-10 run 23", selected) == []
    # The calculation's records alone hold 17 items: 27 rows cannot be all of them.
    assert _count("OIG-10 run 23", {"inputs": ["reconciliation_records"], "rows": "all"})[0]["items_in"] == 17


def test_faa10_run24_restates_the_calculation():
    assert _count("FAA-10 run 24", {"inputs": ["calculated_metrics"], "rows": "all"}) == []
    columns = [f"metric_{index}" for index in range(SAVED["FAA-10 run 24"]["register"]["column_count"])]
    plan, existing = _plan(
        "FAA-10 run 24", {"inputs": ["calculated_metrics"], "rows": "all"},
        input_columns={"calculated_metrics": columns}, output_columns=columns,
    )
    with pytest.raises(PlanValidationError) as error:
        _validate_records_enumerations(plan, existing)
    assert error.value.rule == "records_render_restates_its_input"
    assert error.value.feedback["with"] == {"profile": "exact_tabular_records_v1"}
    # With a column the calculation does not hold, the register adds to it and is admitted.
    plan, existing = _plan(
        "FAA-10 run 24", {"inputs": ["calculated_metrics"], "rows": "all"},
        input_columns={"calculated_metrics": columns}, output_columns=[*columns, "key_data_gaps"],
    )
    _validate_records_enumerations(plan, existing)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
