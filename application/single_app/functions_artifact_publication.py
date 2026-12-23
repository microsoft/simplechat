# functions_artifact_publication.py
"""Explicit workspace publication of existing artifacts, with scoped retry receipts."""

from copy import deepcopy
from contextlib import ExitStack
from datetime import datetime, timezone
import hashlib
import json
import os
import uuid

from azure.core import MatchConditions
from azure.core.exceptions import AzureError
from azure.cosmos.exceptions import CosmosHttpResponseError, CosmosResourceNotFoundError

from config import (
    cosmos_conversations_container,
    cosmos_group_documents_container,
    cosmos_messages_container,
    cosmos_notifications_container,
    cosmos_public_documents_container,
    cosmos_user_documents_container,
)
from content_screening.access import public_document_payload
from content_screening.contracts import SCREENING_FIELD, ScreeningError, generated_screening_exemption, screening_active
from functions_appinsights import log_event
from functions_artifact_publication_readiness import (
    PUBLICATION_BINDING, PUBLICATION_SCREENING_HOLD_MESSAGE, inspect_publication_readiness,
    publication_binding_matches, publication_handoff_observed, publication_processing_observation,
)
from functions_artifact_publication_status import public_publication_status
from functions_collaboration import build_conversation_participation_context
from functions_document_provenance import publication_origin_fields
from functions_documents import allowed_file, create_document, update_document
from functions_generated_file_approvals import assert_generated_file_approval_allows_download
from functions_generated_artifact_sources import authorize_generated_artifact_source, has_generated_artifact_source
from functions_group import assert_group_role, check_group_status_allows_operation, find_group_by_id
from functions_group_document_policy import GROUP_DOCUMENT_MANAGER_ROLES
from functions_notifications import (
    create_group_notification, create_notification, create_public_workspace_notification,
    delete_notifications_by_metadata, get_notifications_by_metadata,
)
from functions_orchestration_execution_policy import (
    OrchestrationFilePolicyError,
    require_generated_file_publication_allowed,
)
from functions_personal_workflows import normalize_workflow_publication
from functions_public_workspaces import (
    check_public_workspace_status_allows_operation,
    find_public_workspace_by_id,
    get_user_role_in_public_workspace,
)
from functions_saved_analysis import authorize_analysis_artifact
from functions_simplechat_operations import (
    _write_temp_generated_file,
    assert_generated_chat_artifact_is_published_for_user,
    download_blob_content,
    queue_generated_document_processing,
)
from utils_cache import invalidate_group_search_cache, invalidate_personal_search_cache
from public_errors import PublicLookupError, PublicPermissionError, PublicValueError


RECEIPTS_FIELD = "generated_artifact_workspace_publications"
MAX_ARTIFACT_PUBLICATION_REQUESTS = 100
WORKSPACE_SAVE_REQUEST_ID = "manual"
PUBLICATION_CONVERSATION_FIELD = "publication_conversation_id"
PUBLICATION_REQUEST_TYPE = "generated_artifact_promotion"


def _text(value, label):
    if not isinstance(value, str) or not value.strip() or len(value) > 1024:
        raise PublicValueError(f"{label} is required.")
    return value.strip()


def _authorize_artifact(user_id, conversation_id, message_id):
    conversation = cosmos_conversations_container.read_item(item=conversation_id, partition_key=conversation_id)
    build_conversation_participation_context(user_id, conversation)
    artifact = cosmos_messages_container.read_item(item=message_id, partition_key=conversation_id)
    metadata = artifact.get("metadata") or {}
    if (
        artifact.get("id") != message_id or artifact.get("conversation_id") != conversation_id
        or artifact.get("role") != "file" or not metadata.get("is_generated_chat_artifact")
        or artifact.get("file_content_source") != "blob"
        or not artifact.get("blob_container") or not artifact.get("blob_path")
    ):
        raise PublicLookupError("Generated artifact is unavailable.")
    assert_generated_file_approval_allows_download(user_id, artifact)
    assert_generated_chat_artifact_is_published_for_user(user_id, artifact)
    authorize_generated_artifact_source(
        user_id, artifact, for_publication=True, native_authorizer=authorize_analysis_artifact,
    )
    return artifact


def _authorize_destination(user_id, destination, *, operation="upload"):
    if not isinstance(destination, dict):
        raise PublicValueError("Choose an explicit publication destination.")
    scope = _text(destination.get("workspace_scope"), "Publication destination").lower()
    if scope not in {"personal", "group", "public"}:
        raise PublicValueError("Publication destination must be personal, group, or public.")
    field = {"group": "group_id", "public": "public_workspace_id"}.get(scope)
    if any(destination.get(key) for key in ("group_id", "public_workspace_id") if key != field):
        raise PublicValueError("Publication must have exactly one destination.")
    normalized = {"workspace_scope": scope}
    if scope == "personal":
        return normalized, "your personal workspace", cosmos_user_documents_container
    target_id = _text(destination.get(field), "Publication workspace id")
    normalized[field] = target_id
    if scope == "group":
        assert_group_role(user_id, target_id, allowed_roles=("Owner", "Admin", "DocumentManager", "User"))
        workspace = find_group_by_id(target_id)
        if not workspace:
            raise PublicLookupError("Publication workspace is unavailable.")
        allowed, _ = check_group_status_allows_operation(workspace, operation)
        container = cosmos_group_documents_container
    else:
        workspace = find_public_workspace_by_id(target_id)
        if not workspace or get_user_role_in_public_workspace(workspace, user_id) not in {
            "Owner", "Admin", "DocumentManager",
        }:
            raise PublicPermissionError("You cannot publish to this public workspace.")
        allowed, _ = check_public_workspace_status_allows_operation(workspace, operation)
        container = cosmos_public_documents_container
    if not allowed:
        raise PublicPermissionError(
            "This workspace does not currently allow uploads." if operation == "upload"
            else "This workspace does not currently allow publication cleanup."
        )
    return normalized, str(workspace.get("name") or f"{scope} workspace"), container


def is_direct_group_save(receipt):
    """True for a save by someone who approves the group's documents, which needs no second approval."""
    return ((receipt or {}).get("decision") or {}).get("self_approved") is True


def group_save_is_direct(user_id, group_id):
    """Whether this person's save needs no approval, because they manage the group's documents."""
    try:
        assert_group_role(user_id, group_id, allowed_roles=GROUP_DOCUMENT_MANAGER_ROLES)
    except PermissionError:
        return False
    return True


def _own_workspace_saves(user_id, artifact, destination):
    """This person's saves of this file to one destination, oldest first. Workflow publications have other ids."""
    receipts = ((artifact.get("metadata") or {}).get(RECEIPTS_FIELD) or {}).values()
    return sorted(
        (
            receipt for receipt in receipts
            if receipt.get("actor_user_id") == user_id and receipt.get("destination") == destination
            and str(receipt.get("request_id") or "").split(":", 1)[0] == WORKSPACE_SAVE_REQUEST_ID
        ),
        key=lambda receipt: str(receipt.get("created_at") or ""),
    )


def workspace_save_request_id(user_id, artifact, destination):
    """The id that makes repeated saves one save.

    Pressing Save again returns the save that exists. A new id is given only when the last one is over:
    the person cancelled it, or its document was deleted from the workspace.
    """
    saves = _own_workspace_saves(user_id, artifact, destination)
    if not saves:
        return WORKSPACE_SAVE_REQUEST_ID
    last = saves[-1]
    choice = (last.get("decision") or {}).get("choice")
    created = (last.get("stages") or {}).get("create") == "complete"
    container = {
        "personal": cosmos_user_documents_container, "group": cosmos_group_documents_container,
        "public": cosmos_public_documents_container,
    }[destination["workspace_scope"]]
    over = choice == "cancelled" or (
        choice != "rejected" and created and _destination_document(container, last) is None
    )
    return f"{WORKSPACE_SAVE_REQUEST_ID}:{len(saves) + 1}" if over else last["request_id"]


