# functions_search_service.py
"""Shared search, retrieval, and summarization services for documents."""

import hashlib
import io
import json
import logging
import math
import os
from typing import Any, Dict, List, Optional

from azure.identity import DefaultAzureCredential, get_bearer_token_provider
from azure.cosmos.exceptions import CosmosResourceNotFoundError
from openai import AzureOpenAI
from openpyxl.utils.cell import get_column_letter
from azure.core.exceptions import ResourceNotFoundError

from content_screening import access as screening_access
from content_screening.access import (
    PROVENANCE_FIELD,
    assert_document_available,
    assert_document_chunks_available,
    assert_evidence_available,
    document_provenance,
    guard_model_callable,
    public_document_payload,
    raise_source_authority_error,
    strict_source_authority_enabled,
)
from content_screening.contracts import SourceAuthorityUnverifiedError
from content_screening.storage import ScreeningStorage
from config import (
    CLIENTS,
    cognitive_services_scope,
    cosmos_conversations_container,
    cosmos_messages_container,
    storage_account_content_screening_container_name,
)
from excel_workbook_reader import ExcelWorkbookReader, bounded_range
from functions_appinsights import log_event
from functions_debug import debug_print
from functions_documents import get_document_record, get_ordered_document_chunks
from functions_excel_inventory import (
    EXCEL_INVENTORY_SECTIONS,
    open_excel_inventory,
    open_stored_excel_inventory,
)
from functions_group import get_user_groups, groups_with_accepted_agreement
from functions_model_endpoint_identity_header import build_model_endpoint_identity_headers
from functions_office_media import extract_docx_comments
from functions_native_document_inspection import has_retained_native_source, inspect_native_document
from functions_native_audit import build_native_audit
from native_document_evidence import NativeInspectionRequestError, validate_native_report_request
from public_source_access import get_public_source_workspace_ids
from public_source_policy import uses_all_public_sources
from functions_search import (
    SEARCH_DEFAULT_TOP_N,
    SEARCH_MAX_TOP_N,
    hybrid_search,
    normalize_search_id_list,
    normalize_search_scope,
    normalize_search_top_n,
)
from functions_settings import get_settings, get_user_settings
from functions_workflow_document_selection import selected_document_context_validator, selected_source_matches
from functions_workspace_conversation_usage import note_document_context_use
from public_chat_scope_state import aggregate_public_workspace_ids, current_public_chat_scope


SUMMARY_DEFAULT_WINDOW_UNIT = "pages"
SUMMARY_DEFAULT_WINDOW_SUMMARY_TARGET = "2 pages"
SUMMARY_DEFAULT_FINAL_TARGET = "2 pages"
SUMMARY_DEFAULT_REDUCTION_BATCH_SIZE = 4
SUMMARY_DEFAULT_MAX_REDUCTION_ROUNDS = 4
SUMMARY_DEFAULT_MIN_PAGE_WINDOW = 5
SUMMARY_DEFAULT_MAX_PAGE_WINDOW = 25
SUMMARY_DEFAULT_CHUNK_WINDOW = 20
SUMMARY_MAX_WINDOW_SIZE = 50
CHAT_UPLOAD_CHUNK_WORD_SIZE = 400
CHAT_UPLOAD_CHUNK_WORD_OVERLAP = 40
MIXED_SOURCE_TABULAR_CANDIDATE_TOP_N = 50
MIXED_SOURCE_TABULAR_CANDIDATE_LIMIT = 100
MIXED_SOURCE_TABULAR_EXTENSIONS = frozenset({".csv", ".xls", ".xlsx", ".xlsm"})


def _coerce_positive_int(value, default_value, min_value=1, max_value=None):
    try:
        normalized_value = int(value)
    except (TypeError, ValueError):
        normalized_value = default_value

    if normalized_value < min_value:
        normalized_value = default_value
    if max_value is not None:
        normalized_value = min(normalized_value, max_value)
    return normalized_value


def _normalize_window_unit(window_unit, chunks):
    normalized_window_unit = str(window_unit or SUMMARY_DEFAULT_WINDOW_UNIT).strip().lower()
    if normalized_window_unit == "pages":
        has_page_numbers = any(chunk.get("page_number") is not None for chunk in chunks or [])
        if has_page_numbers:
            return "pages"
    return "chunks"


def _get_user_accessible_group_ids(user_id, *, agreed_only=False):
    """The groups of ``user_id``, or only those whose workspace agreement they have accepted."""
    if not user_id:
        return []

    try:
        groups = get_user_groups(user_id)
        if strict_source_authority_enabled() and (
            not isinstance(groups, list) or any(
                not isinstance(group, dict) or not isinstance(group.get("id"), str) or not group["id"].strip()
                for group in groups
            )
        ):
            raise SourceAuthorityUnverifiedError()
        if agreed_only:
            groups = groups_with_accepted_agreement(groups, user_id, "chat")
        return normalize_search_id_list([
            group.get("id")
            for group in groups
            if group.get("id")
        ])
    except Exception as exc:
        if strict_source_authority_enabled():
            raise_source_authority_error(exc)
        log_event(
            f"[SEARCH_SERVICE] Failed to resolve authorized group ids: {exc}",
            extra={"user_id": user_id},
            level=logging.WARNING,
            exceptionTraceback=True,
        )
        return []


def _resolve_active_group_ids(user_id, active_group_ids=None, fallback_to_memberships=False):
    requested_group_ids = normalize_search_id_list(active_group_ids)
    # The search itself refuses a requested group whose agreement isn't accepted, and says so. Nobody
    # asked for the groups below, so those are left out instead.
    accessible_group_ids = _get_user_accessible_group_ids(user_id, agreed_only=not requested_group_ids)
    authorized_group_ids = set(accessible_group_ids)
    if requested_group_ids:
        return [group_id for group_id in requested_group_ids if group_id in authorized_group_ids]

    user_settings = get_user_settings(user_id)
    active_group_id = str(user_settings.get("settings", {}).get("activeGroupOid") or "").strip()
    if active_group_id and active_group_id in authorized_group_ids:
        return [active_group_id]

    if not fallback_to_memberships:
        return []

    return accessible_group_ids


def _resolve_public_workspace_ids(user_id, active_public_workspace_id=None, visible_public_workspace_ids=None):
    """Intersect requested public workspaces with the current discovery policy.

    A caller that must not write, such as a workflow dry run, passes ``visible_public_workspace_ids``
    it computed from a read-only settings snapshot, because the classic settings lookup can
    repair that document. V2 instead resolves all currently available public workspaces.
    """
    aggregate_ids = aggregate_public_workspace_ids(user_id)
    if aggregate_ids is not None:
        requested_ids = normalize_search_id_list(active_public_workspace_id)
        return [value for value in aggregate_ids if not requested_ids or value in requested_ids]
    try:
        if visible_public_workspace_ids is None or uses_all_public_sources(user_id):
            visible_ids = get_public_source_workspace_ids(user_id)
        else:
            visible_ids = visible_public_workspace_ids
        if strict_source_authority_enabled() and (
            not isinstance(visible_ids, list) or any(not isinstance(value, str) or not value for value in visible_ids)
        ):
            raise SourceAuthorityUnverifiedError()
        visible_workspace_ids = normalize_search_id_list(visible_ids)
    except Exception as exc:
        if strict_source_authority_enabled():
            raise_source_authority_error(exc)
        log_event(
            f"[SEARCH_SERVICE] Failed to resolve visible public workspace ids: {exc}",
            extra={"user_id": user_id},
            level=logging.WARNING,
            exceptionTraceback=True,
        )
        return []

    requested_workspace_ids = normalize_search_id_list(active_public_workspace_id)
    if requested_workspace_ids:
        visible_workspace_id_set = set(visible_workspace_ids)
        return [
            workspace_id
            for workspace_id in requested_workspace_ids
            if workspace_id in visible_workspace_id_set
        ]

    return visible_workspace_ids


