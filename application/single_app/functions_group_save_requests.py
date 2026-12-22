# functions_group_save_requests.py
"""The generated files waiting for a group's approval, grouped by the conversation they came from.

One busy conversation can send many files, so approvers decide them together. Each file is still
decided through its own request in ``functions_group_document_publication``.
"""

from config import cosmos_group_documents_container
from functions_group import assert_group_role
from functions_group_document_policy import GROUP_DOCUMENT_MANAGER_ROLES


MAX_PENDING_REQUESTS = 200


def _text(value):
    return str(value or "").strip()


def list_group_save_requests(user_id, group_id):
    """A group's waiting files, grouped by the conversation they came from.

    Approvers see every request; anyone else sees their own. The conversation is never named, because
    an approver may not be able to open it.
    """
    role = assert_group_role(user_id, group_id, allowed_roles=("Owner", "Admin", "DocumentManager", "User"))
    can_decide = role in GROUP_DOCUMENT_MANAGER_ROLES
    parameters = [{"name": "@group_id", "value": group_id}]
    own_only = ""
    if not can_decide:
        own_only = "AND c.generated_artifact_requested_by_user_id = @user_id "
        parameters.append({"name": "@user_id", "value": user_id})
    documents = list(cosmos_group_documents_container.query_items(
        query=(
            f"SELECT TOP {MAX_PENDING_REQUESTS} c.id, c._etag, c.file_name, c.generated_artifact_original_file_name, "
            "c.generated_artifact_source_conversation_id, c.generated_artifact_requested_by_user_id, "
            "c.generated_artifact_requested_by_display_name, c.generated_artifact_requested_at, "
            "c.generated_artifact_summary FROM c WHERE c.group_id = @group_id "
            f"AND c.generated_artifact_promotion_status = 'pending_approval' {own_only}"
        ),
        parameters=parameters, enable_cross_partition_query=True,
    ))
    groups = {}
    for document in sorted(documents, key=lambda item: _text(item.get("generated_artifact_requested_at"))):
        requester_id = _text(document.get("generated_artifact_requested_by_user_id"))
        key = (_text(document.get("generated_artifact_source_conversation_id")) or document["id"], requester_id)
        group = groups.setdefault(key, {
            "id": f"request-group-{len(groups) + 1}",
            "requested_by": _text(document.get("generated_artifact_requested_by_display_name")) or "A workspace member",
            "is_requester": requester_id == user_id,
            "requested_at": _text(document.get("generated_artifact_requested_at")),
            "files": [],
        })
        group["files"].append({
            "document_id": document["id"],
            "etag": _text(document.get("_etag")),
            "file_name": _text(document.get("generated_artifact_original_file_name")) or _text(document.get("file_name")),
            "summary": _text(document.get("generated_artifact_summary"))[:300],
        })
    return {"can_decide": can_decide, "groups": list(groups.values()), "truncated": len(documents) >= MAX_PENDING_REQUESTS}