def _artifact_identity(artifact):
    metadata = artifact.get("metadata") or {}
    identity = {
        "conversation_id": artifact["conversation_id"],
        "message_id": artifact["id"],
        "blob_container": artifact["blob_container"],
        "blob_path": artifact["blob_path"],
        "producer": metadata.get("analysis_producer"),
        "contexts": metadata.get("analysis_result_contexts"),
        "content_sha256": metadata.get("generated_artifact_content_sha256"),
    }
    if has_generated_artifact_source(metadata):
        identity["generated_source"] = deepcopy(metadata.get("generated_artifact_source"))
        identity["source_required"] = metadata.get("generated_artifact_source_required")
    return identity


def _artifact_producer(artifact):
    metadata = artifact.get("metadata") or {}
    if has_generated_artifact_source(metadata):
        binding = metadata["generated_artifact_source"]
        return {"kind": binding["kind"], **binding["producer"]}
    return metadata.get("analysis_producer")


def _publication_destination(publication):
    return {key: value for key, value in publication.items()
            if key not in {"artifact_format", "completion_policy", "source_kind"}}


def _read_publication_artifact_content(artifact, resources, expected_digest, *, check=None):
    if has_generated_artifact_source(artifact.get("metadata") or {}):
        # The existing transport verifies into bounded private storage before any handoff.
        from functions_simplechat_operations import open_generated_chat_artifact_stream

        if (artifact.get("metadata") or {}).get("generated_artifact_content_sha256") != expected_digest:
            raise PublicValueError("The generated artifact bytes changed.")
        return resources.enter_context(open_generated_chat_artifact_stream(artifact, check=check))
    content = download_blob_content(artifact["blob_container"], artifact["blob_path"])
    if hashlib.sha256(content).hexdigest() != expected_digest:
        raise PublicValueError("The generated artifact bytes changed.")
    return content


def _receipt_change(artifact, key, change):
    """CAS only this artifact's receipt; an unacknowledged write grants no execution right."""
    for _ in range(8):
        current = cosmos_messages_container.read_item(item=artifact["id"], partition_key=artifact["conversation_id"])
        if _artifact_identity(current) != _artifact_identity(artifact):
            raise PublicValueError("The generated artifact changed. Reload it before publishing.")
        receipts = (current.get("metadata") or {}).get(RECEIPTS_FIELD) or {}
        receipt = deepcopy(receipts.get(key))
        updated = change(receipt)
        if updated is None:
            return receipt, False
        require_generated_file_publication_allowed()
        if updated.get("completion_policy") and any(
            other_key != key and other.get("request_id") == updated.get("request_id")
            for other_key, other in receipts.items()
        ):
            raise PublicValueError("This publication request is already bound to different artifact bytes.")
        if receipt is None and len(receipts) >= MAX_ARTIFACT_PUBLICATION_REQUESTS:
            raise PublicValueError("This artifact has reached its publication request limit.")
        if not current.get("_etag"):
            raise RuntimeError("Conditional publication persistence is unavailable.")
        current = deepcopy(current)
        current.setdefault("metadata", {})[RECEIPTS_FIELD] = {**receipts, key: updated}
        try:
            cosmos_messages_container.replace_item(
                item=current["id"], body=current, etag=current["_etag"],
                match_condition=MatchConditions.IfNotModified,
            )
            return updated, True
        except CosmosHttpResponseError as exc:
            if exc.status_code != 412:
                raise
    raise RuntimeError("Publication is busy. Retry this same request.")


def _stage(artifact, receipt, name, *, complete=False):
    def change(current):
        if current is None:
            raise RuntimeError("Publication receipt is unavailable.")
        state = current.setdefault("stages", {}).get(name)
        if state == "complete" or (state and not complete):
            return None
        current["stages"][name] = "complete" if complete else "started"
        return current

    return _receipt_change(artifact, receipt["id"], change)[1]


def _destination_document(container, receipt):
    try:
        document = container.read_item(item=receipt["document_id"], partition_key=receipt["document_id"])
    except CosmosResourceNotFoundError:
        return None
    destination = receipt["destination"]
    scope_field = {"personal": "user_id", "group": "group_id", "public": "public_workspace_id"}[
        destination["workspace_scope"]
    ]
    expected_scope = receipt["actor_user_id"] if scope_field == "user_id" else destination[scope_field]
    if (
        document.get(scope_field) != expected_scope or document.get("file_name") != receipt["file_name"]
        or document.get("generated_artifact_publication_receipt_id") not in (None, receipt["id"])
    ):
        raise PublicPermissionError("The publication destination could not be confirmed.")
    return document


def _publication_destination_admits_approval(document):
    """Approval never overrides a screening hold on the destination itself.

    Generated destinations carry no screening marker, so approval proceeds. A destination
    enrolled before generated content was exempt is approved only once its release is
    available; otherwise the requester cancels and requests publication again.
    """
    if not screening_active() or SCREENING_FIELD not in document:
        return True
    return (public_document_payload(document).get(SCREENING_FIELD) or {}).get("available") is True


def artifact_publication_approval_available(document):
    """Read fresh receipt and destination evidence before offering an approval."""
    _artifact, receipt, _bound = read_artifact_publication_request(document)
    container = cosmos_group_documents_container if document.get("group_id") else cosmos_public_documents_container
    current = _destination_document(container, receipt)
    if current is None or current.get("_etag") != document.get("_etag"):
        return False
    return _publication_destination_admits_approval(current)



def _log_uncertain(stage, exc):
    log_event(
        "[SIMPLE_CHAT] Artifact publication needs reconciliation",
        {"stage": stage, "exception_type": type(exc).__name__}, debug_only=True,
    )


def _notification_exists(receipt, notification_type):
    return bool(list(cosmos_notifications_container.query_items(
        query=(
            "SELECT TOP 1 c.id FROM c WHERE c.metadata.publication_receipt_id = @receipt "
            "AND c.notification_type = @notification_type"
        ),
        parameters=[
            {"name": "@receipt", "value": receipt["id"]},
            {"name": "@notification_type", "value": notification_type},
        ],
        enable_cross_partition_query=True,
    )))


def _notify_once(artifact, receipt, stage, notification_type, create, *, before=None):
    require_generated_file_publication_allowed()
    if _stage(artifact, receipt, stage):
        if before is not None:
            before()
        require_generated_file_publication_allowed()
        try:
            if create():
                _stage(artifact, receipt, stage, complete=True)
                return
        except OrchestrationFilePolicyError:
            raise
        except (AzureError, OSError, RuntimeError) as exc:
            _log_uncertain(stage, exc)
    if _notification_exists(receipt, notification_type):
        _stage(artifact, receipt, stage, complete=True)


def _open_conversation_notice(notification_type, conversation_id, scope_args, user_id=None):
    """A notice about this conversation's waiting files that nobody has read yet."""
    notices = get_notifications_by_metadata(
        metadata_filters={
            **scope_args, PUBLICATION_CONVERSATION_FIELD: conversation_id, "request_type": PUBLICATION_REQUEST_TYPE,
        },
        notification_types=[notification_type],
    )
    return next(
        (
            notice for notice in notices
            if not notice.get("read_by") and not notice.get("dismissed_by")
            and (user_id is None or notice.get("user_id") == user_id)
        ),
        None,
    )


