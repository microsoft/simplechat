# functions_simplechat_operations.py
"""Shared SimpleChat-native operations for routes and Semantic Kernel plugins."""

import copy
import hashlib
import logging
import mimetypes
import os
import re
import tempfile
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote

import requests
from azure.core import MatchConditions
from azure.core.exceptions import AzureError, ResourceExistsError, ResourceNotFoundError
from azure.cosmos.exceptions import CosmosResourceExistsError, CosmosResourceNotFoundError
from flask import current_app, has_app_context, session

from blob_container_readiness import write_blob_with_container_recovery
from collaboration_models import is_shared_conversation_backing, normalize_collaboration_user
from conversation_memory_lifecycle import clone_owned_memory, delete_referenced_conversation_memory, remap_memory_references
from functions_conversation_memory import ConversationMemoryStore, MemoryContext, is_conversation_memory_blob_path
from config import (
    CLIENTS,
    TENANT_ID,
    build_enhanced_citations_blob_service_client,
    cosmos_activity_logs_container,
    cosmos_conversations_container,
    cosmos_groups_container,
    cosmos_messages_container,
    cosmos_tabular_export_runs_container,
    storage_account_personal_chat_container_name,
    TABULAR_EXTENSIONS,
)
from functions_activity_logging import (
    log_chat_activity,
    log_conversation_creation,
    log_document_upload,
    log_group_status_change,
    log_workflow_creation,
)
from functions_appinsights import log_event
from content_screening.contracts import generated_screening_exemption
from content_screening.service import prepare_document_upload
from functions_citation_tracking import rebuild_conversation_used_documents
from functions_authentication import (
    get_current_user_info,
    get_graph_endpoint,
    get_valid_access_token,
)
from functions_collaboration import (
    assert_user_can_participate_in_collaboration_conversation,
    build_conversation_participation_context,
    create_collaboration_message_notifications,
    create_group_collaboration_conversation_record,
    create_personal_collaboration_conversation_record,
    get_collaboration_conversation,
    invite_personal_collaboration_participants,
    is_group_collaboration_conversation,
    persist_collaboration_message,
)
from functions_documents import (
    allowed_file,
    create_document,
    persist_xsd_source_for_existing_document,
    process_document_upload_background,
    update_document,
)
from functions_generated_file_approvals import (
    APPROVAL_STATE_APPROVED,
    APPROVAL_STATE_AUTO_DENIED,
    APPROVAL_STATE_DENIED,
    APPROVAL_STATE_PENDING,
    GENERATED_FILE_APPROVAL_NOTIFICATION_TYPE,
    apply_generated_file_approval_decision,
    build_generated_file_approval_client_payload,
    build_generated_file_approval_metadata,
    list_expired_pending_generated_file_artifacts,
    requires_generated_file_approval,
    user_can_approve_generated_file,
)
from functions_generated_artifact_sources import (
    authorize_generated_artifact_preparation,
    authorize_generated_artifact_source,
    generated_artifact_source_metadata,
    generated_chat_artifact_address,
    has_generated_artifact_source,
)
from functions_chat_bootstrap_cache import bump_chat_bootstrap_global_cache_version
import functions_group
from functions_group import (
    assert_group_role,
    check_group_status_allows_operation,
    create_group,
    find_group_by_id,
    get_user_groups,
    get_user_role_in_group,
    require_active_group,
)
from functions_notifications import create_notification, delete_notifications_by_metadata
from functions_orchestration_execution_policy import (
    MANAGED_FILE_FUNCTIONS,
    generated_file_publication_allowed,
    require_generated_file_publication_allowed,
)
from functions_orchestration_artifacts import (
    assert_artifact_matches,
    authorize_orchestration_artifact_cleanup,
    invalidate_orchestration_artifact,
    orchestration_artifact_file_extensions,
)
from functions_orchestration_output_store import OutputStorageError, OutputUnavailableError
from functions_m365_action_cards import strip_pending_action_references
from functions_message_deletion import exclude_soft_deleted_messages
from functions_personal_workflows import save_personal_workflow
from functions_public_workspaces import (
    check_public_workspace_status_allows_operation,
    find_public_workspace_by_id,
)
from functions_settings import get_settings, is_user_workflows_enabled_for_user
from functions_saved_analysis import analysis_artifact_metadata, authorize_analysis_artifact
from functions_temp_files import scratch_file_dir
from utils_cache import invalidate_group_search_cache, invalidate_personal_search_cache


SIMPLECHAT_PLUGIN_TYPE = "simplechat"
SIMPLECHAT_DEFAULT_ENDPOINT = "simplechat://internal"
# Marks a message an agent posted through add_conversation_message. Clients render it as
# markdown, the same way they render the agent's replies (see isAgentPostedMessage in the V2 UI).
AGENT_POSTED_MESSAGE_METADATA = {"posted_via": "agent_action", "content_format": "markdown"}
GENERATED_CHAT_ARTIFACT_LIFECYCLE_STAGED = "staged"
GENERATED_CHAT_ARTIFACT_LIFECYCLE_PUBLISHED = "published"
GENERATED_CHAT_ARTIFACT_LIFECYCLE_ROLLED_BACK = "rolled_back"
GENERATED_CHAT_ARTIFACT_VALIDATION_VALIDATED = "validated"
FORKABLE_SINGLE_USER_CHAT_TYPES = {
    "",
    "new",
    "personal",
    "personal_single_user",
    "group-single-user",
    "public",
}
FORKABLE_PERSONAL_CONTEXT_SCOPES = {
    "",
    "personal",
    "model",
    "model_knowledge",
}
PERSONAL_FORK_CONVERSATION_FIELDS = (
    "context",
    "tags",
    "used_documents_tracking_version",
    "legacy_used_documents",
    "strict",
    "classification",
    "scope_locked",
    "locked_contexts",
    "selected_agent_id",
    "selected_agent_name",
    "selected_agent_is_global",
    "model_endpoint_id",
    "model_id",
)
COSMOS_SYSTEM_FIELDS = {"_rid", "_self", "_etag", "_attachments", "_ts"}
SIMPLECHAT_CAPABILITY_TO_FUNCTION = {
    "create_group": "create_group",
    "add_group_member": "add_user_to_group",
    "make_group_inactive": "make_group_inactive",
    "create_group_conversation": "create_group_conversation",
    "invite_group_conversation_members": "invite_group_conversation_members",
    "add_conversation_message": "add_conversation_message",
    "upload_markdown_document": "upload_markdown_document",
    "upload_word_document": "upload_word_document",
    "upload_powerpoint_document": "upload_powerpoint_document",
    "create_personal_conversation": "create_personal_conversation",
    "create_personal_workflow": "create_personal_workflow",
    "create_personal_collaboration_conversation": "create_personal_collaboration_conversation",
    "raise_workflow_alert": "raise_workflow_alert",
}
SIMPLECHAT_CAPABILITY_DEFINITIONS = [
    {
        "key": "create_group",
        "function_name": SIMPLECHAT_CAPABILITY_TO_FUNCTION["create_group"],
        "label": "Create Groups",
        "description": "Create a new group workspace as the current user.",
    },
    {
        "key": "add_group_member",
        "function_name": SIMPLECHAT_CAPABILITY_TO_FUNCTION["add_group_member"],
        "label": "Add Group Members",
        "description": "Add a user directly to a group as a member, admin, or document manager.",
    },
    {
        "key": "make_group_inactive",
        "function_name": SIMPLECHAT_CAPABILITY_TO_FUNCTION["make_group_inactive"],
        "label": "Make Groups Inactive",
        "description": "Mark a group inactive using the current user's Control Center admin permissions.",
    },
    {
        "key": "create_group_conversation",
        "function_name": SIMPLECHAT_CAPABILITY_TO_FUNCTION["create_group_conversation"],
        "label": "Create Group Multi-User Conversations",
        "description": "Create an invite-managed multi-user conversation in a group the current user can access, then add current group members as participants to grant access.",
    },
    {
        "key": "invite_group_conversation_members",
        "function_name": SIMPLECHAT_CAPABILITY_TO_FUNCTION["invite_group_conversation_members"],
        "label": "Invite Group Conversation Members",
        "description": "Invite current group members into an existing invite-managed group multi-user conversation the current user manages.",
    },
    {
        "key": "add_conversation_message",
        "function_name": SIMPLECHAT_CAPABILITY_TO_FUNCTION["add_conversation_message"],
        "label": "Add Conversation Messages",
        "description": "Add a user-authored message to a personal or collaborative conversation the current user can access.",
    },
    {
        "key": "upload_markdown_document",
        "function_name": SIMPLECHAT_CAPABILITY_TO_FUNCTION["upload_markdown_document"],
        "label": "Upload Markdown Documents",
        "description": "Create and upload a Markdown document into the current user's personal workspace or an allowed group workspace.",
    },
    {
        "key": "upload_word_document",
        "function_name": SIMPLECHAT_CAPABILITY_TO_FUNCTION["upload_word_document"],
        "label": "Upload Word Documents",
        "description": "Create and upload a Word document into the current user's personal workspace or an allowed group workspace.",
    },
    {
        "key": "upload_powerpoint_document",
        "function_name": SIMPLECHAT_CAPABILITY_TO_FUNCTION["upload_powerpoint_document"],
        "label": "Upload PowerPoint Documents",
        "description": "Create and upload a PowerPoint presentation into the current user's personal workspace or an allowed group workspace.",
    },
    {
        "key": "create_personal_conversation",
        "function_name": SIMPLECHAT_CAPABILITY_TO_FUNCTION["create_personal_conversation"],
        "label": "Create Personal Conversations",
        "description": "Create a standard one-user personal conversation.",
    },
    {
        "key": "create_personal_workflow",
        "function_name": SIMPLECHAT_CAPABILITY_TO_FUNCTION["create_personal_workflow"],
        "label": "Create Personal Workflows",
        "description": "Create a personal workflow for the current user using the existing workflow engine and permissions.",
    },
    {
        "key": "create_personal_collaboration_conversation",
        "function_name": SIMPLECHAT_CAPABILITY_TO_FUNCTION["create_personal_collaboration_conversation"],
        "label": "Create Personal Collaborative Conversations",
        "description": "Create a personal collaborative conversation and invite other users.",
    },
    {
        "key": "raise_workflow_alert",
        "function_name": SIMPLECHAT_CAPABILITY_TO_FUNCTION["raise_workflow_alert"],
        "label": "Raise Workflow Alerts",
        "description": "Raise an alert signal during a workflow run so the workflow's alert rules can notify the owner.",
        # Opt-in: an agent that can create notifications should be granted that
        # deliberately rather than inheriting it when the capability was added.
        "default_enabled": False,
    },
]
CONVERSATION_ACCESS_ERROR = "Conversation not found or access denied"


def get_default_simplechat_capabilities() -> Dict[str, bool]:
    return {
        definition["key"]: bool(definition.get("default_enabled", True))
        for definition in SIMPLECHAT_CAPABILITY_DEFINITIONS
    }


def normalize_simplechat_capabilities(raw_capabilities: Any = None) -> Dict[str, bool]:
    normalized = get_default_simplechat_capabilities()

    if raw_capabilities is None:
        return normalized

    if isinstance(raw_capabilities, dict):
        for capability_key in normalized:
            if capability_key in raw_capabilities:
                normalized[capability_key] = bool(raw_capabilities[capability_key])
        if "upload_markdown_document" in raw_capabilities:
            upload_enabled = bool(raw_capabilities["upload_markdown_document"])
            for upload_capability_key in ("upload_word_document", "upload_powerpoint_document"):
                if upload_capability_key not in raw_capabilities:
                    normalized[upload_capability_key] = upload_enabled
        return normalized

    if isinstance(raw_capabilities, (list, tuple, set)):
        enabled_items = {str(item or "").strip() for item in raw_capabilities if str(item or "").strip()}
        return {
            definition["key"]: (
                definition["key"] in enabled_items or definition["function_name"] in enabled_items
            )
            for definition in SIMPLECHAT_CAPABILITY_DEFINITIONS
        }

    return normalized


def get_simplechat_enabled_function_names(raw_capabilities: Any = None) -> List[str]:
    normalized = normalize_simplechat_capabilities(raw_capabilities)
    return [
        definition["function_name"]
        for definition in SIMPLECHAT_CAPABILITY_DEFINITIONS
        if normalized.get(definition["key"], False)
        and (
            generated_file_publication_allowed()
            or definition["function_name"] not in MANAGED_FILE_FUNCTIONS
        )
    ]


def resolve_simplechat_action_capabilities(
    action_capability_map: Any,
    action_defaults: Any = None,
    action_id: Optional[str] = None,
    action_name: Optional[str] = None,
) -> Dict[str, bool]:
    resolved_defaults = normalize_simplechat_capabilities(action_defaults)

    if not isinstance(action_capability_map, dict):
        return resolved_defaults

    for candidate_key in (str(action_id or "").strip(), str(action_name or "").strip()):
        if candidate_key and candidate_key in action_capability_map:
            return normalize_simplechat_capabilities(action_capability_map.get(candidate_key))

    return resolved_defaults


def derive_conversation_title_from_message(content: str) -> str:
    normalized_content = re.sub(r"\s+", " ", str(content or "").strip())
    if not normalized_content:
        return "New Conversation"
    return f"{normalized_content[:30]}..." if len(normalized_content) > 30 else normalized_content


class ConversationForkConflictError(RuntimeError):
    """Raised when the source changes or cannot be forked safely."""


def is_forkable_single_user_conversation(conversation_item: Dict[str, Any]) -> bool:
    """Return whether a user-owned single-user conversation can be considered for forking."""
    chat_type = str((conversation_item or {}).get("chat_type") or "").strip().lower()
    return chat_type in FORKABLE_SINGLE_USER_CHAT_TYPES


def _authorize_fork_conversation_context(
    conversation_item: Dict[str, Any],
    user_id: str,
) -> str:
    """Revalidate stored workspace context and return the destination chat type."""
    if not is_forkable_single_user_conversation(conversation_item):
        raise ConversationForkConflictError("Only supported single-user conversations can be forked")

    authorized_scopes = set()
    for context_item in conversation_item.get("context") or []:
        if not isinstance(context_item, dict):
            raise ConversationForkConflictError("The conversation context is invalid")

        scope = str(context_item.get("scope") or "").strip().lower()
        if scope in FORKABLE_PERSONAL_CONTEXT_SCOPES:
            authorized_scopes.add("personal")
            continue

        context_id = str(context_item.get("id") or "").strip()
        if not context_id:
            raise ConversationForkConflictError("The conversation workspace context is incomplete")

        if scope == "group":
            group_doc = find_group_by_id(context_id)
            if not group_doc:
                raise ConversationForkConflictError("The conversation group is no longer available")
            allowed, _ = check_group_status_allows_operation(group_doc, "chat")
            if not allowed:
                raise ConversationForkConflictError("The conversation group no longer allows chat")
            try:
                assert_group_role(
                    user_id,
                    context_id,
                    allowed_roles=("Owner", "Admin", "DocumentManager", "User"),
                )
            except (LookupError, PermissionError) as access_error:
                raise ConversationForkConflictError(
                    "The conversation group is no longer available to this user"
                ) from access_error
            authorized_scopes.add(scope)
            continue

        if scope == "public":
            workspace_doc = find_public_workspace_by_id(context_id)
            if not workspace_doc:
                raise ConversationForkConflictError("The public workspace is no longer available")
            allowed, _ = check_public_workspace_status_allows_operation(workspace_doc, "chat")
            if not allowed:
                raise ConversationForkConflictError("The public workspace no longer allows chat")
            authorized_scopes.add(scope)
            continue

        raise ConversationForkConflictError("The conversation has an unsupported workspace context")

    if "group" in authorized_scopes and "public" in authorized_scopes:
        raise ConversationForkConflictError("Mixed group and public workspace context cannot be forked")
    if "group" in authorized_scopes:
        return "group-single-user"
    if "public" in authorized_scopes:
        return "public"

    source_chat_type = str(conversation_item.get("chat_type") or "").strip().lower()
    if source_chat_type in {"group-single-user", "public"}:
        raise ConversationForkConflictError("The conversation workspace context is incomplete")
    return "personal_single_user"


def _message_fork_sort_key(message_doc: Dict[str, Any]) -> Tuple[str, int, str]:
    fork_sequence = message_doc.get("fork_sequence")
    try:
        normalized_sequence = int(fork_sequence)
    except (TypeError, ValueError):
        normalized_sequence = 0
    return (
        str(message_doc.get("timestamp") or ""),
        normalized_sequence,
        str(message_doc.get("id") or ""),
    )


def _is_active_fork_timeline_message(message_doc: Dict[str, Any]) -> bool:
    metadata = message_doc.get("metadata") or {}
    thread_info = metadata.get("thread_info") or {}
    active_thread = thread_info.get("active_thread")
    return active_thread is not False


def _is_assistant_artifact_document(message_doc: Dict[str, Any]) -> bool:
    metadata = message_doc.get("metadata") or {}
    role = str(message_doc.get("role") or "").strip().lower()
    return bool(metadata.get("is_generated_chat_artifact")) or role.startswith("assistant_artifact")


def _collect_artifact_message_reference_ids(value: Any, key: str = "") -> set:
    referenced_ids = set()
    if isinstance(value, dict):
        for child_key, child_value in value.items():
            referenced_ids.update(_collect_artifact_message_reference_ids(child_value, child_key))
    elif isinstance(value, list):
        for child_value in value:
            referenced_ids.update(_collect_artifact_message_reference_ids(child_value, key))
    elif isinstance(value, str) and (key == "artifact_message_id" or key.endswith("_artifact_message_id")):
        normalized_value = value.strip()
        if normalized_value:
            referenced_ids.add(normalized_value)
    return referenced_ids


def _collect_fork_documents(
    all_documents: List[Dict[str, Any]],
    selected_message_id: str,
) -> List[Dict[str, Any]]:
    # Messages deleted while archiving was enabled are not part of the conversation and are
    # not copied. The caller still compares the full set to detect concurrent changes.
    ordered_documents = sorted(exclude_soft_deleted_messages(all_documents), key=_message_fork_sort_key)
    timeline_documents = [
        document
        for document in ordered_documents
        if not _is_assistant_artifact_document(document)
        and _is_active_fork_timeline_message(document)
    ]

    selected_index = next(
        (
            index
            for index, document in enumerate(timeline_documents)
            if str(document.get("id") or "") == selected_message_id
        ),
        None,
    )
    if selected_index is None:
        raise LookupError("Selected assistant message was not found on the active conversation timeline")

    selected_document = timeline_documents[selected_index]
    if str(selected_document.get("role") or "").strip().lower() != "assistant":
        raise ValueError("Selected message must be a persisted assistant message")

    included_documents = timeline_documents[:selected_index + 1]
    included_ids = {
        str(document.get("id") or "")
        for document in included_documents
        if document.get("id")
    }
    documents_by_id = {
        str(document.get("id") or ""): document
        for document in ordered_documents
        if document.get("id")
    }
    referenced_artifact_ids = _collect_artifact_message_reference_ids(included_documents)
    missing_artifact_ids = referenced_artifact_ids.difference(documents_by_id)
    if missing_artifact_ids:
        raise ConversationForkConflictError(
            "A generated assistant artifact is no longer available to fork"
        )

    pending_artifacts = [
        document
        for document in ordered_documents
        if _is_assistant_artifact_document(document)
    ]
    while pending_artifacts:
        added_document = False
        remaining_artifacts = []
        for artifact_document in pending_artifacts:
            artifact_id = str(artifact_document.get("id") or "")
            parent_message_id = str(artifact_document.get("parent_message_id") or "")
            if artifact_id in referenced_artifact_ids or (
                parent_message_id and parent_message_id in included_ids
            ):
                included_documents.append(artifact_document)
                if artifact_id:
                    included_ids.add(artifact_id)
                referenced_artifact_ids.update(
                    _collect_artifact_message_reference_ids(artifact_document)
                )
                added_document = True
            else:
                remaining_artifacts.append(artifact_document)
        if not added_document:
            break
        pending_artifacts = remaining_artifacts

    return sorted(included_documents, key=_message_fork_sort_key)


