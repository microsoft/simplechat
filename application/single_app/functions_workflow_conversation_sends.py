# functions_workflow_conversation_sends.py
"""Queue an approved conversation send for a durable personal workflow task."""

import hashlib

from functions_conversation_handoff_runtime import enqueue_conversation_handoff
from functions_conversation_send_contract import normalize_conversation_send
from functions_workflow_definition_contract import validate_private_workflow_conversations


def _input_error(message):
    from functions_workflow_definition_contract import WorkflowInputError

    return WorkflowInputError(message)


def enqueue_workflow_conversation_send(
    workflow, run_id, task, *, actor_user_id=None, source_conversation_id=None,
    input_digest="", approval_override=None, enqueuer=None,
):
    """Queue an approved personal workflow conversation_send handoff."""
    if not isinstance(workflow, dict) or workflow.get("group_id") or workflow.get("durable_execution") is not True:
        raise _input_error("Conversation sends require a durable personal workflow and task approval.")
    validate_private_workflow_conversations(workflow)
    owner_id = str(workflow.get("user_id") or "")
    actor = str(actor_user_id or owner_id)
    if not owner_id or actor != owner_id:
        raise _input_error("Conversation sends can be executed only by the workflow owner.")
    task_approval = (task or {}).get("approval") or {}
    if task_approval.get("required") is not True or not (task or {}).get("conversation_send"):
        raise _input_error("Conversation sends require task approval.")
    configured = normalize_conversation_send(task["conversation_send"])
    source_id = source_conversation_id or workflow.get("conversation_id")
    if not source_id and configured.get("conversation_references"):
        source_id = configured["conversation_references"][0]["id"]
    if not source_id:
        raise _input_error("A source conversation is required for a workflow conversation send.")
    if enqueuer is None:
        enqueuer = enqueue_conversation_handoff
    approval = approval_override or {
        "kind": "workflow",
        "workflow_id": workflow["id"],
        "run_id": run_id,
        "task_id": task["id"],
        "unit_id": f"task:{task['id']}",
        "input_digest": input_digest,
        "definition_revision": workflow.get("definition_revision"),
        "approved_by": owner_id,
        "state": "approved",
    }
    request_id = hashlib.sha256(f"workflow:{workflow['id']}:{run_id}:{task['id']}".encode("utf-8")).hexdigest()
    return enqueuer(
        owner_id,
        source_id,
        configured["destination_conversation_id"],
        configured["instruction"],
        references=configured["conversation_references"],
        request_id=request_id,
        approval=approval,
        origin={
            "kind": "workflow",
            "workflow_id": workflow["id"],
            "run_id": run_id,
            "visited_conversation_ids": [source_id],
            "hop_count": 0,
        },
    )