def clear_settled_publication_notices(document):
    """Remove a conversation's waiting notices once none of its files are waiting any more."""
    conversation_id = document.get("generated_artifact_source_conversation_id")
    field = "group_id" if document.get("group_id") else "public_workspace_id"
    if not conversation_id or not document.get(field):
        return
    container = cosmos_group_documents_container if field == "group_id" else cosmos_public_documents_container
    try:
        waiting = list(container.query_items(
            query=(
                f"SELECT TOP 1 c.id FROM c WHERE c.{field} = @scope_id AND c.id != @document_id "
                "AND c.generated_artifact_source_conversation_id = @conversation_id "
                "AND c.generated_artifact_promotion_status = 'pending_approval'"
            ),
            parameters=[
                {"name": "@scope_id", "value": document[field]},
                {"name": "@document_id", "value": document["id"]},
                {"name": "@conversation_id", "value": conversation_id},
            ],
            enable_cross_partition_query=True,
        ))
        if not waiting:
            delete_notifications_by_metadata(
                metadata_filters={
                    field: document[field], PUBLICATION_CONVERSATION_FIELD: conversation_id,
                    "request_type": PUBLICATION_REQUEST_TYPE,
                },
                notification_types=["approval_request_pending", "approval_request_pending_submitter"],
            )
    except Exception as exc:
        # The decision is already saved, so nothing here may make it look unconfirmed. A notice left
        # behind only links to a list with nothing waiting.
        _log_uncertain("conversation_notice_cleanup", exc)


def _publication_response(artifact, receipt, container):
    receipt, _ = _receipt_change(artifact, receipt["id"], lambda current: None)
    document = _destination_document(container, receipt)
    if receipt.get("completion_policy"):
        return _completion_response(receipt, document)
    scope = receipt["destination"]["workspace_scope"]
    stages = receipt.get("stages") or {}
    direct = is_direct_group_save(receipt)
    required = ["create", "prepare", "queue"] if scope == "personal" else [
        "create", "prepare", "approval_queue",
    ] if direct else [
        "create", "prepare", "workspace_notification", "submitter_notification",
    ]
    unresolved = [stage for stage in required if stages.get(stage) != "complete"]
    state = "uncertain" if unresolved or not document else ("queued" if scope == "personal" else "pending_approval")
    if direct and state == "pending_approval":
        state = "approved"
    elif document and not direct and document.get("generated_artifact_promotion_status") in {"approved", "approval_failed"}:
        state = document["generated_artifact_promotion_status"]
        unresolved = []
    choice = (receipt.get("decision") or {}).get("choice")
    if choice in {"rejected", "cancelled"}:
        state, unresolved = choice, []
    message = {
        "queued": "Generated artifact added to your personal workspace.",
        "pending_approval": "Generated artifact submitted to the destination workspace for approval.",
        "approved": "Saved to the group workspace." if direct else "This artifact publication has already been approved.",
        "rejected": "The workspace did not approve this file.",
        "cancelled": "This request was cancelled.",
        "approval_failed": "The existing approval could not finish processing. No second copy was created.",
        "uncertain": "Publication could not be fully confirmed. Check the existing destination; no second copy was created.",
    }[state]
    return {
        "message": message,
        **receipt["destination"],
        "approval_required": scope != "personal" and not direct,
        "document": {
            "id": receipt["document_id"], "file_name": receipt["file_name"],
            "status": document.get("status") if document else "Publication unconfirmed",
        },
        "publication": {
            "id": receipt["id"], "state": state, "document_id": receipt["document_id"],
            "destination": receipt["destination"], "unresolved_stages": unresolved,
        },
    }


def _completion_response(receipt, document):
    scope = receipt["destination"]["workspace_scope"]
    required = ["create", "prepare", "queue"] if scope == "personal" else [
        "create", "prepare", "workspace_notification", "submitter_notification",
    ]
    decision = (receipt.get("decision") or {}).get("choice", "pending")
    if decision not in {"pending", "approved", "rejected", "cancelled"}:
        raise PublicValueError("The saved publication decision is unsupported.")
    if decision == "approved":
        required.append("approval_queue")
    unresolved = [name for name in required if receipt.get("stages", {}).get(name) != "complete"]
    processing = publication_processing_observation(receipt, document)
    if processing == "not_started" and receipt.get("stages", {}).get("queue") == "complete":
        processing = "queued"
    status = {
        "version": 1, "id": receipt["id"], "document_id": receipt["document_id"],
        "document_version": receipt.get("document_version"), "destination": deepcopy(receipt["destination"]),
        "completion_policy": receipt["completion_policy"], "policy_satisfied": False,
        "state": "uncertain", "submission": "uncertain" if unresolved else "confirmed",
        "approval": "not_required" if scope == "personal" else decision,
        "processing": processing, "screening": "not_required", "index": "pending",
        "reason_code": "", "retryable": False, "unresolved_stages": unresolved,
    }
    facts = {}
    if publication_binding_matches(receipt, document):
        facts = inspect_publication_readiness(receipt, document, check_index=False)
        status.update({key: facts[key] for key in ("processing", "screening", "index")})
        if status["processing"] == "not_started" and any(
            receipt.get("stages", {}).get(stage) == "complete" for stage in ("queue", "approval_queue")
        ):
            status["processing"] = "queued"
    if decision in {"rejected", "cancelled"}:
        status.update(state=decision, reason_code=f"publication_{decision}")
    elif document is None and receipt.get("stages", {}).get("create") != "complete":
        status.update(reason_code="publication_effect_uncertain", retryable=True)
    elif document is None:
        status.update(state="unavailable", reason_code="publication_destination_unavailable")
    elif not publication_binding_matches(receipt, document):
        status.update(state="content_changed", reason_code="publication_revision_changed")
    elif document.get("generated_artifact_promotion_status") == "approval_failed" and receipt.get("stages", {}).get("approval_queue") != "complete":
        status.update(state="approval_failed", approval="failed", reason_code="publication_approval_failed", retryable=True)
    elif unresolved:
        status.update(reason_code="publication_effect_uncertain", retryable=True)
    elif facts.get("reason_code") == "publication_content_changed":
        status.update(state="content_changed", reason_code="publication_content_changed")
    elif status["processing"] == "failed":
        status.update(state="processing_failed", reason_code="publication_processing_failed", retryable=True)
    elif receipt["completion_policy"] == "submitted":
        status.update(state="submitted", policy_satisfied=True)
    elif status["approval"] == "pending":
        status["state"] = "waiting_approval"
    elif receipt["completion_policy"] == "approved":
        status.update(state="approved", policy_satisfied=True)
    else:
        status.update(inspect_publication_readiness(receipt, document))
        reason = status["reason_code"]
        if reason:
            status.update(
                state="content_changed" if reason in {"publication_content_changed", "publication_revision_changed"} else
                "processing_failed" if reason == "publication_processing_failed" else "unavailable",
                retryable=reason in {"publication_processing_failed", "publication_screening_unavailable"},
            )
        elif status["index"] == "ready":
            status.update(state="indexed_ready", policy_satisfied=True)
        else:
            status["state"] = (
                "waiting_screening" if status["screening"] in {"pending", "held"} else
                "waiting_index" if status["processing"] == "complete" else "waiting_processing"
            )
    messages = {
        "submitted": "The existing artifact was submitted. Approval and index readiness were not requested.",
        "approved": "Publication approval is satisfied. Index readiness was not requested.",
        "indexed_ready": "The original artifact's exact destination revision is indexed and available.",
        "waiting_approval": "Waiting for destination approval in the existing workspace review.",
        "waiting_processing": "Waiting for the existing destination document to finish processing.",
        "waiting_screening": "Waiting for the destination's content screening and review.",
        "waiting_index": "Waiting for the complete destination revision to become visible in the index.",
        "uncertain": "An existing publication effect could not be confirmed. Check the same receipt; do not create another copy.",
        "rejected": "The destination rejected this publication. Cancel this run before starting a new request.",
        "cancelled": "The destination publication request was cancelled.",
        "approval_failed": "Destination approval could not finish processing. Check the existing request.",
        "processing_failed": "The existing destination document could not finish processing.",
        "unavailable": "The exact destination or its readiness proof is unavailable. No replacement was published.",
        "content_changed": "The destination content or revision changed. The original publication policy was not satisfied.",
    }
    return {
        "message": messages[status["state"]], **receipt["destination"], "approval_required": scope != "personal",
        "document": {"id": receipt["document_id"], "file_name": receipt["file_name"]},
        "publication": public_publication_status(status),
    }