def _remap_fork_references(
    value: Any,
    key: str,
    source_conversation_id: str,
    fork_conversation_id: str,
    message_id_map: Dict[str, str],
    thread_id_map: Dict[str, str],
) -> Any:
    if isinstance(value, dict):
        return {
            child_key: _remap_fork_references(
                child_value,
                child_key,
                source_conversation_id,
                fork_conversation_id,
                message_id_map,
                thread_id_map,
            )
            for child_key, child_value in value.items()
        }
    if isinstance(value, list):
        return [
            _remap_fork_references(
                child_value,
                key,
                source_conversation_id,
                fork_conversation_id,
                message_id_map,
                thread_id_map,
            )
            for child_value in value
        ]
    if isinstance(value, str):
        if (key == "conversation_id" or key.endswith("_conversation_id")) and value == source_conversation_id:
            return fork_conversation_id
        if key == "thread_id" or key.endswith("_thread_id"):
            if value not in thread_id_map:
                thread_id_map[value] = str(uuid.uuid4())
            return thread_id_map[value]
        if key == "message_id" or key.endswith("_message_id"):
            return message_id_map.get(value, value)
        if key == "artifact_id" or key.endswith("_artifact_id"):
            return message_id_map.get(value, value)
    return value


def _build_fork_message_documents(
    source_documents: List[Dict[str, Any]],
    source_conversation_id: str,
    fork_conversation_id: str,
) -> List[Dict[str, Any]]:
    message_id_map = {
        str(document["id"]): f"{fork_conversation_id}_{index:06d}_{uuid.uuid4().hex}"
        for index, document in enumerate(source_documents, start=1)
    }
    thread_id_map: Dict[str, str] = {}
    fork_documents = []

    for sequence, source_document in enumerate(source_documents, start=1):
        source_message_id = str(source_document["id"])
        fork_document = {
            key: copy.deepcopy(value)
            for key, value in source_document.items()
            if key not in COSMOS_SYSTEM_FIELDS
        }
        fork_document = strip_pending_action_references(fork_document)
        fork_document["id"] = message_id_map[source_message_id]
        fork_document["conversation_id"] = fork_conversation_id
        fork_document["fork_sequence"] = sequence
        fork_document = _remap_fork_references(
            fork_document,
            "",
            source_conversation_id,
            fork_conversation_id,
            message_id_map,
            thread_id_map,
        )
        fork_documents.append(fork_document)

    return fork_documents


def _build_fork_conversation_document(
    source_conversation: Dict[str, Any],
    selected_message_id: str,
    fork_conversation_id: str,
    user_id: str,
    destination_chat_type: str,
) -> Dict[str, Any]:
    source_title = str(source_conversation.get("title") or "New Conversation").strip() or "New Conversation"
    fork_title = f"Fork of {source_title}"
    timestamp = datetime.now(timezone.utc).isoformat()
    fork_conversation = {
        "id": fork_conversation_id,
        "user_id": user_id,
        "last_updated": timestamp,
        "title": fork_title,
        "context": [],
        "tags": [],
        "strict": False,
        "is_pinned": False,
        "is_hidden": False,
        "chat_type": destination_chat_type,
        "has_unread_assistant_response": False,
        "last_unread_assistant_message_id": None,
        "last_unread_assistant_at": None,
        "added_to_activity_log": True,
        "forked_from": {
            "conversation_id": str(source_conversation.get("id") or ""),
            "message_id": selected_message_id,
        },
    }
    for field_name in PERSONAL_FORK_CONVERSATION_FIELDS:
        if field_name in source_conversation:
            fork_conversation[field_name] = copy.deepcopy(source_conversation[field_name])
    return fork_conversation


def _source_record_changed(original_record: Dict[str, Any], current_record: Dict[str, Any]) -> bool:
    original_etag = original_record.get("_etag")
    current_etag = current_record.get("_etag")
    if original_etag or current_etag:
        return original_etag != current_etag
    return original_record != current_record


def _source_document_set_changed(
    original_documents: List[Dict[str, Any]],
    current_documents: List[Dict[str, Any]],
) -> bool:
    original_by_id = {
        str(document.get("id") or ""): document
        for document in original_documents
    }
    current_by_id = {
        str(document.get("id") or ""): document
        for document in current_documents
    }
    if original_by_id.keys() != current_by_id.keys():
        return True
    return any(
        _source_record_changed(original_document, current_by_id[message_id])
        for message_id, original_document in original_by_id.items()
    )


def _build_fork_blob_path(
    source_blob_path: str,
    source_conversation_id: str,
    fork_conversation_id: str,
    source_message_id: str,
    fork_message_id: str,
) -> str:
    normalized_path = str(source_blob_path or "").strip().replace("\\", "/")
    fork_blob_path = normalized_path.replace(source_message_id, fork_message_id, 1)
    fork_blob_path = fork_blob_path.replace(source_conversation_id, fork_conversation_id, 1)
    if fork_blob_path != normalized_path:
        return fork_blob_path

    parent_path, _, file_name = normalized_path.rpartition("/")
    normalized_file_name = file_name or "artifact"
    prefix = f"{parent_path}/" if parent_path else ""
    return f"{prefix}forks/{fork_conversation_id}/{fork_message_id}/{normalized_file_name}"


def _copy_fork_blob_files(
    source_documents: List[Dict[str, Any]],
    fork_documents: List[Dict[str, Any]],
    source_conversation_id: str,
    fork_conversation_id: str,
    created_blob_targets: List[Tuple[str, str]],
) -> None:
    blob_service_client = CLIENTS.get("storage_account_office_docs_client")
    for source_document, fork_document in zip(source_documents, fork_documents):
        blob_container = str(source_document.get("blob_container") or "").strip()
        source_blob_path = str(source_document.get("blob_path") or "").strip()
        if is_conversation_memory_blob_path(source_blob_path):
            raise PermissionError("Internal conversation evidence cannot be copied as an ordinary attachment.")
        if not blob_container or not source_blob_path:
            continue
        if not blob_service_client:
            raise RuntimeError("Blob storage client is required to fork attached files")

        fork_blob_path = _build_fork_blob_path(
            source_blob_path,
            source_conversation_id,
            fork_conversation_id,
            str(source_document.get("id") or ""),
            str(fork_document.get("id") or ""),
        )
        source_blob_client = blob_service_client.get_blob_client(
            container=blob_container,
            blob=source_blob_path,
        )
        source_blob_properties = source_blob_client.get_blob_properties()
        source_blob_content = source_blob_client.download_blob().readall()
        fork_blob_client = blob_service_client.get_blob_client(
            container=blob_container,
            blob=fork_blob_path,
        )
        source_metadata = dict(getattr(source_blob_properties, "metadata", None) or {})
        if source_metadata.get("conversation_id") == source_conversation_id:
            source_metadata["conversation_id"] = fork_conversation_id
        upload_options = {
            "overwrite": True,
            "metadata": source_metadata,
        }
        content_settings = getattr(source_blob_properties, "content_settings", None)
        if content_settings is not None:
            upload_options["content_settings"] = content_settings
        fork_blob_client.upload_blob(source_blob_content, **upload_options)
        created_blob_targets.append((blob_container, fork_blob_path))
        fork_document["blob_path"] = fork_blob_path


def _cleanup_failed_fork(
    fork_conversation_id: str,
    written_message_ids: List[str],
    created_blob_targets: List[Tuple[str, str]],
) -> None:
    for message_id in reversed(written_message_ids):
        try:
            cosmos_messages_container.delete_item(
                item=message_id,
                partition_key=fork_conversation_id,
            )
        except Exception as cleanup_error:
            log_event(
                f"[CONVERSATION_FORK] Failed to clean up fork message: {cleanup_error}",
                level=logging.ERROR,
                extra={
                    "fork_conversation_id": fork_conversation_id,
                    "message_id": message_id,
                },
            )
    blob_service_client = CLIENTS.get("storage_account_office_docs_client")
    for blob_container, blob_path in reversed(created_blob_targets):
        try:
            if not blob_service_client:
                raise RuntimeError("Blob storage client is unavailable")
            blob_service_client.get_blob_client(
                container=blob_container,
                blob=blob_path,
            ).delete_blob()
        except Exception as cleanup_error:
            log_event(
                f"[CONVERSATION_FORK] Failed to clean up fork blob: {cleanup_error}",
                level=logging.ERROR,
                extra={
                    "fork_conversation_id": fork_conversation_id,
                    "blob_container": blob_container,
                    "blob_path": blob_path,
                },
            )
    try:
        cosmos_conversations_container.delete_item(
            item=fork_conversation_id,
            partition_key=fork_conversation_id,
        )
    except CosmosResourceNotFoundError:
        log_event(
            "[CONVERSATION_FORK] Fork conversation already absent during cleanup",
            level=logging.INFO,
            extra={"fork_conversation_id": fork_conversation_id},
        )
    except Exception as cleanup_error:
        log_event(
            f"[CONVERSATION_FORK] Failed to clean up fork conversation: {cleanup_error}",
            level=logging.ERROR,
            extra={"fork_conversation_id": fork_conversation_id},
        )


def fork_personal_conversation_for_user(
    source_conversation: Dict[str, Any],
    selected_message_id: str,
    user_id: str,
) -> Dict[str, Any]:
    """Create an independent personal conversation through one assistant message."""
    source_conversation_id = str(source_conversation.get("id") or "").strip()
    normalized_message_id = str(selected_message_id or "").strip()
    normalized_user_id = str(user_id or "").strip()
    if not source_conversation_id or not normalized_message_id or not normalized_user_id:
        raise ValueError("Source conversation, assistant message, and user are required")
    if source_conversation.get("user_id") != normalized_user_id:
        raise PermissionError("Forbidden")
    destination_chat_type = _authorize_fork_conversation_context(
        source_conversation,
        normalized_user_id,
    )

    query = (
        "SELECT * FROM c "
        "WHERE c.conversation_id = @conversation_id"
    )
    all_documents = list(cosmos_messages_container.query_items(
        query=query,
        parameters=[{"name": "@conversation_id", "value": source_conversation_id}],
        partition_key=source_conversation_id,
    ))
    source_documents = _collect_fork_documents(all_documents, normalized_message_id)
    selected_document = next(
        document
        for document in source_documents
        if str(document.get("id") or "") == normalized_message_id
    )

    try:
        current_conversation = cosmos_conversations_container.read_item(
            item=source_conversation_id,
            partition_key=source_conversation_id,
        )
        current_selected_message = cosmos_messages_container.read_item(
            item=normalized_message_id,
            partition_key=source_conversation_id,
        )
        current_documents = list(cosmos_messages_container.query_items(
            query=query,
            parameters=[{"name": "@conversation_id", "value": source_conversation_id}],
            partition_key=source_conversation_id,
        ))
    except CosmosResourceNotFoundError as exc:
        raise ConversationForkConflictError("The source conversation changed before it could be forked") from exc

    if _source_record_changed(source_conversation, current_conversation) or _source_record_changed(
        selected_document,
        current_selected_message,
    ) or _source_document_set_changed(all_documents, current_documents):
        raise ConversationForkConflictError("The source conversation changed before it could be forked")

    fork_conversation_id = str(uuid.uuid4())
    fork_documents = _build_fork_message_documents(
        source_documents,
        source_conversation_id,
        fork_conversation_id,
    )
    fork_conversation = _build_fork_conversation_document(
        source_conversation,
        normalized_message_id,
        fork_conversation_id,
        normalized_user_id,
        destination_chat_type,
    )
    rebuild_conversation_used_documents(
        fork_conversation,
        fork_documents,
        rebuild_legacy=True,
    )
    written_message_ids = []
    created_blob_targets: List[Tuple[str, str]] = []
    memory_cleanup = None

    try:
        _copy_fork_blob_files(
            source_documents,
            fork_documents,
            source_conversation_id,
            fork_conversation_id,
            created_blob_targets,
        )
        selected_at = _message_fork_sort_key(selected_document)
        memory_records = [
            item for item in all_documents
            if item.get("artifact_kind") == "conversation_memory"
            and _message_fork_sort_key(item) <= selected_at
            and str((item.get("metadata") or {}).get("memory_purpose") or "").startswith(("m365_file_", "m365_search_"))
        ]
        if memory_records:
            from functions_settings import get_settings
            client = CLIENTS.get("storage_account_office_docs_client")
            if client is None:
                client = build_enhanced_citations_blob_service_client(get_settings())
            source_context = MemoryContext(TENANT_ID, normalized_user_id, source_conversation_id, normalized_user_id)
            target_context = MemoryContext(TENANT_ID, normalized_user_id, fork_conversation_id, normalized_user_id)
            store = ConversationMemoryStore(
                client,
                authorize_access=lambda candidate, operation: candidate in (source_context, target_context),
                log_event=log_event,
            )
            memory_cleanup = (store, target_context)
            run_map = {}
            try:
                for record in memory_records:
                    old_id = record["metadata"]["memory_run_id"]
                    cloned = clone_owned_memory(store, source_context, target_context, old_id)
                    run_map.update(cloned["reference_map"])
                    fork_documents.append({
                        "id": f"memory-{cloned['run_id']}", "conversation_id": fork_conversation_id,
                        "user_id": normalized_user_id, "role": "assistant_artifact",
                        "artifact_kind": "conversation_memory", "timestamp": record.get("timestamp"),
                        "metadata": {
                            "memory_run_id": cloned["run_id"], "memory_purpose": cloned["purpose"],
                            "memory_context": {
                                "tenant_id": TENANT_ID, "principal_id": normalized_user_id,
                                "conversation_id": fork_conversation_id,
                                "storage_owner": normalized_user_id, "container": "personal-chat",
                            },
                            "publication": None,
                        },
                    })
                fork_documents = [remap_memory_references(document, run_map) for document in fork_documents]
            except Exception:
                store.delete_conversation_memory(target_context)
                memory_cleanup = None
                raise
        for fork_document in fork_documents:
            cosmos_messages_container.upsert_item(fork_document)
            written_message_ids.append(fork_document["id"])
        cosmos_conversations_container.upsert_item(fork_conversation)
    except Exception:
        if memory_cleanup is not None:
            memory_cleanup[0].delete_conversation_memory(memory_cleanup[1])
        _cleanup_failed_fork(
            fork_conversation_id,
            written_message_ids,
            created_blob_targets,
        )
        raise

    try:
        log_conversation_creation(
            user_id=normalized_user_id,
            conversation_id=fork_conversation_id,
            title=fork_conversation["title"],
            workspace_type="personal",
        )
    except Exception as log_error:
        log_event(
            f"[CONVERSATION_FORK] Fork created but activity logging failed: {log_error}",
            level=logging.WARNING,
            extra={"fork_conversation_id": fork_conversation_id},
        )

    return {
        "conversation": fork_conversation,
        "message_count": len([
            document
            for document in fork_documents
            if not _is_assistant_artifact_document(document)
        ]),
    }


