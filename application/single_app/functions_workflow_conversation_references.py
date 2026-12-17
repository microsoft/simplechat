# functions_workflow_conversation_references.py
"""Private conversation reference bindings for personal workflows.

Version: 0.261.381
"""

from copy import deepcopy
import hashlib
import json

from functions_conversation_reference_runtime import resolve_conversation_snapshot
from functions_conversation_references import ConversationReferenceError, normalize_conversation_references
from functions_workflow_definitions import (
    WorkflowDefinitionError,
    normalize_workflow_conversation_references,
    validate_private_workflow_conversations,
)


def _input_error(message):
    from functions_workflow_definition_contract import WorkflowInputError

    return WorkflowInputError(message)


def load_workflow_conversation_reference(
    workflow, reference, *, actor_user_id=None, query="", snapshot=None, resolver=None,
):
    """Resolve fresh bounded private conversation excerpts for a personal workflow run."""
    if not isinstance(workflow, dict) or workflow.get("group_id") or not workflow.get("user_id"):
        raise _input_error("Conversation references are available only in private personal workflows.")
    try:
        validate_private_workflow_conversations(workflow)
        normalized = normalize_workflow_conversation_references(
            [reference], user_id=workflow["user_id"], group_id=workflow.get("group_id") or "",
        )[0]
    except WorkflowDefinitionError as exc:
        raise _input_error(str(exc)) from exc
    owner_id = str(workflow["user_id"])
    actor = str(actor_user_id or owner_id)
    if actor != owner_id:
        raise _input_error("Conversation references can be resolved only by the workflow owner.")
    prior_snapshot = snapshot.get("snapshot") if isinstance(snapshot, dict) else None
    try:
        resolved = resolve_conversation_snapshot(
            owner_id,
            normalized["conversation_references"],
            query=query or "",
            destination_id=workflow.get("conversation_id") or None,
            snapshot=prior_snapshot,
            resolver=resolver,
        )
    except ConversationReferenceError as exc:
        raise _input_error(exc.public_message) from exc
    source = {
        "kind": "conversation",
        "reference_id": normalized["reference_id"],
        "scope_type": "personal",
        "scope_id": owner_id,
        "conversation_ids": [item["id"] for item in normalized["conversation_references"]],
        "source_version": resolved["revision"],
        "content_sha256": hashlib.sha256(resolved["prompt"].encode("utf-8")).hexdigest(),
    }
    if snapshot is not None and snapshot.get("source") != source:
        raise _input_error(
            "A conversation reference changed during this run. Start a new run to use the updated source."
        )
    return {
        "reference_id": normalized["reference_id"],
        "name": normalized["name"],
        "conversation_references": deepcopy(normalized["conversation_references"]),
        "source": source,
        "snapshot": resolved,
        "excerpts": deepcopy(resolved.get("excerpts") or []),
        "partial": bool(resolved.get("partial")),
        "text": resolved["prompt"],
    }


def resolve_workflow_conversation_inputs(
    workflow, task, *, actor_user_id=None, query="", load_conversation_reference=None,
    conversation_reference_cache=None, resolver=None,
):
    """Resolve a workflow task's bound private conversation references."""
    configured = workflow.get("conversation_reference_inputs") or []
    if not configured and "conversation_reference_ids" not in (task or {}):
        return {"references": [], "sources": [], "context": ""}
    try:
        validate_private_workflow_conversations(workflow)
        normalized_inputs = normalize_workflow_conversation_references(
            configured, user_id=workflow.get("user_id") or "", group_id=workflow.get("group_id") or "",
        )
    except WorkflowDefinitionError as exc:
        raise _input_error(str(exc)) from exc
    by_id = {item["reference_id"]: item for item in normalized_inputs}
    selected_ids = (task or {}).get("conversation_reference_ids")
    if selected_ids is not None:
        if not isinstance(selected_ids, list) or set(selected_ids) - set(by_id):
            raise _input_error("A selected conversation input is missing from this workflow.")
        selected = [by_id[item] for item in selected_ids if item in by_id]
    else:
        selected = list(normalized_inputs)
    loader = load_conversation_reference or (
        lambda entry, snapshot=None: load_workflow_conversation_reference(
            workflow, entry, actor_user_id=actor_user_id,
            query=query or (task or {}).get("instructions") or "",
            snapshot=snapshot, resolver=resolver,
        )
    )
    cache = conversation_reference_cache if conversation_reference_cache is not None else {}
    resolved_items = []
    for entry in selected:
        item = loader(entry, snapshot=cache.get(entry["reference_id"]))
        cache[entry["reference_id"]] = item
        resolved_items.append(item)
    return {
        "references": resolved_items,
        "sources": [dict(item["source"]) for item in resolved_items],
        "context": (
            json.dumps(
                {
                    "conversation_references": [
                        {
                            "reference_id": item["reference_id"],
                            "name": item["name"],
                            "source": item["source"],
                            "excerpts": item.get("excerpts") or [],
                            "partial": bool(item.get("partial")),
                            "text": item["text"],
                        }
                        for item in resolved_items
                    ]
                },
                ensure_ascii=False,
                sort_keys=True,
            )
            if resolved_items else ""
        ),
    }
