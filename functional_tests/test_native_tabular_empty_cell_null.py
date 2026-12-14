#!/usr/bin/env python3
# test_native_tabular_empty_cell_null.py
"""
Functional test for a table with an empty cell, read by every operation that retains rows.
Version: 1.0.221
Implemented in: 1.0.221

Run 24 (build 1.0.217): every read of a table with one empty cell in a numeric column failed.
The column was read as numbers, so the empty cell became NaN; staging wrote it as a bare
``NaN``; every batch completed; then the retained result's strict encoder refused the row with
"Out of range float values are not JSON compliant: nan". Ten failure records (ARMY-10 t2 and
t3, TRE-14 t2), each reported to the planner as ``result_invalid`` with nothing to act on.

This test ensures that:
- an empty cell is null after staging, for every row a run stages, at any depth of the row;
- the real row-read operation (``query``) and the real row transformation (``transform``)
  over a table of the saved tables' shape (4, 2 and 20 rows, one empty numeric cell) complete,
  with the empty cell null;
- the staged input of such a run holds no value that is not JSON;
- with the defect put back, the run fails at the commit with the closed code
  ``output_value_not_json``, the stage and the column, the native result passes them on, and
  the orchestration bridge reports an ``engine_fault`` whose observation names the operation,
  the table, the stage and the column, never ``result_invalid``;
- a number that is not finite and is not an empty cell is refused by name where it is staged.

Provider, Cosmos, Blob and document metadata I/O are the native compute suite's local doubles;
the plugin, query, transformation, staging, runner, commit, readers and bridge run for real.
"""

import json
import math
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.screening_gate import activate_screening_for_module  # noqa: E402
from test_native_tabular_compute_service import (  # noqa: E402
    CONVERSATION, USER, native_runtime, open_result, submit,
)

# The native suite's tests describe Content Screening active; these run in the same harness.
setUpModule, tearDownModule = activate_screening_for_module()

IMPLEMENTED_VERSION = "1.0.221"


def _rows(count, empty_at):
    """A table of the saved tables' shape: one identifier and one numeric column, one cell empty."""
    return [
        {"Item_ID": f"item-{index:03}", "minutes": "" if index == empty_at else str(index * 5)}
        for index in range(1, count + 1)
    ]


def _query_plan(runtime, query="index == index"):
    return runtime.planner.plan_tabular_request(
        "Read every row.", [{"file_name": "source.csv", "document_id": "source-1"}],
        requested_output_hints={
            "native_operation": "query", "query_expression": query,
            "public_output_schema": ["Item_ID", "minutes"],
        },
    )


def _transform_plan(runtime):
    return runtime.planner.plan_tabular_request(
        "Copy every row.", [{"file_name": "source.csv", "document_id": "source-1"}],
        settings=runtime.settings,
        requested_output_hints={
            "public_output_schema": ["Item_ID", "minutes"],
            "query_expression": "index == index",
            "transformation_spec": {
                "version": "tabular-transform-v2",
                "fields": [
                    {"name": "Item_ID", "mode": "deterministic", "type": "string", "nullable": False,
                     "expression": {"op": "copy", "source": "Item_ID"}},
                    {"name": "minutes", "mode": "deterministic", "type": "number", "nullable": True,
                     "expression": {"op": "copy", "source": "minutes"}},
                ],
            },
        },
    )


def _staged_rows(runtime):
    staged = []
    for (container, path), value in runtime.blobs.values.items():
        if "/tabular_runs/" in path and "/input/" in path:
            staged.extend(json.loads(value["bytes"].decode("utf-8")))
    return staged


def test_an_empty_cell_is_null_at_any_depth_of_a_staged_row(monkeypatch):
    with native_runtime(monkeypatch) as runtime:
        engine = runtime.engine
        [row] = engine._prepare_tabular_source_rows([
            {"a": math.nan, "b": [1.0, math.nan], "c": {"d": math.nan}, "e": 0.0, "f": math.inf, "g": ""},
        ])
        assert row["a"] is None and row["b"] == [1.0, None] and row["c"] == {"d": None}
        # Only NaN is an empty cell: zero, text and infinity are kept as they were.
        assert row["e"] == 0.0 and row["g"] == "" and row["f"] == math.inf