def publish_generated_chat_artifact_for_user(
    user_id, *, conversation_id, message_id, destination, request_id, requester_display_name="", file_name="",
    completion_policy=None, source_receipt=None, execution_check=None, workspace_save=False,
):
    """``workspace_save`` is a person's own save, not a workflow's publication step: someone who approves
    the group's documents saves to it directly, and requests from one conversation share a notice."""
    require_generated_file_publication_allowed()
    with ExitStack() as resources:
        return _publish_generated_chat_artifact_for_user(
            user_id, conversation_id=conversation_id, message_id=message_id, destination=destination,
            request_id=request_id, requester_display_name=requester_display_name, file_name=file_name,
            completion_policy=completion_policy, source_receipt=source_receipt,
            execution_check=execution_check, workspace_save=workspace_save, resources=resources,
        )


def _publish_generated_chat_artifact_for_user(
    user_id, *, conversation_id, message_id, destination, request_id, requester_display_name="", file_name="",
    completion_policy=None, source_receipt=None, execution_check=None, workspace_save=False, resources,
):
    """Copy or request approval once; uncertain external work is never blindly repeated."""
    require_generated_file_publication_allowed()
    user_id = _text(user_id, "Acting user")
    request_id = _text(request_id, "Explicit publication request id")
    artifact = _authorize_artifact(
        user_id, _text(conversation_id, "Conversation id"), _text(message_id, "Artifact message id"),
    )
    destination, workspace_name, container = _authorize_destination(user_id, destination)
    direct = (
        workspace_save and destination["workspace_scope"] == "group"
        and group_save_is_direct(user_id, destination["group_id"])
    )
    if completion_policy is not None:
        # Kept at this opt-in boundary so ordinary artifact publication needs no workflow compiler.
        from functions_workflow_definitions import normalize_publication_completion_policy

        completion_policy = normalize_publication_completion_policy(completion_policy)
        if not isinstance(source_receipt, dict) or (source_receipt.get("producer") or {}).get("kind") == "chat":
            raise PublicValueError("Publication completion needs an exact saved workflow source receipt.")

    def reauthorize():
        require_generated_file_publication_allowed()
        if execution_check is not None:
            execution_check()
        current = _authorize_artifact(user_id, artifact["conversation_id"], artifact["id"])
        if _artifact_identity(current) != _artifact_identity(artifact):
            raise PublicValueError("The generated artifact changed before publication.")
        _authorize_destination(user_id, destination)
        if direct:
            assert_group_role(user_id, destination["group_id"], allowed_roles=GROUP_DOCUMENT_MANAGER_ROLES)

    metadata = artifact.get("metadata") or {}
    bound_source = has_generated_artifact_source(metadata)
    # A group or public save is bound to its receipt from the start, so its decision is recorded there.
    recheck_effect = (
        completion_policy is not None or bound_source
        or workspace_save and destination["workspace_scope"] != "personal"
    )
    if (
        bound_source and source_receipt is None
        and metadata["generated_artifact_source"]["kind"] == "workflow_saved_output"
    ):
        # A merged file (version 3 binding, from 1.0.213) is made from workspace documents and has no receipt.
        source_receipt = deepcopy(metadata["generated_artifact_source"].get("source_receipt"))
    name = str(file_name or artifact.get("filename") or "generated-artifact.json").replace("\\", "/").split("/")[-1]
    output_format = str(metadata.get("generated_artifact_output_format") or "").lower()
    extension = {"markdown": ".md", "md": ".md", "csv": ".csv", "json": ".json"}.get(output_format)
    if extension and os.path.splitext(name)[1].lower() in {"", ".json"}:
        name = f"{os.path.splitext(name)[0]}{extension}"
    if not allowed_file(name):
        raise PublicValueError("Generated file type is not supported.")
    artifact_bytes = None
    content_sha256 = metadata.get("generated_artifact_content_sha256")
    if not content_sha256:
        artifact_bytes = download_blob_content(artifact["blob_container"], artifact["blob_path"])
        content_sha256 = hashlib.sha256(artifact_bytes).hexdigest()
    identity = {
        "source": _artifact_identity(artifact), "content_sha256": content_sha256,
        "destination": destination, "actor_user_id": user_id, "request_id": request_id,
    }
    key = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    if key not in (metadata.get(RECEIPTS_FIELD) or {}):
        if artifact_bytes is None:
            artifact_bytes = _read_publication_artifact_content(
                artifact, resources, content_sha256, check=execution_check,
            )
        if not bound_source and hashlib.sha256(artifact_bytes).hexdigest() != content_sha256:
            raise PublicValueError("The generated artifact bytes changed.")
    if destination["workspace_scope"] != "personal":
        stem, suffix = os.path.splitext(name)
        name = f"{stem} (artifact {key[:12]}){suffix}"
    receipt = {
        "id": key, "request_id": request_id, "actor_user_id": user_id, "destination": destination,
        "content_sha256": content_sha256, "document_id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"simplechat-publication:{key}")),
        "file_name": name, "created_at": datetime.now(timezone.utc).isoformat(), "stages": {},
    }
    if recheck_effect:
        receipt.update(
            source_receipt=deepcopy(source_receipt),
            artifact_reference={"conversation_id": conversation_id, "artifact_message_id": message_id},
            source_identity=_artifact_identity(artifact),
        )
        if completion_policy is not None:
            receipt["completion_policy"] = completion_policy
    if direct:
        receipt["decision"] = {
            "choice": "approved", "actor_user_id": user_id, "decided_at": receipt["created_at"], "self_approved": True,
        }
    if len(metadata.get(RECEIPTS_FIELD) or {}) >= MAX_ARTIFACT_PUBLICATION_REQUESTS and key not in metadata[RECEIPTS_FIELD]:
        raise PublicValueError("This artifact has reached its publication request limit.")
    reauthorize()
    receipt, _new_request = _receipt_change(artifact, key, lambda current: None if current else receipt)
    if receipt.get("completion_policy") != completion_policy or completion_policy is not None and receipt.get("source_receipt") != source_receipt:
        raise PublicValueError("The publication request is already bound to different inputs or a different policy.")
    # The first request decides: a role that changed since does not turn a waiting request into a saved one.
    direct = is_direct_group_save(receipt)
    document = _destination_document(container, receipt)
    if completion_policy and (receipt.get("decision") or {}).get("choice") in {"rejected", "cancelled"}:
        return _completion_response(receipt, document)
    if workspace_save and (receipt.get("decision") or {}).get("choice") in {"rejected", "cancelled"}:
        return _publication_response(artifact, receipt, container)
    scope_args = {field: value for field, value in destination.items() if field != "workspace_scope"}
    scope = destination["workspace_scope"]
    if document is None:
        reauthorize()
    if document is None and _stage(artifact, receipt, "create"):
        require_generated_file_publication_allowed()
        if recheck_effect:
            reauthorize()
        try:
            with ExitStack() as cleanup:
                source_file_path = None
                if scope == "personal" and os.path.splitext(name)[1].lower() == ".xsd":
                    if artifact_bytes is None:
                        artifact_bytes = download_blob_content(artifact["blob_container"], artifact["blob_path"])
                    if hashlib.sha256(artifact_bytes).hexdigest() != content_sha256:
                        raise PublicValueError("The generated artifact bytes changed.")
                    source_file_path = _write_temp_generated_file(artifact_bytes, ".xsd")
                    cleanup.callback(os.remove, source_file_path)
                # The origin comes only from the server-held artifact binding, producer, and
                # receipt. The create stage runs once per receipt, so replays never restamp it.
                origin_fields = publication_origin_fields(
                    user_id, artifact, source_receipt=source_receipt, destination=destination,
                )
                # A published artifact is generated content, so its destination is never screened.
                create_document(
                    file_name=name, user_id=user_id, document_id=receipt["document_id"], num_file_chunks=0,
                    status="Queued for processing" if scope == "personal" or direct else "Pending approval",
                    source_file_path=source_file_path, allow_deferred_xsd_source=scope != "personal",
                    screening_exemption=generated_screening_exemption(),
                    **scope_args, **origin_fields,
                )
        except OrchestrationFilePolicyError:
            raise
        except (AzureError, OSError, RuntimeError) as exc:
            _log_uncertain("create", exc)
        document = _destination_document(container, receipt)
    if document is None:
        return _publication_response(artifact, receipt, container)
    _stage(artifact, receipt, "create", complete=True)
    if recheck_effect and "document_version" not in receipt:
        if type(document.get("version")) is not int or document["version"] < 1:
            raise PublicValueError("The publication destination has no valid native revision.")
        reauthorize()
        receipt, _ = _receipt_change(
            artifact, key, lambda current: {**current, "document_version": document["version"]}
            if "document_version" not in current else None,
        )
    if not document.get("generated_artifact_publication_receipt_id"):
        reauthorize()
    if not document.get("generated_artifact_publication_receipt_id") and _stage(artifact, receipt, "prepare"):
        require_generated_file_publication_allowed()
        if recheck_effect:
            reauthorize()
        updates = {"generated_artifact_publication_receipt_id": key}
        if recheck_effect:
            updates[PUBLICATION_BINDING] = {
                "version": 1, "receipt_id": key, "document_version": receipt["document_version"],
                "content_sha256": content_sha256, "conversation_id": conversation_id,
                "artifact_message_id": message_id,
            }
        if scope != "personal":
            updates.update(
                generated_artifact_promotion_status="pending_approval",
                generated_artifact_original_file_name=str(file_name or artifact.get("filename") or name),
                generated_artifact_source_conversation_id=conversation_id,
                generated_artifact_source_message_id=message_id,
                generated_artifact_source_blob_container=artifact["blob_container"],
                generated_artifact_source_blob_path=artifact["blob_path"],
                generated_artifact_requested_by_user_id=user_id,
                generated_artifact_requested_by_display_name=requester_display_name or "A workspace member",
                generated_artifact_requested_at=receipt["created_at"],
                generated_artifact_capability=metadata.get("generated_artifact_capability") or "",
                generated_artifact_output_format=metadata.get("generated_artifact_output_format") or "",
                generated_artifact_summary=metadata.get("generated_artifact_summary") or "",
            )
        if direct:
            updates.update(
                generated_artifact_promotion_status="approved",
                generated_artifact_approved_at=receipt["decision"]["decided_at"],
                generated_artifact_approved_by_user_id=user_id,
            )
        try:
            # These are destination documents, not saved-result projections: do not inherit source ACL metadata.
            update_document(document_id=receipt["document_id"], user_id=user_id, **scope_args, **updates)
        except OrchestrationFilePolicyError:
            raise
        except (AzureError, OSError, RuntimeError) as exc:
            _log_uncertain("prepare", exc)
        document = _destination_document(container, receipt)
    if not document or document.get("generated_artifact_publication_receipt_id") != key:
        return _publication_response(artifact, receipt, container)
    _stage(artifact, receipt, "prepare", complete=True)
    if scope == "personal" or direct:
        # The queue stage of a direct save has the name an approval's has, because it is the same handoff.
        queue_stage = "approval_queue" if direct else "queue"
        if not (receipt.get("stages") or {}).get(queue_stage):
            if artifact_bytes is None:
                artifact_bytes = _read_publication_artifact_content(
                    artifact, resources, receipt["content_sha256"], check=execution_check,
                )
            if not bound_source and hashlib.sha256(artifact_bytes).hexdigest() != receipt["content_sha256"]:
                raise PublicValueError("The generated artifact bytes changed.")
        reauthorize()
        if _stage(artifact, receipt, queue_stage):
            require_generated_file_publication_allowed()
            if recheck_effect:
                reauthorize()
            try:
                queue_generated_document_processing(
                    document_id=receipt["document_id"], owner_user_id=user_id,
                    normalized_file_name=name, file_content_bytes=artifact_bytes, **scope_args,
                )
                _stage(artifact, receipt, queue_stage, complete=True)
                if direct:
                    invalidate_group_search_cache(destination["group_id"])
                else:
                    invalidate_personal_search_cache(user_id)
            except OrchestrationFilePolicyError:
                raise
            except (AzureError, OSError, RuntimeError) as exc:
                _log_uncertain("queue", exc)
        elif (
            publication_handoff_observed(receipt, document)
            if completion_policy or direct else document.get("status") not in {None, "", "Queued for processing"}
        ):
            _stage(artifact, receipt, queue_stage, complete=True)
    elif document.get("generated_artifact_promotion_status") == "pending_approval":
        reauthorize()
        target_field = "group_id" if scope == "group" else "public_workspace_id"
        link_url = "/group_workspaces" if scope == "group" else "/public_workspaces"
        link_context = {"workspace_type": scope, **scope_args, "document_id": receipt["document_id"]}
        notification_metadata = {
            **scope_args, "document_id": receipt["document_id"], "request_type": "generated_artifact_promotion",
            "publication_receipt_id": key, "conversation_id": conversation_id, "message_id": message_id,
        }
        requester = requester_display_name or "A workspace member"
        if workspace_save:
            # Shared by every waiting file of the conversation, so it names no single document.
            notification_metadata.pop("document_id")
            notification_metadata[PUBLICATION_CONVERSATION_FIELD] = conversation_id
        notify_workspace = create_group_notification if scope == "group" else create_public_workspace_notification
        def workspace_notice():
            if workspace_save and _open_conversation_notice("approval_request_pending", conversation_id, scope_args):
                return True
            kwargs = {
                "notification_type": "approval_request_pending", "title": "Approval required: generated artifact",
                "message": (
                    f"{requester} asked to save {name} to {workspace_name}. Other files from the same "
                    "conversation wait in the same list." if workspace_save else
                    f"{requester} requested approval for {name} in {workspace_name}."
                ),
                "link_url": link_url, "link_context": link_context, "metadata": notification_metadata,
            }
            if recheck_effect:
                return create_notification(**scope_args, **kwargs, idempotency_key=f"publication:{key}:workspace")
            return notify_workspace(destination[target_field], kwargs.pop("notification_type"), kwargs.pop("title"), kwargs.pop("message"), **kwargs)

        _notify_once(
            artifact, receipt, "workspace_notification", "approval_request_pending",
            workspace_notice, before=reauthorize if recheck_effect else None,
        )
        reauthorize()

        def submitter_notice():
            if workspace_save and _open_conversation_notice(
                "approval_request_pending_submitter", conversation_id, scope_args, user_id=user_id,
            ):
                return True
            return create_notification(
                user_id=user_id, notification_type="approval_request_pending_submitter",
                title="Generated artifact submitted for approval",
                message=f"{name} is waiting for approval in {workspace_name}.",
                link_url=link_url, link_context=link_context, metadata=notification_metadata,
                **({"idempotency_key": f"publication:{key}:submitter"} if recheck_effect else {}),
            )

        _notify_once(
            artifact, receipt, "submitter_notification", "approval_request_pending_submitter",
            submitter_notice, before=reauthorize if recheck_effect else None,
        )
        if scope == "group":
            invalidate_group_search_cache(destination["group_id"])
    if recheck_effect:
        reauthorize()
    return _publication_response(artifact, receipt, container)