def _serialize_document(document_item, scope_name):
    payload = {
        "id": document_item.get("id"),
        "file_name": document_item.get("file_name"),
        "title": document_item.get("title"),
        "abstract": document_item.get("abstract"),
        "version": document_item.get("version"),
        "revision_family_id": document_item.get("revision_family_id"),
        "document_classification": document_item.get("document_classification"),
        "tags": document_item.get("tags", []),
        "scope": scope_name,
        "scope_id": (
            document_item.get("public_workspace_id")
            or document_item.get("group_id")
            or document_item.get("user_id")
        ),
        "group_id": document_item.get("group_id"),
        "public_workspace_id": document_item.get("public_workspace_id"),
        "user_id": document_item.get("user_id"),
        "conversation_id": document_item.get("conversation_id"),
        "source_type": document_item.get("source_type") or ("chat_upload" if scope_name == "chat" else "workspace_document"),
    }
    if scope_name != "chat":
        payload[PROVENANCE_FIELD] = document_provenance(document_item)
        if "content_screening" in document_item:
            payload["content_screening"] = public_document_payload(document_item)["content_screening"]
    elif PROVENANCE_FIELD in document_item:
        payload[PROVENANCE_FIELD] = document_item[PROVENANCE_FIELD]
        payload["workspace_document_id"] = document_item.get("workspace_document_id")
    return payload


def _load_chat_upload_blob_text(message_item):
    if str(message_item.get("file_content_source") or "").strip().lower() != "blob":
        return ""

    blob_container = str(message_item.get("blob_container") or "").strip()
    blob_path = str(message_item.get("blob_path") or "").strip()
    if not blob_container or not blob_path:
        return ""

    blob_service_client = CLIENTS.get("storage_account_office_docs_client")
    if not blob_service_client:
        return ""

    try:
        blob_client = blob_service_client.get_blob_client(container=blob_container, blob=blob_path)
        blob_data = blob_client.download_blob().readall()
        file_ext = os.path.splitext(str(message_item.get("filename") or ""))[1].lower()

        if file_ext in {".xlsx", ".xlsm", ".xls"}:
            # Import locally because spreadsheet parsing is only needed for blob-backed chat uploads.
            import pandas as pd

            if file_ext == ".xls":
                dataframe = pd.read_excel(io.BytesIO(blob_data), engine="xlrd")
            else:
                dataframe = pd.read_excel(io.BytesIO(blob_data), engine="openpyxl")
            return dataframe.to_csv(index=False)

        return blob_data.decode("utf-8", errors="replace")
    except Exception as exc:
        debug_print(
            "[SEARCH_SERVICE] Failed to load chat upload blob content | "
            f"message_id={message_item.get('id')} | error={exc}"
        )
        return ""


def _coerce_chat_upload_text(message_item):
    for field_name in ("file_content", "extracted_text"):
        field_value = message_item.get(field_name)
        if isinstance(field_value, str) and field_value.strip():
            return field_value.strip()

    blob_text = _load_chat_upload_blob_text(message_item)
    if blob_text:
        return blob_text.strip()

    vision_analysis = message_item.get("vision_analysis")
    if isinstance(vision_analysis, str) and vision_analysis.strip():
        return vision_analysis.strip()
    if vision_analysis not in (None, "", [], {}):
        try:
            return json.dumps(vision_analysis, ensure_ascii=False, indent=2).strip()
        except (TypeError, ValueError):
            return ""

    return ""


def _build_chat_upload_chunks(text_content, max_chunks=None):
    normalized_text = str(text_content or "").strip()
    if not normalized_text:
        return []

    words = normalized_text.split()
    if not words:
        return []

    step_size = max(1, CHAT_UPLOAD_CHUNK_WORD_SIZE - CHAT_UPLOAD_CHUNK_WORD_OVERLAP)
    chunks = []

    for chunk_index, start_offset in enumerate(range(0, len(words), step_size), start=1):
        chunk_text = " ".join(words[start_offset:start_offset + CHAT_UPLOAD_CHUNK_WORD_SIZE]).strip()
        if not chunk_text:
            continue

        chunks.append({
            "chunk_id": str(chunk_index),
            "chunk_text": chunk_text,
            "page_number": chunk_index,
            "chunk_sequence": chunk_index,
        })
        if max_chunks is not None and len(chunks) >= max_chunks:
            break

    return chunks


def _authorize_chat_upload_conversation(user_id, conversation_id):
    normalized_user_id = str(user_id or "").strip()
    normalized_conversation_id = str(conversation_id or "").strip()
    if not normalized_user_id or not normalized_conversation_id:
        return False

    try:
        conversation_item = cosmos_conversations_container.read_item(
            item=normalized_conversation_id,
            partition_key=normalized_conversation_id,
        )
    except CosmosResourceNotFoundError:
        return False
    except Exception as exc:
        if strict_source_authority_enabled():
            raise_source_authority_error(exc)
        log_event(
            "[SEARCH_SERVICE] Failed to authorize chat upload conversation.",
            extra={"exception_type": type(exc).__name__},
            level=logging.WARNING,
            exceptionTraceback=True,
            debug_only=True,
        )
        return False

    if strict_source_authority_enabled() and (
        not isinstance(conversation_item, dict) or conversation_item.get("id") != normalized_conversation_id
        or not isinstance(conversation_item.get("user_id"), str)
    ):
        raise_source_authority_error(SourceAuthorityUnverifiedError())
    return str(conversation_item.get("user_id") or "").strip() == normalized_user_id


def _resolve_chat_upload_context(
    document_id,
    user_id=None,
    conversation_id=None,
    include_content=True,
    authorization_prechecked=False,
):
    normalized_conversation_id = str(conversation_id or "").strip()
    normalized_document_id = str(document_id or "").strip()
    if not normalized_conversation_id or not normalized_document_id:
        return None
    if (
        not authorization_prechecked
        and not _authorize_chat_upload_conversation(user_id, normalized_conversation_id)
    ):
        return None

    try:
        if include_content:
            message_item = cosmos_messages_container.read_item(
                item=normalized_document_id,
                partition_key=normalized_conversation_id,
            )
        else:
            metadata_items = list(cosmos_messages_container.query_items(
                query="""
                    SELECT TOP 1
                        c.id,
                        c.role,
                        c.filename,
                        c.title,
                        c.version,
                        c.workspace_document_id,
                        c.metadata.is_user_upload AS is_user_upload,
                        c.metadata.is_generated_chat_artifact AS is_generated_chat_artifact,
                        c.metadata.generated_artifact_capability AS generated_artifact_capability,
                        c.metadata.generated_artifact_output_format AS generated_artifact_output_format
                    FROM c
                    WHERE c.id = @document_id
                """,
                parameters=[
                    {"name": "@document_id", "value": normalized_document_id},
                ],
                partition_key=normalized_conversation_id,
            ))
            if not metadata_items:
                return None
            message_item = metadata_items[0]
    except CosmosResourceNotFoundError:
        return None
    except Exception as exc:
        if strict_source_authority_enabled():
            raise_source_authority_error(exc)
        log_event(
            "[SEARCH_SERVICE] Failed to resolve authorized chat upload context.",
            extra={"exception_type": type(exc).__name__},
            level=logging.WARNING,
            exceptionTraceback=True,
            debug_only=True,
        )
        return None

    if strict_source_authority_enabled() and (
        not isinstance(message_item, dict) or message_item.get("id") != normalized_document_id
        or not isinstance(message_item.get("role"), str)
    ):
        raise_source_authority_error(SourceAuthorityUnverifiedError())
    role_name = str(message_item.get("role") or "").strip().lower()
    metadata = message_item.get("metadata", {}) or {}
    is_uploaded_image = role_name == "image" and bool(
        metadata.get("is_user_upload") or message_item.get("is_user_upload")
    )
    if role_name not in {"file", "image"} or (role_name == "image" and not is_uploaded_image):
        return None

    linked_document = None
    if message_item.get("workspace_document_id"):
        linked_document = assert_document_available(
            message_item["workspace_document_id"], user_id=user_id, purpose="chat_upload",
        )
    comparison_text = ""
    if include_content and linked_document is not None:
        linked_chunks = get_ordered_document_chunks(
            linked_document["id"], user_id=user_id,
            group_id=linked_document.get("group_id"),
            public_workspace_id=linked_document.get("public_workspace_id"),
        )
        linked_chunks = assert_document_chunks_available(linked_chunks, linked_document, user_id=user_id)
        comparison_text = "\n\n".join(chunk.get("chunk_text", "") for chunk in linked_chunks)
    elif include_content:
        comparison_text = _coerce_chat_upload_text(message_item)
    if include_content and not comparison_text:
        return None

    message_title = str(message_item.get("filename") or message_item.get("title") or normalized_document_id).strip() or normalized_document_id
    resolved_document = {
        "id": normalized_document_id,
        "file_name": message_title,
        "title": message_title,
        "conversation_id": normalized_conversation_id,
        "source_type": "chat_upload",
        "source_subtype": "generated_chat_artifact" if (
            metadata.get("is_generated_chat_artifact")
            or message_item.get("is_generated_chat_artifact")
        ) else "chat_upload",
        "artifact_capability": str(
            metadata.get("generated_artifact_capability")
            or message_item.get("generated_artifact_capability")
            or ""
        ).strip().lower() or None,
        "artifact_output_format": str(
            metadata.get("generated_artifact_output_format")
            or message_item.get("generated_artifact_output_format")
            or ""
        ).strip().lower() or None,
        "version": message_item.get("version"),
    }
    if include_content:
        resolved_document["comparison_text"] = comparison_text
    if linked_document is not None:
        resolved_document["file_name"] = linked_document.get("file_name") or message_title
        resolved_document["workspace_document_id"] = linked_document["id"]
        resolved_document[PROVENANCE_FIELD] = document_provenance(linked_document)
    return {
        "scope": "chat",
        "group_id": None,
        "public_workspace_id": None,
        "conversation_id": normalized_conversation_id,
        "document": resolved_document,
    }


