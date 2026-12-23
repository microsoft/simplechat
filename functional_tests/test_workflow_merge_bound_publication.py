#!/usr/bin/env python3
# test_workflow_merge_bound_publication.py
"""
Functional test for the merged file of a workflow Merge task on the one workflow file publisher.
Version: 1.0.213
Implemented in: 1.0.213

This test ensures that a Merge task's file is published by the same publisher as a file task:
uploaded once into the run's conversation through the real generated-file upload, bound to its
run by a version 3 ``workflow_saved_output`` binding that carries its own digest and size, and
authorized again at every download and history read. The same binding serves version 1, 2 and 3
workflow definitions without reading a run journal. A replay over the same files reuses the file;
one over changed files makes a new one. A reader who lost the workflow, the run or the
conversation is refused, and so is a file whose stored digest, size, name or key was changed.
No model, Azure service or network is used.
"""

from copy import deepcopy
import hashlib
import io

import pytest

from functions_analysis_access import AnalysisResultUnavailable
from functions_workflow_artifacts import (
    authorize_workflow_saved_output_artifact,
    load_workflow_artifact_binding,
    materialize_workflow_merged_file,
    validate_workflow_artifact_binding,
)
from functions_workflow_file_card import workflow_file_card
from test_analysis_artifact_publication import publication  # noqa: F401  (fixture)
from test_workflow_saved_output_artifacts import artifact_services, history_messages, operations_upload  # noqa: F401  (fixture)


MERGED = b"Source File,Region,Amount\r\nnorth.csv,North,10\r\nsouth.csv,South,7\r\n"
SOURCES = [
    {"document_id": "south", "source_version": 3, "file_name": "south.csv"},
    {"document_id": "north", "source_version": 1, "file_name": "north.csv"},
]


def workflow(definition_version=2, **changes):
    value = {"id": "wf-merge", "user_id": "owner", "definition_version": definition_version,
             "durable_execution": definition_version != 1}
    value.update(changes)
    return value


@pytest.fixture
def merge_services(artifact_services, monkeypatch):
    # A merged file is proven from the run record and the binding alone: no run journal is read.
    monkeypatch.setattr(
        "functions_workflow_artifacts.workflow_runtime_store",
        lambda *args: pytest.fail("A merged file must not read the run journal."),
    )
    artifact_services.bind(workflow(), None)
    return artifact_services


def publish(services, *, content=MERGED, sources=SOURCES, definition=None, file_name="Sales.csv"):
    current = definition or services.state["workflow"]
    return materialize_workflow_merged_file(
        current, run_id="run", task_id="merge-task", conversation_id="conversation-1", actor_user_id="owner",
        merge_kind="tabular", documents=sources, file_name=file_name, output_format="csv",
        file_content=io.BytesIO(content), size_bytes=len(content), content_sha256=hashlib.sha256(content).hexdigest(),
        capability="file_merge", summary="Merged 2 row(s) from 2 file(s).", execution_check=lambda: None,
        upload=operations_upload,
    )


def download(services, artifact):
    response = services.download("owner", "conversation-1", artifact["artifact_message_id"])
    try:
        return response.get_data()
    finally:
        response.close()


def test_a_merged_file_is_uploaded_once_bound_to_its_run_and_downloads_exact_bytes(merge_services):
    artifact = publish(merge_services)
    binding = artifact["source_binding"]
    assert binding["version"] == 3 and binding["kind"] == "workflow_saved_output"
    assert binding["scope"] == {"type": "personal", "id": "owner"}
    assert binding["producer"] == {"workflow_id": "wf-merge", "run_id": "run", "task_id": "merge-task"}
    assert binding["source"]["kind"] == "workspace_merge" and binding["source"]["document_count"] == 2
    # Only the digest of the merged sources is kept, never their names or ids.
    assert "south" not in str(binding) and "north.csv" not in str(binding)
    assert (binding["content_sha256"], binding["size_bytes"]) == (hashlib.sha256(MERGED).hexdigest(), len(MERGED))
    message = merge_services.publication.messages.records[artifact["artifact_message_id"]]
    assert message["metadata"]["generated_artifact_source"] == binding
    assert message["metadata"]["generated_artifact_idempotency_key"] == f"generated-export:v1:{binding['export_key']}"
    assert message["filename"] == "Sales.csv" and message["conversation_id"] == "conversation-1"
    assert download(merge_services, artifact) == MERGED
    assert merge_services.blobs.writes == 1


def test_one_binding_serves_every_definition_version(merge_services):
    addresses = []
    for version in (1, 2, 3):
        definition = workflow(version)
        merge_services.bind(definition, None)
        artifact = publish(merge_services, definition=definition)
        addresses.append((artifact["artifact_message_id"], artifact["source_binding"]["export_key"]))
        assert download(merge_services, artifact) == MERGED
    # The definition version is not part of the file's identity, and no journal was read.
    assert len(set(addresses)) == 1
    assert merge_services.blobs.writes == 1


