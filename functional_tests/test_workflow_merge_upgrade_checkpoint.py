#!/usr/bin/env python3
# test_workflow_merge_upgrade_checkpoint.py
"""
Functional test for Merge tasks checkpointed before the one workflow file publisher.
Version: 1.0.213
Implemented in: 1.0.213

This test ensures that a run saved by the code before 1.0.213 keeps working after the upgrade.
The fixture ``fixtures/workflow_merge_checkpoint_1_0_210.json`` was written by the 1.0.210 code
(its own merge executor, publish closure and execution fingerprint) for a version 2 durable
Merge task. The new code computes the same input digest for the task unit and its nested
document unit, so the run is not paused as changed. A completed unit's saved result is replayed
as it is: its file counts as delivered, but it has no run binding, so its card is not posted to
another chat and the run reports what it reported before. A saved "nothing to merge" is not
needed, not missing. A unit that was still running merges again and publishes the same bytes
with a version 3 binding. A file the old code published stays an unbound file with its own
conversation check. No model, Azure service or network is used.
"""

import copy
import hashlib
import importlib
import json
from pathlib import Path

import pytest

from test_workflow_merge_task import app, merge_action, normalize, runner_merge, world  # noqa: F401  (fixture)


FIXTURE = json.loads(
    (Path(__file__).resolve().parent / "fixtures" / "workflow_merge_checkpoint_1_0_210.json").read_text(encoding="utf-8")
)


def deliverables():
    return importlib.import_module("functions_workflow_deliverables")


def test_the_fixture_was_written_by_the_code_before_the_change():
    assert FIXTURE["captured_on_version"] == "1.0.210"
    saved = FIXTURE["saved_result"]
    assert "file_output" not in saved and saved["merge_summary"]["status"] == "merged"
    assert "source_kind" not in saved["generated_analysis_artifacts"][0]
    assert FIXTURE["old_upload"]["key"].startswith("workflow-merge:")


def test_a_checkpointed_merge_unit_keeps_its_input_digest(app):
    execution = importlib.import_module("functions_workflow_execution")
    unit = FIXTURE["task_unit"]
    assert execution.execution_fingerprint(unit["inputs"]) == unit["input_digest"]
    assert execution.execution_fingerprint(unit["document_unit_inputs"]) == unit["document_input_digest"]
    # The saved merge action is still exactly what the definition normalizes to: nothing is added
    # to the task, its prompt or its action, so a resumed run is not paused as changed.
    action = unit["inputs"]["task"]["document_action"]
    assert normalize(app, copy.deepcopy(action)) == action


def test_a_completed_unit_replays_and_delivers_what_it_did_before(app):
    module = deliverables()
    workflow = FIXTURE["workflow"]
    [task] = workflow["tasks"]
    outcomes = module.workflow_deliverable_outcomes(
        workflow, [{"task": task, "status": "succeeded", "result": copy.deepcopy(FIXTURE["saved_result"])}],
    )
    assert outcomes == [{
        "task_id": task["id"], "deliverable": {"id": f"merge-{task['id']}", "description": "Sales.csv"},
        "output_format": "csv", "state": "delivered",
    }]
    # The old file has no run binding, so its card is not posted to the chat that asked, and no
    # "Not delivered" line is written: the chat gets the message it got before.
    assert module.workflow_delivered_cards(outcomes) == []
    assert module.workflow_delivery_notes(outcomes) == ""


def test_a_saved_nothing_to_merge_is_not_needed(app):
    module = deliverables()
    workflow = FIXTURE["workflow"]
    [task] = workflow["tasks"]
    outcomes = module.workflow_deliverable_outcomes(
        workflow, [{"task": task, "status": "succeeded", "result": copy.deepcopy(FIXTURE["nothing_to_merge_result"])}],
    )
    assert [outcome["state"] for outcome in outcomes] == ["not_needed"]
    assert outcomes[0]["reason"] == "nothing_to_merge"
    assert module.workflow_delivery_notes(outcomes) == ""


def test_a_run_without_outcomes_reports_no_merged_file(app):
    # A run record saved before the upgrade (or a failed run) has no outcomes; the delivery worker
    # then reports only file tasks, so a Merge-only workflow adds nothing to the message.
    assert deliverables().workflow_undelivered_outcomes(FIXTURE["workflow"]) == []


def test_a_running_unit_merges_again_and_publishes_the_same_bytes_with_a_binding(app, monkeypatch):
    files = world()
    run, uploads, _thoughts = runner_merge(app, monkeypatch, files)
    action = FIXTURE["task_unit"]["inputs"]["task"]["document_action"]
    result = run(copy.deepcopy(action))
    [upload] = uploads
    # The same files merge into the same bytes the old code uploaded...
    old_digest = FIXTURE["old_upload"]["key"].rsplit(":", 1)[-1]
    assert hashlib.sha256(upload["content"]).hexdigest() == old_digest
    assert (upload["file_name"], upload["size"]) == (FIXTURE["old_upload"]["file_name"], FIXTURE["old_upload"]["size"])
    # ...now under the binding's key, so the old copy is not reused and stays as it was.
    assert upload["binding"]["version"] == 3 and upload["key"] != FIXTURE["old_upload"]["key"]
    assert result["file_output"]["state"] == "delivered"
    assert result["reply"] == FIXTURE["saved_result"]["reply"]
    assert result["merge_summary"] == FIXTURE["saved_result"]["merge_summary"]


def test_a_file_the_old_code_published_keeps_its_own_check(app):
    sources = importlib.import_module("functions_generated_artifact_sources")
    old = FIXTURE["old_upload"]
    metadata = {
        "is_generated_chat_artifact": True, "generated_artifact_capability": old["capability"],
        "generated_artifact_output_format": old["output_format"],
        "generated_artifact_idempotency_key": old["key"],
    }
    # Not a bound workflow file: it keeps the conversation check it had, and nothing is migrated.
    assert sources.has_generated_artifact_source(metadata) is False