def publish_workflow_artifact(
    user_id, *, publication, artifact_reference, request_id, source_receipt=None, execution_check=None,
):
    """Dispatch only a configured publication task using an actual upstream artifact address."""
    if publication is None:
        return {"reply": "", "execution_status": "skipped", "publication": {"state": "not_requested"}, "model_calls": 0}
    require_generated_file_publication_allowed()
    publication = normalize_workflow_publication(publication)
    if not isinstance(artifact_reference, dict):
        raise PublicValueError("This publication task needs an existing upstream analysis artifact.")
    conversation_id = _text(artifact_reference.get("conversation_id"), "Artifact conversation id")
    message_id = _text(artifact_reference.get("artifact_message_id"), "Upstream artifact message id")
    artifact = _authorize_artifact(user_id, conversation_id, message_id)
    metadata = artifact.get("metadata") or {}
    saved_output = publication.get("source_kind") == "saved_output"
    if saved_output:
        if (
            not has_generated_artifact_source(metadata)
            or metadata["generated_artifact_source"]["kind"] != "workflow_saved_output"
        ):
            raise PublicValueError("The upstream artifact is not bound to saved workflow records.")
        bound_receipt = metadata["generated_artifact_source"].get("source_receipt")
        if not isinstance(bound_receipt, dict):
            raise PublicValueError("The upstream artifact is not bound to saved workflow records.")
        if not isinstance(source_receipt, dict) or any(
            source_receipt.get(key) != bound_receipt[key]
            for key in ("producer", "result_ref", "output_name", "output_ref")
        ):
            raise PublicValueError("Publication requires the exact saved-output source receipt.")
    elif not metadata.get("analysis_result_required") or has_generated_artifact_source(metadata):
        raise PublicValueError("The upstream artifact is not bound to a saved final analysis.")
    if (saved_output or artifact_reference.get("producer") is not None) and artifact_reference.get("producer") != _artifact_producer(artifact):
        raise PublicValueError("The upstream artifact belongs to a different analysis result.")
    output_format = str(metadata.get("generated_artifact_output_format") or "").lower()
    if output_format == "markdown":
        output_format = "md"
    if output_format != publication["artifact_format"]:
        raise PublicValueError("The requested format is not available. Publish an existing upstream artifact.")
    if "completion_policy" in publication:
        producer = _artifact_producer(artifact) or {}
        if (
            producer.get("kind") != ("workflow_saved_output" if saved_output else "workflow") or not producer.get("execution_id")
            or not isinstance(source_receipt, dict)
            or source_receipt.get("producer") != {key: value for key, value in producer.items() if key != "kind"}
            or not isinstance(source_receipt.get("result_ref"), dict)
            or not isinstance(source_receipt.get("output_ref"), dict)
            or not source_receipt.get("output_name")
        ):
            raise PublicValueError("Publication completion needs the exact saved workflow result and attempt.")
    result = publish_generated_chat_artifact_for_user(
        user_id, conversation_id=conversation_id, message_id=message_id,
        destination=_publication_destination(publication),
        request_id=request_id,
        completion_policy=publication.get("completion_policy"), source_receipt=source_receipt,
        execution_check=execution_check,
    )
    response = {
        "reply": result["message"], "publication": result["publication"], "model_calls": 0,
        "execution_status": "blocked" if result["publication"]["state"] in {"uncertain", "approval_failed"} else "succeeded",
        "authoritative_result": {"kind": "json", "value": {"publication": result["publication"]}},
    }
    if "completion_policy" in publication:
        response["execution_status"] = "succeeded" if result["publication"]["policy_satisfied"] else "pending"
        response["_publication_request"] = {
            "publication": deepcopy(publication), "artifact_reference": deepcopy(artifact_reference),
            "request_id": request_id, "receipt_id": result["publication"]["id"],
            "source_receipt": deepcopy(source_receipt),
        }
    return response


