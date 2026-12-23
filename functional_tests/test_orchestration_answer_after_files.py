#!/usr/bin/env python3
# test_orchestration_answer_after_files.py
"""
Functional test for an answer that describes the turn's files after the files are made.
Version: 1.0.87
Implemented in: 1.0.87

This test ensures that a plan whose answer step is listed before its export steps still writes
the answer after those exports have run, and that the answer-writing model is given the files
the run made, from the render steps' committed results. Run 18A (FAA-02 t3, TRIB-04 t4): a
confirmation step ran before the CSV exports and said "the export operation has not run, so the
CSV files are not ready", while the same message then listed both CSVs as ready.

Uses the initialized headless harness (real bootstrap, schema, executor, result store and
renderers); only the answering model is replaced by offline replies.
"""

import json
from copy import deepcopy

from test_orchestration_deliverables import _deliverable, _file_bytes, _normalize, _store
from test_orchestration_harness_execution import harness, initialized_application  # noqa: F401
from test_support.orchestration_harness_execution import input_binding
from test_support.versioning import assert_app_version_at_least


CONFIRMATION = "Both export files are ready below."


def test_version_includes_the_answer_after_files():
    assert_app_version_at_least("1.0.87")


def _plan():
    """Rows, then a confirmation answer, then the CSV export that reads the rows."""
    return {
        "kind": "plan", "intent": {"summary": "Export the capitals as a CSV and confirm it.", "complexity": "simple"},
        "assumptions": [],
        "deliverables": [
            _deliverable("capitals_csv", "file", "A CSV of the states and their capitals", format="csv"),
            _deliverable("confirmation", "answer", "A confirmation of the export"),
        ],
        "steps": [
            {
                "step_id": "rows", "capability_id": "compose", "title": "List states and capitals",
                "arguments": {"instruction": "List every U.S. state with its capital.",
                              "knowledge_basis": "general_knowledge"},
                "inputs": {}, "outputs": [{"name": "rows", "kind": "records-v1", "columns": [
                    {"name": "State", "value_type": "string", "nullable": False},
                    {"name": "Capital", "value_type": "string", "nullable": False},
                ], "enumerates": {"rows": "authored"}}],
            },
            {
                "step_id": "prepare_export_confirmation", "capability_id": "compose",
                "title": "Confirm the export",
                "arguments": {"instruction": "Confirm the CSV export to the user.",
                              "knowledge_basis": "general_knowledge"},
                "inputs": {}, "outputs": [{"name": "answer", "kind": "markdown-v1"}],
                "delivers": ["confirmation"],
            },
            {
                "step_id": "capitals", "capability_id": "render_file", "title": "Save the CSV file",
                "arguments": {
                    "file_name": "us_states_capitals.csv", "output_format": "csv",
                    "profile": "tabular_records_v1", "options": {"columns": ["State", "Capital"]},
                },
                "inputs": {"source": {"binding": input_binding("rows", "rows"), "allow_partial": False}},
                "outputs": [], "delivers": ["capitals_csv"],
            },
        ],
        "final_response": input_binding("prepare_export_confirmation", "answer"),
    }


def test_the_compiled_plan_runs_the_confirmation_after_the_export(harness):
    plan = _normalize(harness, _plan())
    assert [step["step_id"] for step in plan["steps"]] == ["rows", "capitals", "prepare_export_confirmation"]
    # Revalidating the saved plan keeps the same order.
    again = _normalize(harness, deepcopy(plan))
    assert [step["step_id"] for step in again["steps"]] == ["rows", "capitals", "prepare_export_confirmation"]


def test_the_confirmation_is_written_with_the_files_the_run_made(harness):
    _store(harness, _normalize(harness, _plan()), replies=[
        json.dumps({"rows": [
            {"State": "Alabama", "Capital": "Montgomery"}, {"State": "Alaska", "Capital": "Juneau"},
        ]}),
        CONFIRMATION,
    ])

    harness.prepare().execute()
    saved = harness.read()

    assert saved["status"] == "completed", saved.get("failure")
    # The export ran before the answer: its file exists and the answer step was told about it.
    assert _file_bytes(harness, ".csv").decode("utf-8").splitlines() == [
        "State,Capital", "Alabama,Montgomery", "Alaska,Juneau",
    ]
    confirmation_calls = [
        call for call in harness.model_calls
        if any("Confirm the CSV export" in str(message.get("content")) for message in call["messages"])
    ]
    assert len(confirmation_calls) == 1
    guidance = "\n".join(
        message["content"] for message in confirmation_calls[0]["messages"] if message["role"] == "system"
    )
    assert "This run has already made these files." in guidance
    assert "- us_states_capitals.csv, a CSV file, 2 rows" in guidance
    # The rows step ran before any file existed, so it is not told about one.
    rows_call = next(
        call for call in harness.model_calls
        if any("List every U.S. state" in str(message.get("content")) for message in call["messages"])
    )
    assert not any(
        "This run has already made these files." in str(message.get("content")) for message in rows_call["messages"]
    )
    answer = harness.assistant_messages()[0]["content"]
    assert CONFIRMATION in answer
    assert r"us\_states\_capitals\.csv: ready" in answer


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__, "-q"]))
