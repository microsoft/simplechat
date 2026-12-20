#!/usr/bin/env python3
# test_workflow_file_output_materialization.py
"""
Functional test for workflow file tasks rendering a node output into a file.
Version: 1.0.210
Implemented in: 1.0.210

This test ensures that a workflow file task renders the exact committed records of a node into
the requested registry format (CSV here) in the run's own conversation, through the same bound
journal units as the saved-output publication: the download returns the rendered bytes, a replay
reuses the prepared file without a second upload, the binding is version 2 and names the format,
profile and file name, a binding changed to another format is refused, and the JSON saved-output
publication keeps its version 1 binding and file name.

Uses the real Collect, journal, result stores, renderer, uploader and download route of
test_workflow_saved_output_artifacts with in-memory service doubles. No live Azure access.
"""

import csv
import io
import sys
from copy import deepcopy
from pathlib import Path

import pytest

sys.path.append(str(Path(__file__).resolve().parent))

from test_workflow_saved_output_artifacts import (  # noqa: E402,F401
    artifact_services,
    history_messages,
    operations_upload,
    saved_output_artifact,
)
from test_analysis_artifact_publication import publication  # noqa: E402,F401
from functions_analysis_access import AnalysisResultUnavailable  # noqa: E402
from functions_workflow_artifacts import (  # noqa: E402
    load_workflow_artifact_binding,
    materialize_workflow_file_output,
)
from functions_workflow_deliverables import workflow_file_name
from functions_workflow_file_output import workflow_file_request  # noqa: E402
from functions_workflow_execution import workflow_execution_scope  # noqa: E402
from functions_workflow_runtime_store import WorkflowRuntimeLease  # noqa: E402
from functions_workflow_structured_execution import StructuredWorkflowExecution  # noqa: E402


FLAT_ROWS = [
    {"project": "Alpha", "owner": "Team A", "status": "On track"},
    {"project": "Beta", "owner": "Team B", "status": "At risk"},
]
FILE_OUTPUT = {
    "deliverable": {"id": "tracker", "description": "Project tracker"},
    "output_format": "csv", "profile": "tabular_records_v1",
    "columns": ["project", "status", "owner"],
}


def _materialize_file(fixture, file_output=FILE_OUTPUT):
    with WorkflowRuntimeLease(fixture.store, owner_id="file-worker") as lease:
        execution = StructuredWorkflowExecution(
            fixture.store, lease, fixture.workflow, "run", settings=fixture.services.settings,
        )
        with workflow_execution_scope(execution):
            return materialize_workflow_file_output(
                execution, fixture.receipt, workflow_file_request(file_output), source_kind="records",
                file_name=workflow_file_name(file_output), actor_user_id="owner",
                conversation_id="conversation-1", upload=operations_upload,
            )


@pytest.mark.parametrize("saved_output_artifact", [{"rows": FLAT_ROWS}], indirect=True)
def test_records_render_to_a_csv_file_in_the_run_conversation(saved_output_artifact, monkeypatch):
    fixture, services = saved_output_artifact, saved_output_artifact.services
    artifact = _materialize_file(fixture)

    assert artifact["file_name"] == "Project_tracker.csv"
    assert artifact["output_format"] == "csv"
    assert artifact["profile"] == "tabular_records_v1"
    assert artifact["source_kind"] == "records"
    binding = artifact["source_binding"]
    assert binding["version"] == 2
    assert binding["output_format"] == "csv"
    assert binding["file_name"] == "Project_tracker.csv"

    response = services.download("owner", "conversation-1", artifact["artifact_message_id"])
    try:
        body = response.get_data().decode("utf-8-sig")
    finally:
        response.close()
    reader = csv.DictReader(io.StringIO(body))
    # The columns the file task names, in its order.
    assert reader.fieldnames == ["project", "status", "owner"], reader.fieldnames
    assert list(reader) == FLAT_ROWS

    # A replay of the same unit reuses the prepared file under the same key.
    assert _materialize_file(fixture) == artifact
    assert services.blobs.writes == 1

    context = load_workflow_artifact_binding("owner", binding, for_publication=True)
    assert context["source"].record_count == len(FLAT_ROWS)


@pytest.mark.parametrize("saved_output_artifact", [{"rows": FLAT_ROWS}], indirect=True)
def test_a_binding_changed_to_another_format_is_refused(saved_output_artifact, monkeypatch):
    fixture = saved_output_artifact
    binding = deepcopy(_materialize_file(fixture)["source_binding"])
    binding["output_format"] = "json"
    with pytest.raises(AnalysisResultUnavailable):
        load_workflow_artifact_binding("owner", binding, for_publication=True)


def test_the_json_publication_keeps_its_version_1_binding(saved_output_artifact):
    artifact = saved_output_artifact.materialize()
    assert artifact["source_binding"]["version"] == 1
    assert artifact["file_name"].startswith("workflow-output-")
    assert artifact["file_name"].endswith(".json")


@pytest.mark.parametrize("saved_output_artifact", [{"rows": FLAT_ROWS}], indirect=True)
def test_an_unknown_source_kind_is_refused_before_any_work(saved_output_artifact):
    fixture = saved_output_artifact
    with WorkflowRuntimeLease(fixture.store, owner_id="file-worker") as lease:
        execution = StructuredWorkflowExecution(fixture.store, lease, fixture.workflow, "run")
        with workflow_execution_scope(execution), pytest.raises(AnalysisResultUnavailable):
            materialize_workflow_file_output(
                execution, fixture.receipt, workflow_file_request(FILE_OUTPUT), source_kind="images",
                file_name="x.csv", actor_user_id="owner", conversation_id="conversation-1",
                upload=operations_upload,
            )
    assert fixture.services.blobs.writes == 0


@pytest.mark.parametrize("saved_output_artifact", [{"rows": FLAT_ROWS}], indirect=True)
def test_the_requesting_chat_shows_a_card_for_the_file_in_the_run_conversation(saved_output_artifact):
    fixture, services = saved_output_artifact, saved_output_artifact.services
    artifact = _materialize_file(fixture)
    card = {
        "capability": "file_export", "source_kind": "workflow_saved_output",
        "conversation_id": "conversation-1", "artifact_message_id": artifact["artifact_message_id"],
        "file_name": artifact["file_name"], "output_format": "csv", "storage_scope": "chat",
        "source_binding": artifact["source_binding"],
    }
    # The delivery message lives in the chat that asked; the file stays in the run's conversation.
    delivery = {"id": "delivery", "conversation_id": "requesting-chat", "role": "assistant",
                "content": "Results.", "metadata": {"generated_analysis_artifacts": [card]}}
    shown = history_messages(services, [delivery])[0]["metadata"]["generated_analysis_artifacts"][0]
    assert shown.get("status") != "unavailable", shown
    assert shown["artifact_message_id"] == artifact["artifact_message_id"]
    assert shown["output_format"] == "csv"
    assert "source_binding" not in shown

    # The reader is still authorized where the file is.
    services.state["workflow_allowed"] = False
    hidden = history_messages(services, [delivery])[0]["metadata"]["generated_analysis_artifacts"][0]
    assert hidden["status"] == "unavailable"
    assert "artifact_message_id" not in hidden

    # Any other source kind still has to be in the message's own conversation.
    services.state["workflow_allowed"] = True
    other = {**delivery, "metadata": {"generated_analysis_artifacts": [{**card, "source_kind": "orchestration_retained_output"}]}}
    unbound = history_messages(services, [other])[0]["metadata"]["generated_analysis_artifacts"][0]
    assert unbound["status"] == "unavailable"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
