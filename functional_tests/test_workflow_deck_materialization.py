#!/usr/bin/env python3
# test_workflow_deck_materialization.py
"""
Functional test for a workflow file task that makes a PowerPoint deck.
Version: 1.0.212
Implemented in: 1.0.212

This test ensures that a slide deck a workflow task writes for its file (``prepared_for``) is
rendered by a file task into a real .pptx in the run's own conversation: the flow compiler
accepts the pair, the file downloads and opens with the declared slide count, a replay reuses the
prepared file without a second upload, and the binding is version 2 with the deck's format,
profile and source kind. It also ensures that the compiler refuses a deck file task whose
producer's content was not written for that file, so an unchecked deck never reaches the
renderer.

Uses the real flow compiler, journal, result stores, renderer, uploader and download route of
test_workflow_saved_output_artifacts with in-memory service doubles. No live Azure access.
"""

import copy
import io
import sys
from pathlib import Path

import pytest

sys.path.append(str(Path(__file__).resolve().parent))

from test_workflow_saved_output_artifacts import (  # noqa: E402,F401
    artifact_services,
    history_messages,
    operations_upload,
)
from test_analysis_artifact_publication import publication  # noqa: E402,F401
from test_workflow_for_each_execution import loop_runtime  # noqa: E402
from test_generated_file_office_bridge import deck_value  # noqa: E402
from functions_workflow_artifacts import materialize_workflow_file_output  # noqa: E402
from functions_workflow_definitions import WorkflowDefinitionError  # noqa: E402
from functions_workflow_deliverables import workflow_file_name
from functions_workflow_file_output import workflow_file_request, workflow_file_source_kind
from functions_workflow_execution import workflow_execution_scope  # noqa: E402
from functions_workflow_flow import compile_workflow_flow  # noqa: E402
from functions_workflow_flow_runner import WorkflowFlowRunner  # noqa: E402
from functions_workflow_results import (  # noqa: E402
    build_workflow_task_result,
    persist_workflow_task_result,
    workflow_result_summary,
)
from functions_workflow_runtime_store import WorkflowRuntimeLease  # noqa: E402
from functions_workflow_structured_execution import StructuredWorkflowExecution  # noqa: E402
from functions_workflow_validation import validate_workflow_task_output  # noqa: E402


DECK_FILE = {
    "deliverable": {"id": "deck", "description": "Findings deck"},
    "output_format": "pptx", "profile": "prepared_slide_deck_v1",
}
PREPARED_FOR = {"output_format": "pptx", "profile": "prepared_slide_deck_v1"}


def _task(identifier, **fields):
    return {
        "id": identifier, "type": "instructions", "name": identifier, "instructions": "Use only declared inputs.",
        "runner": {"type": "inherit"}, "document_action": {"type": "none"}, "inputs": [], "reference_ids": [],
        **fields,
    }


def deck_definition(contract=None):
    file_input = {
        "name": "content", "source": {"kind": "node_output", "node_id": "deck-node", "output": "json", "scope": "current"},
        "required": True, "expected_kind": "json", "allow_partial": False,
    }
    return {
        "id": "workflow", "user_id": "owner", "definition_version": 3, "durable_execution": True,
        "runner_type": "model", "chat_capabilities_enabled": False,
        "tasks": [
            _task("deck", output_contract=contract or {"kind": "json", "prepared_for": dict(PREPARED_FOR)}),
            _task("deck-file", inputs=[file_input], file_output=copy.deepcopy(DECK_FILE)),
        ],
        "flow": {"id": "root", "nodes": [
            {"id": "deck-node", "kind": "task", "task_id": "deck"},
            {"id": "file-node", "kind": "task", "task_id": "deck-file"},
        ], "outputs": [{
            "name": "deck", "source": {"kind": "node_output", "node_id": "deck-node", "output": "json", "scope": "current"},
            "required": True, "expected_kind": "json", "allow_partial": False,
        }]},
    }