def _read_strict_document_context(document_id, user_id, group_id=None, public_workspace_id=None):
    """Probe current authority without the legacy document reader's None-on-error fallback."""
    try:
        return screening_access._read_authorized_document(
            document_id, user_id, group_id, public_workspace_id,
            scope_type="personal" if group_id is None and public_workspace_id is None else None,
        )
    except PermissionError:
        return None
    except LookupError as error:
        if type(error) is LookupError:
            return None
        raise_source_authority_error(error)
    except Exception as error:
        raise_source_authority_error(error)
    return None


def _resolve_personal_document_context(document_id, user_id):
    reader = _read_strict_document_context if strict_source_authority_enabled() else get_document_record
    personal_document = reader(
        user_id=user_id,
        document_id=document_id,
    )
    if not personal_document:
        return None
    personal_document = assert_document_available(personal_document, user_id=user_id)
    return {
        "scope": "personal",
        "group_id": None,
        "public_workspace_id": None,
        "document": personal_document,
    }


def _resolve_group_document_context(document_id, user_id, authorized_group_ids, context_validator=None):
    reader = _read_strict_document_context if strict_source_authority_enabled() else get_document_record
    for group_id in authorized_group_ids or []:
        group_document = reader(
            user_id=user_id,
            document_id=document_id,
            group_id=group_id,
        )
        if group_document:
            group_document = assert_document_available(
                group_document, user_id=user_id, group_id=group_id,
            )
            context = {
                "scope": "group",
                "group_id": group_id,
                "public_workspace_id": None,
                "document": group_document,
            }
            if context_validator is None or context_validator(context, document_id):
                return context
    return None


def _resolve_public_document_context(
    document_id,
    user_id,
    authorized_public_workspace_ids,
    context_validator=None,
):
    reader = _read_strict_document_context if strict_source_authority_enabled() else get_document_record
    for public_workspace_id in authorized_public_workspace_ids or []:
        public_document = reader(
            user_id=user_id,
            document_id=document_id,
            public_workspace_id=public_workspace_id,
        )
        if public_document:
            public_document = assert_document_available(
                public_document, user_id=user_id, public_workspace_id=public_workspace_id,
            )
            context = {
                "scope": "public",
                "group_id": None,
                "public_workspace_id": public_workspace_id,
                "document": public_document,
            }
            if context_validator is None or context_validator(context, document_id):
                return context
    return None


def resolve_document_context(
    document_id,
    user_id,
    doc_scope="all",
    active_group_ids=None,
    active_public_workspace_id=None,
    conversation_id=None,
    include_content=True,
    visible_public_workspace_ids=None,
):
    validator = selected_document_context_validator(user_id)
    context_options = {'context_validator': validator} if validator is not None else {}
    normalized_scope = normalize_search_scope(doc_scope)
    if current_public_chat_scope(user_id):
        normalized_scope = "public"
    public_visibility = (
        {} if visible_public_workspace_ids is None
        else {"visible_public_workspace_ids": visible_public_workspace_ids}
    )

    if normalized_scope in ("all", "personal"):
        personal_context = _resolve_personal_document_context(document_id, user_id)
        if personal_context and (validator is None or validator(personal_context, document_id)):
            return personal_context

    if normalized_scope in ("all", "group"):
        group_context = _resolve_group_document_context(
            document_id,
            user_id,
            _resolve_active_group_ids(
                user_id,
                active_group_ids=active_group_ids,
                fallback_to_memberships=True,
            ),
            **context_options,
        )
        if group_context:
            return group_context

    if normalized_scope in ("all", "public"):
        public_context = _resolve_public_document_context(
            document_id,
            user_id,
            _resolve_public_workspace_ids(
                user_id,
                active_public_workspace_id=active_public_workspace_id,
                **public_visibility,
            ),
            **context_options,
        )
        if public_context:
            return public_context

    if current_public_chat_scope(user_id):
        return None
    chat_upload_context = _resolve_chat_upload_context(
        document_id=document_id,
        user_id=user_id,
        conversation_id=conversation_id,
        include_content=include_content,
    )
    if chat_upload_context and (validator is None or validator(chat_upload_context, document_id)):
        return chat_upload_context

    return None


def resolve_document_contexts(
    document_ids,
    user_id,
    doc_scope="all",
    active_group_ids=None,
    active_public_workspace_id=None,
    conversation_id=None,
    include_content=True,
    allow_scope_fallback=True,
    context_validator=None,
):
    """Resolve documents, optionally requiring explicit scopes and an accepted access path."""
    context_validator = selected_document_context_validator(user_id, context_validator)
    normalized_scope = normalize_search_scope(doc_scope)
    aggregate = current_public_chat_scope(user_id)
    if aggregate:
        normalized_scope = "public"
    normalized_document_ids = normalize_search_id_list(document_ids)
    authorized_group_ids = []
    if normalized_scope in ("all", "group") and (
        allow_scope_fallback or normalize_search_id_list(active_group_ids)
    ):
        authorized_group_ids = _resolve_active_group_ids(
            user_id,
            active_group_ids=active_group_ids,
            fallback_to_memberships=True,
        )
    authorized_public_workspace_ids = []
    if normalized_scope in ("all", "public") and (
        allow_scope_fallback or normalize_search_id_list(active_public_workspace_id)
    ):
        authorized_public_workspace_ids = _resolve_public_workspace_ids(
            user_id,
            active_public_workspace_id=active_public_workspace_id,
        )

    normalized_conversation_id = str(conversation_id or "").strip()
    chat_conversation_authorized = bool(
        not aggregate and normalized_conversation_id
        and _authorize_chat_upload_conversation(user_id, normalized_conversation_id)
    )

    resolved_contexts = []
    context_options = {"context_validator": context_validator} if context_validator is not None else {}
    for document_id in normalized_document_ids:
        document_context = None
        if normalized_scope in ("all", "personal"):
            document_context = _resolve_personal_document_context(document_id, user_id)
            if document_context and context_validator and not context_validator(document_context, document_id):
                document_context = None
        if not document_context and normalized_scope in ("all", "group"):
            document_context = _resolve_group_document_context(
                document_id,
                user_id,
                authorized_group_ids,
                **context_options,
            )
        if not document_context and normalized_scope in ("all", "public"):
            document_context = _resolve_public_document_context(
                document_id,
                user_id,
                authorized_public_workspace_ids,
                **context_options,
            )
        if not document_context and chat_conversation_authorized:
            document_context = _resolve_chat_upload_context(
                document_id=document_id,
                user_id=user_id,
                conversation_id=normalized_conversation_id,
                include_content=include_content,
                authorization_prechecked=True,
            )
            if document_context and context_validator and not context_validator(document_context, document_id):
                document_context = None
        resolved_contexts.append(document_context)

    return resolved_contexts


