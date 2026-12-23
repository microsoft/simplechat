# functions_artifact_publication_access.py
"""Who may read the status of a publication a workflow made.

Publishing reads the workflow's saved results, and proving a saved result's lineage checks this
access, so the check sits below both.
"""

from azure.cosmos.exceptions import CosmosResourceNotFoundError

from config import cosmos_group_documents_container, cosmos_public_documents_container, cosmos_user_documents_container
from functions_group import assert_group_role
from functions_public_workspaces import find_public_workspace_by_id


def authorize_publication_status_read(user_id, status, *, actor_user_id):
    """A workflow viewer does not inherit the publisher's destination permissions."""
    destination = status["destination"]
    scope = destination["workspace_scope"]
    if scope == "personal":
        if user_id != actor_user_id:
            raise PermissionError("This publication destination is private to its requester.")
        container = cosmos_user_documents_container
    elif scope == "group":
        assert_group_role(user_id, destination["group_id"], allowed_roles=("Owner", "Admin", "DocumentManager", "User"))
        container = cosmos_group_documents_container
    elif scope == "public" and find_public_workspace_by_id(destination["public_workspace_id"]):
        container = cosmos_public_documents_container
    else:
        raise PermissionError("Publication destination access could not be confirmed.")
    try:
        document = container.read_item(item=status["document_id"], partition_key=status["document_id"])
    except CosmosResourceNotFoundError:
        return
    field = {"personal": "user_id", "group": "group_id", "public": "public_workspace_id"}[scope]
    if (
        document.get(field) != (actor_user_id if scope == "personal" else destination[field])
        or document.get("generated_artifact_publication_receipt_id") != status["id"]
    ):
        raise PermissionError("Publication destination access could not be confirmed.")