def test_a_replay_reuses_its_file_and_changed_sources_make_a_new_one(merge_services):
    first = publish(merge_services)
    assert publish(merge_services) == first
    assert merge_services.blobs.writes == 1
    changed = deepcopy(SOURCES)
    changed[0]["source_version"] = 4
    second = publish(merge_services, sources=changed)
    assert second["source_binding"]["export_key"] != first["source_binding"]["export_key"]
    assert second["artifact_message_id"] != first["artifact_message_id"]
    assert merge_services.blobs.writes == 2


@pytest.mark.parametrize("change", ["workflow", "conversation", "message_digest", "message_size",
                                    "message_name", "message_key", "binding_digest", "blob"])
def test_a_merged_file_is_refused_once_access_or_its_record_changes(merge_services, change):
    artifact = publish(merge_services)
    message = merge_services.publication.messages.records[artifact["artifact_message_id"]]
    metadata = message["metadata"]
    if change == "workflow":
        merge_services.state["workflow_allowed"] = False
    elif change == "conversation":
        merge_services.state["conversation_allowed"] = False
    elif change == "message_digest":
        metadata["generated_artifact_content_sha256"] = "0" * 64
    elif change == "message_size":
        metadata["generated_artifact_size_bytes"] += 1
    elif change == "message_name":
        message["filename"] = "Other.csv"
    elif change == "message_key":
        metadata["generated_artifact_idempotency_key"] = "workflow-merge:run:merge-task:" + "0" * 64
    elif change == "binding_digest":
        metadata["generated_artifact_source"]["content_sha256"] = "0" * 64
    else:
        merge_services.blobs.data[(artifact["blob_container"], artifact["blob_path"])] = b"changed"
    with pytest.raises((AnalysisResultUnavailable, PermissionError, ValueError)):
        download(merge_services, artifact)


def test_another_reader_and_a_moved_run_are_refused(merge_services, monkeypatch):
    artifact = publish(merge_services)
    binding = artifact["source_binding"]
    with pytest.raises(AnalysisResultUnavailable):
        load_workflow_artifact_binding("other-user", binding)
    # A run whose conversation is not the file's conversation does not authorize the file.
    personal = __import__("functions_personal_workflows")
    original = personal.get_personal_workflow_run
    monkeypatch.setattr(personal, "get_personal_workflow_run", lambda scope_id, run_id: {
        **original(scope_id, run_id), "conversation_id": "conversation-2",
    })
    message = merge_services.publication.messages.records[artifact["artifact_message_id"]]
    with pytest.raises(AnalysisResultUnavailable):
        authorize_workflow_saved_output_artifact("owner", message)


@pytest.mark.parametrize("field, value", [
    ("version", 4), ("kind", "workflow_merged_file"), ("scope", {"type": "public", "id": "owner"}),
    ("producer", {"workflow_id": "wf-merge", "run_id": "run"}), ("output_format", ""),
    ("file_name", "../Sales.csv"), ("size_bytes", 0), ("content_sha256", "abc"), ("blob_container", ""),
    ("export_key", "0" * 64), ("extra", True),
])
def test_a_malformed_or_rekeyed_binding_is_refused(merge_services, field, value):
    binding = deepcopy(publish(merge_services)["source_binding"])
    binding[field] = value
    with pytest.raises(AnalysisResultUnavailable):
        validate_workflow_artifact_binding(binding)
    # Changing any field without its key is refused too: the key is the digest of every other field.
    binding = deepcopy(publish(merge_services)["source_binding"])
    binding["source"]["document_count"] = 3
    with pytest.raises(AnalysisResultUnavailable):
        validate_workflow_artifact_binding(binding)


def test_the_history_card_is_authorized_against_the_binding(merge_services):
    artifact = publish(merge_services)
    message = deepcopy(merge_services.publication.messages.records[artifact["artifact_message_id"]])
    card = workflow_file_card(
        artifact, "conversation-1", capability="file_merge", output_format="csv",
        summary="Merged 2 row(s) from 2 file(s).", row_count=2, profile="exact_tabular_records_v1",
    )
    assistant = {"id": "reply", "conversation_id": "conversation-1", "role": "assistant", "content": "Merged.",
                 "metadata": {"generated_analysis_artifacts": [card]}}
    safe = history_messages(merge_services, [message, assistant])
    assert "generated_artifact_source" not in str(safe)
    assert safe[1]["metadata"]["generated_analysis_artifacts"][0]["artifact_message_id"] == artifact["artifact_message_id"]
    merge_services.state["workflow_allowed"] = False
    hidden = history_messages(merge_services, [message, assistant])
    assert hidden[1]["metadata"]["generated_analysis_artifacts"][0]["status"] == "unavailable"