@pytest.mark.parametrize("count, empty_at", [(4, 2), (2, 2), (20, 7)])
def test_the_row_read_completes_with_the_empty_cell_null(monkeypatch, count, empty_at):
    with native_runtime(monkeypatch, source_rows=_rows(count, empty_at)) as runtime:
        result = submit(runtime, _query_plan(runtime))
        assert result["status"] == "completed", result
        rows = list(result["reader"].iter_records())
        assert len(rows) == count
        assert rows[empty_at - 1] == {"Item_ID": f"item-{empty_at:03}", "minutes": None}
        assert all(row["minutes"] == index * 5 for index, row in enumerate(rows, start=1) if index != empty_at)
        assert result["reader"].completeness["status"] == "complete"
        staged = _staged_rows(runtime)
        assert staged, "the run staged its rows"
        # The staged rows were written strictly: no value that is not JSON.
        json.dumps(staged, allow_nan=False)


def test_the_row_transformation_completes_with_the_empty_cell_null(monkeypatch):
    with native_runtime(monkeypatch, source_rows=_rows(4, 2)) as runtime:
        result = submit(runtime, _transform_plan(runtime))
        assert result["status"] == "completed", result
        rows = list(result["reader"].iter_records())
        assert [row["minutes"] for row in rows] == [5, None, 15, 20]


def _defect_back(monkeypatch, runtime):
    """Put the run 24 defect back: staging keeps NaN as it was, and writes it leniently."""
    engine = runtime.engine
    monkeypatch.setattr(engine, "_empty_cell_as_null", lambda value: value)
    real_upload = engine._upload_json_blob
    monkeypatch.setattr(
        engine, "_upload_json_blob",
        lambda path, payload, metadata=None, overwrite=True, strict=False: real_upload(
            path, payload, metadata=metadata, overwrite=overwrite, strict=False,
        ),
    )


def test_with_the_defect_the_run_states_its_code_stage_and_column(monkeypatch):
    with native_runtime(monkeypatch, source_rows=_rows(4, 2)) as runtime:
        _defect_back(monkeypatch, runtime)
        result = submit(runtime, _query_plan(runtime))
        assert result["status"] == "failed"
        assert result["failure_code"] == "output_value_not_json"
        assert result["failure_stage"] == "commit"
        assert result["failure_column"] == "minutes"
        stored = runtime.engine._read_run(USER, result["handle"]["job_id"])
        assert stored["failure_code"] == "output_value_not_json" and stored["failure_stage"] == "commit"
        # The status page reads the stated code, not the error text.
        assert runtime.engine._build_safe_tabular_run_failure(stored)["failure_code"] == "output_value_not_json"


def test_with_the_defect_the_bridge_reports_an_engine_fault_with_the_table(monkeypatch):
    native = __import__("functions_orchestration_native_results")
    ledger = __import__("functions_orchestration_turn_ledger")
    with native_runtime(monkeypatch, source_rows=_rows(4, 2)) as runtime:
        _defect_back(monkeypatch, runtime)
        failed = submit(runtime, _query_plan(runtime))
    logged = []
    monkeypatch.setattr(native, "log_event", lambda message, extra=None, **_kwargs: logged.append(extra))
    step = {
        "step_id": "query_sequence", "capability_id": "tabular_analyze",
        "arguments": {"native_operation": "query", "document_ids": ["source-1"]},
    }
    context = SimpleNamespace(run_id="run-1", conversation_id=CONVERSATION, turn_ledger=ledger.TurnLedger())
    with pytest.raises(native.EngineFaultError) as raised:
        native._finish(failed, context, None, None, None, None, None, None)
    result = native._failure(step, raised.value, "retention", context)
    failure = result["failure"]
    assert failure["code"] == "engine_fault" and failure["native_code"] == "native_engine_fault"
    assert failure["execution_code"] == "output_value_not_json"
    # The same rows fail the same way again, so the unchanged retry is skipped.
    assert failure["repeats_on_retry"] is True
    assert len(failure["subject_sha256"]) == 64
    assert result["observation"] == {
        "code": "engine_fault", "engine_code": "output_value_not_json", "stage": "commit",
        "operation": "query", "document_ids": ["source-1"], "column": "minutes",
    }
    # Codes and counts only in the log: the column is the source's own text.
    assert all("minutes" not in repr(extra) for extra in logged)
    [entry] = [item for item in context.turn_ledger.entries(kind="observation") if item.get("code") == "engine_fault"]
    assert entry["count"] == 1


def test_a_number_that_is_not_finite_is_refused_by_name(monkeypatch):
    rows = [{"Item_ID": "item-001", "minutes": "5"}, {"Item_ID": "item-002", "minutes": "inf"}]
    with native_runtime(monkeypatch, source_rows=rows) as runtime:
        result = submit(runtime, _query_plan(runtime))
        assert result["status"] == "failed"
        assert (result["failure_code"], result["failure_stage"], result["failure_column"]) == (
            "output_value_not_json", "staging", "minutes",
        )


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
