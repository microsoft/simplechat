#!/usr/bin/env python3
# test_orchestration_run24_column_value_counts.py
"""
Functional test for per-column value counts on every retained table.
Version: 1.0.229
Implemented in: 1.0.229

This test ensures that every records-v1 result written through the result store keeps, per
column, how many records hold a value; that a result written before keeps its exact
descriptor and digest; and that the contract refuses counts that cannot be true. Run 24,
TRE-14 t1: a calculation completed with 152 records and four of its nine columns empty in
every one, and nothing after the write could tell.
"""

from copy import deepcopy
import json
import os
import sys

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from functions_orchestration_result_contracts import (  # noqa: E402
    RecordColumn, ResultContractError, ResultRef, TaskResult, canonical_digest, holds_value,
)
from functions_orchestration_results import NamedOutput  # noqa: E402
from test_support.orchestration_results import COLUMNS, ROWS, ResultFixture, complete  # noqa: E402


def test_one_rule_for_a_cell_that_holds_a_value():
    """Null and the empty string hold nothing; zero, false, blank text and containers do."""
    for value in (0, 0.0, False, " ", "0", [], {}, [None], "text"):
        assert holds_value(value) is True, value
    for value in (None, ""):
        assert holds_value(value) is False, value


def test_store_counts_every_column_as_it_writes_the_records():
    """ROWS: amount is 0, 1.25 and null, so two of three hold a value; false is a value."""
    fixture = ResultFixture()
    task = fixture.save()
    reference = task.output("findings")
    assert reference.column_value_counts == (3, 2, 3, 3)
    assert reference.column_values() == {"id": 3, "amount": 2, "enabled": 3, "detail": 3}


def test_counts_survive_the_descriptor_round_trip_and_a_restart():
    fixture = ResultFixture()
    task = fixture.save()
    descriptor = json.loads(json.dumps(task.to_dict()))
    output = next(item for item in descriptor["outputs"] if item["output_name"] == "findings")
    assert output["column_value_counts"] == [3, 2, 3, 3]
    again = TaskResult.from_dict(descriptor)
    assert again == task
    assert again.to_dict() == descriptor
    reader = fixture.restart().open_result(again.output("findings"))
    assert list(reader.iter_records()) == ROWS


def test_an_empty_string_and_a_null_column_count_zero():
    fixture = ResultFixture()
    columns = (RecordColumn("name", "string"), RecordColumn("note", "string", nullable=True))
    rows = [{"name": "a", "note": ""}, {"name": "b", "note": None}]
    task = fixture.save(outputs=[NamedOutput("rows", "records-v1", rows, complete(2), columns)])
    assert task.output("rows").column_value_counts == (2, 0)


def test_a_result_with_no_records_counts_zero_in_every_column():
    fixture = ResultFixture()
    task = fixture.save(outputs=[NamedOutput("findings", "records-v1", [], complete(0), COLUMNS)])
    assert task.output("findings").column_value_counts == (0, 0, 0, 0)


def test_other_kinds_keep_no_counts():
    fixture = ResultFixture()
    task = fixture.save(outputs=[
        NamedOutput("findings", "records-v1", deepcopy(ROWS), complete(3), COLUMNS),
        NamedOutput("summary", "structured-v1", {"total": 3}, complete(1)),
        NamedOutput("note", "markdown-v1", "Three rows.", complete(1)),
    ])
    assert task.output("summary").column_value_counts is None
    assert task.output("note").column_value_counts is None
    assert "column_value_counts" not in task.output("summary").to_dict()
    assert "column_value_counts" not in task.output("note").to_dict()


def _old_descriptor(reference):
    """The descriptor a result written before 1.0.229 has: no counts member."""
    value = reference.to_dict()
    value.pop("column_value_counts")
    return value


def test_a_descriptor_saved_before_keeps_its_exact_shape_and_digest():
    """Aliases, lineage, receipts and the shown-answer link key on a reference's digest."""
    reference = ResultFixture().save().output("findings")
    old = _old_descriptor(reference)
    read = ResultRef.from_dict(deepcopy(old))
    assert read.column_value_counts is None
    assert read.column_values() is None
    assert read.to_dict() == old
    assert canonical_digest(read.to_dict()) == canonical_digest(old)


def test_a_manifest_saved_before_is_read_with_no_counts():
    """A stored manifest without the member is the shape every result before 1.0.229 has."""
    fixture = ResultFixture()
    reference = fixture.save().output("findings")
    store = fixture.service.store
    args = (reference.producer.user_id, reference.producer.conversation_id,
            reference.producer.run_id, reference.producer.step_id)
    manifest = store.load_committed_orchestration_result(*args, reference.manifest_sha256)
    manifest["outputs"]["findings"].pop("column_value_counts")
    stored = store.save_orchestration(*args, manifest, guard_token="server-attempt-token", require_analysis_guard=True)
    store.commit_orchestration_result(*args, stored, guard_token="server-attempt-token")
    old = ResultRef.from_dict({**_old_descriptor(reference), "manifest_sha256": stored["sha256"]})
    reader = fixture.restart().open_result(old)
    assert reader.reference.column_value_counts is None
    assert list(reader.iter_records()) == ROWS


@pytest.mark.parametrize("change", [
    lambda value: value.update(column_value_counts=[3, 2, 3]),
    lambda value: value.update(column_value_counts=[3, 2, 3, 4]),
    lambda value: value.update(column_value_counts=[3, -1, 3, 3]),
    lambda value: value.update(column_value_counts="3,2,3,3"),
])
def test_counts_that_cannot_be_true_are_refused(change):
    value = ResultFixture().save().output("findings").to_dict()
    change(value)
    with pytest.raises(ResultContractError):
        ResultRef.from_dict(value)


def test_counts_on_a_kind_without_columns_are_refused():
    value = ResultFixture().save(outputs=[
        NamedOutput("summary", "structured-v1", {"total": 3}, complete(1)),
    ]).output("summary").to_dict()
    value["column_value_counts"] = []
    with pytest.raises(ResultContractError):
        ResultRef.from_dict(value)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