def _run_deck_task(workflow, store):
    """Run the deck task with a fixed reply and return the receipt the file task reads."""
    outcomes = []
    with WorkflowRuntimeLease(store, owner_id="deck-worker") as lease:
        execution = StructuredWorkflowExecution(store, lease, workflow, "run")
        with workflow_execution_scope(execution):
            flow = WorkflowFlowRunner(workflow, "run", execution, outcomes, actor_user_id="owner")
            for current in flow.tasks():
                resolved = flow.resolve(current["inputs"])
                if current.get("file_output"):
                    return resolved["consumed_inputs"][0]
                result = execution.run_unit(
                    f"task:{current['id']}",
                    lambda: {"reply": "", "authoritative_result": {"kind": "json", "value": deck_value()}},
                    inputs={"task": current, "receipts": resolved["consumed_inputs"],
                            "iteration_inputs": resolved["iteration_inputs"]},
                    replay_safe=True,
                )
                attempt = execution.unit(f"task:{current['id']}")["attempt"]
                envelope = build_workflow_task_result(result, workflow=workflow, run_id="run", task=current, attempt_count=attempt)
                envelope["consumed_inputs"] = resolved["consumed_inputs"]
                envelope["workflow_validation"] = validate_workflow_task_output(envelope, current["output_contract"])
                assert envelope["workflow_validation"]["status"] == "valid", envelope["workflow_validation"]
                manifest, reference = persist_workflow_task_result(
                    envelope, workflow=workflow, run_id="run", task_id=current["id"], settings={},
                )
                outcomes.append({
                    "task": current, "status": "succeeded", "attempt_count": attempt,
                    "execution_id": execution.execution_id(), "iteration_path": [],
                    "consumed_inputs": resolved["consumed_inputs"],
                    "result": {**result, "workflow_result": workflow_result_summary(manifest, reference),
                               "workflow_validation": envelope["workflow_validation"]},
                })
    raise AssertionError("The file task was never reached.")


def _materialize(workflow, store, services, receipt):
    file_task = next(task for task in workflow["tasks"] if task.get("file_output"))
    with WorkflowRuntimeLease(store, owner_id="file-worker") as lease:
        execution = StructuredWorkflowExecution(store, lease, workflow, "run", settings=services.settings)
        with workflow_execution_scope(execution):
            return materialize_workflow_file_output(
                execution, receipt, workflow_file_request(file_task["file_output"]),
                source_kind=workflow_file_source_kind(file_task["file_output"], "json"),
                file_name=workflow_file_name(file_task["file_output"]), actor_user_id="owner",
                conversation_id="conversation-1", upload=operations_upload,
            )


def test_a_deck_written_for_its_file_renders_to_a_pptx_in_the_run_conversation(artifact_services, monkeypatch):
    from pptx import Presentation

    workflow, store, _container, _clock = loop_runtime(monkeypatch, definition=deck_definition())
    artifact_services.bind(workflow, store)
    receipt = _run_deck_task(workflow, store)
    artifact = _materialize(workflow, store, artifact_services, receipt)

    assert artifact["file_name"] == "Findings_deck.pptx"
    assert artifact["output_format"] == "pptx"
    assert artifact["profile"] == "prepared_slide_deck_v1"
    assert artifact["source_kind"] == "structured_value"
    binding = artifact["source_binding"]
    assert binding["version"] == 2
    assert (binding["output_format"], binding["profile"], binding["source_kind"]) == (
        "pptx", "prepared_slide_deck_v1", "structured_value",
    )

    response = artifact_services.download("owner", "conversation-1", artifact["artifact_message_id"])
    try:
        body = response.get_data()
    finally:
        response.close()
    deck = Presentation(io.BytesIO(body))
    assert len(deck.slides) == deck_value()["slide_count"]

    # A replay of the same unit reuses the prepared file under the same key.
    assert _materialize(workflow, store, artifact_services, receipt) == artifact
    assert artifact_services.blobs.writes == 1


@pytest.mark.parametrize("contract", [
    {"kind": "json"},
    {"kind": "json", "schema": {"type": "object"}},
    {"kind": "json", "prepared_for": {"output_format": "json", "profile": "structured_value_v1"}},
])
def test_a_deck_file_whose_content_was_not_written_for_it_is_refused_when_compiled(contract):
    with pytest.raises(WorkflowDefinitionError) as caught:
        compile_workflow_flow(deck_definition(contract))
    assert "prepared_for" in str(caught.value), str(caught.value)


def test_an_open_profile_file_needs_no_prepared_content():
    definition = deck_definition({"kind": "json", "schema": {"type": "object"}})
    definition["tasks"][1]["file_output"] = {
        "deliverable": {"id": "facts", "description": "Key facts"}, "output_format": "yaml",
        "profile": "structured_value_v1",
    }
    compiled = compile_workflow_flow(definition)
    assert compiled["tasks"][1]["file_output"]["output_format"] == "yaml"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