def publish_workflow_analysis_artifact(
    user_id, *, publication, artifact_reference, request_id, source_receipt=None, execution_check=None,
):
    """Compatibility entry point; native definitions retain their original source checks."""
    return publish_workflow_artifact(
        user_id, publication=publication, artifact_reference=artifact_reference, request_id=request_id,
        source_receipt=source_receipt, execution_check=execution_check,
    )


def read_workflow_artifact_publication(
    user_id, request, *, reconcile=False, execution_check=None, authorization_only=False,
):
    """Observe one exact receipt. Only the leased workflow may reconcile stage acknowledgements."""
    if reconcile:
        require_generated_file_publication_allowed()
    publication = normalize_workflow_publication(request["publication"])
    address = request["artifact_reference"]
    artifact = _authorize_artifact(user_id, address["conversation_id"], address["artifact_message_id"])
    receipt, _ = _receipt_change(artifact, request["receipt_id"], lambda current: None)
    if not receipt or any(receipt.get(name) != expected for name, expected in (
        ("actor_user_id", user_id), ("request_id", request["request_id"]),
        ("completion_policy", publication.get("completion_policy")), ("source_receipt", request["source_receipt"]),
        ("artifact_reference", {key: address[key] for key in ("conversation_id", "artifact_message_id")}),
    )):
        raise PublicPermissionError("The publication receipt does not match this workflow request.")
    destination = _publication_destination(publication)
    if (
        receipt["destination"] != destination or receipt.get("source_identity") != _artifact_identity(artifact)
        or address.get("producer") != _artifact_producer(artifact)
    ):
        raise PublicPermissionError("The publication receipt belongs to a different producer or destination.")
    _, _, container = _authorize_destination(user_id, destination)
    document = _destination_document(container, receipt)
    if authorization_only:
        # A fulfilled checkpoint is historical; later deletion must not rewrite it.
        if reconcile or document is not None and not publication_binding_matches(receipt, document):
            raise PublicPermissionError("The completed publication destination could not be confirmed.")
        if execution_check is not None:
            execution_check()
        return None
    if reconcile:
        if execution_check is None:
            raise PublicValueError("Publication reconciliation requires the current workflow write fence.")
        execution_check()
        confirmed = []
        if document:
            confirmed.append("create")
        if publication_binding_matches(receipt, document):
            confirmed.append("prepare")
            if publication_handoff_observed(receipt, document):
                confirmed.append("queue")
                if (receipt.get("decision") or {}).get("choice") == "approved":
                    confirmed.append("approval_queue")
        for stage, notification in (
            ("workspace_notification", "approval_request_pending"),
            ("submitter_notification", "approval_request_pending_submitter"),
        ):
            if receipt.get("stages", {}).get(stage) == "started" and _notification_exists(receipt, notification):
                confirmed.append(stage)
        for stage in confirmed:
            if receipt.get("stages", {}).get(stage) == "started":
                execution_check()
                _stage(artifact, receipt, stage, complete=True)
        receipt, _ = _receipt_change(artifact, receipt["id"], lambda current: None)
    result = _completion_response(receipt, document)
    _authorize_artifact(user_id, address["conversation_id"], address["artifact_message_id"])
    _authorize_destination(user_id, destination)
    if execution_check is not None:
        execution_check()
    return result


