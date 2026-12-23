#!/usr/bin/env python3
# test_orchestration_run24_empty_columns_observation.py
"""
Functional test for a calculation whose result has columns no record holds a value in.
Version: 1.0.229
Implemented in: 1.0.229

This test ensures that such a result is stated where each reader looks: in the result review
its author reads, in the coverage the answer reads, in the step's observation and summary,
on the retained records' per-column counts, and in the earlier-result facts the next turn's
planner is given. The statement its author kept the result with is kept in the observation.

The replay runs run 24 TRE-14 turn 1's saved program (fixture
orchestration_run24_tre14_t1_saved_program.json) through the real engine over synthetic
tables of the columns it reads, 152 rows in all. On 1.0.217 the step said "Calculated and
retained 152 prepared records." and its observation named the rule but not that four of
its nine columns hold nothing.
"""

from copy import deepcopy
import json
import os
from pathlib import Path
import sys

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from functions_orchestration_checkpoints import CheckpointError, CheckpointStore  # noqa: E402
from functions_orchestration_native_results import (  # noqa: E402
    CALCULATION_OBSERVATION_MAX_CHARS, STATEMENT_AT_REVIEW_CHECK, _calculation_observation, _result_profile,
    _state_columns_without_a_value, _with_columns_without_a_value, columns_without_a_value,
)
from functions_orchestration_result_contracts import RecordColumn  # noqa: E402
from functions_orchestration_results import NamedOutput  # noqa: E402
from functions_orchestration_services import _result_detail  # noqa: E402
from functions_tabular_merge import TabularMergeLimits, TabularMergeSource, read_tabular_source_records  # noqa: E402
from functions_tabular_relational import (  # noqa: E402
    CALCULATION_OBSERVATION_CODES, COLUMNS_WITHOUT_A_VALUE_OBSERVATION, RULES_NOT_DEFINED_OBSERVATION,
    calculate_relational_sources,
)
from test_support.orchestration_results import ResultFixture, complete  # noqa: E402

FIXTURE = Path(__file__).parent / "fixtures" / "orchestration_run24_tre14_t1_saved_program.json"
EMPTY = ["exception_category", "monetary_magnitude_usd", "priority", "disposition"]


def _saved():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _tables(program, rows_per_table):
    """One synthetic CSV per dataset, with every column the saved program reads from it."""
    read = {}
    for step in program["steps"]:
        for field in (step.get("transform") or {}).get("fields") or ():
            source = field["expression"].get("source")
            if source:
                alias, column = source.split(".", 1)
                read.setdefault(alias, []).append(column)
    tables = {}
    for selected, rows in zip(program["datasets"], rows_per_table):
        columns = read[selected["alias"]]
        lines = [",".join(columns)] + [
            ",".join(f"{selected['alias']}-{column}-{index:03d}" for column in columns) for index in range(rows)
        ]
        tables[selected["document_id"]] = ("\n".join(lines) + "\n").encode("utf-8")
    return tables


def _replay():
    saved = _saved()
    program = saved["program"]
    tables = _tables(program, saved["replay_rows_per_table"])
    limits = TabularMergeLimits()
    datasets = {}
    for selected in program["datasets"]:
        source = TabularMergeSource(selected["document_id"], "source.csv", lambda raw=tables[selected["document_id"]]: raw)
        datasets[selected["alias"]] = lambda source=source: read_tabular_source_records(source, limits=limits)
    return saved, calculate_relational_sources(program, datasets, limits=limits)


def test_saved_program_yields_152_records_with_four_empty_columns():
    """The proof on saved data: the four columns the rule names are empty in every record."""
    saved, calculated = _replay()
    assert len(calculated["records"]) == 152
    assert saved["saved"]["step_summary"] == "Calculated and retained 152 prepared records."
    assert columns_without_a_value(calculated) == EMPTY
    # The program column is read from four of the ten tables (61 of 152 synthetic rows).
    assert sum(1 for record in calculated["records"] if record["program"]) == 61


def test_the_review_its_author_reads_names_the_empty_columns():
    _, calculated = _replay()
    review = _result_profile(calculated)
    assert review["output_fields_without_a_value_in_any_record"] == EMPTY
    fields = {field["name"]: field for field in review["output_fields"]}
    assert all(fields[name]["records_without_a_value"] == 152 for name in EMPTY)


def test_coverage_observation_and_summary_state_it():
    _, calculated = _replay()
    empty = _state_columns_without_a_value(calculated)
    assert calculated["coverage"]["columns_without_a_value"] == {"columns": EMPTY, "records": 152}
    statement = {"kind": "rule", "name": "materiality and priority-ranking rule", "reason": "No threshold is defined."}
    observation = _calculation_observation(calculated["coverage"], statement)
    # The rule observation the step had on 1.0.217, with the new facts as members of it.
    assert observation["code"] == RULES_NOT_DEFINED_OBSERVATION
    assert observation["rules_not_defined"][0]["fields"] == EMPTY
    assert observation["columns_without_a_value"] == {"columns": EMPTY, "records": 152}
    assert observation["statement_at_review"] == {
        "stated_by": "calculation_author", "kind": "rule",
        "name_checked": "materiality and priority-ranking rule",
        "server_check": STATEMENT_AT_REVIEW_CHECK,
        "author_reason": "No threshold is defined.",
        "author_reason_is": "the_author_s_own_words_not_checked_by_the_server",
    }
    assert _with_columns_without_a_value(
        "Calculated and retained 152 prepared records.", empty, calculated,
    ) == "Calculated and retained 152 prepared records. 4 of 9 columns hold no value in any record."