def build_search_request(
    query,
    user_id,
    top_n=None,
    doc_scope="all",
    document_id=None,
    document_ids=None,
    tags_filter=None,
    active_group_ids=None,
    active_public_workspace_id=None,
    enable_file_sharing=True,
    include_all_public_workspaces=False,
    document_source_selection=None,
    document_source_conversation_id=None,
):
    normalized_query = str(query or "").strip()
    if not normalized_query:
        raise ValueError("Query is required")

    normalized_scope = normalize_search_scope(doc_scope)
    if current_public_chat_scope(user_id):
        normalized_scope = "public"
    normalized_top_n = normalize_search_top_n(top_n, SEARCH_DEFAULT_TOP_N, SEARCH_MAX_TOP_N)
    normalized_document_ids = normalize_search_id_list(document_ids)
    if document_id and not normalized_document_ids:
        normalized_document_ids = [str(document_id).strip()]

    search_request = {
        "query": normalized_query,
        "user_id": user_id,
        "top_n": normalized_top_n,
        "doc_scope": normalized_scope,
        "enable_file_sharing": bool(enable_file_sharing),
    }
    if document_source_selection is not None:
        search_request["document_source_selection"] = document_source_selection
        search_request["document_source_conversation_id"] = document_source_conversation_id

    if normalized_document_ids:
        search_request["document_ids"] = normalized_document_ids

    normalized_tags = normalize_search_id_list(tags_filter)
    if normalized_tags:
        search_request["tags_filter"] = normalized_tags

    resolved_group_ids = _resolve_active_group_ids(
        user_id,
        active_group_ids=active_group_ids,
        fallback_to_memberships=False,
    )
    if resolved_group_ids and normalized_scope in ("all", "group"):
        search_request["active_group_ids"] = resolved_group_ids

    resolved_public_workspace_ids = _resolve_public_workspace_ids(
        user_id,
        active_public_workspace_id=active_public_workspace_id,
    )
    if resolved_public_workspace_ids and normalized_scope in ("all", "public"):
        search_request["active_public_workspace_id"] = (
            resolved_public_workspace_ids
            if include_all_public_workspaces or current_public_chat_scope(user_id) or uses_all_public_sources(user_id)
            else resolved_public_workspace_ids[0]
        )

    return search_request


def search_documents(
    query,
    user_id,
    top_n=None,
    doc_scope="all",
    document_id=None,
    document_ids=None,
    tags_filter=None,
    active_group_ids=None,
    active_public_workspace_id=None,
    enable_file_sharing=True,
    include_all_public_workspaces=False,
    document_source_selection=None,
    document_source_conversation_id=None,
):
    if current_public_chat_scope(user_id) and not aggregate_public_workspace_ids(user_id):
        return {"query": query, "scope": "public", "results": [], "result_count": 0, "document_count": 0}
    search_request = build_search_request(
        query=query,
        user_id=user_id,
        top_n=top_n,
        doc_scope=doc_scope,
        document_id=document_id,
        document_ids=document_ids,
        tags_filter=tags_filter,
        active_group_ids=active_group_ids,
        active_public_workspace_id=active_public_workspace_id,
        enable_file_sharing=enable_file_sharing,
        include_all_public_workspaces=include_all_public_workspaces,
        document_source_selection=document_source_selection,
        document_source_conversation_id=document_source_conversation_id,
    )
    results = hybrid_search(**search_request) or []
    results = [
        result for result in results if selected_source_matches(
            user_id, result.get('document_id'), result.get('scope'), result.get('scope_id'),
        )
    ]
    unique_document_ids = {
        result.get("document_id")
        for result in results
        if result.get("document_id")
    }

    return {
        "query": search_request.get("query"),
        "scope": search_request.get("doc_scope"),
        "top_n": search_request.get("top_n"),
        "document_ids": search_request.get("document_ids", []),
        "tags_filter": search_request.get("tags_filter", []),
        "group_ids": search_request.get("active_group_ids", []),
        "active_public_workspace_id": search_request.get("active_public_workspace_id"),
        "result_count": len(results),
        "document_count": len(unique_document_ids),
        "results": results,
    }


def search_relevant_tabular_candidates(
    query,
    user_id,
    doc_scope="all",
    document_ids=None,
    tags_filter=None,
    active_group_ids=None,
    active_public_workspace_id=None,
    max_candidates=MIXED_SOURCE_TABULAR_CANDIDATE_LIMIT,
):
    """Find a bounded set of authorized table candidates from indexed schema chunks."""
    normalized_limit = _coerce_positive_int(
        max_candidates,
        MIXED_SOURCE_TABULAR_CANDIDATE_LIMIT,
        min_value=1,
        max_value=MIXED_SOURCE_TABULAR_CANDIDATE_LIMIT,
    )
    candidate_query = (
        f"{str(query or '').strip()}\n"
        "Relevant spreadsheet, workbook, worksheet, CSV, table schema, columns, and data fields."
    ).strip()
    search_result = search_documents(
        query=candidate_query,
        user_id=user_id,
        top_n=MIXED_SOURCE_TABULAR_CANDIDATE_TOP_N,
        doc_scope=doc_scope,
        document_ids=document_ids,
        tags_filter=tags_filter,
        active_group_ids=active_group_ids,
        active_public_workspace_id=active_public_workspace_id,
        include_all_public_workspaces=True,
    )

    candidate_document_ids = []
    seen_document_ids = set()
    for result in search_result.get("results") or []:
        file_name = str(result.get("file_name") or "").strip()
        if os.path.splitext(file_name)[1].lower() not in MIXED_SOURCE_TABULAR_EXTENSIONS:
            continue
        document_id = str(result.get("document_id") or "").strip()
        if not document_id or document_id in seen_document_ids:
            continue
        seen_document_ids.add(document_id)
        candidate_document_ids.append(document_id)
        if len(candidate_document_ids) >= normalized_limit:
            break

    log_event(
        "[MIXED_SOURCE_CHAT_SEARCH] Completed bounded authorized tabular candidate search.",
        extra={
            "candidate_search_result_count": search_result.get("result_count", 0),
            "tabular_candidate_count": len(candidate_document_ids),
            "candidate_limit": normalized_limit,
        },
        level=logging.INFO,
    )
    return {
        "document_ids": candidate_document_ids,
        "candidate_count": len(candidate_document_ids),
        "search_result_count": search_result.get("result_count", 0),
        "query": search_result.get("query"),
    }


def _derive_window_size(chunks, window_unit, window_size=None, window_percent=None):
    if not chunks:
        return 0

    if window_unit == "pages":
        total_units = len({chunk.get("page_number") for chunk in chunks if chunk.get("page_number") is not None})
        if total_units <= 0:
            return 0

        if window_size is not None and str(window_size).strip() != "":
            return _coerce_positive_int(
                window_size,
                default_value=min(total_units, SUMMARY_DEFAULT_MAX_PAGE_WINDOW),
                min_value=1,
                max_value=min(total_units, SUMMARY_MAX_WINDOW_SIZE),
            )

        if window_percent:
            computed_size = int(math.ceil(total_units * (float(window_percent) / 100.0)))
        else:
            computed_size = int(math.ceil(total_units / 4.0))

        computed_size = max(SUMMARY_DEFAULT_MIN_PAGE_WINDOW, computed_size)
        computed_size = min(SUMMARY_DEFAULT_MAX_PAGE_WINDOW, computed_size)
        return min(total_units, computed_size)

    total_units = len(chunks)
    if total_units <= 0:
        return 0

    default_chunk_window = min(total_units, SUMMARY_DEFAULT_CHUNK_WINDOW)
    if window_size is not None and str(window_size).strip() != "":
        return _coerce_positive_int(
            window_size,
            default_value=default_chunk_window,
            min_value=1,
            max_value=min(total_units, SUMMARY_MAX_WINDOW_SIZE),
        )

    if window_percent:
        computed_size = int(math.ceil(total_units * (float(window_percent) / 100.0)))
        return min(total_units, max(1, computed_size))

    return default_chunk_window