def _replace_publication_destination(container, receipt, updates):
    require_generated_file_publication_allowed()
    for _ in range(8):
        document = _destination_document(container, receipt)
        if not publication_binding_matches(receipt, document):
            raise PublicValueError("The publication destination revision is unavailable.")
        require_generated_file_publication_allowed()
        try:
            container.replace_item(
                item=document["id"], body={**document, **updates}, etag=document["_etag"],
                match_condition=MatchConditions.IfNotModified,
            )
            return
        except CosmosHttpResponseError as exc:
            if exc.status_code != 412:
                raise
    raise RuntimeError("The publication destination is busy.")


def read_artifact_publication_request(document):
    """Resolve an existing request without granting source-content access."""
    binding = document.get(PUBLICATION_BINDING) or {}
    if not isinstance(binding, dict):
        raise PublicValueError("The publication binding could not be confirmed.")
    conversation_id = binding.get("conversation_id") or document.get("generated_artifact_source_conversation_id")
    message_id = binding.get("artifact_message_id") or document.get("generated_artifact_source_message_id")
    receipt_id = binding.get("receipt_id") or document.get("generated_artifact_publication_receipt_id")
    try:
        artifact = cosmos_messages_container.read_item(
            item=_text(message_id, "Artifact reference"), partition_key=_text(conversation_id, "Artifact reference"),
        )
    except CosmosResourceNotFoundError as error:
        raise PublicValueError("The original publication artifact could not be confirmed.") from error
    receipt = (artifact.get("metadata") or {}).get(RECEIPTS_FIELD, {}).get(_text(receipt_id, "Publication request"))
    if not isinstance(receipt, dict) or receipt.get("id") != receipt_id:
        raise PublicValueError("The existing publication request could not be confirmed.")
    destination = receipt.get("destination") or {}
    scope = destination.get("workspace_scope")
    field = {"group": "group_id", "public": "public_workspace_id"}.get(scope)
    if (
        not field or destination.get(field) != document.get(field)
        or receipt.get("document_id") != document.get("id")
        or receipt.get("file_name") != document.get("file_name")
        or document.get("generated_artifact_publication_receipt_id") != receipt_id
        or artifact.get("conversation_id") != conversation_id or artifact.get("id") != message_id
    ):
        raise PublicPermissionError("The publication request belongs to a different source or destination.")
    identity = {
        "source": _artifact_identity(artifact), "content_sha256": receipt.get("content_sha256"),
        "destination": destination, "actor_user_id": receipt.get("actor_user_id"), "request_id": receipt.get("request_id"),
    }
    expected_key = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    if (
        expected_key != receipt_id
        or document.get("id") != str(uuid.uuid5(uuid.NAMESPACE_URL, f"simplechat-publication:{receipt_id}"))
        or document.get("generated_artifact_requested_by_user_id") != receipt.get("actor_user_id")
        or document.get("generated_artifact_source_blob_container") != artifact.get("blob_container")
        or document.get("generated_artifact_source_blob_path") != artifact.get("blob_path")
        or type(document.get("version")) is not int or document["version"] < 1
    ):
        raise PublicValueError("The publication request needs source reconciliation.")
    if binding:
        if not publication_binding_matches(receipt, document):
            raise PublicValueError("The publication destination revision changed.")
        return artifact, deepcopy(receipt), True
    return artifact, deepcopy(receipt), False


def enroll_legacy_artifact_publication(document, *, operation_guard, cleanup_only=False):
    """Conditionally bind a verifiable old request; never create another receipt."""
    artifact, receipt, bound = read_artifact_publication_request(document)
    if bound:
        return document
    if receipt.get("decision") or document.get("generated_artifact_promotion_status") != "pending_approval":
        raise PublicValueError("Only an undecided pending legacy request may be enrolled.")
    operation_guard()
    source = _authorize_artifact(receipt["actor_user_id"], artifact["conversation_id"], artifact["id"])
    _authorize_destination(
        receipt["actor_user_id"], receipt["destination"], operation="delete" if cleanup_only else "upload",
    )
    if _artifact_identity(source) != _artifact_identity(artifact):
        raise PublicValueError("The original publication source changed.")
    with ExitStack() as resources:
        _read_publication_artifact_content(source, resources, receipt["content_sha256"], check=operation_guard)
        operation_guard()
    reference = {"conversation_id": artifact["conversation_id"], "artifact_message_id": artifact["id"]}
    updates = {
        "document_version": document["version"], "artifact_reference": reference,
        "source_identity": _artifact_identity(artifact),
    }

    def bind(current):
        if current.get("decision") or any(
            key in current and current[key] != value for key, value in updates.items()
        ):
            raise PublicValueError("The legacy request changed before enrollment.")
        return {**current, **updates}

    receipt, _ = _receipt_change(artifact, receipt["id"], bind)
    operation_guard()
    binding = {
        "version": 1, "receipt_id": receipt["id"], "document_version": document["version"],
        "content_sha256": receipt["content_sha256"], **reference,
    }
    container = cosmos_group_documents_container if document.get("group_id") else cosmos_public_documents_container
    return container.replace_item(
        item=document["id"], body={**document, PUBLICATION_BINDING: binding},
        etag=document["_etag"], match_condition=MatchConditions.IfNotModified,
    )


def decide_artifact_publication(
    user_id, document, choice, *, operation_guard=None, delete_destination=None, decision_link_url=None,
):
    """Use the destination's existing review role, while retaining a durable receipt outcome."""
    require_generated_file_publication_allowed()
    try:
        result = _decide_artifact_publication(
            user_id, document, choice, operation_guard=operation_guard,
            delete_destination=delete_destination, decision_link_url=decision_link_url,
        )
        clear_settled_publication_notices(document)
        return result
    except OrchestrationFilePolicyError:
        raise
    except PermissionError as exc:
        _log_uncertain("destination_authorization", exc)
        raise PublicPermissionError("Current publication source or destination access could not be confirmed.") from exc
    except (AzureError, OSError, RuntimeError, ScreeningError) as exc:
        _log_uncertain("destination_decision", exc)
        raise RuntimeError("The publication decision could not be fully confirmed. Refresh the existing request.") from exc


def _decide_artifact_publication(
    user_id, document, choice, *, operation_guard=None, delete_destination=None, decision_link_url=None,
):
    require_generated_file_publication_allowed()
    with ExitStack() as resources:
        return _decide_artifact_publication_with_content(
            user_id, document, choice, resources=resources, operation_guard=operation_guard,
            delete_destination=delete_destination, decision_link_url=decision_link_url,
        )