def create_personal_conversation_for_current_user(
    title: str = "New Conversation",
    notify_creation: bool = False,
    *,
    conversation_id: Optional[str] = None,
    group_id: str = "",
    workflow_provenance: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    current_user = _require_current_user_info()
    normalized_title = str(title or "").strip() or "New Conversation"
    retry_id = conversation_id
    conversation_id = conversation_id or str(uuid.uuid4())
    group_doc = None
    if group_id:
        group_doc = _resolve_group_doc_for_current_user(
            current_user["userId"], group_id=group_id,
            allowed_roles=("Owner", "Admin", "DocumentManager", "User"),
        )
        allowed, reason = check_group_status_allows_operation(group_doc, "chat")
        if not allowed:
            raise PermissionError(reason)
    conversation_item = {
        "id": conversation_id,
        "user_id": current_user["userId"],
        "last_updated": datetime.utcnow().isoformat(),
        "title": normalized_title,
        "context": [],
        "tags": [],
        "strict": False,
        "is_pinned": False,
        "is_hidden": False,
        "chat_type": "new",
        "has_unread_assistant_response": False,
        "last_unread_assistant_message_id": None,
        "last_unread_assistant_at": None,
    }
    if workflow_provenance:
        conversation_item.update(
            workflow_id=workflow_provenance["workflow_id"],
            workflow_provenance=dict(workflow_provenance),
            tags=["workflow"],
            chat_type="personal_single_user",
        )
    if group_id:
        conversation_item.update(
            group_id=group_id,
            workspace_type="group",
            chat_type="group-single-user",
            context=[{"type": "primary", "scope": "group", "id": group_id, "name": group_doc.get("name", "")}],
        )
    if retry_id:
        try:
            cosmos_conversations_container.create_item(conversation_item)
        except CosmosResourceExistsError:
            existing = cosmos_conversations_container.read_item(item=retry_id, partition_key=retry_id)
            if (
                existing.get("user_id") != current_user["userId"]
                or str(existing.get("group_id") or "") != group_id
                or existing.get("workflow_provenance") != workflow_provenance
            ):
                raise PermissionError("The result conversation does not belong to this workflow run.")
            return existing
    else:
        cosmos_conversations_container.upsert_item(conversation_item)

    log_conversation_creation(
        user_id=current_user["userId"],
        conversation_id=conversation_id,
        title=normalized_title,
        workspace_type="group" if group_id else "personal",
        group_id=group_id or None,
    )

    conversation_item["added_to_activity_log"] = True
    cosmos_conversations_container.upsert_item(conversation_item)

    if notify_creation:
        _notify_personal_conversation_created(
            conversation_item=conversation_item,
            current_user=current_user,
        )

    return conversation_item


def create_personal_workflow_for_current_user(
    name: str,
    task_prompt: str,
    description: str = "",
    runner_type: str = "model",
    trigger_type: str = "manual",
    selected_agent_name: str = "",
    selected_agent_id: str = "",
    selected_agent_is_global: bool = False,
    model_endpoint_id: str = "",
    model_id: str = "",
    alert_priority: str = "none",
    is_enabled: bool = True,
    schedule_value: int = 1,
    schedule_unit: str = "hours",
    conversation_id: str = "",
) -> Dict[str, Any]:
    _require_user_workflows_enabled()
    current_user_info = _require_current_user_info()

    normalized_runner_type = str(runner_type or "model").strip().lower() or "model"
    normalized_trigger_type = str(trigger_type or "manual").strip().lower() or "manual"
    workflow_payload = {
        "name": str(name or "").strip(),
        "description": str(description or "").strip(),
        "task_prompt": str(task_prompt or "").strip(),
        "runner_type": normalized_runner_type,
        "trigger_type": normalized_trigger_type,
        "alert_priority": str(alert_priority or "none").strip().lower() or "none",
        "is_enabled": bool(is_enabled) if normalized_trigger_type == "interval" else True,
        "conversation_id": str(conversation_id or "").strip(),
    }

    if normalized_runner_type == "agent":
        workflow_payload["selected_agent"] = {
            "id": str(selected_agent_id or "").strip(),
            "name": str(selected_agent_name or "").strip(),
            "is_global": bool(selected_agent_is_global),
        }
    else:
        workflow_payload["model_endpoint_id"] = str(model_endpoint_id or "").strip()
        workflow_payload["model_id"] = str(model_id or "").strip()

    if normalized_trigger_type == "interval":
        workflow_payload["schedule"] = {
            "value": int(schedule_value),
            "unit": str(schedule_unit or "hours").strip().lower() or "hours",
        }

    workflow = save_personal_workflow(
        current_user_info["userId"],
        workflow_payload,
        actor_user_id=current_user_info["userId"],
    )
    log_workflow_creation(
        user_id=current_user_info["userId"],
        workflow_id=str(workflow.get("id") or "").strip(),
        workflow_name=str(workflow.get("name") or "").strip(),
        runner_type=workflow.get("runner_type"),
        trigger_type=workflow.get("trigger_type"),
    )
    return {
        "workflow": workflow,
        "message": f"Created workflow '{workflow.get('name', 'Workflow')}'.",
    }


def raise_workflow_alert_for_current_user(
    severity: str = "medium",
    title: str = "",
    reason: str = "",
    signal_name: str = "",
) -> Dict[str, Any]:
    """Raise an alert signal for the workflow run the caller is executing inside.

    The signal is only recorded while a workflow run is active. Outside a run the
    call is refused so a normal chat cannot fabricate a workflow notification.
    """
    # Imported lazily because functions_workflow_runner imports this module.
    from functions_workflow_runner import (
        is_workflow_alert_signal_scope_active,
        record_workflow_alert_signal,
    )

    if not is_workflow_alert_signal_scope_active():
        raise PermissionError(
            "Workflow alerts can only be raised while a workflow run is executing."
        )

    signal = record_workflow_alert_signal(
        severity=severity,
        title=title,
        reason=reason,
        signal_name=signal_name,
    )
    if not signal:
        raise PermissionError(
            "Workflow alerts can only be raised while a workflow run is executing."
        )

    return {
        "signal": signal,
        "message": (
            f"Recorded a {signal.get('severity')} workflow alert signal. "
            "The workflow's alert rules decide whether it notifies the owner."
        ),
    }


def add_conversation_message_for_current_user(
    conversation_id: str,
    content: str,
    reply_to_message_id: str = "",
) -> Dict[str, Any]:
    """Post a message an agent wrote, through the SimpleChat action, as the current user.

    The message is stored as the user's own, because it is sent with their permissions, and is
    marked with AGENT_POSTED_MESSAGE_METADATA so clients render it as markdown, the way the
    agent's replies are rendered, while messages people type stay plain text.
    """
    current_user_info = _require_current_user_info()
    normalized_conversation_id = str(conversation_id or "").strip()
    normalized_content = str(content or "").strip()
    normalized_reply_to_message_id = str(reply_to_message_id or "").strip() or None

    if not normalized_conversation_id:
        raise ValueError("conversation_id is required")
    if not normalized_content:
        raise ValueError("content is required")

    try:
        conversation_item = cosmos_conversations_container.read_item(
            item=normalized_conversation_id,
            partition_key=normalized_conversation_id,
        )
    except CosmosResourceNotFoundError:
        conversation_item = None
    # Orchestrate's backing record shares its shared conversation's id; posts go to the thread.
    if is_shared_conversation_backing(conversation_item):
        conversation_item = None

    if conversation_item is not None:
        if str(conversation_item.get("user_id") or "").strip() != current_user_info["userId"]:
            raise LookupError(CONVERSATION_ACCESS_ERROR)

        message_doc, updated_conversation = _persist_personal_conversation_message(
            conversation_item=conversation_item,
            current_user_info=current_user_info,
            content=normalized_content,
            reply_to_message_id=normalized_reply_to_message_id,
            extra_metadata=AGENT_POSTED_MESSAGE_METADATA,
        )
        return {
            "conversation": updated_conversation,
            "message": message_doc,
            "conversation_kind": "personal",
        }

    current_user = normalize_collaboration_user(current_user_info)
    if not current_user:
        raise PermissionError("User not authenticated")

    try:
        collaboration_conversation = get_collaboration_conversation(normalized_conversation_id)
    except CosmosResourceNotFoundError as exc:
        raise LookupError(CONVERSATION_ACCESS_ERROR) from exc

    try:
        assert_user_can_participate_in_collaboration_conversation(
            current_user["user_id"],
            collaboration_conversation,
        )
    except (LookupError, PermissionError) as exc:
        raise LookupError(CONVERSATION_ACCESS_ERROR) from exc
    message_doc, updated_conversation = persist_collaboration_message(
        collaboration_conversation,
        current_user,
        normalized_content,
        reply_to_message_id=normalized_reply_to_message_id,
        extra_metadata=AGENT_POSTED_MESSAGE_METADATA,
    )
    create_collaboration_message_notifications(updated_conversation, message_doc)
    return {
        "conversation": updated_conversation,
        "message": message_doc,
        "conversation_kind": "collaboration",
    }


def upload_markdown_document_for_current_user(
    file_name: str,
    markdown_content: str,
    workspace_scope: str = "personal",
    group_id: str = "",
    default_group_id: str = "",
) -> Dict[str, Any]:
    require_generated_file_publication_allowed()
    current_user_info = _require_current_user_info()
    current_user_id = current_user_info["userId"]
    normalized_workspace_scope = _normalize_document_workspace_scope(workspace_scope)
    normalized_file_name = _normalize_markdown_file_name(file_name)
    raw_markdown_content = str(markdown_content or "")

    if not raw_markdown_content.strip():
        raise ValueError("markdown_content is required")
    if not allowed_file(normalized_file_name, allowed_extensions={"md"}):
        raise ValueError("Only Markdown files are supported")

    return _upload_generated_document_for_current_user(
        current_user_id=current_user_id,
        normalized_file_name=normalized_file_name,
        file_content_bytes=raw_markdown_content.encode("utf-8"),
        normalized_workspace_scope=normalized_workspace_scope,
        group_id=group_id,
        default_group_id=default_group_id,
        process_inline=False,
    )


def upload_generated_document_for_current_user(
    file_name: str,
    file_content: Any,
    workspace_scope: str = "personal",
    group_id: str = "",
    default_group_id: str = "",
    process_inline: bool = False,
) -> Dict[str, Any]:
    """Upload generated JSON/CSV-style content into the current user's workspace."""
    require_generated_file_publication_allowed()
    current_user_info = _require_current_user_info()
    current_user_id = current_user_info["userId"]
    normalized_workspace_scope = _normalize_document_workspace_scope(workspace_scope)
    normalized_file_name = _normalize_generated_document_file_name(file_name)

    if isinstance(file_content, bytes):
        file_content_bytes = file_content
    else:
        file_content_bytes = str(file_content or "").encode("utf-8")

    if not file_content_bytes.strip():
        raise ValueError("file_content is required")
    if not allowed_file(normalized_file_name):
        raise ValueError("Generated file type is not supported")

    return _upload_generated_document_for_current_user(
        current_user_id=current_user_id,
        normalized_file_name=normalized_file_name,
        file_content_bytes=file_content_bytes,
        normalized_workspace_scope=normalized_workspace_scope,
        group_id=group_id,
        default_group_id=default_group_id,
        process_inline=process_inline,
    )


def upload_word_document_for_current_user(
    file_name: str,
    title: str = "",
    markdown_content: str = "",
    workspace_scope: str = "personal",
    group_id: str = "",
    default_group_id: str = "",
) -> Dict[str, Any]:
    """Create a simple DOCX document from markdown-like text and upload it."""
    require_generated_file_publication_allowed()
    # Optional Office rendering dependency; keep lazy so non-export SimpleChat actions still import locally.
    from docx import Document as DocxDocument

    normalized_file_name = _normalize_generated_document_file_name(file_name or title or "generated_word_document.docx")
    if not normalized_file_name.lower().endswith(".docx"):
        normalized_file_name = f"{os.path.splitext(normalized_file_name)[0] or 'generated_word_document'}.docx"

    normalized_title = str(title or os.path.splitext(normalized_file_name)[0] or "Generated Document").strip()
    normalized_content = str(markdown_content or "").strip()
    if not normalized_content:
        raise ValueError("markdown_content is required")

    document = DocxDocument()
    if normalized_title:
        document.add_heading(normalized_title, level=1)
    _append_markdown_like_content_to_docx(document, normalized_content)

    buffer = tempfile.SpooledTemporaryFile(max_size=2 * 1024 * 1024)
    document.save(buffer)
    buffer.seek(0)
    return upload_generated_document_for_current_user(
        file_name=normalized_file_name,
        file_content=buffer.read(),
        workspace_scope=workspace_scope,
        group_id=group_id,
        default_group_id=default_group_id,
    )


def upload_powerpoint_document_for_current_user(
    file_name: str,
    title: str = "",
    markdown_content: str = "",
    workspace_scope: str = "personal",
    group_id: str = "",
    default_group_id: str = "",
) -> Dict[str, Any]:
    """Create a simple PPTX presentation from markdown-like text and upload it."""
    require_generated_file_publication_allowed()
    # Optional Office rendering dependency; keep lazy so non-export SimpleChat actions still import locally.
    from pptx import Presentation

    normalized_file_name = _normalize_generated_document_file_name(file_name or title or "generated_presentation.pptx")
    if not normalized_file_name.lower().endswith(".pptx"):
        normalized_file_name = f"{os.path.splitext(normalized_file_name)[0] or 'generated_presentation'}.pptx"

    normalized_title = str(title or os.path.splitext(normalized_file_name)[0] or "Generated Presentation").strip()
    normalized_content = str(markdown_content or "").strip()
    if not normalized_content:
        raise ValueError("markdown_content is required")

    presentation = Presentation()
    _populate_simple_presentation(presentation, normalized_title, normalized_content)

    buffer = tempfile.SpooledTemporaryFile(max_size=2 * 1024 * 1024)
    presentation.save(buffer)
    buffer.seek(0)
    return upload_generated_document_for_current_user(
        file_name=normalized_file_name,
        file_content=buffer.read(),
        workspace_scope=workspace_scope,
        group_id=group_id,
        default_group_id=default_group_id,
    )


def upload_generated_chat_artifact_for_current_user(
    conversation_id: str,
    file_name: str,
    file_content: Any,
) -> Dict[str, Any]:
    """Upload generated JSON/CSV-style content into the current user's current chat."""
    return upload_generated_analysis_artifact_for_current_user(
        conversation_id=conversation_id,
        file_name=file_name,
        file_content=file_content,
        capability="tabular",
    )


def upload_generated_analysis_artifact_for_current_user(
    conversation_id: str,
    file_name: str,
    file_content: Any,
    capability: str = "analysis",
    output_format: str = "",
    summary: str = "",
    analysis_producer: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Upload generated analysis content into the current user's current chat."""
    require_generated_file_publication_allowed()
    current_user_info = _require_current_user_info()
    current_user_id = current_user_info["userId"]
    normalized_conversation_id = str(conversation_id or "").strip()
    normalized_file_name = _normalize_generated_document_file_name(file_name)
    normalized_capability = str(capability or "analysis").strip().lower() or "analysis"
    normalized_output_format = str(output_format or "").strip().lower() or os.path.splitext(normalized_file_name)[1].lower().lstrip(".")
    normalized_summary = str(summary or "").strip()

    if isinstance(file_content, bytes):
        file_content_bytes = file_content
    else:
        file_content_bytes = str(file_content or "").encode("utf-8")

    if not normalized_conversation_id:
        raise ValueError("conversation_id is required")
    if not file_content_bytes.strip():
        raise ValueError("file_content is required")
    if not allowed_file(normalized_file_name):
        raise ValueError("Generated file type is not supported")

    settings = get_settings()
    max_artifact_size_mb = settings.get("max_generated_chat_artifact_size_mb", 500)
    try:
        max_artifact_size_mb = max(1, int(max_artifact_size_mb))
    except (TypeError, ValueError):
        max_artifact_size_mb = 500

    max_artifact_size_bytes = max_artifact_size_mb * 1024 * 1024
    if len(file_content_bytes) > max_artifact_size_bytes:
        raise ValueError(
            f"Generated artifact exceeds the {max_artifact_size_mb} MB size limit"
        )

    return _upload_generated_chat_artifact_for_current_user(
        current_user_id=current_user_id,
        conversation_id=normalized_conversation_id,
        normalized_file_name=normalized_file_name,
        file_content_bytes=file_content_bytes,
        artifact_metadata={
            "capability": normalized_capability,
            "output_format": normalized_output_format,
            "summary": normalized_summary,
            **analysis_artifact_metadata(analysis_producer),
        },
    )


def delete_generated_chat_artifact_for_current_user(
    conversation_id: str,
    artifact_message_id: str,
) -> bool:
    """Delete one generated artifact after reauthorizing its conversation and stored identity."""
    current_user_info = _require_current_user_info()
    current_user_id = str(current_user_info.get("userId") or "").strip()
    return delete_generated_chat_artifact_for_user(
        current_user_id,
        conversation_id,
        artifact_message_id,
    )


def delete_generated_chat_artifact_for_user(
    current_user_id: str,
    conversation_id: str,
    artifact_message_id: str,
) -> bool:
    """Delete one generated artifact for a known user after object-level authorization."""
    current_user_id = str(current_user_id or "").strip()
    normalized_conversation_id = str(conversation_id or "").strip()
    normalized_message_id = str(artifact_message_id or "").strip()
    if not current_user_id or not normalized_conversation_id or not normalized_message_id:
        return False

    try:
        conversation_item = cosmos_conversations_container.read_item(
            item=normalized_conversation_id,
            partition_key=normalized_conversation_id,
        )
        message_item = cosmos_messages_container.read_item(
            item=normalized_message_id,
            partition_key=normalized_conversation_id,
        )
    except CosmosResourceNotFoundError:
        return False

    # Shared conversations are owned by their creator, so a participant rolling back their own
    # generated artifact is authorized through the linked shared conversation instead.
    build_conversation_participation_context(current_user_id, conversation_item)
    message_metadata = message_item.get("metadata") if isinstance(message_item.get("metadata"), dict) else {}
    if (
        str(message_item.get("conversation_id") or "").strip() != normalized_conversation_id
        or message_item.get("role") != "file"
        or not message_metadata.get("is_generated_chat_artifact")
    ):
        raise PermissionError("Forbidden")

    source_binding = message_metadata.get("generated_artifact_source")
    if isinstance(source_binding, dict) and source_binding.get("kind") == "orchestration_retained_output":
        invalidate_orchestration_artifact(current_user_id, message_item)

    delete_blob_backed_chat_message_files([message_item])
    cosmos_messages_container.delete_item(
        item=normalized_message_id,
        partition_key=normalized_conversation_id,
    )
    log_event(
        "[SIMPLE_CHAT] Generated chat artifact rolled back after cancellation",
        {
            "artifact_count": 1,
            "rollback_reason": "cancellation",
        },
        debug_only=True,
    )
    return True


def delete_staged_orchestration_chat_artifact_for_user(
    current_user_id: str,
    conversation_id: str,
    artifact_message_id: str,
    *,
    generated_artifact_source: Dict[str, Any],
) -> bool:
    """Clean only a tombstoned/abandoned intent, including a blob-only upload."""
    context = authorize_orchestration_artifact_cleanup(current_user_id, generated_artifact_source)
    descriptor = context["descriptor"]
    address = descriptor["artifact"]
    if address["conversation_id"] != conversation_id or address["artifact_message_id"] != artifact_message_id:
        raise PermissionError("Forbidden")
    conversation = cosmos_conversations_container.read_item(item=conversation_id, partition_key=conversation_id)
    build_conversation_participation_context(current_user_id, conversation)
    if conversation.get("user_id") != current_user_id:
        raise PermissionError("Forbidden")
    try:
        message = cosmos_messages_container.read_item(item=artifact_message_id, partition_key=conversation_id)
    except CosmosResourceNotFoundError:
        message = None
    if message is not None:
        assert_artifact_matches(message, context["binding"], descriptor)
    blob_service = CLIENTS.get("storage_account_office_docs_client")
    if blob_service is None:
        raise RuntimeError("Blob storage client not available")
    authorize_orchestration_artifact_cleanup(current_user_id, generated_artifact_source)
    try:
        blob_service.get_blob_client(
            container=address["blob_container"], blob=address["blob_path"],
        ).delete_blob(delete_snapshots="include")
    except ResourceNotFoundError:
        pass  # The artifact blob was already deleted.
    if message is not None:
        authorize_orchestration_artifact_cleanup(current_user_id, generated_artifact_source)
        try:
            cosmos_messages_container.delete_item(
                item=artifact_message_id, partition_key=conversation_id,
                etag=message["_etag"], match_condition=MatchConditions.IfNotModified,
            )
        except CosmosResourceNotFoundError:
            pass  # The artifact message was already deleted.
    return True


def upload_generated_analysis_artifact_for_user(
    current_user_id: str,
    conversation_id: str,
    file_name: str,
    file_content: Any,
    capability: str = "analysis",
    output_format: str = "",
    summary: str = "",
    artifact_lifecycle_metadata: Optional[Dict[str, Any]] = None,
    analysis_producer: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Upload generated analysis content for a known authorized user outside request context."""
    require_generated_file_publication_allowed()
    normalized_user_id = str(current_user_id or "").strip()
    normalized_conversation_id = str(conversation_id or "").strip()
    normalized_file_name = _normalize_generated_document_file_name(file_name)
    normalized_capability = str(capability or "analysis").strip().lower() or "analysis"
    normalized_output_format = str(output_format or "").strip().lower() or os.path.splitext(normalized_file_name)[1].lower().lstrip(".")
    normalized_summary = str(summary or "").strip()

    if isinstance(file_content, bytes):
        file_content_bytes = file_content
    else:
        file_content_bytes = str(file_content or "").encode("utf-8")

    if not normalized_user_id:
        raise ValueError("current_user_id is required")
    if not normalized_conversation_id:
        raise ValueError("conversation_id is required")
    if not file_content_bytes.strip():
        raise ValueError("file_content is required")
    if not allowed_file(normalized_file_name):
        raise ValueError("Generated file type is not supported")

    settings = get_settings()
    max_artifact_size_mb = settings.get("max_generated_chat_artifact_size_mb", 500)
    try:
        max_artifact_size_mb = max(1, int(max_artifact_size_mb))
    except (TypeError, ValueError):
        max_artifact_size_mb = 500

    max_artifact_size_bytes = max_artifact_size_mb * 1024 * 1024
    if len(file_content_bytes) > max_artifact_size_bytes:
        raise ValueError(
            f"Generated artifact exceeds the {max_artifact_size_mb} MB size limit"
        )

    return _upload_generated_chat_artifact_for_current_user(
        current_user_id=normalized_user_id,
        conversation_id=normalized_conversation_id,
        normalized_file_name=normalized_file_name,
        file_content_bytes=file_content_bytes,
        artifact_metadata={
            "capability": normalized_capability,
            "output_format": normalized_output_format,
            "summary": normalized_summary,
            **(artifact_lifecycle_metadata if isinstance(artifact_lifecycle_metadata, dict) else {}),
            **analysis_artifact_metadata(analysis_producer),
        },
    )


def upload_generated_analysis_artifact_stream_for_user(
    current_user_id: str,
    conversation_id: str,
    file_name: str,
    file_stream: Any,
    file_size: int,
    capability: str = "analysis",
    output_format: str = "",
    summary: str = "",
    artifact_idempotency_key: str = "",
    artifact_lifecycle_metadata: Optional[Dict[str, Any]] = None,
    analysis_producer: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Compatibility entry point for real native Analyze producers."""
    return upload_generated_file_artifact_stream_for_user(
        current_user_id, conversation_id, file_name, file_stream, file_size,
        capability=capability, output_format=output_format, summary=summary,
        artifact_idempotency_key=artifact_idempotency_key,
        artifact_lifecycle_metadata=artifact_lifecycle_metadata, analysis_producer=analysis_producer,
    )


def upload_generated_file_artifact_stream_for_user(
    current_user_id: str,
    conversation_id: str,
    file_name: str,
    file_stream: Any,
    file_size: int,
    capability: str = "analysis",
    output_format: str = "",
    summary: str = "",
    artifact_idempotency_key: str = "",
    artifact_lifecycle_metadata: Optional[Dict[str, Any]] = None,
    analysis_producer: Optional[Dict[str, Any]] = None,
    generated_artifact_source: Optional[Dict[str, Any]] = None,
    execution_check=None,
) -> Dict[str, Any]:
    """Upload a bounded-memory generated artifact stream for an authorized user."""
    require_generated_file_publication_allowed()
    normalized_user_id = str(current_user_id or "").strip()
    normalized_conversation_id = str(conversation_id or "").strip()
    normalized_file_name = _normalize_generated_document_file_name(file_name)
    normalized_capability = str(capability or "analysis").strip().lower() or "analysis"
    normalized_output_format = str(output_format or "").strip().lower() or os.path.splitext(normalized_file_name)[1].lower().lstrip(".")
    normalized_summary = str(summary or "").strip()

    if not normalized_user_id:
        raise ValueError("current_user_id is required")
    if not normalized_conversation_id:
        raise ValueError("conversation_id is required")
    if not hasattr(file_stream, "read") or not hasattr(file_stream, "seek"):
        raise ValueError("file_stream must be seekable and readable")
    if generated_artifact_source is not None and analysis_producer is not None:
        raise ValueError("A generated artifact must have exactly one producer binding.")

    source_metadata = (
        generated_artifact_source_metadata(generated_artifact_source)
        if generated_artifact_source is not None else {}
    )
    is_orchestration_source = (
        (source_metadata.get("generated_artifact_source") or {}).get("kind") == "orchestration_retained_output"
    )
    # A workflow file (from 1.0.210) is a registry render, like an orchestration file: its
    # extension is the registry format's, not one of the upload types.
    is_registry_render = is_orchestration_source or (
        (source_metadata.get("generated_artifact_source") or {}).get("kind") == "workflow_saved_output"
    )
    supported_file_name = (
        allowed_file(
            normalized_file_name,
            allowed_extensions=orchestration_artifact_file_extensions(normalized_output_format),
        ) if is_registry_render else allowed_file(normalized_file_name)
    )
    if not supported_file_name:
        raise ValueError("Generated file type is not supported")
    if is_orchestration_source and (
        type(file_size) is not int or file_size < 0
        or artifact_lifecycle_metadata or not callable(execution_check)
    ):
        raise ValueError("The orchestration artifact admission is invalid.")
    normalized_file_size = max(0, int(file_size or 0))
    if normalized_file_size <= 0 and not (
        is_orchestration_source and normalized_output_format in {"txt", "md"}
    ):
        raise ValueError("Generated artifact is empty")

    settings = get_settings()
    max_artifact_size_mb = settings.get("max_generated_chat_artifact_size_mb", 500)
    try:
        max_artifact_size_mb = max(1, int(max_artifact_size_mb))
    except (TypeError, ValueError):
        max_artifact_size_mb = 500

    max_artifact_size_bytes = max_artifact_size_mb * 1024 * 1024
    if normalized_file_size > max_artifact_size_bytes:
        raise ValueError(
            f"Generated artifact exceeds the {max_artifact_size_mb} MB size limit"
        )

    file_stream.seek(0)
    return _upload_generated_chat_artifact_for_current_user(
        current_user_id=normalized_user_id,
        conversation_id=normalized_conversation_id,
        normalized_file_name=normalized_file_name,
        file_content_bytes=file_stream,
        artifact_metadata={
            "capability": normalized_capability,
            "output_format": normalized_output_format,
            "summary": normalized_summary,
            **(artifact_lifecycle_metadata if isinstance(artifact_lifecycle_metadata, dict) else {}),
            **analysis_artifact_metadata(analysis_producer),
            **source_metadata,
        },
        artifact_idempotency_key=artifact_idempotency_key,
        execution_check=execution_check,
    )


def delete_blob_backed_chat_message_files(
    messages: Iterable[Dict[str, Any]],
    raise_on_error: bool = False,
    conversation: Optional[Dict[str, Any]] = None,
) -> int:
    """Delete blob-backed chat files referenced by the provided message documents."""
    messages = list(messages or [])
    memory_context = None
    if conversation and conversation.get("m365_working_memory"):
        memory_context = MemoryContext(
            TENANT_ID, conversation["user_id"], conversation["id"], conversation["user_id"],
        )
    blob_service_client = CLIENTS.get("storage_account_office_docs_client")
    has_memory = memory_context is not None or any(
        isinstance(message, dict) and message.get("artifact_kind") == "conversation_memory"
        for message in messages
    )
    if blob_service_client is None and has_memory:
        # Cleanup uses the same configured account even when citation display is disabled.
        from functions_settings import get_settings
        blob_service_client = build_enhanced_citations_blob_service_client(get_settings())
    if not blob_service_client:
        if raise_on_error or memory_context is not None or any(
            message.get("artifact_kind") == "conversation_memory"
            for message in messages if isinstance(message, dict)
        ):
            raise RuntimeError("Blob storage client is unavailable for chat file cleanup")
        return 0

    deleted_count = delete_referenced_conversation_memory(
        messages,
        blob_service_client,
        tenant_id=TENANT_ID,
        read_conversation=lambda conversation_id: cosmos_conversations_container.read_item(
            item=conversation_id, partition_key=conversation_id,
        ),
        log_event=log_event,
        conversation_context=memory_context,
    )
    deleted_targets = set()

    for message in messages or []:
        if not isinstance(message, dict):
            continue

        if str(message.get("file_content_source") or "").strip().lower() != "blob":
            continue

        blob_container = str(message.get("blob_container") or "").strip()
        blob_path = str(message.get("blob_path") or "").strip()
        if not blob_container or not blob_path:
            continue

        target = (blob_container, blob_path)
        if target in deleted_targets:
            continue

        try:
            blob_client = blob_service_client.get_blob_client(
                container=blob_container,
                blob=blob_path,
            )
            if not blob_client.exists():
                deleted_targets.add(target)
                continue

            blob_client.delete_blob()
            deleted_targets.add(target)
            deleted_count += 1
        except Exception as exc:
            if raise_on_error:
                raise
            log_event(
                "[SIMPLE_CHAT] Failed to delete blob-backed chat file",
                {
                    "blob_container": blob_container,
                    "blob_path": blob_path,
                    "error": str(exc),
                },
                debug_only=True,
            )

    return deleted_count


def download_blob_content(blob_container: str, blob_path: str) -> bytes:
    """Download a blob into memory for internal workspace promotion flows."""
    normalized_blob_container = str(blob_container or "").strip()
    normalized_blob_path = str(blob_path or "").strip()

    if not normalized_blob_container or not normalized_blob_path:
        raise ValueError("blob_container and blob_path are required")
    if is_conversation_memory_blob_path(normalized_blob_path):
        raise PermissionError("Use the authorized evidence reader for conversation working memory.")

    blob_service_client = CLIENTS.get("storage_account_office_docs_client")
    if not blob_service_client:
        raise RuntimeError("Blob storage client not available")

    blob_client = blob_service_client.get_blob_client(
        container=normalized_blob_container,
        blob=normalized_blob_path,
    )
    return blob_client.download_blob().readall()


def _normalize_chat_image_file_name(file_name: str, content_type: str = "image/png") -> str:
    normalized_file_name = str(file_name or "").replace("\\", "/").split("/")[-1].strip()
    normalized_content_type = str(content_type or "image/png").split(";", 1)[0].strip().lower() or "image/png"
    guessed_extension = mimetypes.guess_extension(normalized_content_type) or ".png"

    if not normalized_file_name:
        return f"chat-image{guessed_extension}"

    base_name, extension = os.path.splitext(normalized_file_name)
    if extension:
        return normalized_file_name

    normalized_base_name = base_name.strip() or normalized_file_name.strip() or "chat-image"
    return f"{normalized_base_name}{guessed_extension}"


def upload_chat_image_bytes_for_user(
    user_id: str,
    conversation_id: str,
    message_id: str,
    file_name: str,
    image_bytes: bytes,
    content_type: str = "image/png",
    image_source: str = "generated",
) -> Dict[str, Any]:
    """Upload chat image bytes to the conversation blob folder and return message fields."""
    require_generated_file_publication_allowed()
    normalized_user_id = str(user_id or "").strip()
    normalized_conversation_id = str(conversation_id or "").strip()
    normalized_message_id = str(message_id or "").strip()
    normalized_content_type = str(content_type or "image/png").split(";", 1)[0].strip() or "image/png"
    normalized_image_source = str(image_source or "generated").strip().lower() or "generated"

    if not normalized_user_id or not normalized_conversation_id or not normalized_message_id:
        raise ValueError("user_id, conversation_id, and message_id are required")
    if not isinstance(image_bytes, (bytes, bytearray)) or not image_bytes:
        raise ValueError("image_bytes are required")

    blob_service_client = CLIENTS.get("storage_account_office_docs_client")
    if not blob_service_client:
        raise RuntimeError("Blob storage client not available")

    file_content_bytes = bytes(image_bytes)
    normalized_file_name = _normalize_chat_image_file_name(file_name, normalized_content_type)
    blob_path = (
        f"{normalized_user_id}/{normalized_conversation_id}/images/"
        f"{normalized_message_id}/{normalized_file_name}"
    )
    blob_client = blob_service_client.get_blob_client(
        container=storage_account_personal_chat_container_name,
        blob=blob_path,
    )
    write_blob_with_container_recovery(
        blob_service_client, storage_account_personal_chat_container_name,
        lambda: blob_client.upload_blob(
            file_content_bytes, overwrite=True,
            metadata={
                "conversation_id": normalized_conversation_id, "user_id": normalized_user_id,
                "message_id": normalized_message_id, "chat_image": "true",
                "image_source": normalized_image_source,
            },
        ),
        before_retry=require_generated_file_publication_allowed, log=log_event,
    )

    log_event(
        "[SIMPLE_CHAT] Chat image saved to blob storage",
        {
            "conversation_id": normalized_conversation_id,
            "message_id": normalized_message_id,
            "blob_container": storage_account_personal_chat_container_name,
            "blob_path": blob_path,
            "content_type": normalized_content_type,
            "image_source": normalized_image_source,
            "image_size": len(file_content_bytes),
        },
        debug_only=True,
    )

    return {
        "content": f"/api/image/{normalized_message_id}",
        "filename": normalized_file_name,
        "file_content_source": "blob",
        "blob_container": storage_account_personal_chat_container_name,
        "blob_path": blob_path,
        "mime_type": normalized_content_type,
        "image_size": len(file_content_bytes),
    }


def create_group_for_current_user(name: str, description: str = "") -> Dict[str, Any]:
    settings = _require_group_workspaces_enabled()
    _require_group_creation_enabled(settings)

    normalized_name = str(name or "").strip() or "Untitled Group"
    normalized_description = str(description or "").strip()
    current_user = _require_current_user_info()

    group_doc = create_group(normalized_name, normalized_description)
    _notify_group_created(group_doc=group_doc, actor_user=current_user)
    return group_doc


class _GroupAlreadyInactive(Exception):
    """The group's current copy is already inactive; carries it, so nothing is written."""

    def __init__(self, group_doc):
        super().__init__("The group is already inactive.")
        self.group_doc = group_doc


def make_group_inactive_for_current_user(
    group_id: str = "",
    reason: str = "",
    default_group_id: str = "",
) -> Dict[str, Any]:
    current_user_info = _require_current_user_info()
    admin_session_user = _require_control_center_admin_access()

    resolved_group_id = str(group_id or default_group_id or "").strip()
    if not resolved_group_id:
        resolved_group_id = require_active_group(current_user_info["userId"])

    changed_by_user_id = str(admin_session_user.get("oid") or current_user_info.get("userId") or "").strip() or "unknown"
    changed_by_email = str(
        admin_session_user.get("preferred_username")
        or current_user_info.get("email")
        or current_user_info.get("userPrincipalName")
        or ""
    ).strip() or "unknown"
    normalized_reason = str(reason or "").strip()
    transition = {}

    def apply_inactive(fresh_group_doc):
        # Decided on the copy being written: a status or membership change made
        # meanwhile is kept, and the previous status logged is the one replaced.
        old_status = str(fresh_group_doc.get("status") or "active").strip() or "active"
        if old_status == "inactive":
            raise _GroupAlreadyInactive(fresh_group_doc)
        changed_at = datetime.utcnow().isoformat()
        fresh_group_doc["status"] = "inactive"
        fresh_group_doc["modifiedDate"] = changed_at
        fresh_group_doc.setdefault("statusHistory", []).append(
            {
                "old_status": old_status,
                "new_status": "inactive",
                "changed_by_user_id": changed_by_user_id,
                "changed_by_email": changed_by_email,
                "changed_at": changed_at,
                "reason": normalized_reason,
            }
        )
        transition["old_status"] = old_status
        return fresh_group_doc

    # Reached through the module, as the direct add is, so callers that stub
    # functions_group with only the names imported above can still import this module.
    try:
        updated_group_doc = functions_group.update_group_document_with_etag_guard(
            resolved_group_id, apply_inactive, cache_reason="group_marked_inactive",
        )
    except _GroupAlreadyInactive as already:
        group_doc = already.group_doc
        return {
            "group": group_doc,
            "old_status": "inactive",
            "new_status": "inactive",
            "message": f"Group '{group_doc.get('name', 'Unknown')}' is already inactive.",
        }
    if updated_group_doc is None:
        raise LookupError("Group not found")
    old_status = transition["old_status"]

    log_group_status_change(
        group_id=resolved_group_id,
        group_name=str(updated_group_doc.get("name") or "Unknown").strip() or "Unknown",
        old_status=old_status,
        new_status="inactive",
        changed_by_user_id=changed_by_user_id,
        changed_by_email=changed_by_email,
        reason=normalized_reason or None,
    )
    log_event(
        "[SIMPLE_CHAT] Group marked inactive",
        {
            "group_id": resolved_group_id,
            "group_name": updated_group_doc.get("name"),
            "old_status": old_status,
            "new_status": "inactive",
            "changed_by_user_id": changed_by_user_id,
            "changed_by_email": changed_by_email,
            "reason": normalized_reason,
        },
    )

    return {
        "group": updated_group_doc,
        "old_status": old_status,
        "new_status": "inactive",
        "message": f"Marked group '{updated_group_doc.get('name', 'Unknown')}' as inactive.",
    }


def create_group_collaboration_conversation_for_current_user(
    title: str = "",
    group_id: str = "",
    default_group_id: str = "",
) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    _require_collaboration_feature_enabled()
    current_user_info = _require_current_user_info()
    current_user = normalize_collaboration_user(current_user_info)
    if not current_user:
        raise PermissionError("User not authenticated")

    group_doc = _resolve_group_doc_for_current_user(
        current_user_info["userId"],
        group_id=group_id,
        default_group_id=default_group_id,
        allowed_roles=("Owner", "Admin", "DocumentManager", "User"),
        missing_group_message="group_id is required for group collaborative conversations",
    )
    allowed, reason = check_group_status_allows_operation(group_doc, "chat")
    if not allowed:
        raise PermissionError(reason)

    conversation_doc, _ = create_group_collaboration_conversation_record(
        title=str(title or "").strip(),
        creator_user=current_user,
        group_doc=group_doc,
    )
    _notify_group_conversation_created(
        conversation_doc=conversation_doc,
        group_doc=group_doc,
        creator_user=current_user,
    )
    return conversation_doc, current_user, group_doc


def invite_group_conversation_members_for_current_user(
    conversation_id: str,
    participants: Optional[Iterable[Dict[str, Any]]] = None,
    participant_identifiers: Any = None,
) -> Dict[str, Any]:
    _require_collaboration_feature_enabled()
    current_user_info = _require_current_user_info()
    current_user = normalize_collaboration_user(current_user_info)
    if not current_user:
        raise PermissionError("User not authenticated")

    normalized_conversation_id = str(conversation_id or "").strip()
    if not normalized_conversation_id:
        raise ValueError("conversation_id is required")

    try:
        conversation_doc = get_collaboration_conversation(normalized_conversation_id)
    except CosmosResourceNotFoundError as exc:
        raise LookupError(CONVERSATION_ACCESS_ERROR) from exc
    if not is_group_collaboration_conversation(conversation_doc):
        raise LookupError(CONVERSATION_ACCESS_ERROR)

    group_id = str(((conversation_doc.get("scope") or {}).get("group_id")) or "").strip()
    participants_to_add = _build_invited_participants(
        creator_user=current_user,
        participants=participants,
        participant_identifiers=participant_identifiers,
        group_members=_group_member_summaries(find_group_by_id(group_id) if group_id else None),
    )
    if not participants_to_add:
        raise ValueError("At least one participant identifier is required")

    try:
        updated_conversation_doc, invited_state_docs = invite_personal_collaboration_participants(
            normalized_conversation_id,
            current_user["user_id"],
            participants_to_add,
        )
    except (LookupError, PermissionError) as exc:
        raise LookupError(CONVERSATION_ACCESS_ERROR) from exc

    conversation_title = str((updated_conversation_doc or {}).get("title") or "Group Conversation").strip() or "Group Conversation"
    scope = (updated_conversation_doc or {}).get("scope") if isinstance((updated_conversation_doc or {}).get("scope"), dict) else {}
    group_id = str(scope.get("group_id") or "").strip()
    group_name = str(scope.get("group_name") or "Group Workspace").strip() or "Group Workspace"
    invited_participants = [
        {
            "user_id": state_doc.get("user_id"),
            "display_name": state_doc.get("user_display_name"),
            "email": state_doc.get("user_email"),
            "membership_status": state_doc.get("membership_status"),
        }
        for state_doc in invited_state_docs
    ]

    if invited_participants:
        message = (
            f"Invited {len(invited_participants)} current group member(s) to "
            f"'{conversation_title}' in '{group_name}'."
        )
    else:
        message = (
            f"No new group members were invited to '{conversation_title}' in '{group_name}'."
        )

    return {
        "conversation": updated_conversation_doc,
        "group": {
            "id": group_id,
            "name": group_name,
        },
        "invited_participants": invited_participants,
        "message": message,
    }


def create_personal_collaboration_conversation_for_current_user(
    title: str = "",
    participants: Optional[Iterable[Dict[str, Any]]] = None,
    participant_identifiers: Any = None,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]], Dict[str, Any]]:
    _require_collaboration_feature_enabled()
    current_user_info = _require_current_user_info()
    creator_user = normalize_collaboration_user(current_user_info)
    if not creator_user:
        raise PermissionError("User not authenticated")

    invited_participants = _build_invited_participants(
        creator_user=creator_user,
        participants=participants,
        participant_identifiers=participant_identifiers,
    )
    conversation_doc, user_states = create_personal_collaboration_conversation_record(
        title=str(title or "").strip(),
        creator_user=creator_user,
        invited_participants=invited_participants,
    )
    _notify_personal_collaboration_conversation_created(
        conversation_doc=conversation_doc,
        creator_user=creator_user,
        invited_participants=invited_participants,
    )
    return conversation_doc, user_states, creator_user


def add_group_member_for_current_user(
    group_id: str = "",
    user_id: str = "",
    user_identifier: str = "",
    email: str = "",
    display_name: str = "",
    role: str = "user",
    default_group_id: str = "",
) -> Dict[str, Any]:
    current_user = _require_current_user_info()
    group_doc = _resolve_group_doc_for_current_user(
        current_user["userId"],
        group_id=group_id,
        default_group_id=default_group_id,
        allowed_roles=("Owner", "Admin"),
        missing_group_message="group_id is required when adding a user to a group",
    )
    actor_role = get_user_role_in_group(group_doc, current_user["userId"])
    if actor_role not in ["Owner", "Admin"]:
        raise PermissionError("Only the owner or admin can add members")

    member_role = str(role or "user").strip().lower()
    valid_roles = ["admin", "document_manager", "user"]
    if member_role not in valid_roles:
        raise ValueError(f"Invalid role. Must be: {', '.join(valid_roles)}")

    resolved_user = resolve_directory_user(
        user_id=user_id,
        user_identifier=user_identifier,
        email=email,
        display_name=display_name,
    )
    target_user_id = resolved_user["id"]
    if get_user_role_in_group(group_doc, target_user_id):
        raise ValueError("User is already a member")

    new_member_doc = {
        "userId": target_user_id,
        "email": resolved_user.get("email", ""),
        "displayName": resolved_user.get("displayName") or resolved_user.get("email") or target_user_id,
    }
    added = {}

    def apply(fresh_group_doc):
        # Re-checked on every fresh copy: a concurrent change is kept, and a
        # demotion or an approval that lands first refuses the add.
        fresh_actor_role = get_user_role_in_group(fresh_group_doc, current_user["userId"])
        if fresh_actor_role not in ["Owner", "Admin"]:
            raise PermissionError("Only the owner or admin can add members")
        if get_user_role_in_group(fresh_group_doc, target_user_id):
            raise ValueError("User is already a member")

        fresh_group_doc.setdefault("users", []).append(dict(new_member_doc))
        if member_role == "admin":
            if target_user_id not in fresh_group_doc.get("admins", []):
                fresh_group_doc.setdefault("admins", []).append(target_user_id)
        elif member_role == "document_manager":
            if target_user_id not in fresh_group_doc.get("documentManagers", []):
                fresh_group_doc.setdefault("documentManagers", []).append(target_user_id)
        # A member added directly has no request left to decide.
        pending_users = fresh_group_doc.get("pendingUsers")
        if isinstance(pending_users, list):
            fresh_group_doc["pendingUsers"] = [
                entry for entry in pending_users
                if not (isinstance(entry, dict) and entry.get("userId") == target_user_id)
            ]

        fresh_group_doc["modifiedDate"] = datetime.utcnow().isoformat()
        added["actor_role"] = fresh_actor_role
        return fresh_group_doc

    # Reached through the module so callers that stub functions_group with only the
    # names imported above can still import this module.
    updated_group_doc = functions_group.update_group_document_with_etag_guard(
        group_doc.get("id"), apply, cache_reason="group_member_added",
    )
    if updated_group_doc is None:
        raise LookupError("Group not found")

    _log_group_member_addition(
        actor_user=current_user,
        actor_role=added["actor_role"],
        group_doc=updated_group_doc,
        member_doc=new_member_doc,
        member_role=member_role,
    )
    _notify_group_member_addition(
        group_doc=updated_group_doc,
        member_doc=new_member_doc,
        member_role=member_role,
        added_by_email=current_user.get("email", "unknown"),
        actor_user=current_user,
    )

    return {
        "success": True,
        "message": "Member added",
        "group_id": updated_group_doc.get("id"),
        "group_name": updated_group_doc.get("name", "Unknown"),
        "member": new_member_doc,
        "member_role": member_role,
        "group": updated_group_doc,
    }


def resolve_directory_user(
    user_id: str = "",
    user_identifier: str = "",
    email: str = "",
    display_name: str = "",
) -> Dict[str, str]:
    normalized_user_id = str(user_id or "").strip()
    normalized_identifier = str(user_identifier or "").strip()
    normalized_email = str(email or "").strip()
    normalized_display_name = str(display_name or "").strip()

    if normalized_user_id and (normalized_email or normalized_display_name):
        return {
            "id": normalized_user_id,
            "displayName": normalized_display_name or normalized_email or normalized_user_id,
            "email": normalized_email,
        }

    if normalized_user_id:
        try:
            direct_match = _get_directory_user_by_id(normalized_user_id)
        except PermissionError:
            direct_match = None
        if direct_match:
            return direct_match
        if not (normalized_identifier or normalized_email or normalized_display_name):
            return {
                "id": normalized_user_id,
                "displayName": normalized_user_id,
                "email": "",
            }

    if normalized_email or "@" in normalized_identifier:
        lookup_value = normalized_email or normalized_identifier
        exact_matches = _find_directory_users_by_email(lookup_value)
        if len(exact_matches) == 1:
            return exact_matches[0]
        if len(exact_matches) > 1:
            raise ValueError(f"Multiple directory users matched '{lookup_value}'")

    lookup_query = normalized_identifier or normalized_display_name or normalized_email or normalized_user_id
    if not lookup_query:
        raise ValueError("Missing userId or user identifier")

    search_results = search_directory_users(lookup_query, limit=10)
    if not search_results:
        raise LookupError(f"User '{lookup_query}' was not found in the directory")

    exact_matches = []
    lowered_lookup = lookup_query.lower()
    for candidate in search_results:
        candidate_email = str(candidate.get("email") or "").strip().lower()
        candidate_name = str(candidate.get("displayName") or "").strip().lower()
        candidate_id = str(candidate.get("id") or "").strip().lower()
        if lowered_lookup in {candidate_email, candidate_name, candidate_id}:
            exact_matches.append(candidate)

    if len(exact_matches) == 1:
        return exact_matches[0]
    if len(exact_matches) > 1:
        raise ValueError(f"Multiple directory users matched '{lookup_query}'")
    if len(search_results) == 1:
        return search_results[0]

    raise ValueError(
        f"Multiple directory users matched '{lookup_query}'. Provide a more specific email or user ID."
    )


def search_directory_users(query: str, limit: int = 10) -> List[Dict[str, str]]:
    normalized_query = str(query or "").strip()
    if not normalized_query:
        return []

    escaped_query = _escape_odata_value(normalized_query)
    payload = _graph_get_json(
        "/users",
        params={
            "$filter": (
                f"startswith(displayName, '{escaped_query}') "
                f"or startswith(mail, '{escaped_query}') "
                f"or startswith(userPrincipalName, '{escaped_query}')"
            ),
            "$top": max(1, min(int(limit or 10), 50)),
            "$select": "id,displayName,mail,userPrincipalName",
        },
    )
    return _normalize_directory_users(payload.get("value", []))


def _build_invited_participants(
    creator_user: Dict[str, str],
    participants: Optional[Iterable[Dict[str, Any]]] = None,
    participant_identifiers: Any = None,
    group_members: Optional[List[Dict[str, str]]] = None,
) -> List[Dict[str, str]]:
    invited_participants: List[Dict[str, str]] = []
    seen_user_ids = {creator_user.get("user_id")}

    for raw_participant in participants or []:
        normalized_participant = normalize_collaboration_user(raw_participant)
        if not normalized_participant:
            continue
        participant_user_id = normalized_participant.get("user_id")
        if participant_user_id in seen_user_ids:
            continue
        seen_user_ids.add(participant_user_id)
        invited_participants.append(normalized_participant)

    for raw_identifier in _split_participant_identifiers(participant_identifiers):
        resolved_user = _match_group_member(group_members, raw_identifier)
        if resolved_user is None:
            resolved_user = resolve_directory_user(user_identifier=raw_identifier)
        normalized_participant = normalize_collaboration_user(resolved_user)
        if not normalized_participant:
            continue
        participant_user_id = normalized_participant.get("user_id")
        if participant_user_id in seen_user_ids:
            continue
        seen_user_ids.add(participant_user_id)
        invited_participants.append(normalized_participant)

    return invited_participants


def _group_member_summaries(group_doc: Optional[Dict[str, Any]]) -> List[Dict[str, str]]:
    """The group's owner and members as collaboration user summaries, once each."""
    if not isinstance(group_doc, dict):
        return []
    owner = group_doc.get("owner") if isinstance(group_doc.get("owner"), dict) else {}
    raw_members = [
        {"userId": owner.get("id"), "displayName": owner.get("displayName"), "email": owner.get("email")},
        *(group_doc.get("users") or []),
    ]
    members: Dict[str, Dict[str, str]] = {}
    for raw_member in raw_members:
        summary = normalize_collaboration_user(raw_member)
        if summary:
            members.setdefault(summary["user_id"], summary)
    return list(members.values())


def _match_group_member(group_members: Optional[List[Dict[str, str]]], identifier: str) -> Optional[Dict[str, str]]:
    """The one group member an invite identifier names by user ID, email or display name.

    Matching the group's own records needs no directory lookup, which a scheduled
    workflow run cannot make. An identifier that names no member, or several, is left
    to the directory.
    """
    wanted = str(identifier or "").strip().lower()
    matches = [
        member for member in group_members or []
        if wanted in {
            str(member.get("user_id") or "").lower(),
            str(member.get("email") or "").lower(),
            str(member.get("display_name") or "").lower(),
        }
    ]
    return matches[0] if len(matches) == 1 else None


def _split_participant_identifiers(raw_identifiers: Any) -> List[str]:
    if raw_identifiers is None:
        return []
    if isinstance(raw_identifiers, str):
        values = re.split(r"[,;\n]+", raw_identifiers)
    elif isinstance(raw_identifiers, (list, tuple, set)):
        values = []
        for item in raw_identifiers:
            if isinstance(item, str):
                values.extend(re.split(r"[,;\n]+", item))
    else:
        values = [str(raw_identifiers)]

    return [str(value or "").strip() for value in values if str(value or "").strip()]


def _persist_personal_conversation_message(
    conversation_item: Dict[str, Any],
    current_user_info: Dict[str, str],
    content: str,
    reply_to_message_id: Optional[str] = None,
    extra_metadata: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    conversation_id = str(conversation_item.get("id") or "").strip()
    if not conversation_id:
        raise ValueError("Conversation is missing an id")

    timestamp = datetime.now(timezone.utc).isoformat()
    current_thread_id = str(uuid.uuid4())
    previous_thread_id = _get_latest_personal_thread_id(conversation_id)
    normalized_chat_type = str(conversation_item.get("chat_type") or "personal_single_user").strip() or "personal_single_user"

    message_doc = {
        "id": f"{conversation_id}_user_{uuid.uuid4().hex}",
        "conversation_id": conversation_id,
        "role": "user",
        "content": str(content or "").strip(),
        "reply_to_message_id": reply_to_message_id,
        "timestamp": timestamp,
        "model_deployment_name": None,
        "metadata": {
            "user_info": {
                "user_id": current_user_info.get("userId"),
                "username": current_user_info.get("userPrincipalName"),
                "display_name": current_user_info.get("displayName"),
                "email": current_user_info.get("email"),
                "timestamp": timestamp,
            },
            "button_states": {
                "image_generation": False,
                "document_search": False,
                "web_search": False,
            },
            "workspace_search": {
                "search_enabled": False,
            },
            "chat_context": {
                "conversation_id": conversation_id,
                "chat_type": normalized_chat_type,
            },
            "thread_info": {
                "thread_id": current_thread_id,
                "previous_thread_id": previous_thread_id,
                "active_thread": True,
                "thread_attempt": 1,
            },
        },
    }
    if extra_metadata:
        message_doc["metadata"].update(extra_metadata)

    cosmos_messages_container.upsert_item(message_doc)

    conversation_item["chat_type"] = normalized_chat_type
    if str(conversation_item.get("title") or "").strip() in {"", "New Conversation"}:
        conversation_item["title"] = _derive_personal_conversation_title(message_doc["content"])
    conversation_item["last_updated"] = timestamp
    cosmos_conversations_container.upsert_item(conversation_item)

    log_chat_activity(
        user_id=current_user_info["userId"],
        conversation_id=conversation_id,
        message_type="user_message",
        message_length=len(message_doc["content"]),
        has_document_search=False,
        has_image_generation=False,
        chat_context=normalized_chat_type,
        workspace_type="personal",
    )

    return message_doc, conversation_item


def _get_latest_personal_thread_id(conversation_id: str) -> Optional[str]:
    query = (
        "SELECT TOP 1 c.metadata.thread_info.thread_id AS thread_id "
        "FROM c WHERE c.conversation_id = @conversation_id ORDER BY c.timestamp DESC"
    )
    items = list(cosmos_messages_container.query_items(
        query=query,
        parameters=[{"name": "@conversation_id", "value": conversation_id}],
        partition_key=conversation_id,
    ))
    if not items:
        return None
    return str(items[0].get("thread_id") or "").strip() or None


def _normalize_document_workspace_scope(workspace_scope: str = "personal") -> str:
    normalized_workspace_scope = str(workspace_scope or "personal").strip().lower()
    if normalized_workspace_scope not in {"personal", "group"}:
        raise ValueError("workspace_scope must be 'personal' or 'group'")
    return normalized_workspace_scope


def _normalize_markdown_file_name(file_name: str) -> str:
    normalized_file_name = str(file_name or "").replace("\\", "/").split("/")[-1].strip()
    if not normalized_file_name:
        normalized_file_name = "generated_markdown_document"

    base_name, extension = os.path.splitext(normalized_file_name)
    if extension.lower() == ".md" and base_name.strip():
        return normalized_file_name

    normalized_base_name = base_name.strip() or normalized_file_name.strip() or "generated_markdown_document"
    return f"{normalized_base_name}.md"


def _normalize_generated_document_file_name(file_name: str) -> str:
    normalized_file_name = str(file_name or "").replace("\\", "/").split("/")[-1].strip()
    if not normalized_file_name:
        normalized_file_name = "generated_tabular_output.json"

    base_name, extension = os.path.splitext(normalized_file_name)
    normalized_extension = extension.lower().strip()
    if normalized_extension and normalized_extension != "." and base_name.strip():
        return normalized_file_name

    normalized_base_name = base_name.strip() or normalized_file_name.strip() or "generated_tabular_output"
    return f"{normalized_base_name}.json"


def _clean_markdown_like_text(value: str) -> str:
    cleaned_text = str(value or "").strip()
    cleaned_text = re.sub(r"\[([^\[\]]+)\]\(([^()]+(?:\([^()]*\)[^()]*)*)\)", r"\1 (\2)", cleaned_text)
    cleaned_text = cleaned_text.replace("**", "").replace("__", "").replace("`", "")
    cleaned_text = cleaned_text.replace("*_", "").replace("_*", "")
    return cleaned_text.strip()


def _append_markdown_like_content_to_docx(document, markdown_content: str) -> None:
    in_code_block = False
    for raw_line in str(markdown_content or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw_line.rstrip()
        stripped_line = line.strip()
        if stripped_line.startswith("```"):
            in_code_block = not in_code_block
            continue
        if not stripped_line:
            document.add_paragraph("")
            continue
        if in_code_block:
            document.add_paragraph(line)
            continue

        heading_match = re.match(r"^(#{1,6})\s+(\S.*)$", stripped_line)
        if heading_match:
            heading_level = min(len(heading_match.group(1)) + 1, 4)
            document.add_heading(_clean_markdown_like_text(heading_match.group(2)), level=heading_level)
            continue

        bullet_match = re.match(r"^[-*+]\s+(\S.*)$", stripped_line)
        if bullet_match:
            document.add_paragraph(_clean_markdown_like_text(bullet_match.group(1)), style="List Bullet")
            continue

        number_match = re.match(r"^\d+[.)]\s+(\S.*)$", stripped_line)
        if number_match:
            document.add_paragraph(_clean_markdown_like_text(number_match.group(1)), style="List Number")
            continue

        document.add_paragraph(_clean_markdown_like_text(stripped_line))


def _split_markdown_like_content_for_slides(markdown_content: str, fallback_title: str) -> List[Dict[str, Any]]:
    sections = []
    current_section = {
        "title": fallback_title or "Overview",
        "bullets": [],
    }

    for raw_line in str(markdown_content or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        stripped_line = raw_line.strip()
        if not stripped_line or stripped_line.startswith("```"):
            continue

        heading_match = re.match(r"^(#{1,3})\s+(.+)$", stripped_line)
        if heading_match:
            if current_section["bullets"]:
                sections.append(current_section)
            current_section = {
                "title": _clean_markdown_like_text(heading_match.group(2)) or fallback_title or "Overview",
                "bullets": [],
            }
            continue

        bullet_match = re.match(r"^(?:[-*+]|\d+[.)])\s+(.+)$", stripped_line)
        bullet_text = bullet_match.group(1) if bullet_match else stripped_line
        cleaned_bullet = _clean_markdown_like_text(bullet_text)
        if cleaned_bullet:
            current_section["bullets"].append(cleaned_bullet)

    if current_section["bullets"] or not sections:
        sections.append(current_section)

    split_sections = []
    for section in sections:
        bullets = section.get("bullets") or ["No content recorded."]
        for start_index in range(0, len(bullets), 8):
            split_sections.append({
                "title": str(section.get("title") or fallback_title or "Overview")[:120],
                "bullets": [str(item or "")[:220] for item in bullets[start_index:start_index + 8]],
            })
            if len(split_sections) >= 20:
                return split_sections
    return split_sections


def _get_slide_body_shape(slide):
    # Optional PowerPoint rendering dependency used only while creating generated presentations.
    from pptx.util import Inches as PptxInches

    for placeholder in slide.placeholders:
        if placeholder.placeholder_format.idx == 1:
            return placeholder
    return slide.shapes.add_textbox(PptxInches(0.8), PptxInches(1.6), PptxInches(11.7), PptxInches(5.2))


def _add_simple_content_slide(presentation, title: str, bullets: List[str]) -> None:
    slide_layout = presentation.slide_layouts[1] if len(presentation.slide_layouts) > 1 else presentation.slide_layouts[0]
    slide = presentation.slides.add_slide(slide_layout)
    if slide.shapes.title:
        slide.shapes.title.text = str(title or "Overview")[:120]

    body_shape = _get_slide_body_shape(slide)
    text_frame = body_shape.text_frame
    text_frame.clear()
    for index, bullet in enumerate(bullets or ["No content recorded."]):
        paragraph = text_frame.paragraphs[0] if index == 0 else text_frame.add_paragraph()
        paragraph.text = str(bullet or "")[:220]
        paragraph.level = 0


def _populate_simple_presentation(presentation, title: str, markdown_content: str) -> None:
    normalized_title = str(title or "Generated Presentation").strip() or "Generated Presentation"
    title_slide_layout = presentation.slide_layouts[0]
    title_slide = presentation.slides.add_slide(title_slide_layout)
    if title_slide.shapes.title:
        title_slide.shapes.title.text = normalized_title[:120]
    if len(title_slide.placeholders) > 1:
        title_slide.placeholders[1].text = "Generated by SimpleChat"

    for section in _split_markdown_like_content_for_slides(markdown_content, normalized_title):
        _add_simple_content_slide(
            presentation,
            section.get("title") or normalized_title,
            section.get("bullets") or [],
        )


def _write_temp_markdown_file(markdown_content: str) -> str:
    sc_temp_files_dir = "/sc-temp-files" if os.path.exists("/sc-temp-files") else None
    with tempfile.NamedTemporaryFile(delete=False, suffix=".md", dir=sc_temp_files_dir) as temp_file:
        temp_file.write(str(markdown_content or "").encode("utf-8"))
        return temp_file.name


def _write_temp_generated_file(file_content_bytes: Any, suffix: str) -> str:
    require_generated_file_publication_allowed()
    sc_temp_files_dir = "/sc-temp-files" if os.path.exists("/sc-temp-files") else None
    normalized_suffix = suffix if suffix.startswith('.') else f'.{suffix}' if suffix else '.json'
    with tempfile.NamedTemporaryFile(delete=False, suffix=normalized_suffix, dir=sc_temp_files_dir) as temp_file:
        path = temp_file.name
        complete = False
        try:
            if hasattr(file_content_bytes, "read") and hasattr(file_content_bytes, "seek"):
                file_content_bytes.seek(0)
                for chunk in iter(lambda: file_content_bytes.read(1024 * 1024), b""):
                    if not isinstance(chunk, bytes):
                        raise ValueError("A generated file stream must contain bytes.")
                    temp_file.write(chunk)
            else:
                temp_file.write(file_content_bytes)
            if temp_file.tell() == 0:
                raise ValueError("Generated file content is empty.")
            complete = True
            return path
        finally:
            if not complete:
                temp_file.close()
                os.remove(path)


def _queue_document_upload_background_task(
    document_id: str,
    user_id: str,
    temp_file_path: str,
    original_filename: str,
    group_id: Optional[str] = None,
    public_workspace_id: Optional[str] = None,
) -> None:
    require_generated_file_publication_allowed()
    task_kwargs = {
        "document_id": document_id,
        "user_id": user_id,
        "temp_file_path": temp_file_path,
        "original_filename": original_filename,
    }
    if group_id:
        task_kwargs["group_id"] = group_id
    if public_workspace_id:
        task_kwargs["public_workspace_id"] = public_workspace_id

    if not has_app_context():
        raise RuntimeError("SimpleChat document uploads require an active app context")

    if get_settings().get("enable_content_screening") is True:
        prepare_document_upload(**task_kwargs)

    executor = current_app.extensions.get("executor")
    if executor and hasattr(executor, "submit_stored"):
        executor.submit_stored(
            document_id,
            process_document_upload_background,
            **task_kwargs,
        )
        return

    if executor and hasattr(executor, "submit"):
        executor.submit(process_document_upload_background, **task_kwargs)
        return

    process_document_upload_background(**task_kwargs)


def queue_generated_document_processing(
    document_id: str,
    owner_user_id: str,
    normalized_file_name: str,
    file_content_bytes: Any,
    group_id: Optional[str] = None,
    public_workspace_id: Optional[str] = None,
    process_inline: bool = False,
) -> None:
    """Queue processing for an existing generated document shell."""
    require_generated_file_publication_allowed()
    normalized_document_id = str(document_id or "").strip()
    normalized_owner_user_id = str(owner_user_id or "").strip()
    normalized_name = str(normalized_file_name or "").strip()

    if not normalized_document_id:
        raise ValueError("document_id is required")
    if not normalized_owner_user_id:
        raise ValueError("owner_user_id is required")
    if not normalized_name:
        raise ValueError("normalized_file_name is required")

    if hasattr(file_content_bytes, "read") and hasattr(file_content_bytes, "seek"):
        normalized_file_content_bytes = file_content_bytes
    elif isinstance(file_content_bytes, bytes):
        normalized_file_content_bytes = file_content_bytes
    else:
        normalized_file_content_bytes = str(file_content_bytes or "").encode("utf-8")

    if isinstance(normalized_file_content_bytes, bytes) and not normalized_file_content_bytes.strip():
        raise ValueError("file_content_bytes is required")

    file_extension = os.path.splitext(normalized_name)[1].lower() or ".json"
    temp_file_path = _write_temp_generated_file(normalized_file_content_bytes, file_extension)

    try:
        if file_extension == ".xsd":
            persist_xsd_source_for_existing_document(
                document_id=normalized_document_id,
                user_id=normalized_owner_user_id,
                source_file_path=temp_file_path,
                file_name=normalized_name,
                group_id=group_id,
                public_workspace_id=public_workspace_id,
            )

        if process_inline:
            process_document_upload_background(
                document_id=normalized_document_id,
                user_id=normalized_owner_user_id,
                temp_file_path=temp_file_path,
                original_filename=normalized_name,
                group_id=group_id,
                public_workspace_id=public_workspace_id,
            )
            return

        _queue_document_upload_background_task(
            document_id=normalized_document_id,
            user_id=normalized_owner_user_id,
            temp_file_path=temp_file_path,
            original_filename=normalized_name,
            group_id=group_id,
            public_workspace_id=public_workspace_id,
        )
    except Exception:
        if os.path.exists(temp_file_path):
            os.remove(temp_file_path)
        raise


def _upload_generated_document_for_current_user(
    current_user_id: str,
    normalized_file_name: str,
    file_content_bytes: bytes,
    normalized_workspace_scope: str,
    group_id: str = "",
    default_group_id: str = "",
    process_inline: bool = False,
) -> Dict[str, Any]:
    require_generated_file_publication_allowed()
    document_id = str(uuid.uuid4())
    file_extension = os.path.splitext(normalized_file_name)[1].lower() or '.json'
    temp_file_path = _write_temp_generated_file(file_content_bytes, file_extension)
    resolved_group_id = None
    initial_status = "Processing file..." if process_inline else "Queued for processing"

    try:
        if normalized_workspace_scope == "group":
            resolved_group_id = _resolve_group_upload_target_for_current_user(
                current_user_id,
                group_id=group_id,
                default_group_id=default_group_id,
            )
            create_document(
                file_name=normalized_file_name,
                group_id=resolved_group_id,
                user_id=current_user_id,
                document_id=document_id,
                num_file_chunks=0,
                status=initial_status,
                source_file_path=temp_file_path,
                screening_exemption=generated_screening_exemption(),
            )
            update_document(
                document_id=document_id,
                user_id=current_user_id,
                group_id=resolved_group_id,
                percentage_complete=0,
            )
        else:
            create_document(
                file_name=normalized_file_name,
                user_id=current_user_id,
                document_id=document_id,
                num_file_chunks=0,
                status=initial_status,
                source_file_path=temp_file_path,
                screening_exemption=generated_screening_exemption(),
            )
            update_document(
                document_id=document_id,
                user_id=current_user_id,
                percentage_complete=0,
            )

        if process_inline:
            process_document_upload_background(
                document_id=document_id,
                user_id=current_user_id,
                temp_file_path=temp_file_path,
                original_filename=normalized_file_name,
                group_id=resolved_group_id,
            )
        else:
            _queue_document_upload_background_task(
                document_id=document_id,
                user_id=current_user_id,
                temp_file_path=temp_file_path,
                original_filename=normalized_file_name,
                group_id=resolved_group_id,
            )

        if normalized_workspace_scope == "group":
            invalidate_group_search_cache(resolved_group_id)
            log_document_upload(
                user_id=current_user_id,
                container_type="group",
                document_id=document_id,
                file_size=len(file_content_bytes),
                file_type=file_extension,
            )
        else:
            invalidate_personal_search_cache(current_user_id)
            log_document_upload(
                user_id=current_user_id,
                container_type="personal",
                document_id=document_id,
                file_size=len(file_content_bytes),
                file_type=file_extension,
            )

        return {
            "document": {
                "id": document_id,
                "file_name": normalized_file_name,
                "status": "Processing complete" if process_inline else "Queued for processing",
            },
            "workspace_scope": normalized_workspace_scope,
            "group_id": resolved_group_id,
        }
    except Exception:
        if os.path.exists(temp_file_path):
            os.remove(temp_file_path)
        raise


def _get_current_user_summary_or_none(fallback_user_id: str = "") -> Dict[str, str]:
    """Return a best-effort identity summary for the acting user.

    Background workers run outside a request context, so the caller-supplied id is used as the
    fallback rather than failing the artifact write.
    """
    normalized_fallback_id = str(fallback_user_id or "").strip()
    try:
        current_user = get_current_user_info() or {}
    except Exception:
        current_user = {}

    resolved_user_id = str(current_user.get("userId") or "").strip() or normalized_fallback_id
    return {
        "user_id": resolved_user_id,
        "display_name": str(current_user.get("displayName") or "").strip(),
        "email": str(current_user.get("email") or "").strip(),
    }


def _resolve_generated_file_approver_ids(access_context: Dict[str, Any]) -> List[str]:
    """Return the users allowed to release one staged artifact."""
    context = access_context if isinstance(access_context, dict) else {}
    group_id = str(context.get("group_id") or "").strip()

    if not group_id:
        owner_user_id = str(context.get("owner_user_id") or "").strip()
        return [owner_user_id] if owner_user_id else []

    group_doc = find_group_by_id(group_id)
    if not group_doc:
        return []

    approver_ids = []
    owner_user_id = str((group_doc.get("owner") or {}).get("id") or "").strip()
    if owner_user_id:
        approver_ids.append(owner_user_id)
    for candidate_id in list(group_doc.get("admins", []) or []) + list(group_doc.get("documentManagers", []) or []):
        normalized_candidate_id = str(candidate_id or "").strip()
        if normalized_candidate_id and normalized_candidate_id not in approver_ids:
            approver_ids.append(normalized_candidate_id)
    return approver_ids


def _notify_generated_file_approval_requested(
    message_doc: Dict[str, Any],
    access_context: Dict[str, Any],
) -> None:
    """Notify every eligible approver that a participant staged a file for release."""
    metadata = message_doc.get("metadata") if isinstance(message_doc.get("metadata"), dict) else {}
    collaboration_conversation_id = str(
        metadata.get("generated_artifact_approval_collaboration_conversation_id") or ""
    ).strip()
    requester_name = str(
        metadata.get("generated_artifact_approval_requested_by_name") or ""
    ).strip() or "A participant"
    file_name = str(message_doc.get("filename") or "").strip() or "a generated file"

    link_url = (
        f"/chats?conversationId={collaboration_conversation_id}"
        if collaboration_conversation_id
        else ""
    )
    notification_metadata = {
        "generated_artifact_message_id": str(message_doc.get("id") or "").strip(),
        "source_conversation_id": str(message_doc.get("conversation_id") or "").strip(),
        "collaboration_conversation_id": collaboration_conversation_id,
        "approval_scope": str(metadata.get("generated_artifact_approval_scope") or "").strip(),
        "group_id": str(metadata.get("generated_artifact_approval_group_id") or "").strip(),
    }

    for approver_user_id in _resolve_generated_file_approver_ids(access_context):
        _create_personal_notification(
            user_id=approver_user_id,
            notification_type=GENERATED_FILE_APPROVAL_NOTIFICATION_TYPE,
            title="File approval requested",
            message=f"{requester_name} generated {file_name} in a shared conversation and needs your approval.",
            link_url=link_url,
            link_context={
                "conversation_id": collaboration_conversation_id,
                "conversation_kind": "collaborative",
            },
            metadata=notification_metadata,
        )


def list_pending_generated_file_approvals_for_user(user_id: str, limit: int = 50) -> List[Dict[str, Any]]:
    """Return staged artifacts the supplied user is allowed to release.

    Candidates are narrowed in the query by the approval scopes this user could possibly
    approve, so the row cap never truncates another user's items ahead of the caller's.
    """
    normalized_user_id = str(user_id or "").strip()
    if not normalized_user_id:
        return []

    normalized_limit = max(1, min(int(limit or 50), 200))
    approver_group_ids = []
    try:
        for group_doc in get_user_groups(normalized_user_id) or []:
            group_id = str((group_doc or {}).get("id") or "").strip()
            if not group_id or group_id in approver_group_ids:
                continue
            if str(get_user_role_in_group(group_doc, normalized_user_id) or "").strip() in (
                "Owner",
                "Admin",
                "DocumentManager",
            ):
                approver_group_ids.append(group_id)
    except Exception as exc:
        log_event(
            "[GENERATED_FILE_APPROVALS] Failed to resolve approver group scope",
            {"error": str(exc)},
            level=logging.WARNING,
            exceptionTraceback=True,
        )

    scope_clauses = ["c.metadata.generated_artifact_approval_owner_user_id = @user_id"]
    parameters = [
        {"name": "@limit", "value": normalized_limit},
        {"name": "@pending_state", "value": APPROVAL_STATE_PENDING},
        {"name": "@user_id", "value": normalized_user_id},
    ]
    if approver_group_ids:
        group_placeholders = []
        for index, group_id in enumerate(approver_group_ids):
            placeholder = f"@group_id_{index}"
            group_placeholders.append(placeholder)
            parameters.append({"name": placeholder, "value": group_id})
        scope_clauses.append(
            f"c.metadata.generated_artifact_approval_group_id IN ({', '.join(group_placeholders)})"
        )

    query = (
        "SELECT TOP @limit * FROM c "
        "WHERE c.role = 'file' "
        "AND IS_DEFINED(c.metadata.generated_artifact_approval_state) "
        "AND c.metadata.generated_artifact_approval_state = @pending_state "
        "AND c.metadata.generated_artifact_approval_requested_by_id != @user_id "
        f"AND ({' OR '.join(scope_clauses)})"
    )
    try:
        candidates = list(cosmos_messages_container.query_items(
            query=query,
            parameters=parameters,
            enable_cross_partition_query=True,
        ))
    except Exception as exc:
        log_event(
            "[GENERATED_FILE_APPROVALS] Failed to list pending approvals",
            {"error": str(exc)},
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        return []

    pending_approvals = []
    for candidate in candidates:
        # The query narrows candidates; authorization is still decided by the shared predicate.
        if not user_can_approve_generated_file(normalized_user_id, candidate):
            continue
        candidate_metadata = candidate.get("metadata") or {}
        pending_approvals.append({
            "artifact_message_id": str(candidate.get("id") or "").strip(),
            "source_conversation_id": str(candidate.get("conversation_id") or "").strip(),
            "collaboration_conversation_id": str(
                candidate_metadata.get("generated_artifact_approval_collaboration_conversation_id") or ""
            ).strip(),
            "file_name": str(candidate.get("filename") or "").strip(),
            "output_format": str(candidate_metadata.get("generated_artifact_output_format") or "").strip(),
            "approval": build_generated_file_approval_client_payload(candidate, normalized_user_id),
        })
    return pending_approvals


def resolve_generated_file_approval_for_user(
    user_id: str,
    source_conversation_id: str,
    artifact_message_id: str,
    decision: str,
) -> Dict[str, Any]:
    """Approve or deny one staged artifact after re-authorizing the acting user.

    Denial keeps the artifact message so the conversation still shows who declined it, but the
    stored blob is removed immediately so unapproved content does not linger in storage.
    """
    require_generated_file_publication_allowed()
    normalized_user_id = str(user_id or "").strip()
    normalized_conversation_id = str(source_conversation_id or "").strip()
    normalized_message_id = str(artifact_message_id or "").strip()
    normalized_decision = str(decision or "").strip().lower()

    if not normalized_user_id or not normalized_conversation_id or not normalized_message_id:
        raise ValueError("Approval target is incomplete")
    if normalized_decision not in {APPROVAL_STATE_APPROVED, APPROVAL_STATE_DENIED}:
        raise ValueError("Approval decision must be approved or denied")

    try:
        message_item = cosmos_messages_container.read_item(
            item=normalized_message_id,
            partition_key=normalized_conversation_id,
        )
    except CosmosResourceNotFoundError as exc:
        raise LookupError("Generated file approval not found") from exc

    metadata = message_item.get("metadata") if isinstance(message_item.get("metadata"), dict) else {}
    if (
        str(message_item.get("conversation_id") or "").strip() != normalized_conversation_id
        or message_item.get("role") != "file"
        or not metadata.get("is_generated_chat_artifact")
        or not metadata.get("generated_artifact_approval_required")
    ):
        raise LookupError("Generated file approval not found")

    # Re-authorize against the stored approval scope on every call so a client can never
    # nominate itself as the approver.
    if not user_can_approve_generated_file(normalized_user_id, message_item):
        raise PermissionError("You are not allowed to approve this file")

    resolver_summary = _get_current_user_summary_or_none(normalized_user_id)
    updated_message = apply_generated_file_approval_decision(
        message_item,
        normalized_decision,
        resolver=resolver_summary,
    )

    if normalized_decision == APPROVAL_STATE_DENIED:
        delete_blob_backed_chat_message_files([updated_message])

    cosmos_messages_container.upsert_item(updated_message)
    _clear_generated_file_approval_notifications(normalized_message_id)
    _notify_generated_file_approval_resolved(updated_message, normalized_decision, resolver_summary)

    log_event(
        "[GENERATED_FILE_APPROVALS] Resolved staged artifact",
        {
            "conversation_id": normalized_conversation_id,
            "message_id": normalized_message_id,
            "decision": normalized_decision,
        },
        debug_only=True,
    )
    return updated_message


def _clear_generated_file_approval_notifications(artifact_message_id: str) -> None:
    """Remove approver notifications once a staged artifact has been resolved."""
    normalized_message_id = str(artifact_message_id or "").strip()
    if not normalized_message_id:
        return

    try:
        delete_notifications_by_metadata(
            metadata_filters={"generated_artifact_message_id": normalized_message_id},
            notification_types=[GENERATED_FILE_APPROVAL_NOTIFICATION_TYPE],
        )
    except Exception as exc:
        log_event(
            f"[GENERATED_FILE_APPROVALS] Failed to clear approval notifications: {exc}",
            level=logging.WARNING,
            exceptionTraceback=True,
        )


def _notify_generated_file_approval_resolved(
    message_item: Dict[str, Any],
    decision: str,
    resolver: Optional[Dict[str, Any]] = None,
) -> None:
    """Tell the requester what happened to the file they generated."""
    metadata = message_item.get("metadata") if isinstance(message_item.get("metadata"), dict) else {}
    requester_user_id = str(metadata.get("generated_artifact_approval_requested_by_id") or "").strip()
    if not requester_user_id:
        return

    collaboration_conversation_id = str(
        metadata.get("generated_artifact_approval_collaboration_conversation_id") or ""
    ).strip()
    file_name = str(message_item.get("filename") or "").strip() or "your generated file"
    resolver_name = str((resolver or {}).get("display_name") or "").strip() or "An approver"
    approved = decision == APPROVAL_STATE_APPROVED

    _create_personal_notification(
        user_id=requester_user_id,
        notification_type=(
            "generated_file_approval_approved" if approved else "generated_file_approval_denied"
        ),
        title="File approved" if approved else "File not approved",
        message=(
            f"{resolver_name} approved {file_name}. It is now available to download."
            if approved
            else f"{resolver_name} declined {file_name}."
        ),
        link_url=(
            f"/chats?conversationId={collaboration_conversation_id}"
            if collaboration_conversation_id
            else ""
        ),
        link_context={
            "conversation_id": collaboration_conversation_id,
            "conversation_kind": "collaborative",
        },
        metadata={
            "generated_artifact_message_id": str(message_item.get("id") or "").strip(),
            "source_conversation_id": str(message_item.get("conversation_id") or "").strip(),
            "collaboration_conversation_id": collaboration_conversation_id,
        },
    )


def _collect_generated_artifact_entries(message: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Return the generated-artifact descriptors embedded in one serialized message."""
    metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
    entries = []
    for collection_key in ("generated_analysis_artifacts", "generated_tabular_outputs"):
        for entry in metadata.get(collection_key) or []:
            if isinstance(entry, dict) and str(entry.get("artifact_message_id") or "").strip():
                entries.append(entry)
    return entries


def attach_generated_file_approval_state(
    messages: Optional[List[Dict[str, Any]]],
    viewer_user_id: str,
) -> Optional[List[Dict[str, Any]]]:
    """Attach live approval state to generated-file artifacts in serialized messages.

    Approval state is read fresh rather than trusted from the stored assistant metadata so an
    approver sees actionable controls and a requester sees the current decision after a reload.
    """
    normalized_viewer_id = str(viewer_user_id or "").strip()
    if not messages:
        return messages

    entries_by_conversation: Dict[str, List[Dict[str, Any]]] = {}
    for message in messages:
        if not isinstance(message, dict):
            continue
        for entry in _collect_generated_artifact_entries(message):
            entry_conversation_id = str(entry.get("conversation_id") or "").strip()
            if entry_conversation_id:
                entries_by_conversation.setdefault(entry_conversation_id, []).append(entry)

    if not entries_by_conversation:
        return messages

    query = (
        "SELECT c.id, c.conversation_id, c.filename, c.role, c.metadata FROM c "
        "WHERE c.role = 'file' "
        "AND IS_DEFINED(c.metadata.generated_artifact_approval_state)"
    )
    for entry_conversation_id, entries in entries_by_conversation.items():
        try:
            artifact_docs = list(cosmos_messages_container.query_items(
                query=query,
                partition_key=entry_conversation_id,
            ))
        except Exception as exc:
            log_event(
                "[GENERATED_FILE_APPROVALS] Failed to hydrate approval state for a conversation",
                {"conversation_id": entry_conversation_id, "error": str(exc)},
                debug_only=True,
            )
            continue

        approval_by_message_id = {
            str(artifact_doc.get("id") or "").strip(): build_generated_file_approval_client_payload(
                artifact_doc,
                normalized_viewer_id,
            )
            for artifact_doc in artifact_docs
        }
        for entry in entries:
            approval_payload = approval_by_message_id.get(
                str(entry.get("artifact_message_id") or "").strip()
            )
            if approval_payload:
                entry["approval"] = approval_payload

    return messages


def auto_deny_expired_generated_file_approvals() -> int:
    """Auto-deny staged artifacts whose approval window elapsed and drop their blobs."""
    require_generated_file_publication_allowed()
    expired_artifacts = list_expired_pending_generated_file_artifacts()
    denied_count = 0

    for message_item in expired_artifacts:
        message_id = str(message_item.get("id") or "").strip()
        conversation_id = str(message_item.get("conversation_id") or "").strip()
        if not message_id or not conversation_id:
            continue

        try:
            updated_message = apply_generated_file_approval_decision(
                message_item,
                APPROVAL_STATE_AUTO_DENIED,
                resolver={"display_name": "Automatic expiry"},
            )
            delete_blob_backed_chat_message_files([updated_message])
            cosmos_messages_container.upsert_item(updated_message)
            _clear_generated_file_approval_notifications(message_id)
            _notify_generated_file_approval_resolved(
                updated_message,
                APPROVAL_STATE_AUTO_DENIED,
                resolver={"display_name": "Automatic expiry"},
            )
            denied_count += 1
        except Exception as exc:
            log_event(
                "[GENERATED_FILE_APPROVALS] Failed to auto-deny an expired staged artifact",
                {
                    "conversation_id": conversation_id,
                    "message_id": message_id,
                    "error": str(exc),
                },
                level=logging.WARNING,
                exceptionTraceback=True,
            )

    if denied_count:
        log_event(
            "[GENERATED_FILE_APPROVALS] Auto-denied expired staged artifacts",
            {"artifact_count": denied_count},
        )
    return denied_count


def _verify_generated_artifact_blob(blob_client, expected_digest, expected_size, *, check=None):
    digest, size = hashlib.sha256(), 0
    for chunk in blob_client.download_blob().chunks():
        digest.update(chunk)
        size += len(chunk)
        if size > expected_size:
            raise ValueError("The existing generated artifact contains different bytes.")
        if check is not None:
            check()
    if size != expected_size or digest.hexdigest() != expected_digest:
        raise ValueError("The existing generated artifact contains different bytes.")


@contextmanager
def open_generated_chat_artifact_stream(artifact, *, check=None):
    """Verify an entire bound file before a caller hands off or returns its bytes."""
    metadata = artifact.get("metadata") or {}
    expected_size = metadata.get("generated_artifact_size_bytes")
    expected_digest = metadata.get("generated_artifact_content_sha256")
    binding = metadata.get("generated_artifact_source")
    permits_empty_text = (
        isinstance(binding, dict) and binding.get("kind") == "orchestration_retained_output"
        and metadata.get("generated_artifact_output_format") in {"txt", "md"}
    )
    if type(expected_size) is not int or expected_size < (0 if permits_empty_text else 1) or not expected_digest:
        raise ValueError("The generated artifact byte binding is unavailable.")
    blob_service_client = CLIENTS.get("storage_account_office_docs_client")
    if not blob_service_client:
        if isinstance(binding, dict) and binding.get("kind") == "orchestration_retained_output":
            raise OutputStorageError()
        raise RuntimeError("Blob storage client not available")
    blob_client = blob_service_client.get_blob_client(container=artifact["blob_container"], blob=artifact["blob_path"])
    try:
        with tempfile.TemporaryFile(mode="w+b", dir=scratch_file_dir()) as content:
            digest, size = hashlib.sha256(), 0
            if check is not None:
                check()
            for chunk in blob_client.download_blob().chunks():
                size += len(chunk)
                if size > expected_size:
                    raise ValueError("The generated artifact bytes changed.")
                content.write(chunk)
                digest.update(chunk)
                if check is not None:
                    check()
            if size != expected_size or digest.hexdigest() != expected_digest:
                raise ValueError("The generated artifact bytes changed.")
            if check is not None:
                check()
            content.seek(0)
            yield content
    except Exception as exc:
        if isinstance(binding, dict) and binding.get("kind") == "orchestration_retained_output":
            if isinstance(exc, ResourceNotFoundError):
                raise OutputUnavailableError("output_artifact_missing") from exc
            if isinstance(exc, (AzureError, TimeoutError, ConnectionError)):
                raise OutputStorageError() from exc
        raise


def _upload_generated_chat_artifact_for_current_user(
    current_user_id: str,
    conversation_id: str,
    normalized_file_name: str,
    file_content_bytes: bytes,
    artifact_metadata: Optional[Dict[str, Any]] = None,
    artifact_idempotency_key: str = "",
    execution_check=None,
) -> Dict[str, Any]:
    require_generated_file_publication_allowed()
    try:
        conversation_item = cosmos_conversations_container.read_item(
            item=conversation_id,
            partition_key=conversation_id,
        )
    except CosmosResourceNotFoundError as exc:
        raise LookupError(f"Conversation {conversation_id} not found") from exc

    # Shared conversations are backed by a source conversation owned by their creator, so a
    # participant can never satisfy a plain ownership comparison even though they are a
    # legitimate member. Authorize against the linked shared conversation instead, then decide
    # whether this deliverable has to be staged for approval.
    access_context = build_conversation_participation_context(current_user_id, conversation_item)

    artifact_metadata = artifact_metadata if isinstance(artifact_metadata, dict) else {}
    analysis_metadata = analysis_artifact_metadata(artifact_metadata.get("analysis_producer"))
    if artifact_metadata.get("analysis_result_required") and not analysis_metadata:
        raise ValueError("The analysis artifact has no producer binding.")
    source_context = (
        authorize_generated_artifact_preparation(current_user_id, artifact_metadata)
        if has_generated_artifact_source(artifact_metadata) else None
    )
    source_metadata = (
        generated_artifact_source_metadata(source_context["binding"]) if source_context else {}
    )
    is_orchestration_source = bool(
        source_context and source_context["binding"].get("kind") == "orchestration_retained_output"
    )
    if is_orchestration_source and (
        conversation_item.get("user_id") != current_user_id or not callable(execution_check)
    ):
        raise PermissionError("Forbidden")
    content_digest = hashlib.sha256()
    content_size = 0
    if hasattr(file_content_bytes, "read") and hasattr(file_content_bytes, "seek"):
        file_content_bytes.seek(0)
        for block in iter(lambda: file_content_bytes.read(1024 * 1024), b""):
            content_digest.update(block)
            content_size += len(block)
            if execution_check is not None:
                execution_check()
        file_content_bytes.seek(0)
    else:
        content_digest.update(file_content_bytes)
        content_size = len(file_content_bytes)
    content_sha256 = content_digest.hexdigest()
    if source_context and (
        content_sha256 != source_context["descriptor"]["content_sha256"]
        or content_size != source_context["descriptor"]["size_bytes"]
    ):
        raise ValueError("The prepared generated artifact contains different bytes.")
    approval_metadata = {}
    if requires_generated_file_approval(
        access_context,
        file_name=normalized_file_name,
        output_format=str(artifact_metadata.get("output_format") or ""),
    ):
        approval_metadata = build_generated_file_approval_metadata(
            access_context,
            requester=_get_current_user_summary_or_none(current_user_id),
        )

    blob_service_client = CLIENTS.get("storage_account_office_docs_client")
    if not blob_service_client:
        raise RuntimeError("Blob storage client not available")

    normalized_idempotency_key = str(artifact_idempotency_key or "").strip()
    address = source_context["descriptor"]["artifact"] if source_context else generated_chat_artifact_address(
        current_user_id, conversation_id, normalized_file_name, normalized_idempotency_key,
        storage_account_personal_chat_container_name,
    )
    expected_idempotency_key = (
        source_context["idempotency_key"] if is_orchestration_source else
        f"generated-export:v1:{source_context['binding']['export_key']}" if source_context else None
    )
    # A workflow file binding names its own format (from 1.0.210); a version 1 binding is always JSON.
    expected_output_format = (
        source_context["output_format"] if is_orchestration_source
        else source_context["binding"].get("output_format", "json") if source_context else "json"
    )
    if source_context and (
        address["conversation_id"] != conversation_id or address["file_name"] != normalized_file_name
        or normalized_idempotency_key != expected_idempotency_key
        or artifact_metadata.get("output_format") != expected_output_format
    ):
        raise ValueError("The generated artifact does not match its prepared address.")
    artifact_message_id, blob_path = address["artifact_message_id"], address["blob_path"]
    blob_container = address["blob_container"]
    blob_client = blob_service_client.get_blob_client(
        container=blob_container,
        blob=blob_path,
    )

    def reauthorize_write():
        require_generated_file_publication_allowed()
        if execution_check is not None:
            execution_check()
        if source_context:
            current_conversation = cosmos_conversations_container.read_item(
                item=conversation_id, partition_key=conversation_id,
            )
            build_conversation_participation_context(current_user_id, current_conversation)
            authorize_generated_artifact_preparation(current_user_id, artifact_metadata)

    def check_existing(existing):
        metadata = existing.get("metadata") or {}
        if (
            existing.get("role") != "file" or existing.get("conversation_id") != conversation_id
            or existing.get("filename") != normalized_file_name or existing.get("blob_path") != blob_path
            or existing.get("blob_container") != blob_container or existing.get("file_content_source") != "blob"
            or any(metadata.get(key) != value for key, value in source_metadata.items())
            or metadata.get("generated_artifact_content_sha256") != content_sha256
            or metadata.get("generated_artifact_size_bytes") != content_size
            or metadata.get("generated_artifact_idempotency_key") != normalized_idempotency_key
            or metadata.get("generated_artifact_output_format") != expected_output_format
        ):
            raise ValueError("The existing generated artifact has a different immutable binding.")
        _verify_generated_artifact_blob(blob_client, content_sha256, content_size, check=execution_check)
        reauthorize_write()

    if normalized_idempotency_key:
        try:
            existing_message = cosmos_messages_container.read_item(
                item=artifact_message_id,
                partition_key=conversation_id,
            )
        except CosmosResourceNotFoundError:
            existing_message = None
        if source_context and existing_message is not None:
            check_existing(existing_message)
        if (
            isinstance(existing_message, dict)
            and existing_message.get("role") == "file"
            and existing_message.get("filename") == normalized_file_name
            and existing_message.get("blob_path") == blob_path
            and blob_client.exists()
        ):
            existing_metadata = existing_message.get("metadata") or {}
            if existing_metadata.get("analysis_producer") != analysis_metadata.get("analysis_producer"):
                raise ValueError("The existing artifact belongs to a different analysis.")
            if existing_metadata.get("generated_artifact_content_sha256") not in (None, content_sha256):
                raise ValueError("The existing artifact contains different bytes.")
            return {
                "message": {
                    "id": artifact_message_id,
                    "file_name": normalized_file_name,
                    "blob_container": blob_container,
                    "blob_path": blob_path,
                    "capability": existing_metadata.get("generated_artifact_capability") or "analysis",
                    "output_format": existing_metadata.get("generated_artifact_output_format") or "",
                },
                "conversation_id": conversation_id,
            }
    reauthorize_write()

    def upload_bytes():
        if hasattr(file_content_bytes, "read"):
            file_content_bytes.seek(0)
        return blob_client.upload_blob(
            file_content_bytes, overwrite=not bool(source_context),
            metadata={
                "conversation_id": conversation_id, "user_id": current_user_id,
                "generated_artifact": "true",
                "idempotent_artifact": str(bool(normalized_idempotency_key)).lower(),
            },
        )

    try:
        write_blob_with_container_recovery(
            blob_service_client, blob_container, upload_bytes,
            before_retry=reauthorize_write, log=log_event,
        )
    except ResourceExistsError:
        if not source_context:
            raise
        _verify_generated_artifact_blob(blob_client, content_sha256, content_size, check=execution_check)

    timestamp = datetime.now(timezone.utc).isoformat()
    current_thread_id = str(uuid.uuid4())
    previous_thread_id = _get_latest_personal_thread_id(conversation_id)
    file_extension = os.path.splitext(normalized_file_name)[1].lower().lstrip(".")
    artifact_metadata = artifact_metadata if isinstance(artifact_metadata, dict) else {}
    artifact_capability = str(artifact_metadata.get("capability") or "analysis").strip().lower() or "analysis"
    artifact_output_format = str(artifact_metadata.get("output_format") or file_extension).strip().lower() or file_extension
    artifact_summary = str(artifact_metadata.get("summary") or "").strip()
    lifecycle_metadata = _build_generated_chat_artifact_lifecycle_metadata(
        artifact_metadata,
        artifact_run_user_id=current_user_id,
    )

    message_doc = {
        "id": artifact_message_id,
        "conversation_id": conversation_id,
        "role": "file",
        "filename": normalized_file_name,
        "is_table": file_extension in TABULAR_EXTENSIONS,
        "file_content_source": "blob",
        "blob_container": blob_container,
        "blob_path": blob_path,
        "timestamp": timestamp,
        "model_deployment_name": None,
        "metadata": {
            "is_generated_chat_artifact": True,
            "generated_artifact_storage_scope": "chat",
            "generated_artifact_capability": artifact_capability,
            "generated_artifact_output_format": artifact_output_format,
            "generated_artifact_summary": artifact_summary,
            "generated_artifact_idempotency_key": normalized_idempotency_key or None,
            "generated_artifact_content_sha256": content_sha256,
            **analysis_metadata,
            **source_metadata,
            **({"generated_artifact_size_bytes": content_size} if source_context else {}),
            **lifecycle_metadata,
            **approval_metadata,
            "thread_info": {
                "thread_id": current_thread_id,
                "previous_thread_id": previous_thread_id,
                "active_thread": False,
                "thread_attempt": 1,
            },
        },
    }
    reauthorize_write()
    created = True
    if source_context:
        try:
            cosmos_messages_container.create_item(message_doc)
        except CosmosResourceExistsError:
            message_doc = cosmos_messages_container.read_item(item=artifact_message_id, partition_key=conversation_id)
            check_existing(message_doc)
            created = False
    else:
        cosmos_messages_container.upsert_item(message_doc)

    if approval_metadata and created:
        _notify_generated_file_approval_requested(message_doc, access_context)

    log_event(
        "[SIMPLE_CHAT] Generated chat artifact saved",
        {
            "conversation_id": conversation_id,
            "message_id": artifact_message_id,
            "file_name": normalized_file_name,
            "blob_path": blob_path,
            "storage_scope": "chat",
            "capability": artifact_capability,
            "output_format": artifact_output_format,
            "approval_state": approval_metadata.get("generated_artifact_approval_state") or "",
        },
        debug_only=True,
    )

    return {
        "message": {
            "id": artifact_message_id,
            "file_name": normalized_file_name,
            "blob_container": blob_container,
            "blob_path": blob_path,
            "capability": artifact_capability,
            "output_format": artifact_output_format,
            "approval_state": approval_metadata.get("generated_artifact_approval_state") or "",
            "approval_required": bool(approval_metadata),
            **_build_generated_chat_artifact_lifecycle_response(message_doc.get("metadata")),
        },
        "conversation_id": conversation_id,
    }


def _safe_positive_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _build_generated_chat_artifact_lifecycle_metadata(
    artifact_metadata: Dict[str, Any],
    artifact_run_user_id: str = "",
) -> Dict[str, Any]:
    metadata = artifact_metadata if isinstance(artifact_metadata, dict) else {}
    run_id = str(metadata.get("artifact_run_id") or metadata.get("run_id") or "").strip()
    set_id = str(metadata.get("artifact_set_id") or "").strip()
    member_id = str(metadata.get("artifact_member_id") or "").strip()
    if not run_id and not set_id and not member_id:
        return {}

    lifecycle_state = str(
        metadata.get("artifact_lifecycle_state") or GENERATED_CHAT_ARTIFACT_LIFECYCLE_STAGED
    ).strip().lower()
    if lifecycle_state not in {
        GENERATED_CHAT_ARTIFACT_LIFECYCLE_STAGED,
        GENERATED_CHAT_ARTIFACT_LIFECYCLE_PUBLISHED,
        GENERATED_CHAT_ARTIFACT_LIFECYCLE_ROLLED_BACK,
    }:
        lifecycle_state = GENERATED_CHAT_ARTIFACT_LIFECYCLE_STAGED
    validation_state = str(metadata.get("artifact_validation_state") or lifecycle_state).strip().lower()[:40]
    return {
        "generated_artifact_run_id": run_id,
        "generated_artifact_set_id": set_id,
        "generated_artifact_member_id": member_id,
        # Export runs are partitioned by the user who queued them. In a shared conversation the
        # participant queues the run while the owner may be the one downloading, so the run
        # owner is recorded here instead of being inferred from the caller.
        "generated_artifact_run_user_id": str(
            metadata.get("artifact_run_user_id") or artifact_run_user_id or ""
        ).strip(),
        "generated_artifact_lifecycle_state": lifecycle_state,
        "generated_artifact_validation_state": validation_state,
        "generated_artifact_publication_generation": _safe_positive_int(
            metadata.get("artifact_publication_generation")
        ),
        "generated_artifact_staged_at": str(metadata.get("artifact_staged_at") or datetime.now(timezone.utc).isoformat()),
        "generated_artifact_committed_at": metadata.get("artifact_committed_at"),
    }


def _build_generated_chat_artifact_lifecycle_response(metadata: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    normalized_metadata = metadata if isinstance(metadata, dict) else {}
    response = {}
    for key in (
        "generated_artifact_run_id",
        "generated_artifact_set_id",
        "generated_artifact_member_id",
        "generated_artifact_lifecycle_state",
        "generated_artifact_validation_state",
        "generated_artifact_publication_generation",
    ):
        if key in normalized_metadata:
            response[key] = normalized_metadata.get(key)
    return response


def _generated_artifact_has_lifecycle_contract(metadata: Dict[str, Any]) -> bool:
    return bool(
        metadata.get("generated_artifact_run_id")
        or metadata.get("generated_artifact_set_id")
        or metadata.get("generated_artifact_member_id")
        or metadata.get("generated_artifact_lifecycle_state")
    )


def assert_generated_chat_artifact_is_published_for_user(current_user_id: str, message_item: Dict[str, Any]) -> None:
    """Reauthorize the source's distinct output or artifact-set commit authority."""
    metadata = message_item.get("metadata") if isinstance(message_item.get("metadata"), dict) else {}
    if has_generated_artifact_source(metadata) or metadata.get("analysis_result_required") or metadata.get("analysis_result_contexts"):
        authorize_generated_artifact_source(current_user_id, message_item, native_authorizer=authorize_analysis_artifact)
        binding = metadata.get("generated_artifact_source")
        if isinstance(binding, dict) and binding.get("kind") == "orchestration_retained_output":
            return
    if not _generated_artifact_has_lifecycle_contract(metadata):
        return

    lifecycle_state = str(metadata.get("generated_artifact_lifecycle_state") or "").strip().lower()
    validation_state = str(metadata.get("generated_artifact_validation_state") or "").strip().lower()
    publication_generation = _safe_positive_int(metadata.get("generated_artifact_publication_generation"))
    if (
        lifecycle_state != GENERATED_CHAT_ARTIFACT_LIFECYCLE_PUBLISHED
        or validation_state != GENERATED_CHAT_ARTIFACT_VALIDATION_VALIDATED
        or publication_generation <= 0
    ):
        raise PermissionError("Artifact is not published")

    run_id = str(metadata.get("generated_artifact_run_id") or "").strip()
    set_id = str(metadata.get("generated_artifact_set_id") or "").strip()
    member_id = str(metadata.get("generated_artifact_member_id") or "").strip()
    conversation_id = str(message_item.get("conversation_id") or "").strip()
    # Older artifacts predate the recorded run owner, so fall back to the caller for them.
    run_user_id = str(
        metadata.get("generated_artifact_run_user_id") or current_user_id or ""
    ).strip()
    if not run_id or not set_id or not member_id or not conversation_id:
        raise PermissionError("Artifact publication metadata is incomplete")

    try:
        run = cosmos_tabular_export_runs_container.read_item(
            item=run_id,
            partition_key=run_user_id,
        )
    except CosmosResourceNotFoundError as exc:
        raise PermissionError("Artifact publication run is unavailable") from exc

    manifest = run.get("artifact_set_manifest") if isinstance(run.get("artifact_set_manifest"), dict) else {}
    if (
        str(run.get("conversation_id") or "").strip() != conversation_id
        or str(run.get("user_id") or "").strip() != run_user_id
        or str(manifest.get("set_id") or "").strip() != set_id
        or str(manifest.get("lifecycle_state") or "").strip().lower() != "completed"
        or str(manifest.get("validation_state") or "").strip().lower() != GENERATED_CHAT_ARTIFACT_VALIDATION_VALIDATED
        or _safe_positive_int(manifest.get("publication_generation")) != publication_generation
    ):
        raise PermissionError("Artifact is not published")

    for member in list(manifest.get("members") or []):
        if not isinstance(member, dict) or str(member.get("member_id") or "").strip() != member_id:
            continue
        if (
            str(member.get("artifact_message_id") or "").strip() == str(message_item.get("id") or "").strip()
            and str(member.get("lifecycle_state") or "").strip().lower() == GENERATED_CHAT_ARTIFACT_LIFECYCLE_PUBLISHED
            and str(member.get("validation_state") or "").strip().lower() == GENERATED_CHAT_ARTIFACT_VALIDATION_VALIDATED
        ):
            return
        break
    raise PermissionError("Artifact is not published")


def commit_generated_chat_artifact_publication_for_user(
    current_user_id: str,
    conversation_id: str,
    artifact_message_id: str,
    artifact_set_id: str,
    artifact_member_id: str,
    publication_generation: int,
) -> Dict[str, Any]:
    """Mark one staged generated artifact message as published after manifest validation."""
    require_generated_file_publication_allowed()
    current_user_id = str(current_user_id or "").strip()
    normalized_conversation_id = str(conversation_id or "").strip()
    normalized_message_id = str(artifact_message_id or "").strip()
    normalized_set_id = str(artifact_set_id or "").strip()
    normalized_member_id = str(artifact_member_id or "").strip()
    if not current_user_id or not normalized_conversation_id or not normalized_message_id:
        raise ValueError("Artifact publication target is incomplete")

    conversation_item = cosmos_conversations_container.read_item(
        item=normalized_conversation_id,
        partition_key=normalized_conversation_id,
    )
    # Shared conversations are owned by their creator, so the participant whose export run
    # produced this artifact must be authorized through the linked shared conversation.
    build_conversation_participation_context(current_user_id, conversation_item)
    message_item = cosmos_messages_container.read_item(
        item=normalized_message_id,
        partition_key=normalized_conversation_id,
    )
    metadata = message_item.get("metadata") if isinstance(message_item.get("metadata"), dict) else {}
    if (
        str(message_item.get("conversation_id") or "").strip() != normalized_conversation_id
        or message_item.get("role") != "file"
        or not metadata.get("is_generated_chat_artifact")
        or str(metadata.get("generated_artifact_set_id") or "").strip() != normalized_set_id
        or str(metadata.get("generated_artifact_member_id") or "").strip() != normalized_member_id
    ):
        raise PermissionError("Forbidden")

    metadata.update({
        "generated_artifact_lifecycle_state": GENERATED_CHAT_ARTIFACT_LIFECYCLE_PUBLISHED,
        "generated_artifact_validation_state": GENERATED_CHAT_ARTIFACT_VALIDATION_VALIDATED,
        "generated_artifact_publication_generation": _safe_positive_int(publication_generation),
        "generated_artifact_committed_at": datetime.now(timezone.utc).isoformat(),
    })
    message_item["metadata"] = metadata
    cosmos_messages_container.upsert_item(message_item)
    return message_item



def _resolve_group_upload_target_for_current_user(
    current_user_id: str,
    group_id: str = "",
    default_group_id: str = "",
) -> str:
    normalized_group_id = str(group_id or default_group_id or "").strip()
    if not normalized_group_id:
        normalized_group_id = require_active_group(current_user_id)

    group_doc = find_group_by_id(normalized_group_id)
    if not group_doc:
        raise LookupError("Group not found")

    allowed, reason = check_group_status_allows_operation(group_doc, "upload")
    if not allowed:
        raise PermissionError(reason)

    try:
        assert_group_role(
            current_user_id,
            normalized_group_id,
            allowed_roles=("Owner", "Admin", "DocumentManager"),
        )
    except PermissionError as exc:
        # Workspace writes feed the group search index, so they cannot be staged the way chat
        # deliverables are. Tell the requester who can complete it instead of failing blankly.
        group_name = str(group_doc.get("name") or "this group").strip() or "this group"
        raise PermissionError(
            f"Saving documents to the {group_name} workspace requires the Owner, Admin, or "
            "Document Manager role. Ask a document manager to add this file, or request it as "
            "a downloadable file in the conversation instead."
        ) from exc
    return normalized_group_id


def _derive_personal_conversation_title(content: str) -> str:
    return derive_conversation_title_from_message(content)


def _resolve_group_doc_for_current_user(
    current_user_id: str,
    group_id: str = "",
    default_group_id: str = "",
    allowed_roles: Tuple[str, ...] = ("Owner", "Admin", "DocumentManager", "User"),
    missing_group_message: str = "group_id is required",
) -> Dict[str, Any]:
    _require_group_workspaces_enabled()
    resolved_group_id = str(group_id or default_group_id or "").strip()
    if not resolved_group_id:
        resolved_group_id = require_active_group(
            current_user_id,
            allowed_roles=allowed_roles,
        )

    if not resolved_group_id:
        raise ValueError(missing_group_message)

    group_doc = find_group_by_id(resolved_group_id)
    if not group_doc:
        raise LookupError("Group not found")

    assert_group_role(current_user_id, resolved_group_id, allowed_roles=allowed_roles)
    return group_doc


def _require_current_user_info() -> Dict[str, str]:
    current_user = get_current_user_info()
    if not current_user or not current_user.get("userId"):
        raise PermissionError("User not authenticated")
    return current_user


def _require_group_workspaces_enabled() -> Dict[str, Any]:
    settings = get_settings() or {}
    if not settings.get("enable_group_workspaces", False):
        raise PermissionError("Group workspaces are disabled by configuration")
    return settings


def _require_group_creation_enabled(settings: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    settings = settings or get_settings() or {}
    if not settings.get("enable_group_creation", False):
        raise PermissionError("Group creation is disabled by configuration")

    if settings.get("require_member_of_create_group", False):
        user_roles = (session.get("user") or {}).get("roles") or []
        if "CreateGroups" not in user_roles:
            raise PermissionError("Insufficient permissions (CreateGroups role required)")
    return settings


def _require_user_workflows_enabled() -> Dict[str, Any]:
    settings = get_settings() or {}
    user_roles = (session.get("user") or {}).get("roles") or []
    if not is_user_workflows_enabled_for_user(settings, user_roles=user_roles):
        if settings.get("allow_user_workflows", False):
            raise PermissionError("Insufficient permissions (WorkflowUser role required)")
        raise PermissionError("Personal workflows are disabled by configuration")
    return settings


def _require_control_center_admin_access(settings: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    settings = settings or get_settings() or {}
    session_user = (session.get("user") or {})
    user_roles = session_user.get("roles") or []
    require_member_of_control_center_admin = settings.get("require_member_of_control_center_admin", False)

    has_control_center_admin_role = "ControlCenterAdmin" in user_roles
    has_regular_admin_role = "Admin" in user_roles

    if require_member_of_control_center_admin:
        if not has_control_center_admin_role:
            raise PermissionError("Insufficient permissions (ControlCenterAdmin role required)")
        return session_user

    if not has_regular_admin_role:
        raise PermissionError("Insufficient permissions (Admin role required)")
    return session_user


def _require_collaboration_feature_enabled() -> Dict[str, Any]:
    settings = get_settings() or {}
    if not settings.get("enable_collaborative_conversations", False):
        raise PermissionError("Collaborative conversations are disabled by configuration")
    return settings


def _graph_get_json(path: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    token = get_valid_access_token()
    if not token:
        raise PermissionError("Could not acquire access token")

    response = requests.get(
        get_graph_endpoint(path),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        params=params,
        timeout=20,
        allow_redirects=False,
    )
    if 300 <= response.status_code < 400:
        raise requests.exceptions.HTTPError("Microsoft Graph metadata redirects are not allowed", response=response)
    response.raise_for_status()
    return response.json()


def _get_directory_user_by_id(user_id: str) -> Optional[Dict[str, str]]:
    normalized_user_id = str(user_id or "").strip()
    if not normalized_user_id:
        return None

    user_endpoint = get_graph_endpoint(f"/users/{quote(normalized_user_id, safe='')}")
    token = get_valid_access_token()
    if not token:
        raise PermissionError("Could not acquire access token")

    response = requests.get(
        user_endpoint,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        params={"$select": "id,displayName,mail,userPrincipalName"},
        timeout=20,
        allow_redirects=False,
    )
    if 300 <= response.status_code < 400:
        raise requests.exceptions.HTTPError("Microsoft Graph metadata redirects are not allowed", response=response)
    if response.status_code == 404:
        return None
    response.raise_for_status()
    return _normalize_directory_user(response.json())


def _find_directory_users_by_email(email: str) -> List[Dict[str, str]]:
    normalized_email = str(email or "").strip()
    if not normalized_email:
        return []

    escaped_email = _escape_odata_value(normalized_email)
    payload = _graph_get_json(
        "/users",
        params={
            "$filter": f"mail eq '{escaped_email}' or userPrincipalName eq '{escaped_email}'",
            "$top": 5,
            "$select": "id,displayName,mail,userPrincipalName",
        },
    )
    return _normalize_directory_users(payload.get("value", []))


def _normalize_directory_users(raw_users: Iterable[Dict[str, Any]]) -> List[Dict[str, str]]:
    normalized_users = []
    for raw_user in raw_users or []:
        normalized_user = _normalize_directory_user(raw_user)
        if normalized_user:
            normalized_users.append(normalized_user)
    return normalized_users


def _normalize_directory_user(raw_user: Dict[str, Any]) -> Optional[Dict[str, str]]:
    if not isinstance(raw_user, dict):
        return None

    user_id = str(raw_user.get("id") or "").strip()
    if not user_id:
        return None

    email = str(raw_user.get("mail") or raw_user.get("userPrincipalName") or "").strip()
    display_name = str(raw_user.get("displayName") or email or user_id).strip()
    return {
        "id": user_id,
        "displayName": display_name,
        "email": email,
    }


def _escape_odata_value(value: str) -> str:
    return str(value or "").replace("'", "''").strip()


def _log_group_member_addition(
    actor_user: Dict[str, str],
    actor_role: str,
    group_doc: Dict[str, Any],
    member_doc: Dict[str, str],
    member_role: str,
) -> None:
    try:
        activity_record = {
            "id": str(uuid.uuid4()),
            "activity_type": "add_member_directly",
            "timestamp": datetime.utcnow().isoformat(),
            "added_by_user_id": actor_user.get("userId"),
            "added_by_email": actor_user.get("email", "unknown"),
            "added_by_role": actor_role,
            "group_id": group_doc.get("id"),
            "group_name": group_doc.get("name", "Unknown"),
            "member_user_id": member_doc.get("userId", ""),
            "member_email": member_doc.get("email", ""),
            "member_name": member_doc.get("displayName", ""),
            "member_role": member_role,
            "description": (
                f"{actor_role} {actor_user.get('email', 'unknown')} added member "
                f"{member_doc.get('displayName', '')} ({member_doc.get('email', '')}) to group "
                f"{group_doc.get('name', group_doc.get('id', 'Unknown'))} as {member_role}"
            ),
        }
        cosmos_activity_logs_container.create_item(body=activity_record)
    except Exception as exc:
        log_event(
            f"[SIMPLE_CHAT] Failed to log group member addition: {exc}",
            level=logging.WARNING,
            exceptionTraceback=True,
        )


def _notify_group_member_addition(
    group_doc: Dict[str, Any],
    member_doc: Dict[str, str],
    member_role: str,
    added_by_email: str,
    actor_user: Optional[Dict[str, str]] = None,
) -> None:
    role_display = {
        "admin": "Admin",
        "document_manager": "Document Manager",
        "user": "Member",
    }.get(member_role, "Member")

    try:
        create_notification(
            user_id=member_doc.get("userId", ""),
            notification_type="group_member_added",
            title="Added to Group",
            message=(
                f"You have been added to the group '{group_doc.get('name', 'Unknown')}' "
                f"as {role_display} by {added_by_email}."
            ),
            link_url=_build_group_manage_url(group_doc.get("id")),
            link_context={
                "workspace_type": "group",
                "group_id": group_doc.get("id", ""),
            },
            metadata={
                "group_id": group_doc.get("id", ""),
                "group_name": group_doc.get("name", "Unknown"),
                "added_by": added_by_email,
                "role": member_role,
                "audience": "member",
            },
        )
    except Exception as exc:
        log_event(
            f"[SIMPLE_CHAT] Failed to notify group member addition: {exc}",
            level=logging.WARNING,
            exceptionTraceback=True,
        )

    actor_user_id = str((actor_user or {}).get("userId") or "").strip()
    if not actor_user_id or actor_user_id == str(member_doc.get("userId") or "").strip():
        return

    try:
        create_notification(
            user_id=actor_user_id,
            notification_type="group_member_added",
            title="Group member added",
            message=(
                f"Added {member_doc.get('displayName', 'a new member')} to '{group_doc.get('name', 'Unknown')}' "
                f"as {role_display}."
            ),
            link_url=_build_group_manage_url(group_doc.get("id")),
            link_context={
                "workspace_type": "group",
                "group_id": group_doc.get("id", ""),
            },
            metadata={
                "group_id": group_doc.get("id", ""),
                "group_name": group_doc.get("name", "Unknown"),
                "member_user_id": member_doc.get("userId", ""),
                "member_email": member_doc.get("email", ""),
                "member_display_name": member_doc.get("displayName", ""),
                "role": member_role,
                "audience": "actor",
            },
        )
    except Exception as exc:
        log_event(
            f"[SIMPLE_CHAT] Failed to notify actor about group member addition: {exc}",
            level=logging.WARNING,
            exceptionTraceback=True,
        )


def _create_personal_notification(
    user_id: str,
    notification_type: str,
    title: str,
    message: str,
    link_url: str = "",
    link_context: Optional[Dict[str, Any]] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    normalized_user_id = str(user_id or "").strip()
    if not normalized_user_id:
        return None

    try:
        return create_notification(
            user_id=normalized_user_id,
            notification_type=notification_type,
            title=title,
            message=message,
            link_url=link_url,
            link_context=link_context or {},
            metadata=metadata or {},
        )
    except Exception as exc:
        log_event(
            f"[SIMPLE_CHAT] Failed to create notification '{notification_type}': {exc}",
            level=logging.WARNING,
            exceptionTraceback=True,
        )
        return None


def _build_group_link_context(group_doc: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "workspace_type": "group",
        "group_id": str((group_doc or {}).get("id") or "").strip(),
    }


def _build_group_manage_url(group_id: Any) -> str:
    """Link to the group management page, served by ``route_frontend_groups.manage_group``."""
    return f"/groups/{quote(str(group_id or '').strip(), safe='')}"


def _build_conversation_link_context(conversation_doc: Dict[str, Any]) -> Dict[str, Any]:
    conversation_doc = conversation_doc if isinstance(conversation_doc, dict) else {}
    scope = conversation_doc.get("scope") if isinstance(conversation_doc.get("scope"), dict) else {}
    group_id = str(scope.get("group_id") or conversation_doc.get("group_id") or "").strip()
    chat_type = str(conversation_doc.get("chat_type") or "").strip().lower()

    link_context = {
        "conversation_id": str(conversation_doc.get("id") or "").strip(),
        "workspace_type": "group" if group_id or chat_type.startswith("group") else "personal",
    }
    if group_id:
        link_context["group_id"] = group_id
    if conversation_doc.get("conversation_kind"):
        link_context["conversation_kind"] = conversation_doc.get("conversation_kind")
    return link_context


def _build_conversation_link_url(conversation_doc: Dict[str, Any]) -> str:
    conversation_id = str((conversation_doc or {}).get("id") or "").strip()
    if not conversation_id:
        return ""
    return f"/chats?conversationId={conversation_id}"


def _get_group_notification_recipient_ids(group_doc: Dict[str, Any]) -> List[str]:
    recipient_ids = set()
    owner_user_id = str(((group_doc or {}).get("owner") or {}).get("id") or "").strip()
    if owner_user_id:
        recipient_ids.add(owner_user_id)

    for member in list((group_doc or {}).get("users", []) or []):
        member_user_id = str(member.get("userId") or "").strip()
        if member_user_id:
            recipient_ids.add(member_user_id)

    return sorted(recipient_ids)


def _notify_group_created(group_doc: Dict[str, Any], actor_user: Dict[str, str]) -> None:
    group_id = str((group_doc or {}).get("id") or "").strip()
    group_name = str((group_doc or {}).get("name") or "Untitled Group").strip() or "Untitled Group"
    actor_user_id = str((actor_user or {}).get("userId") or "").strip()
    if not group_id or not actor_user_id:
        return

    _create_personal_notification(
        user_id=actor_user_id,
        notification_type="group_created",
        title=f"Group created: {group_name}",
        message=f"You created the group '{group_name}'.",
        link_url=_build_group_manage_url(group_id),
        link_context=_build_group_link_context(group_doc),
        metadata={
            "group_id": group_id,
            "group_name": group_name,
        },
    )


def _notify_personal_conversation_created(
    conversation_item: Dict[str, Any],
    current_user: Dict[str, str],
) -> None:
    conversation_title = str((conversation_item or {}).get("title") or "New Conversation").strip() or "New Conversation"
    _create_personal_notification(
        user_id=str((current_user or {}).get("userId") or "").strip(),
        notification_type="conversation_created",
        title=f"Conversation created: {conversation_title}",
        message=f"Created a new personal conversation named '{conversation_title}'.",
        link_url=_build_conversation_link_url(conversation_item),
        link_context=_build_conversation_link_context(conversation_item),
        metadata={
            "conversation_id": str((conversation_item or {}).get("id") or "").strip(),
            "conversation_title": conversation_title,
            "chat_type": str((conversation_item or {}).get("chat_type") or "").strip(),
            "audience": "actor",
        },
    )


def _notify_group_conversation_created(
    conversation_doc: Dict[str, Any],
    group_doc: Dict[str, Any],
    creator_user: Dict[str, str],
) -> None:
    conversation_title = str((conversation_doc or {}).get("title") or "New group conversation").strip() or "New group conversation"
    group_name = str((group_doc or {}).get("name") or "Group Workspace").strip() or "Group Workspace"
    creator_display_name = str((creator_user or {}).get("display_name") or (creator_user or {}).get("displayName") or "A teammate").strip() or "A teammate"
    link_url = _build_conversation_link_url(conversation_doc)
    link_context = _build_conversation_link_context(conversation_doc)
    metadata = {
        "group_id": str((group_doc or {}).get("id") or "").strip(),
        "group_name": group_name,
        "conversation_id": str((conversation_doc or {}).get("id") or "").strip(),
        "conversation_title": conversation_title,
        "chat_type": str((conversation_doc or {}).get("chat_type") or "").strip(),
    }

    for recipient_user_id in _get_group_notification_recipient_ids(group_doc):
        audience = "actor" if recipient_user_id == str((creator_user or {}).get("user_id") or "").strip() else "member"
        if audience == "actor":
            title = f"Group conversation created: {conversation_title}"
            message = f"You created '{conversation_title}' in '{group_name}'."
        else:
            title = f"New group conversation in {group_name}"
            message = f"{creator_display_name} created '{conversation_title}' in '{group_name}'."

        _create_personal_notification(
            user_id=recipient_user_id,
            notification_type="conversation_created",
            title=title,
            message=message,
            link_url=link_url,
            link_context=link_context,
            metadata={
                **metadata,
                "audience": audience,
            },
        )


def _notify_personal_collaboration_conversation_created(
    conversation_doc: Dict[str, Any],
    creator_user: Dict[str, str],
    invited_participants: Optional[Iterable[Dict[str, Any]]] = None,
) -> None:
    conversation_title = str((conversation_doc or {}).get("title") or "Collaborative conversation").strip() or "Collaborative conversation"
    creator_user_id = str((creator_user or {}).get("user_id") or "").strip()
    creator_display_name = str((creator_user or {}).get("display_name") or "You").strip() or "You"
    link_url = _build_conversation_link_url(conversation_doc)
    link_context = _build_conversation_link_context(conversation_doc)
    base_metadata = {
        "conversation_id": str((conversation_doc or {}).get("id") or "").strip(),
        "conversation_title": conversation_title,
        "chat_type": str((conversation_doc or {}).get("chat_type") or "").strip(),
        "participant_count": len(list(invited_participants or [])) + 1,
    }

    _create_personal_notification(
        user_id=creator_user_id,
        notification_type="conversation_created",
        title=f"Collaborative conversation created: {conversation_title}",
        message=(
            f"Created '{conversation_title}'"
            f" with {len(list(invited_participants or []))} invited participant(s)."
        ),
        link_url=link_url,
        link_context=link_context,
        metadata={
            **base_metadata,
            "audience": "actor",
        },
    )

    for participant in invited_participants or []:
        participant_user_id = str((participant or {}).get("user_id") or "").strip()
        if not participant_user_id or participant_user_id == creator_user_id:
            continue

        _create_personal_notification(
            user_id=participant_user_id,
            notification_type="conversation_created",
            title=f"Added to collaborative conversation: {conversation_title}",
            message=f"{creator_display_name} added you to '{conversation_title}'.",
            link_url=link_url,
            link_context=link_context,
            metadata={
                **base_metadata,
                "created_by_user_id": creator_user_id,
                "created_by_display_name": creator_display_name,
                "audience": "participant",
            },
        )