def build_document_chunk_windows(chunks, window_unit="pages", window_size=None, window_percent=None):
    if not chunks:
        return []

    normalized_window_unit = _normalize_window_unit(window_unit, chunks)
    resolved_window_size = _derive_window_size(
        chunks,
        normalized_window_unit,
        window_size=window_size,
        window_percent=window_percent,
    )
    if resolved_window_size <= 0:
        return []

    windows = []
    if normalized_window_unit == "pages":
        ordered_pages = sorted({chunk.get("page_number") for chunk in chunks if chunk.get("page_number") is not None})
        for window_index, page_offset in enumerate(range(0, len(ordered_pages), resolved_window_size), start=1):
            window_pages = ordered_pages[page_offset:page_offset + resolved_window_size]
            window_chunks = [
                chunk for chunk in chunks
                if chunk.get("page_number") in window_pages
            ]
            windows.append({
                "window_number": window_index,
                "window_unit": normalized_window_unit,
                "window_size": resolved_window_size,
                "chunk_count": len(window_chunks),
                "page_count": len(window_pages),
                "start_page": window_pages[0],
                "end_page": window_pages[-1],
                "start_chunk_sequence": window_chunks[0].get("chunk_sequence") if window_chunks else None,
                "end_chunk_sequence": window_chunks[-1].get("chunk_sequence") if window_chunks else None,
                "chunks": window_chunks,
            })
    else:
        for window_index, chunk_offset in enumerate(range(0, len(chunks), resolved_window_size), start=1):
            window_chunks = chunks[chunk_offset:chunk_offset + resolved_window_size]
            page_numbers = [chunk.get("page_number") for chunk in window_chunks if chunk.get("page_number") is not None]
            windows.append({
                "window_number": window_index,
                "window_unit": normalized_window_unit,
                "window_size": resolved_window_size,
                "chunk_count": len(window_chunks),
                "page_count": len(set(page_numbers)) if page_numbers else 0,
                "start_page": min(page_numbers) if page_numbers else None,
                "end_page": max(page_numbers) if page_numbers else None,
                "start_chunk_sequence": window_chunks[0].get("chunk_sequence") if window_chunks else None,
                "end_chunk_sequence": window_chunks[-1].get("chunk_sequence") if window_chunks else None,
                "chunks": window_chunks,
            })

    return windows


def get_document_chunks_payload(
    document_id,
    user_id,
    doc_scope="all",
    active_group_ids=None,
    active_public_workspace_id=None,
    conversation_id=None,
    window_unit="pages",
    window_size=None,
    window_percent=None,
    window_number=None,
):
    document_context = resolve_document_context(
        document_id=document_id,
        user_id=user_id,
        doc_scope=doc_scope,
        active_group_ids=active_group_ids,
        active_public_workspace_id=active_public_workspace_id,
        conversation_id=conversation_id,
    )
    if not document_context:
        raise LookupError("Document not found or access denied")

    source_evidence = document_context.get("document") if PROVENANCE_FIELD in document_context.get("document", {}) else None
    if document_context.get("scope") != "chat":
        current_document = assert_document_available(
            document_context["document"], user_id=user_id,
            group_id=document_context.get("group_id"),
            public_workspace_id=document_context.get("public_workspace_id"),
            purpose="chunks",
        )
        document_context["document"] = current_document
        source_evidence = {PROVENANCE_FIELD: document_provenance(current_document)}

    if document_context.get("scope") == "chat":
        chunks = _build_chat_upload_chunks(document_context.get("document", {}).get("comparison_text"))
    else:
        chunks = get_ordered_document_chunks(
            document_id=document_id,
            user_id=user_id,
            group_id=document_context.get("group_id"),
            public_workspace_id=document_context.get("public_workspace_id"),
        )
        chunks = assert_document_chunks_available(
            chunks, document_context["document"], user_id=user_id,
            group_id=document_context.get("group_id"),
            public_workspace_id=document_context.get("public_workspace_id"),
            expected_chunk_count=document_context["document"].get("num_chunks"),
        )

    if not chunks:
        raise LookupError("Document content is not available for review")
    note_document_context_use(document_context, user_id)

    windows = build_document_chunk_windows(
        chunks,
        window_unit=window_unit,
        window_size=window_size,
        window_percent=window_percent,
    )
    selected_window = None
    selected_chunks = chunks

    if window_number not in (None, ""):
        resolved_window_number = _coerce_positive_int(window_number, default_value=1)
        selected_window = next(
            (window for window in windows if window.get("window_number") == resolved_window_number),
            None,
        )
        if not selected_window:
            raise LookupError(f"Window {resolved_window_number} was not found for this document")
        selected_chunks = selected_window.get("chunks", [])

    assert_evidence_available(source_evidence, user_id)
    return {
        "document": _serialize_document(document_context.get("document"), document_context.get("scope")),
        "scope": document_context.get("scope"),
        "scope_id": {
            "personal": document_context["document"].get("user_id"),
            "group": document_context.get("group_id"),
            "public": document_context.get("public_workspace_id"),
            "chat": document_context.get("conversation_id") or document_context["document"].get("conversation_id"),
        }[document_context["scope"]],
        "conversation_id": document_context.get("conversation_id") or document_context.get("document", {}).get("conversation_id"),
        "chunk_count": len(chunks),
        "returned_chunk_count": len(selected_chunks),
        "window_count": len(windows),
        "windowing": {
            "window_unit": windows[0].get("window_unit") if windows else _normalize_window_unit(window_unit, chunks),
            "window_size": windows[0].get("window_size") if windows else None,
            "window_percent": window_percent,
            "selected_window_number": selected_window.get("window_number") if selected_window else None,
        },
        "windows": [
            {
                "window_number": window.get("window_number"),
                "window_unit": window.get("window_unit"),
                "window_size": window.get("window_size"),
                "chunk_count": window.get("chunk_count"),
                "page_count": window.get("page_count"),
                "start_page": window.get("start_page"),
                "end_page": window.get("end_page"),
                "start_chunk_sequence": window.get("start_chunk_sequence"),
                "end_chunk_sequence": window.get("end_chunk_sequence"),
            }
            for window in windows
        ],
        "chunks": selected_chunks,
    }


ACCESSIBILITY_REPORT_SECTIONS = ("accessibility", "style", "issues")
NATIVE_WORD_COMMENT_EXTENSIONS = (".docx", ".docm", ".dotx")
ACCESSIBILITY_REPORT_STYLE_KEY = "style_inventory"
ACCESSIBILITY_REPORT_ISSUES_KEY = "issues"


def _normalize_accessibility_sections(sections):
    if isinstance(sections, str):
        requested = [part.strip().lower() for part in sections.split(",")]
    else:
        requested = [str(part or "").strip().lower() for part in (sections or [])]
    requested = [part for part in requested if part in (*ACCESSIBILITY_REPORT_SECTIONS, "comments")]
    return requested or list(ACCESSIBILITY_REPORT_SECTIONS)


def _read_word_comment_inspection(document_context, user_id):
    """Reuse the ingestion parser over the existing authorized original-file reader."""
    document, source_bytes = screening_access.read_available_document_bytes(
        document_context["document"], user_id=user_id,
        group_id=document_context.get("group_id"),
        public_workspace_id=document_context.get("public_workspace_id"), purpose="accessibility",
    )
    document_context["document"] = document
    comments, total_body_words = extract_docx_comments(io.BytesIO(source_bytes), strict=True)
    return {
        "section": "comments", "source_sha256": hashlib.sha256(source_bytes).hexdigest(),
        "records": comments, "total_records": len(comments),
        "total_replies": sum(len(comment["replies"]) for comment in comments),
        "total_body_words": total_body_words, "inventory_complete": True,
        "limitations": [
            "Anchored text is limited to 300 characters; anchor_complete identifies a bounded or unavailable anchor.",
            "Resolution is unknown unless resolution_available is true; a missing flag is not an unresolved comment.",
            "Reply relationships come from the available Word commentsExtended part, not inferred from comment text.",
        ],
    }