def _decide_artifact_publication_with_content(
    user_id, document, choice, *, resources, operation_guard=None, delete_destination=None, decision_link_url=None,
):
    require_generated_file_publication_allowed()
    if choice not in {"approved", "rejected", "cancelled"}:
        raise PublicValueError("Invalid publication decision.")
    roles = ("Owner", "Admin", "DocumentManager", "User") if choice == "cancelled" else ("Owner", "Admin", "DocumentManager")
    if document.get("group_id"):
        assert_group_role(user_id, document["group_id"], allowed_roles=roles)
    elif document.get("public_workspace_id"):
        workspace = find_public_workspace_by_id(document["public_workspace_id"])
        if not workspace or get_user_role_in_public_workspace(workspace, user_id) not in roles:
            raise PublicPermissionError("You cannot decide this publication request.")
    else:
        raise PublicValueError("Personal publication does not require workspace approval.")
    binding = document.get(PUBLICATION_BINDING) or {}
    artifact = cosmos_messages_container.read_item(
        item=binding["artifact_message_id"], partition_key=binding["conversation_id"],
    )
    receipt, _ = _receipt_change(artifact, binding["receipt_id"], lambda current: None)
    if not receipt or not publication_binding_matches(receipt, document):
        raise PublicValueError("The publication decision does not match its destination.")
    destination = receipt["destination"]
    scope = destination["workspace_scope"]
    if scope not in {"group", "public"}:
        raise PublicValueError("Personal publication does not require workspace approval.")
    if (
        scope == "group" and destination["group_id"] != document.get("group_id")
        or scope == "public" and destination["public_workspace_id"] != document.get("public_workspace_id")
        or receipt["document_id"] != document["id"]
    ):
        raise PublicPermissionError("The publication belongs to a different workspace.")
    container = cosmos_group_documents_container if scope == "group" else cosmos_public_documents_container
    recorded_negative = (
        choice in {"rejected", "cancelled"} and (receipt.get("decision") or {}).get("choice") == choice
    )
    destination_deleted = False

    def authorize_decision():
        require_generated_file_publication_allowed()
        if operation_guard is not None:
            operation_guard()
        if scope == "group":
            assert_group_role(user_id, destination["group_id"], allowed_roles=roles)
        else:
            workspace = find_public_workspace_by_id(destination["public_workspace_id"])
            if not workspace or get_user_role_in_public_workspace(workspace, user_id) not in roles:
                raise PublicPermissionError("You cannot decide this publication request.")
        if choice == "cancelled" and receipt["actor_user_id"] != user_id:
            raise PublicPermissionError("Only the publication requester can cancel this request.")
        current = _destination_document(container, receipt)
        if current is None:
            if not (recorded_negative or destination_deleted):
                raise PublicValueError("The publication destination is unavailable.")
        elif not publication_binding_matches(receipt, current):
            raise PublicValueError("The publication destination revision changed.")
        return current

    authorize_decision()
    source_bytes = None
    if choice == "approved":
        if receipt.get("source_identity") != _artifact_identity(artifact):
            raise PublicValueError("The original publication artifact changed.")
        _authorize_artifact(receipt["actor_user_id"], artifact["conversation_id"], artifact["id"])
        _authorize_destination(receipt["actor_user_id"], destination)
        source_bytes = _read_publication_artifact_content(
            artifact, resources, receipt["content_sha256"], check=operation_guard,
        )
        _authorize_artifact(receipt["actor_user_id"], artifact["conversation_id"], artifact["id"])
        _authorize_destination(receipt["actor_user_id"], destination)
    authorize_decision()

    def record_decision(current):
        current_document = authorize_decision()
        previous = current.get("decision")
        if previous and previous.get("choice") != choice:
            raise PublicValueError("A different publication decision already committed.")
        if choice == "approved" and not _publication_destination_admits_approval(current_document):
            raise PublicValueError(PUBLICATION_SCREENING_HOLD_MESSAGE)
        if previous:
            return None
        current["decision"] = {
            "choice": choice, "actor_user_id": user_id, "decided_at": datetime.now(timezone.utc).isoformat(),
        }
        return current

    receipt, _ = _receipt_change(artifact, receipt["id"], record_decision)
    scope_args = {key: destination[key] for key in ("group_id", "public_workspace_id") if key in destination}
    if choice == "approved":
        if has_generated_artifact_source(artifact.get("metadata") or {}):
            _authorize_artifact(receipt["actor_user_id"], artifact["conversation_id"], artifact["id"])
            _authorize_destination(receipt["actor_user_id"], destination)
        authorize_decision()
        _replace_publication_destination(container, receipt, {
            "generated_artifact_promotion_status": "approved",
            "generated_artifact_approved_at": receipt["decision"]["decided_at"],
            "generated_artifact_approved_by_user_id": receipt["decision"]["actor_user_id"],
        })
        if _stage(artifact, receipt, "approval_queue"):
            try:
                _authorize_artifact(receipt["actor_user_id"], artifact["conversation_id"], artifact["id"])
                _authorize_destination(receipt["actor_user_id"], destination)
                receipt, _ = _receipt_change(artifact, receipt["id"], lambda saved: None)
                current = authorize_decision()
                if not _publication_destination_admits_approval(current):
                    raise PublicValueError(PUBLICATION_SCREENING_HOLD_MESSAGE)
                queue_generated_document_processing(
                    document_id=receipt["document_id"], owner_user_id=receipt["actor_user_id"],
                    normalized_file_name=receipt["file_name"], file_content_bytes=source_bytes, **scope_args,
                )
                _stage(artifact, receipt, "approval_queue", complete=True)
            except OrchestrationFilePolicyError:
                raise
            except (AzureError, OSError, RuntimeError, ValueError, PermissionError, ScreeningError) as exc:
                _log_uncertain("approval_queue", exc)
                _replace_publication_destination(container, receipt, {
                    "generated_artifact_promotion_status": "approval_failed",
                })
                raise RuntimeError("Approval was recorded, but its existing processing handoff needs reconciliation.") from exc
        elif publication_handoff_observed(receipt, _destination_document(container, receipt)):
            _stage(artifact, receipt, "approval_queue", complete=True)
        elif operation_guard is not None and receipt.get("stages", {}).get("approval_queue") == "started":
            _replace_publication_destination(container, receipt, {
                "generated_artifact_promotion_status": "approval_failed",
            })
    else:
        # The durable decision survives removal of the pending destination shell.
        from functions_documents import delete_document_revision

        authorize_decision()
        if _destination_document(container, receipt):
            require_generated_file_publication_allowed()
            if delete_destination is not None:
                delete_destination(_destination_document(container, receipt))
            else:
                delete_document_revision(
                    user_id=user_id, document_id=receipt["document_id"], delete_mode="current_only", **scope_args,
                )
            destination_deleted = True
    if choice != "cancelled":
        notification_type = "approval_request_approved" if choice == "approved" else "approval_request_denied"
        _notify_once(
            artifact, receipt, "decision_notification", notification_type,
            lambda: create_notification(
                user_id=receipt["actor_user_id"], notification_type=notification_type,
                title="Generated artifact approved" if choice == "approved" else "Generated artifact denied",
                message="The destination approved your generated artifact." if choice == "approved" else
                "The destination rejected your generated artifact.",
                link_url=decision_link_url or ("/group_workspaces" if scope == "group" else "/public_workspaces"),
                link_context={"workspace_type": scope, **scope_args, "document_id": receipt["document_id"]},
                metadata={**scope_args, "document_id": receipt["document_id"], "publication_receipt_id": receipt["id"],
                          "request_type": "generated_artifact_promotion"},
                idempotency_key=f"publication:{receipt['id']}:decision",
            ),
            before=authorize_decision,
        )
    return {"message": f"Publication {choice}.", "document_id": receipt["document_id"]}