def test_a_step_with_no_filter_or_rule_observation_gets_its_own():
    coverage = {"output_rows": 3, "columns_without_a_value": {"columns": ["note"], "records": 3}}
    observation = _calculation_observation(coverage)
    assert observation == {
        "code": COLUMNS_WITHOUT_A_VALUE_OBSERVATION, "records_returned": 3,
        "columns_without_a_value": {"columns": ["note"], "records": 3},
    }
    # The executor keeps it on the step record with the other calculation observations.
    assert COLUMNS_WITHOUT_A_VALUE_OBSERVATION in CALCULATION_OBSERVATION_CODES


def test_a_full_result_and_an_empty_one_have_no_such_fact():
    full = {"records": [{"a": 1}], "columns": [{"name": "a", "value_type": "integer"}], "coverage": {}}
    assert _state_columns_without_a_value(full) == []
    assert "columns_without_a_value" not in full["coverage"]
    assert _calculation_observation(full["coverage"]) is None
    none = {"records": [], "columns": [{"name": "a", "value_type": "integer"}], "coverage": {}}
    assert columns_without_a_value(none) == []
    assert _with_columns_without_a_value("Calculated.", [], none) == "Calculated."


def test_one_empty_column_reads_in_the_singular():
    calculated = {"columns": [{"name": "a"}, {"name": "b"}]}
    assert _with_columns_without_a_value("Calculated.", ["b"], calculated) == (
        "Calculated. 1 of 2 columns holds no value in any record."
    )


def test_the_observation_keeps_its_bound():
    coverage = {
        "output_rows": 5,
        "columns_without_a_value": {"columns": [f"column_{index:04d}_{'x' * 40}" for index in range(400)], "records": 5},
    }
    statement = {"kind": "rule", "name": "r", "reason": "y" * 800}
    observation = _calculation_observation(coverage, statement)
    assert len(json.dumps(observation)) <= CALCULATION_OBSERVATION_MAX_CHARS
    assert observation["columns_without_a_value"]["column_count"] == 400
    assert "author_reason" not in observation["statement_at_review"]


def test_retained_records_and_the_next_planner_see_the_counts():
    _, calculated = _replay()
    fixture = ResultFixture()
    columns = tuple(RecordColumn.from_dict(column) for column in calculated["columns"])
    count = len(calculated["records"])
    task = fixture.save(outputs=[NamedOutput("records", "records-v1", calculated["records"], complete(count), columns)])
    reference = task.output("records")
    assert reference.column_values() == {
        "exception_category": 0, "monetary_magnitude_usd": 0, "program": 61, "source_record_id": 152,
        "calculation_basis": 152, "source_rule_context": 152, "priority": 0, "disposition": 0,
        "population_origin": 152,
    }
    run = {"plan": {"steps": [{"step_id": reference.producer.step_id, "arguments": {}}]}}
    detail = _result_detail(run, reference, ["doc_1"])
    assert detail["item_count"] == 152
    assert {column["name"]: column["rows_with_a_value"] for column in detail["columns"]}["priority"] == 0
    assert all("rows_with_a_value" in column for column in detail["columns"])


def test_an_earlier_result_without_counts_is_described_as_before():
    reference = ResultFixture().save().output("findings")
    from functions_orchestration_result_contracts import ResultRef

    value = reference.to_dict()
    value.pop("column_value_counts")
    old = ResultRef.from_dict(value)
    detail = _result_detail({"plan": {"steps": []}}, old, [])
    assert detail["columns"] == [{"name": column.name, "type": column.value_type} for column in old.columns]


def _lowering_state(**changes):
    return {
        "version": "tabular-program-lowering-v1", "completion_contract_version": "harness-stop-v1",
        "phase": "context_checked", "calls_used": 1, **changes,
    }


def test_the_checkpoint_keeps_the_statement_at_review():
    validate = CheckpointStore._validate_lowering_state
    validate(None, _lowering_state(statement_at_review={"kind": "rule", "name": "n", "reason": "r"}))
    for bad in (
        "rule", {"kind": "rule", "extra": "x"}, {"kind": 1}, {"kind": "rule", "reason": "y" * 801},
        {"kind": "rule", "name": "n" * 201},
    ):
        with pytest.raises(CheckpointError):
            validate(None, _lowering_state(statement_at_review=deepcopy(bad)))


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