def _read_excel_inspection(
    document_context, user_id, *, native_section="comments", native_cursor=None,
    native_page_size=100, sheet_name=None, cell_range=None,
    max_bytes=14000, _audit_records=None,
):
    document = document_context["document"]
    source_evidence = {PROVENANCE_FIELD: document_provenance(document)}

    def authorize():
        assert_evidence_available(source_evidence, user_id, cached=True)

    if native_section != "all" and native_section not in EXCEL_INVENTORY_SECTIONS:
        raise NativeInspectionRequestError("native_section_invalid", field="native_section")
    if type(native_page_size) is not int or not 1 <= native_page_size <= 200:
        raise NativeInspectionRequestError("native_page_size_invalid", field="native_page_size")
    storage = ScreeningStorage(
        client=CLIENTS.get("storage_account_office_docs_client"),
        container_name=storage_account_content_screening_container_name,
    )
    try:
        inventory = open_stored_excel_inventory(document, storage=storage, authorize=authorize)
    except ResourceNotFoundError:
        inventory = None
        log_event(
            "[DOCUMENT_METADATA] Rebuilding an unavailable derived Excel inventory.",
            level=logging.INFO, extra={"document_id": document["id"]},
        )
    source_bytes = None
    extension = "." + str(document.get("file_name") or "").rsplit(".", 1)[-1].lower()
    if inventory is None or cell_range:
        fresh_document, source_bytes = screening_access.read_available_document_bytes(
            document, user_id=user_id, group_id=document_context.get("group_id"),
            public_workspace_id=document_context.get("public_workspace_id"), purpose="accessibility",
        )
        document_context["document"] = fresh_document
        if inventory is None:
            inventory = open_excel_inventory(
                fresh_document, source_bytes, extension, storage=storage, authorize=authorize,
                cache_namespace=(
                    storage_account_content_screening_container_name,
                    id(CLIENTS.get("storage_account_office_docs_client")),
                ),
            )
    metadata = inventory.metadata
    page = inventory.page(
        native_section, cursor=native_cursor, page_size=native_page_size, max_bytes=max_bytes,
        **({"_audit_records": _audit_records} if _audit_records is not None else {}),
    )
    result = {"metadata": metadata, "page": page}
    if cell_range:
        low_column, low_row, high_column, high_row = bounded_range(cell_range)
        if (high_column - low_column + 1) * (high_row - low_row + 1) > 2000:
            raise ValueError("The Excel cell range exceeds its 2000-cell inspection limit.")
        with ExcelWorkbookReader(source_bytes, extension=extension) as reader:
            if not sheet_name:
                if len(reader.sheet_names) != 1:
                    raise ValueError("Select a worksheet for cell inspection.")
                sheet_name = reader.sheet_names[0]
            references = [
                f"{get_column_letter(column)}{row}"
                for row in range(low_row, high_row + 1)
                for column in range(low_column, high_column + 1)
            ]
            cells = reader.read_cells(sheet_name, references)
            result["cells"] = [
                {"sheet": sheet_name, **cells[reference]} for reference in references
            ]
        authorize()
    return result


