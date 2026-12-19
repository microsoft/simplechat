# functions_m365_workflow_access.py
"""
Who may run a Microsoft 365 workflow into a conversation, and the workflow as it is stored now.

The Microsoft 365 runtime and conversation memory both check these, and the runtime reaches
conversation memory through the Microsoft 365 file runtime, so the checks sit below both.
"""

from azure.cosmos.exceptions import CosmosResourceNotFoundError

from config import cosmos_conversations_container
from cosmos_document_utils import normalize_cosmos_document
from functions_collaboration import (
    assert_user_can_participate_in_collaboration_conversation,
    build_conversation_participation_context,
    get_collaboration_conversation,
)
from functions_m365_approvals import M365PolicyError
from functions_workflow_alert_safety import sanitize_workflow_alert_record
from functions_workflow_definitions import workflow_definition_for_editor


def _conversation_access(user_id, conversation_id):
    try:
        conversation = cosmos_conversations_container.read_item(
            item=conversation_id, partition_key=conversation_id,
        )
    except CosmosResourceNotFoundError:
        return None, None, None
    access = build_conversation_participation_context(user_id, conversation)
    shared_id = access.get("collaboration_conversation_id")
    shared = None
    if shared_id:
        shared = get_collaboration_conversation(shared_id)
        assert_user_can_participate_in_collaboration_conversation(user_id, shared)
    return conversation, access, shared


def workflow_destination_access(actor, workflow, conversation_id):
    """A workflow's output audience can be shared even when its backing chat is hidden."""
    from functions_group import assert_group_role, find_group_by_id
    group_id = workflow.get("group_id")
    if group_id:
        assert_group_role(actor, group_id, ("Owner", "Admin", "DocumentManager", "User"))
        run_as = workflow.get("m365_run_as_user_id")
        if run_as:
            assert_group_role(run_as, group_id, ("Owner", "Admin", "DocumentManager", "User"))
    elif actor != workflow["user_id"]:
        raise PermissionError("This personal workflow is not available to this user.")
    elif workflow.get("m365_run_as_user_id") not in (None, "", workflow["user_id"]):
        raise PermissionError("A personal workflow must use its owner's connected account.")
    if workflow.get("conversation_id") != conversation_id:
        raise PermissionError("This conversation is not the workflow's approved destination.")
    conversation, access, shared = _conversation_access(workflow["user_id"], conversation_id)
    if conversation is None:
        raise LookupError("The workflow conversation was not found.")
    if shared is None and group_id:
        group = find_group_by_id(group_id)
        if not group:
            raise LookupError("The workflow group was not found.")
        shared = {
            "id": f"workflow-{workflow['id']}",
            "scope": {"type": "group", "group_id": group_id},
            "participants": {
                key: group.get(key) for key in ("owner", "admins", "documentManagers", "users")
            },
            "status": group.get("status", "active"),
        }
    elif shared is None and workflow.get("m365_run_as_user_id") != workflow["user_id"]:
        shared = {
            "id": f"workflow-{workflow['id']}",
            "scope": {"type": "personal", "owner_id": workflow["user_id"]},
            "participants": [workflow["user_id"]],
            "status": "active",
        }
    return conversation, access, shared


def load_current_workflow(workflow):
    """Read authoritatively: only a scoped 404 or deletion tombstone means missing."""
    # Storage handles resolve at execution time, after workflow/runtime bootstrap.
    # The UI getters deliberately hide storage errors and cannot establish deletion.
    from config import cosmos_group_workflows_container, cosmos_personal_workflows_container

    group_id = workflow.get("group_id")
    container = cosmos_group_workflows_container if group_id else cosmos_personal_workflows_container
    partition = group_id or workflow["user_id"]
    try:
        current = normalize_cosmos_document(container.read_item(
            item=workflow["id"], partition_key=partition,
        ))
    except CosmosResourceNotFoundError as error:
        raise M365PolicyError("m365_workflow_missing", "The workflow no longer exists.") from error
    if (
        current.get("id") != workflow["id"]
        or current.get("group_id" if group_id else "user_id") != partition
    ):
        raise PermissionError("The workflow does not match its stored scope.")
    if current.get("deleting") is True or current.get("status") == "deleting":
        raise M365PolicyError("m365_workflow_missing", "The workflow no longer exists.")
    cleaned = sanitize_workflow_alert_record({
        key: value for key, value in current.items() if not str(key).startswith("_")
    })
    return workflow_definition_for_editor(cleaned)
