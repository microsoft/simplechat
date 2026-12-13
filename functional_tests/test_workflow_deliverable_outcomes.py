#!/usr/bin/env python3
# test_workflow_deliverable_outcomes.py
"""
Functional test for what a workflow run reports about its files.
Version: 1.0.210
Implemented in: 1.0.210

This test ensures that a workflow's file tasks each end with one typed outcome: delivered with
its public card, or not delivered with a closed reason (a renderer refusal with its code, a source
that can no longer be read, a failed task, or a task that never ran). A renderer refusal or an
unreadable source never halts the run; any other error is raised for the runtime's own retry rules.
The notes a run's delivery message carries are chat's own "Not delivered" lines, and only
delivered files contribute cards.
"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.append(str(Path(__file__).resolve().parent))

import functions_workflow_runner as runner  # noqa: E402
from functions_analysis_access import AnalysisResultUnavailable  # noqa: E402
from functions_generated_export_contracts import GeneratedFileExportError  # noqa: E402
from functions_office_file_renderers import OfficeRenderError  # noqa: E402
from functions_workflow_deliverables import (  # noqa: E402
    workflow_deliverable_outcomes,
    workflow_delivered_cards,
    workflow_delivery_notes,
    workflow_undelivered_outcomes,
)


MEMO = {
    "id": "memo-file", "name": "Memo", "instructions": "Make the file.", "order": 3,
    "inputs": [{"name": "report", "required": True, "expected_kind": "text",
                "source": {"kind": "node_output", "node_id": "memo-content", "output": "result", "scope": "current"}}],
    "file_output": {
        "deliverable": {"id": "memo", "description": "Findings memo"},
        "output_format": "docx", "profile": "prepared_report_v1", "title": "Findings memo",
    },
}
TRACKER = {
    "id": "tracker-file", "name": "Tracker", "instructions": "Make the file.", "order": 4,
    "inputs": [{"name": "records", "required": True, "expected_kind": "records",
                "source": {"kind": "node_output", "node_id": "collect", "output": "records", "scope": "current"}}],
    "file_output": {
        "deliverable": {"id": "tracker", "description": "Project tracker"},
        "output_format": "csv", "profile": "exact_tabular_records_v1",
    },
}
WORKFLOW = {"id": "wf", "user_id": "owner", "definition_version": 3, "tasks": [
    {"id": "review", "name": "Review", "instructions": "Review.", "order": 1}, MEMO, TRACKER,
]}
CARD = {"conversation_id": "run-conversation", "artifact_message_id": "file-1", "file_name": "Findings_memo.docx"}


@pytest.fixture
def execution(monkeypatch):
    current = SimpleNamespace(run_id="run-1")
    monkeypatch.setattr(runner, "current_workflow_execution", lambda: current)
    return current


def _run(task, materialize):
    return runner._execute_workflow_file_output(
        WORKFLOW, task, actor_user_id="owner", conversation_id="run-conversation",
        explicit_inputs=[{"receipt": task["id"]}], materialize=materialize,
    )


def test_a_made_file_is_delivered_with_its_card(execution):
    calls = []

    def materialize(execution, receipt, request, **kwargs):
        calls.append((request, kwargs))
        return {"file_name": "Findings_memo.docx", "artifact_message_id": "file-1", "source_kind": "markdown",
                "record_count": None}

    result, receipts = _run(MEMO, materialize)
    request, kwargs = calls[0]
    assert (request.output_format, request.profile, request.title) == ("docx", "prepared_report_v1", "Findings memo")
    assert kwargs["source_kind"] == "markdown"
    assert kwargs["file_name"] == "Findings_memo.docx"
    assert kwargs["conversation_id"] == "run-conversation"
    assert receipts == [{"receipt": "memo-file"}]
    assert result["file_output"]["state"] == "delivered"
    card = result["file_output"]["card"]
    assert card["source_kind"] == "workflow_saved_output"
    assert card["conversation_id"] == "run-conversation"
    assert result["generated_analysis_artifacts"] == [card]


@pytest.mark.parametrize(("error", "reason"), [
    (GeneratedFileExportError("invalid_records", "refused"), "render_refused:invalid_records"),
    (OfficeRenderError("limit_exceeded"), "render_refused:limit_exceeded"),
    (AnalysisResultUnavailable("workflow_output_unavailable"), "source_unavailable"),
])
def test_a_refused_or_unreadable_file_is_not_delivered_and_the_run_goes_on(execution, error, reason):
    def materialize(*args, **kwargs):
        raise error

    result, _receipts = _run(TRACKER, materialize)
    assert result["file_output"] == {"state": "not_delivered", "reason": reason}
    assert result["reply"] == "Not delivered: Project tracker. The file was not created."
    assert "generated_analysis_artifacts" not in result


@pytest.mark.parametrize("error", [OfficeRenderError("render_io"), TimeoutError("storage")])
def test_a_transient_failure_is_raised_for_the_runtime_to_retry(execution, error):
    def materialize(*args, **kwargs):
        raise error

    with pytest.raises(type(error)):
        _run(TRACKER, materialize)


def test_outcomes_cover_every_file_task():
    results = [
        {"task": {"id": "memo-file"}, "status": "succeeded",
         "result": {"file_output": {"state": "delivered", "card": CARD}}},
        {"task": {"id": "tracker-file"}, "status": "succeeded",
         "result": {"file_output": {"state": "not_delivered", "reason": "render_refused:invalid_records"}}},
    ]
    outcomes = workflow_deliverable_outcomes(WORKFLOW, results)
    assert [(item["deliverable"]["id"], item["state"], item.get("reason")) for item in outcomes] == [
        ("memo", "delivered", None), ("tracker", "not_delivered", "render_refused:invalid_records"),
    ]
    assert workflow_delivered_cards(outcomes) == [CARD]

    failed = workflow_deliverable_outcomes(WORKFLOW, [{"task": {"id": "memo-file"}, "status": "failed"}])
    assert [(item["state"], item["reason"]) for item in failed] == [
        ("not_delivered", "task_failed"), ("not_delivered", "not_run"),
    ]
    assert [item["reason"] for item in workflow_undelivered_outcomes(WORKFLOW)] == ["not_run", "not_run"]
    assert workflow_deliverable_outcomes({"tasks": [WORKFLOW["tasks"][0]]}, results) == []


def test_notes_are_chats_not_delivered_lines():
    outcomes = workflow_deliverable_outcomes(WORKFLOW, [
        {"task": {"id": "memo-file"}, "status": "succeeded",
         "result": {"file_output": {"state": "delivered", "card": CARD}}},
    ])
    notes = workflow_delivery_notes(outcomes)
    assert notes == "Delivery notes:\n- Not delivered: Project tracker. The file was not created.", notes
    assert workflow_delivery_notes([]) == ""
    delivered_only = [item for item in outcomes if item["state"] == "delivered"]
    assert workflow_delivery_notes(delivered_only) == ""


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