def get_document_accessibility_payload(
    document_id,
    user_id,
    doc_scope="all",
    active_group_ids=None,
    active_public_workspace_id=None,
    conversation_id=None,
    sections=None,
    page_number=None,
    native_section="comments",
    native_cursor=None,
    native_page_size=100,
    native_slide_number=None,
    sheet_name=None,
    cell_range=None,
    _native_max_bytes=14000,
):
    """Return the complete stored accessibility, style, and issue metadata for one document.

    The parent document record keeps the uncapped document-wide inventory, so this is the
    programmatic path for custom style-guide or accessibility checks. ``page_number``
    additionally returns that page's stored chunk text, which carries the inline per-page
    structure, formatting, and comment lines.
    """
    document_context = resolve_document_context(
        document_id=document_id,
        user_id=user_id,
        doc_scope=doc_scope,
        active_group_ids=active_group_ids,
        active_public_workspace_id=active_public_workspace_id,
        conversation_id=conversation_id,
    )
    if not document_context:
        raise LookupError("Document not found or access denied")

    if document_context.get("scope") == "chat":
        raise LookupError(
            "Accessibility metadata is not available for chat uploads. "
            "Add the file to a workspace to extract it."
        )

    current_document = assert_document_available(
        document_context["document"], user_id=user_id,
        group_id=document_context.get("group_id"),
        public_workspace_id=document_context.get("public_workspace_id"),
        purpose="accessibility",
    )
    document_context["document"] = current_document
    source_evidence = {PROVENANCE_FIELD: document_provenance(current_document)}

    stored_metadata = current_document.get("accessibility_metadata")
    file_name = str(current_document.get("file_name") or "")
    extension = "." + file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
    requested_sections = _normalize_accessibility_sections(sections)
    validate_native_report_request(
        extension.lstrip("."), requested_sections, native_section=native_section,
        native_cursor=native_cursor, sheet_name=sheet_name, cell_range=cell_range,
    )
    native_inspection = None
    native_source_records = None
    if extension in (".pdf", ".pptx") and has_retained_native_source(current_document):
        if cell_range or sheet_name:
            raise ValueError("PDF and PowerPoint inspection does not accept worksheet filters.")
        current_document, source_bytes = screening_access.read_available_document_bytes(
            current_document, user_id=user_id, group_id=document_context.get("group_id"),
            public_workspace_id=document_context.get("public_workspace_id"), purpose="accessibility",
        )
        document_context["document"] = current_document
        native_source_records = []
        native_inspection = inspect_native_document(
            current_document, source_bytes, extension, section=native_section,
            cursor=native_cursor, page_size=native_page_size, max_bytes=_native_max_bytes,
            native_slide_number=native_slide_number,
            _audit_records=native_source_records,
        )
        stored_metadata = native_inspection["metadata"]
    word_inspection = None
    if "comments" in requested_sections and extension in NATIVE_WORD_COMMENT_EXTENSIONS:
        # validate_native_report_request has already refused paging or filter arguments here.
        word_inspection = _read_word_comment_inspection(document_context, user_id)
        current_document = document_context["document"]
        stored_metadata = current_document.get("accessibility_metadata")
        if not stored_metadata and all(section == "comments" for section in requested_sections):
            stored_metadata = {"format": extension.lstrip(".")}
    if not stored_metadata and extension in (".xlsx", ".xlsm", ".xls") and (
        current_document.get("source_file_available") or current_document.get("enhanced_citations")
        or current_document.get("blob_path") or current_document.get("archived_blob_path")
    ):
        stored_metadata = {"format": extension.lstrip(".")}
    if not isinstance(stored_metadata, dict) or not stored_metadata:
        raise LookupError(
            "No accessibility metadata is stored for this document. It may have been uploaded before "
            "accessibility extraction was available or may be an unsupported file type; "
            "re-upload the file to extract it."
        )

    excel_inspection = None
    if stored_metadata.get("format") in ("xlsx", "xlsm", "xls") and (
        current_document.get("source_file_available") or current_document.get("enhanced_citations")
        or current_document.get("blob_path") or current_document.get("archived_blob_path")
        or current_document.get("excel_native_inventory")
    ):
        native_source_records = []
        excel_inspection = _read_excel_inspection(
            document_context, user_id, native_section=native_section,
            native_cursor=native_cursor, native_page_size=native_page_size,
            sheet_name=sheet_name, cell_range=cell_range,
            max_bytes=_native_max_bytes, _audit_records=native_source_records,
        )
        stored_metadata = excel_inspection["metadata"]
    elif (native_cursor or cell_range) and native_inspection is None:
        if extension not in (".pdf", ".pptx", ".xlsx", ".xlsm", ".xls"):
            # This format has no paged inventory, so the request is refused as a request
            # (from 0.261.549). It used to be reported as a source that could not be read,
            # which ended the step that asked (run 12: a cursor sent for a Word file).
            refused = [
                name for name, supplied in (("native_cursor", native_cursor), ("cell_range", cell_range))
                if supplied
            ]
            raise NativeInspectionRequestError(
                "native_paging_arguments_unsupported", field=refused[0],
                rule="native_paging_arguments_unsupported", refused_arguments=refused,
            )
        raise LookupError("The original workbook or full native inventory is unavailable for this inspection.")

    active_hash = ((current_document.get("content_screening") or {}).get("active_blob") or {}).get("content_hash")
    native_hash = stored_metadata.get("source_sha256") or (stored_metadata.get("inventory_storage") or {}).get("source_sha256")
    if active_hash and stored_metadata.get("format") in ("pdf", "pptx", "xlsx", "xlsm", "xls") and native_hash != active_hash:
        if word_inspection is not None and requested_sections == ["comments"]:
            stored_metadata = {"format": extension.lstrip(".")}
        else:
            raise LookupError("Native metadata is unavailable for the authorized active representation. Inspect or reprocess that representation.")

    if "comments" in requested_sections and word_inspection is None and excel_inspection is None:
        raise LookupError("The native comment inventory is unavailable for this document format.")
    # A call with a cursor continues a native inventory whose first page carried the report
    # (from 1.0.78). It returns the page being read and the audit facts of that page only. It
    # used to return the whole report again with every page: run 18, NASA-16 read 119 records
    # in 13 pages and carried the accessibility metadata, audit and styles 13 times.
    continuation = bool(native_cursor) and (native_inspection is not None or excel_inspection is not None)
    note_document_context_use(document_context, user_id)
    report = {}
    if word_inspection is not None:
        report["word_inspection"] = word_inspection
    if native_inspection is not None:
        report["native_inspection"] = {"page": native_inspection["page"]}
    if "accessibility" in requested_sections:
        report["accessibility_metadata"] = {
            key: value
            for key, value in stored_metadata.items()
            if key not in (ACCESSIBILITY_REPORT_STYLE_KEY, ACCESSIBILITY_REPORT_ISSUES_KEY)
        }
    if "style" in requested_sections:
        report["style_inventory"] = stored_metadata.get(ACCESSIBILITY_REPORT_STYLE_KEY) or {}
    if "issues" in requested_sections:
        report["issues"] = stored_metadata.get(ACCESSIBILITY_REPORT_ISSUES_KEY) or []

    page_chunks = None
    chunks = []
    if page_number not in (None, "") and not continuation:
        chunks = get_ordered_document_chunks(
            document_id=document_id, user_id=user_id,
            group_id=document_context.get("group_id"),
            public_workspace_id=document_context.get("public_workspace_id"),
        )
    elif stored_metadata.get("format") in ("xlsx", "xlsm", "xls"):
        chunks = get_ordered_document_chunks(
            document_id=document_id, user_id=user_id,
            group_id=document_context.get("group_id"),
            public_workspace_id=document_context.get("public_workspace_id"),
            max_chunks=1, native_only=True,
        )
    if page_number not in (None, "") and not continuation:
        resolved_page = _coerce_positive_int(page_number, default_value=1)
        page_chunks = [
            chunk for chunk in (chunks or [])
            if chunk.get("page_number") == resolved_page
        ]

    assert_evidence_available(source_evidence, user_id)
    payload = {
        "document": _serialize_document(current_document, document_context.get("scope")),
        "scope": document_context.get("scope"),
        "format": stored_metadata.get("format"),
        "schema_version": stored_metadata.get("schema_version"),
        "sections": requested_sections,
        **report,
    }
    if page_chunks is not None:
        payload["page_number"] = _coerce_positive_int(page_number, default_value=1)
        payload["page_chunks"] = page_chunks
    if stored_metadata.get("format") in ("xlsx", "xlsm", "xls"):
        native_chunk = next(
            (chunk for chunk in chunks or [] if str(chunk.get("chunk_text") or "").startswith("### Excel native inspection")),
            None,
        )
        if native_chunk is not None:
            payload["citation_chunk"] = native_chunk
    if excel_inspection is not None:
        payload["excel_inspection"] = {
            key: value for key, value in excel_inspection.items() if key != "metadata"
        }
        page = excel_inspection["page"]
        if native_section == "comments" and "accessibility_metadata" in payload:
            payload["accessibility_metadata"]["comments"] = page["records"]
            payload["accessibility_metadata"]["comment_page"] = {
                key: value for key, value in page.items() if key != "records"
            }
    if payload.get("accessibility_metadata"):
        audit = build_native_audit(
            payload, document_facts=not continuation,
            **({"_source_records": native_source_records} if native_source_records is not None else {}),
        )
        if audit is not None:
            payload["native_audit"] = audit
    if continuation:
        for key in ("accessibility_metadata", "style_inventory", "issues"):
            payload.pop(key, None)
        # Stated as data: no report section is in this result, and the report is on the
        # inventory's first page.
        payload["sections"] = []
        payload["report_on_first_page"] = True
    return payload


def _build_summary_citation_chunk(chunks):
    """Return identifying fields for the first chunk so summaries stay citable."""
    first_chunk = next(
        (chunk for chunk in chunks or [] if isinstance(chunk, dict)),
        None,
    )
    if not first_chunk:
        return None

    return {
        "id": first_chunk.get("id"),
        "document_id": first_chunk.get("document_id"),
        "file_name": first_chunk.get("file_name"),
        "page_number": first_chunk.get("page_number"),
        "chunk_id": first_chunk.get("chunk_id"),
        "chunk_sequence": first_chunk.get("chunk_sequence"),
        "version": first_chunk.get("version"),
        "document_classification": first_chunk.get("document_classification"),
    }


def _render_window_source_text(window_payload):
    source_parts = []
    for chunk in window_payload.get("chunks", []):
        chunk_text = str(chunk.get("chunk_text") or "").strip()
        if not chunk_text:
            continue

        chunk_labels = []
        if chunk.get("page_number") is not None:
            chunk_labels.append(f"Page {chunk.get('page_number')}")
        if chunk.get("chunk_sequence") is not None:
            chunk_labels.append(f"Chunk {chunk.get('chunk_sequence')}")
        prefix = f"[{', '.join(chunk_labels)}] " if chunk_labels else ""
        source_parts.append(f"{prefix}{chunk_text}")

    return "\n\n".join(source_parts)


def _create_summary_client(settings, user_id=None):
    extra_headers = build_model_endpoint_identity_headers(
        settings,
        identity_context={'user_id': user_id},
    )
    timeout_options = globals().get('build_openai_client_timeout_options', lambda *_a, **_k: {})(settings)
    if settings.get('enable_gpt_apim', False):
        return AzureOpenAI(
            api_version=settings.get('azure_apim_gpt_api_version'),
            azure_endpoint=settings.get('azure_apim_gpt_endpoint'),
            api_key=settings.get('azure_apim_gpt_subscription_key'),
            default_headers=extra_headers or None,
            **timeout_options,
        )

    auth_type = settings.get('azure_openai_gpt_authentication_type', 'key')
    if auth_type == 'managed_identity':
        token_provider = get_bearer_token_provider(
            DefaultAzureCredential(),
            cognitive_services_scope,
        )
        return AzureOpenAI(
            api_version=settings.get('azure_openai_gpt_api_version'),
            azure_endpoint=settings.get('azure_openai_gpt_endpoint'),
            azure_ad_token_provider=token_provider,
            default_headers=extra_headers or None,
            **timeout_options,
        )

    return AzureOpenAI(
        api_version=settings.get('azure_openai_gpt_api_version'),
        azure_endpoint=settings.get('azure_openai_gpt_endpoint'),
        api_key=settings.get('azure_openai_gpt_key'),
        default_headers=extra_headers or None,
        **timeout_options,
    )


def _resolve_summary_model(settings):
    selected_model = settings.get('gpt_model', {}).get('selected', [{}])
    selected_model = selected_model[0] if selected_model else {}
    model_name = (
        settings.get('metadata_extraction_model')
        or settings.get('azure_openai_gpt_deployment')
        or selected_model.get('deploymentName')
    )
    if not model_name:
        raise RuntimeError('No GPT deployment is configured for document summarization')
    return model_name


def _build_summary_api_params(model_name, messages, max_output_tokens=1600):
    uses_completion_tokens = any(
        marker in model_name.lower()
        for marker in ('o1', 'o3', 'gpt-5')
    )
    api_params = {
        'model': model_name,
        'messages': messages,
    }
    if uses_completion_tokens:
        api_params['max_completion_tokens'] = max_output_tokens
    else:
        api_params['temperature'] = 0.2
        api_params['max_tokens'] = max_output_tokens
    return api_params


def _summarize_text_block(
    gpt_client,
    model_name,
    file_name,
    stage_label,
    target_length,
    focus_instructions,
    coverage_note,
    source_text,
):
    messages = [
        {
            'role': 'system',
            'content': (
                'You summarize document content accurately and conservatively. '
                'Do not invent details. Preserve factual meaning, decisions, risks, dates, and action items when present.'
            ),
        },
        {
            'role': 'user',
            'content': (
                f'Document: {file_name}\n'
                f'Stage: {stage_label}\n'
                f'Coverage: {coverage_note}\n'
                f'Target length: {target_length}\n'
                f'Focus instructions: {focus_instructions or "Summarize the most important facts, decisions, risks, dependencies, and open questions."}\n\n'
                'Write a clear summary with short section headers when useful. '
                'Call out important caveats or ambiguities explicitly.\n\n'
                f'<DocumentContent>\n{source_text}\n</DocumentContent>'
            ),
        },
    ]
    response = gpt_client.chat.completions.create(
        **_build_summary_api_params(model_name, messages)
    )
    return str(response.choices[0].message.content or '').strip()


def _build_reduction_windows(summary_items, batch_size):
    reduction_windows = []
    for window_number, index in enumerate(range(0, len(summary_items), batch_size), start=1):
        batch_items = summary_items[index:index + batch_size]
        source_text = []
        for batch_item in batch_items:
            source_text.append(
                f"[Section {batch_item.get('source_window_numbers')}]\n{batch_item.get('summary', '')}"
            )
        reduction_windows.append({
            'window_number': window_number,
            'window_unit': 'summaries',
            'window_size': batch_size,
            'chunk_count': sum(item.get('chunk_count', 0) for item in batch_items),
            'page_count': sum(item.get('page_count', 0) for item in batch_items),
            'start_page': batch_items[0].get('start_page') if batch_items else None,
            'end_page': batch_items[-1].get('end_page') if batch_items else None,
            'source_text': '\n\n'.join(source_text),
            'source_window_numbers': [item.get('source_window_numbers') for item in batch_items],
        })
    return reduction_windows


def summarize_document_content(
    document_id,
    user_id,
    doc_scope='all',
    active_group_ids=None,
    active_public_workspace_id=None,
    focus_instructions='',
    final_target_length=SUMMARY_DEFAULT_FINAL_TARGET,
    window_target_length=SUMMARY_DEFAULT_WINDOW_SUMMARY_TARGET,
    window_unit=SUMMARY_DEFAULT_WINDOW_UNIT,
    window_size=None,
    window_percent=None,
    reduction_batch_size=SUMMARY_DEFAULT_REDUCTION_BATCH_SIZE,
    max_reduction_rounds=SUMMARY_DEFAULT_MAX_REDUCTION_ROUNDS,
):
    chunk_payload = get_document_chunks_payload(
        document_id=document_id,
        user_id=user_id,
        doc_scope=doc_scope,
        active_group_ids=active_group_ids,
        active_public_workspace_id=active_public_workspace_id,
        window_unit=window_unit,
        window_size=window_size,
        window_percent=window_percent,
    )
    windows = build_document_chunk_windows(
        chunk_payload.get('chunks', []),
        window_unit=window_unit,
        window_size=window_size,
        window_percent=window_percent,
    )
    if not windows:
        raise LookupError('No document chunks were available for summarization')

    settings = get_settings()
    model_name = _resolve_summary_model(settings)
    gpt_client = _create_summary_client(settings, user_id=user_id)
    reduction_batch_size = _coerce_positive_int(
        reduction_batch_size,
        SUMMARY_DEFAULT_REDUCTION_BATCH_SIZE,
        min_value=1,
        max_value=8,
    )
    max_reduction_rounds = _coerce_positive_int(
        max_reduction_rounds,
        SUMMARY_DEFAULT_MAX_REDUCTION_ROUNDS,
        min_value=1,
        max_value=8,
    )
    file_name = chunk_payload.get('document', {}).get('file_name') or document_id
    summarize_block = guard_model_callable(
        _summarize_text_block, chunk_payload.get("document"), user_id,
    )

    stage_records = []
    current_stage_inputs = windows
    stage_number = 1
    final_summary = ''

    while current_stage_inputs and stage_number <= max_reduction_rounds:
        debug_print(
            f"[SEARCH_SERVICE] Summarization stage {stage_number} for {file_name} with {len(current_stage_inputs)} input windows"
        )
        output_items = []

        for stage_input in current_stage_inputs:
            if stage_number == 1:
                coverage_note = (
                    f"pages {stage_input.get('start_page')} to {stage_input.get('end_page')}"
                    if stage_input.get('start_page') is not None else
                    f"chunks {stage_input.get('start_chunk_sequence')} to {stage_input.get('end_chunk_sequence')}"
                )
                source_text = _render_window_source_text(stage_input)
                source_window_numbers = [stage_input.get('window_number')]
                target_length = window_target_length
                page_count = stage_input.get('page_count', 0)
                chunk_count = stage_input.get('chunk_count', 0)
                start_page = stage_input.get('start_page')
                end_page = stage_input.get('end_page')
            else:
                coverage_note = f"summary windows {stage_input.get('source_window_numbers')}"
                source_text = stage_input.get('source_text', '')
                source_window_numbers = stage_input.get('source_window_numbers', [])
                target_length = final_target_length
                page_count = stage_input.get('page_count', 0)
                chunk_count = stage_input.get('chunk_count', 0)
                start_page = stage_input.get('start_page')
                end_page = stage_input.get('end_page')

            if not source_text.strip():
                continue

            summary_text = summarize_block(
                gpt_client=gpt_client,
                model_name=model_name,
                file_name=file_name,
                stage_label=f'stage-{stage_number}',
                target_length=target_length,
                focus_instructions=focus_instructions,
                coverage_note=coverage_note,
                source_text=source_text,
            )
            output_items.append({
                'window_number': stage_input.get('window_number'),
                'source_window_numbers': source_window_numbers,
                'chunk_count': chunk_count,
                'page_count': page_count,
                'start_page': start_page,
                'end_page': end_page,
                'summary': summary_text,
            })

        stage_records.append({
            'stage_number': stage_number,
            'input_count': len(current_stage_inputs),
            'output_count': len(output_items),
            'target_length': window_target_length if stage_number == 1 else final_target_length,
            'outputs': output_items,
        })

        if len(output_items) <= 1:
            final_summary = output_items[0].get('summary', '') if output_items else ''
            break

        current_stage_inputs = _build_reduction_windows(output_items, reduction_batch_size)
        stage_number += 1

    log_event(
        '[SEARCH_SERVICE] Document summarization completed',
        extra={
            'document_id': document_id,
            'file_name': file_name,
            'stage_count': len(stage_records),
            'window_count': len(windows),
            'scope': chunk_payload.get('scope'),
        },
        level=logging.INFO,
    )

    assert_evidence_available(chunk_payload.get("document"), user_id)
    return {
        'document': chunk_payload.get('document'),
        'citation_chunk': _build_summary_citation_chunk(chunk_payload.get('chunks')),
        'scope': chunk_payload.get('scope'),
        'scope_id': chunk_payload.get('scope_id'),
        'chunk_count': chunk_payload.get('chunk_count'),
        'window_count': len(windows),
        'windowing': chunk_payload.get('windowing'),
        'focus_instructions': focus_instructions,
        'window_target_length': window_target_length,
        'final_target_length': final_target_length,
        'stage_count': len(stage_records),
        'stages': stage_records,
        'summary': final_summary,
    }