# route_backend_documents.py

from functions_workspace_artifacts import (
    ArtifactOperationError,
    apply_system_tags,
    document_name_identity,
    is_system_tag,
    without_saved_items_if_asked,
)
from content_screening.access import (
    assert_blob_available,
    assert_document_available,
    assert_document_chunks_available,
    assert_evidence_available,
    get_available_blob_reference,
    read_available_document_bytes,
    register_document_api_guards,
)
from content_screening.contracts import SCREENING_FIELD, ScreeningError
import tempfile
from azure.cosmos import exceptions
import json
from content_screening.contracts import document_is_available
from content_screening.document_scans import prepare_document_upload
from functions_document_access_index import sync_document_access_index_for_document_fail_open, validate_document_access_index_shadow
from functions_document_intake import (
    process_document_reprocess_extraction_background,
    process_document_upload_background,
)
from functions_logging import add_file_task_to_file_processing_log
from functions_document_revisions import DocumentMutationPropagationError, select_current_documents
from config import *
import traceback
import uuid
from azure.core.exceptions import ResourceNotFoundError
from azure.cosmos.exceptions import CosmosResourceNotFoundError
from flask import jsonify, request
from werkzeug.utils import secure_filename
from functions_authentication import *
from functions_documents import *
from functions_appinsights import log_event
from functions_settings import *
from functions_group import get_user_groups
from functions_public_workspaces import get_public_source_workspace_ids
from functions_file_sync import (
    FILE_SYNC_SCOPE_PERSONAL,
    apply_synced_document_delete_action,
    build_synced_document_delete_guard,
)
from functions_notifications import create_notification, delete_notifications_by_metadata
from functions_orchestration_result_contracts import ResultContractError, ResultRef
from functions_orchestration_result_runtime import read_native_citation_evidence
from functions_orchestration_results import ResultUnavailableError
from functions_workflow_result_store import WorkflowResultIntegrityError
from functions_document_access_index import (
    DOCUMENT_ACCESS_SCOPE_PERSONAL,
    is_document_access_shadow_validation_enabled,
    query_items_with_cosmos_diagnostics,
    query_document_access_index_documents,
    query_document_access_index_legacy_count,
    query_document_access_index_tag_counts,
)
from functions_document_queries import (
    DOCUMENT_PLACE_FILTERS,
    DOCUMENT_RECENT_DAYS,
    build_document_facets,
    filter_documents_by_place as filter_workspace_documents_by_place,
)
from functions_document_provenance import (
    DocumentOriginFilterError,
    list_document_usage,
    origin_list_filter,
    remember_document_origin_summary,
    summary_requested,
)
from utils_cache import invalidate_personal_search_cache
from functions_debug import *
from functions_activity_logging import log_document_upload, log_document_metadata_update_transaction
from functions_chat_upload_extraction import build_workspace_upload_file_content
# Imported explicitly rather than relying on the star imports above: several functions in
# this module re-import these names locally, which is a sign the star-imported bindings
# cannot be counted on to be the classes rather than the module.
from datetime import datetime, timezone
import io
import logging
import os
import requests
from flask import current_app
from swagger_wrapper import swagger_route, get_auth_security
from functions_debug import debug_print
from functions_document_readiness import documents_ready_required
from functions_route_errors import log_route_exception


# Names other modules take from this one, through `from route_backend_documents import *` or by name.
# functional_tests/test_module_all_exports.py fails when a module uses a name from
# here that is missing, or when a name here has no user. Modules import what this
# module imports (logging, os, log_event, config names) themselves.
__all__ = [
    "register_route_backend_documents",
]


def _extract_citation_document_id(chunk, citation_id):
    document_id = (chunk or {}).get('document_id') if isinstance(chunk, dict) else None
    if document_id:
        return str(document_id)

    if citation_id and '_' in citation_id:
        return citation_id.rsplit('_', 1)[0]

    return citation_id


def _workspace_upload_file_content_response(message_item, linked_document, user_id, file_id):
    """Return what ingestion extracted for the workspace document behind a chat upload."""
    try:
        linked_chunks = get_ordered_document_chunks(
            linked_document['id'],
            user_id=user_id,
            group_id=linked_document.get('group_id'),
            public_workspace_id=linked_document.get('public_workspace_id'),
        )
    except ScreeningError as screening_error:
        return jsonify({
            'error': screening_error.public_message,
            'error_code': screening_error.code,
        }), screening_error.status_code
    except (LookupError, PermissionError):
        return jsonify({'error': 'File not found in conversation'}), 404
    except Exception as chunk_error:
        log_event(
            "[GET_FILE_CONTENT] Failed to read the indexed content of a workspace-backed upload.",
            extra={
                'file_id': file_id,
                'document_id': linked_document.get('id'),
                'error_type': type(chunk_error).__name__,
            },
            level=logging.WARNING,
            exceptionTraceback=True,
        )
        return jsonify({'error': 'Unable to load the extracted content for this file.'}), 500

    filename = linked_document.get('file_name') or message_item.get('filename') or 'Untitled'
    payload, status_code = build_workspace_upload_file_content(filename, linked_document, linked_chunks)
    return jsonify(payload), status_code


def _normalize_citation_lookup_value(value):
    if value is None:
        return ''

    normalized_value = str(value).strip()
    if normalized_value.startswith('#'):
        normalized_value = normalized_value[1:].strip()

    return normalized_value


def _append_unique_lookup_value(values, seen_values, value):
    normalized_value = _normalize_citation_lookup_value(value)
    if not normalized_value or normalized_value in seen_values:
        return

    seen_values.add(normalized_value)
    values.append(normalized_value)


def _get_citation_id_suffix(citation_id):
    normalized_citation_id = _normalize_citation_lookup_value(citation_id)
    if '_' not in normalized_citation_id:
        return ''

    return normalized_citation_id.rsplit('_', 1)[1]


def _build_citation_locator_values(citation_id, page_number=None, chunk_id=None):
    locator_values = []
    seen_values = set()

    _append_unique_lookup_value(locator_values, seen_values, chunk_id)
    _append_unique_lookup_value(locator_values, seen_values, page_number)
    _append_unique_lookup_value(locator_values, seen_values, _get_citation_id_suffix(citation_id))

    return locator_values


def _build_citation_key_candidates(citation_id, document_id=None, page_number=None, chunk_id=None):
    candidates = []
    seen_values = set()
    normalized_document_id = _normalize_citation_lookup_value(document_id)
    locator_values = _build_citation_locator_values(citation_id, page_number=page_number, chunk_id=chunk_id)

    _append_unique_lookup_value(candidates, seen_values, citation_id)

    if normalized_document_id:
        for locator_value in locator_values:
            if locator_value == normalized_document_id:
                continue
            _append_unique_lookup_value(candidates, seen_values, f'{normalized_document_id}_{locator_value}')

    return candidates


PERSONAL_DOCUMENT_SHARE_PENDING_NOTIFICATION_TYPES = ['personal_document_share_pending']


def _get_document_display_name(document_item):
    return str(
        (document_item or {}).get('title')
        or (document_item or {}).get('file_name')
        or 'Document'
    ).strip()


def _clear_personal_document_share_pending_notifications(document_id, target_user_id):
    delete_notifications_by_metadata(
        metadata_filters={
            'share_scope': 'personal',
            'document_id': document_id,
            'target_user_id': target_user_id,
        },
        notification_types=PERSONAL_DOCUMENT_SHARE_PENDING_NOTIFICATION_TYPES,
    )


def _create_personal_document_share_pending_notification(document_item, owner_user_id, target_user_id):
    document_name = _get_document_display_name(document_item)
    return create_notification(
        user_id=target_user_id,
        notification_type='personal_document_share_pending',
        title='Shared document needs approval',
        message=f'"{document_name}" was shared with you and needs approval before it can be searched.',
        link_url='/workspace',
        link_context={
            'workspace_type': 'personal',
            'document_id': document_item.get('id'),
        },
        metadata={
            'share_scope': 'personal',
            'document_id': document_item.get('id'),
            'document_name': document_name,
            'owner_user_id': owner_user_id,
            'target_user_id': target_user_id,
        },
    )


def _create_personal_document_share_decision_notification(document_item, target_user_id, decision):
    owner_user_id = (document_item or {}).get('user_id')
    if not owner_user_id:
        return None

    normalized_decision = 'approved' if decision == 'approved' else 'denied'
    document_name = _get_document_display_name(document_item)
    return create_notification(
        user_id=owner_user_id,
        notification_type=f'personal_document_share_{normalized_decision}',
        title=f'Document share {normalized_decision}',
        message=f'Your shared document "{document_name}" was {normalized_decision}.',
        link_url='/workspace',
        link_context={
            'workspace_type': 'personal',
            'document_id': document_item.get('id'),
        },
        metadata={
            'share_scope': 'personal',
            'document_id': document_item.get('id'),
            'document_name': document_name,
            'owner_user_id': owner_user_id,
            'target_user_id': target_user_id,
            'decision': normalized_decision,
        },
    )


def _document_search_acl_error_response(error):
    """Return the safe response for a sharing change the search index could not apply."""
    message, status_code, retry_after_seconds = describe_document_search_acl_error(error)
    response = jsonify({'error': message})
    if retry_after_seconds:
        response.headers['Retry-After'] = str(retry_after_seconds)
    return response, status_code


def _escape_citation_odata_literal(value):
    return _normalize_citation_lookup_value(value).replace("'", "''")


def _parse_citation_integer(value):
    normalized_value = _normalize_citation_lookup_value(value)
    if not normalized_value:
        return None

    try:
        return int(normalized_value)
    except (TypeError, ValueError):
        return None


def _build_citation_metadata_filter(document_id, locator_values):
    normalized_document_id = _normalize_citation_lookup_value(document_id)
    if not normalized_document_id:
        return ''

    document_filter = f"document_id eq '{_escape_citation_odata_literal(normalized_document_id)}'"
    locator_filters = []
    seen_filters = set()

    for locator_value in locator_values:
        normalized_locator = _normalize_citation_lookup_value(locator_value)
        if not normalized_locator:
            continue

        chunk_id_filter = f"chunk_id eq '{_escape_citation_odata_literal(normalized_locator)}'"
        if chunk_id_filter not in seen_filters:
            seen_filters.add(chunk_id_filter)
            locator_filters.append(chunk_id_filter)

        integer_locator = _parse_citation_integer(normalized_locator)
        if integer_locator is None:
            continue

        for numeric_filter in (
            f'page_number eq {integer_locator}',
            f'chunk_sequence eq {integer_locator}',
        ):
            if numeric_filter in seen_filters:
                continue
            seen_filters.add(numeric_filter)
            locator_filters.append(numeric_filter)

    if not locator_filters:
        return ''

    return f"{document_filter} and ({' or '.join(locator_filters)})"


def _as_citation_chunk_dict(chunk):
    if isinstance(chunk, dict):
        return chunk

    try:
        return dict(chunk)
    except (TypeError, ValueError):
        return None


def _first_citation_search_result(search_results):
    for result in search_results:
        return _as_citation_chunk_dict(result)

    return None


def _find_citation_chunk_by_metadata(search_client, document_id, locator_values):
    filter_expression = _build_citation_metadata_filter(document_id, locator_values)
    if not filter_expression:
        return None

    search_results = search_client.search(
        search_text='*',
        filter=filter_expression,
        top=1,
    )
    return _first_citation_search_result(search_results)


def _resolve_citation_chunk(search_client, citation_id, document_id=None, page_number=None, chunk_id=None):
    for candidate_key in _build_citation_key_candidates(
        citation_id,
        document_id=document_id,
        page_number=page_number,
        chunk_id=chunk_id,
    ):
        try:
            chunk = search_client.get_document(key=candidate_key)
            return _as_citation_chunk_dict(chunk)
        except ResourceNotFoundError:
            continue

    locator_values = _build_citation_locator_values(citation_id, page_number=page_number, chunk_id=chunk_id)
    return _find_citation_chunk_by_metadata(search_client, document_id, locator_values)


def _try_get_document_json(user_id, document_id, group_id=None, public_workspace_id=None):
    try:
        doc_response, status_code = get_document(
            user_id,
            document_id,
            group_id=group_id,
            public_workspace_id=public_workspace_id,
        )
    except Exception:
        return None

    if status_code != 200:
        return None

    if isinstance(doc_response, dict):
        return doc_response

    get_json = getattr(doc_response, 'get_json', None)
    if callable(get_json):
        return get_json()

    return None


def _find_accessible_citation_document(user_id, document_id, scope_name):
    if not user_id or not document_id:
        return None

    settings = get_settings()

    if scope_name == 'personal':
        if not settings.get('enable_user_workspace', False):
            return None
        return _try_get_document_json(user_id, document_id)

    if scope_name == 'group':
        if not settings.get('enable_group_workspaces', False):
            return None

        try:
            user_groups = get_user_groups(user_id)
        except Exception:
            return None

        for group in user_groups:
            group_id = group.get('id')
            if not group_id:
                continue

            document_json = _try_get_document_json(
                user_id,
                document_id,
                group_id=group_id,
            )
            if document_json:
                return document_json

        return None

    if scope_name == 'public':
        if not settings.get('enable_public_workspaces', False):
            return None

        try:
            workspace_ids = get_public_source_workspace_ids(user_id)
        except Exception:
            return None

        for workspace_id in workspace_ids:
            if not workspace_id:
                continue

            document_json = _try_get_document_json(
                user_id,
                document_id,
                public_workspace_id=workspace_id,
            )
            if document_json:
                return document_json

        return None

    return None


def _load_personal_document_for_delete(user_id, document_id):
    """Fetch a document the caller may delete, or None when there is no such document."""
    try:
        return get_document_record(user_id=user_id, document_id=document_id)
    except Exception:
        return None


def _personal_document_delete_guard(
    document_record,
    document_id,
    user_id,
    *,
    conversation_linked_delete_confirmed=False,
    file_sync_delete_action=None,
):
    """Return the payload that blocks deleting this document, or None to proceed.

    Shared by the single and the bulk delete routes so the two cannot drift. A guard added
    to one of them alone would otherwise turn the other into a way around it, which matters
    here because both guards exist to stop a delete that silently damages something else:
    a conversation that still cites the document, or a file sync pairing that would simply
    re-create it.
    """
    if (
        document_record.get('created_from_chat_upload')
        and document_record.get('conversation_id')
        and not conversation_linked_delete_confirmed
    ):
        conversation_id = document_record.get('conversation_id')
        conversation_url = (
            document_record.get('conversation_url')
            or f'/chats?conversation_id={conversation_id}'
        )
        return {
            'error': 'conversation_linked_document_delete_requires_confirmation',
            'message': 'This document was uploaded through chat and is part of a conversation.',
            'conversation': {
                'id': conversation_id,
                'title': document_record.get('conversation_title_at_upload') or 'Conversation',
                'url': conversation_url,
            },
            'document': {
                'id': document_id,
                'file_name': document_record.get('file_name'),
            },
        }

    return build_synced_document_delete_guard(
        FILE_SYNC_SCOPE_PERSONAL,
        document_id,
        user_id,
        requested_action=file_sync_delete_action,
    ) or None


def _load_accessible_personal_documents(user_id):
    """Every current-revision document the user can see, with no list filters applied.

    Takes the same two paths as the list route: the document access index when it is ready,
    and the source container otherwise. Kept filter-free on purpose -- the counts built from
    this describe the whole workspace, so the navigation rail reads as a table of contents
    instead of shifting underneath the user as they filter.
    """
    index_read_result = query_document_access_index_documents(
        source_scope=DOCUMENT_ACCESS_SCOPE_PERSONAL,
        user_id=user_id,
        filters={},
    )
    if index_read_result.get('success'):
        return index_read_result.get('documents', []) or []

    query = """
        SELECT *
        FROM c
        WHERE (c.user_id = @user_id
            OR ARRAY_CONTAINS(c.shared_user_ids, @user_id)
            OR EXISTS(SELECT VALUE s FROM s IN c.shared_user_ids WHERE STARTSWITH(s, @user_id_prefix)))
    """
    parameters = [
        {"name": "@user_id", "value": user_id},
        {"name": "@user_id_prefix", "value": f"{user_id},"},
    ]
    matching_documents = list(
        cosmos_user_documents_container.query_items(
            query=query,
            parameters=parameters,
            enable_cross_partition_query=True,
        )
    )
    return select_current_documents(matching_documents)


def build_personal_document_facets(documents, user_id, recent_days=DOCUMENT_RECENT_DAYS):
    return build_document_facets(documents, user_id, recent_days)


def filter_documents_by_place(documents, place, user_id, recent_days=DOCUMENT_RECENT_DAYS):
    return filter_workspace_documents_by_place(documents, place, user_id, recent_days)


def register_route_backend_documents(bp):
    register_document_api_guards(bp)

    @bp.route('/api/get_file_content', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_user_workspace")
    def get_file_content():
        data = request.get_json()
        user_id = get_current_user_id()
        conversation_id = data.get('conversation_id')
        file_id = data.get('file_id')
        
        debug_print(f"[GET_FILE_CONTENT] Starting - user_id={user_id}, conversation_id={conversation_id}, file_id={file_id}")

        if not user_id:
            debug_print(f"[GET_FILE_CONTENT] ERROR: User not authenticated")
            return jsonify({'error': 'User not authenticated'}), 401

        if not conversation_id or not file_id:
            debug_print(f"[GET_FILE_CONTENT] ERROR: Missing conversation_id or file_id")
            return jsonify({'error': 'Missing conversation_id or id'}), 400

        try:
            conversation_item = cosmos_conversations_container.read_item(
                item=conversation_id,
                partition_key=conversation_id
            )
        except CosmosResourceNotFoundError:
            return jsonify({'error': 'Conversation not found'}), 404
        except Exception as e:
            log_route_exception('get_file_content', e)
            return jsonify({'error': 'Error reading conversation.'}), 500

        if conversation_item.get('user_id') != user_id:
            return jsonify({'error': 'Forbidden'}), 403
        
        add_file_task_to_file_processing_log(document_id=file_id, user_id=user_id, content="Conversation exists, retrieving file content")
        try:
            query_str = """
                SELECT * FROM c
                WHERE c.conversation_id = @conversation_id
                AND c.id = @file_id
            """
            items = list(cosmos_messages_container.query_items(
                query=query_str,
                parameters=[
                    {'name': '@conversation_id', 'value': conversation_id},
                    {'name': '@file_id', 'value': file_id}
                ],
                partition_key=conversation_id
            ))

            if not items:
                add_file_task_to_file_processing_log(document_id=file_id, user_id=user_id, content="File not found in conversation")
                return jsonify({'error': 'File not found in conversation'}), 404

            assert_evidence_available(items, user_id)
            linked_document = None
            if items[0].get("workspace_document_id"):
                linked_document = assert_document_available(
                    items[0]["workspace_document_id"], user_id=user_id, purpose="chat_file",
                )
                if SCREENING_FIELD in linked_document:
                    linked_document, linked_container, linked_path = get_available_blob_reference(
                        linked_document, user_id=user_id, purpose="chat_file",
                    )
                    items = [{
                        **items[0],
                        "filename": linked_document.get("file_name"),
                        "file_content_source": "blob",
                        "blob_container": linked_container,
                        "blob_path": linked_path,
                    }]

            # A workspace-backed upload keeps no text on the chat message; its content is
            # whatever ingestion indexed for the linked document. Tables keep their own path.
            if (
                linked_document is not None
                and SCREENING_FIELD not in linked_document
                and not items[0].get('is_table')
                and not items[0].get('file_content')
            ):
                return _workspace_upload_file_content_response(
                    items[0], linked_document, user_id, file_id,
                )

            debug_print(f"[GET_FILE_CONTENT] Found {len(items)} items for file_id={file_id}")
            debug_print(f"[GET_FILE_CONTENT] First item structure: {json.dumps(items[0], default=str, indent=2)}")
            add_file_task_to_file_processing_log(document_id=file_id, user_id=user_id, content="File found, processing content: " + str(items))
            items_sorted = sorted(items, key=lambda x: x.get('chunk_index', 0))

            filename = items_sorted[0].get('filename', 'Untitled')
            is_table = items_sorted[0].get('is_table', False)
            file_content_source = items_sorted[0].get('file_content_source', '')
            debug_print(f"[GET_FILE_CONTENT] Filename: {filename}, is_table: {is_table}, source: {file_content_source}")

            # Handle blob-stored tabular files (enhanced citations enabled)
            if file_content_source == 'blob':
                blob_container = items_sorted[0].get('blob_container', '')
                blob_path = items_sorted[0].get('blob_path', '')
                debug_print(f"[GET_FILE_CONTENT] Blob-stored file: container={blob_container}, path={blob_path}")

                if not blob_container or not blob_path:
                    return jsonify({'error': 'Blob storage reference is incomplete'}), 500

                try:
                    blob_service_client = CLIENTS.get("storage_account_office_docs_client")
                    if not blob_service_client:
                        return jsonify({'error': 'Blob storage client not available'}), 500

                    if linked_document is not None and SCREENING_FIELD in linked_document:
                        _, blob_data = read_available_document_bytes(linked_document, user_id=user_id, purpose="chat_file")
                    else:
                        assert_blob_available(blob_container, blob_path, user_id=user_id)
                        blob_client = blob_service_client.get_blob_client(container=blob_container, blob=blob_path)
                        blob_data = blob_client.download_blob().readall()
                        assert_blob_available(blob_container, blob_path, user_id=user_id)

                    # Convert to CSV using pandas for display
                    file_ext = os.path.splitext(filename)[1].lower()
                    if file_ext == '.csv':
                        import pandas
                        from functions_tabular_csv_query import read_tabular_csv
                        df = read_tabular_csv(io.BytesIO(blob_data))
                        combined_content = df.to_csv(index=False)
                    elif file_ext in ['.xlsx', '.xlsm']:
                        import pandas
                        df = pandas.read_excel(io.BytesIO(blob_data), engine='openpyxl')
                        combined_content = df.to_csv(index=False)
                    elif file_ext == '.xls':
                        import pandas
                        df = pandas.read_excel(io.BytesIO(blob_data), engine='xlrd')
                        combined_content = df.to_csv(index=False)
                    else:
                        combined_content = blob_data.decode('utf-8', errors='replace')

                    debug_print(f"[GET_FILE_CONTENT] Successfully read blob content, length: {len(combined_content)}")
                    return jsonify({
                        'file_content': combined_content,
                        'filename': filename,
                        'is_table': is_table,
                        'file_content_source': 'blob'
                    }), 200

                except Exception as blob_err:
                    debug_print(f"[GET_FILE_CONTENT] Error reading from blob: {blob_err}")
                    log_route_exception('get_file_content', blob_err)
                    return jsonify({'error': 'Error reading file from storage.'}), 500

            add_file_task_to_file_processing_log(document_id=file_id, user_id=user_id, content="Combining file content from chunks, filename: " + filename + ", is_table: " + str(is_table))
            combined_parts = []
            for idx, it in enumerate(items_sorted):
                fc = it.get('file_content', '')
                debug_print(f"[GET_FILE_CONTENT] Chunk {idx}: file_content type={type(fc).__name__}, len={len(fc) if hasattr(fc, '__len__') else 'N/A'}")

                if isinstance(fc, list):
                    debug_print(f"[GET_FILE_CONTENT] Processing list of {len(fc)} items")
                    # If file_content is a list of dicts, join their 'content' fields
                    text_chunks = []
                    for chunk_idx, chunk in enumerate(fc):
                        debug_print(f"[GET_FILE_CONTENT] List item {chunk_idx} type: {type(chunk).__name__}")
                        if isinstance(chunk, dict):
                            text_chunks.append(chunk.get('content', ''))
                        elif isinstance(chunk, str):
                            text_chunks.append(chunk)
                        else:
                            debug_print(f"[GET_FILE_CONTENT] Unexpected chunk type in list: {type(chunk).__name__}")
                    combined_parts.append("\n".join(text_chunks))
                elif isinstance(fc, str):
                    debug_print(f"[GET_FILE_CONTENT] Processing string content")
                    # If it's already a string, just append
                    combined_parts.append(fc)
                else:
                    # If it's neither a list nor a string, handle as needed (e.g., skip or log)
                    debug_print(f"[GET_FILE_CONTENT] WARNING: Unexpected file_content type: {type(fc).__name__}, value: {fc}")

            combined_content = "\n".join(combined_parts)
            debug_print(f"[GET_FILE_CONTENT] Combined content length: {len(combined_content)}")

            if not combined_content:
                add_file_task_to_file_processing_log(document_id=file_id, user_id=user_id, content="Combined file content is empty")
                debug_print(f"[GET_FILE_CONTENT] ERROR: Combined content is empty")
                return jsonify({'error': 'File content not found'}), 404

            debug_print(f"[GET_FILE_CONTENT] Successfully returning file content")
            return jsonify({
                'file_content': combined_content,
                'filename': filename,
                'is_table': is_table
            }), 200

        except Exception as e:
            debug_print(f"[GET_FILE_CONTENT] EXCEPTION: {str(e)}")
            debug_print(f"[GET_FILE_CONTENT] Traceback: {traceback.format_exc()}")
            add_file_task_to_file_processing_log(document_id=file_id, user_id=user_id, content="Error retrieving file content: " + str(e))
            log_route_exception('get_file_content', e)
            return jsonify({'error': 'Error retrieving file content.'}), 500
    
    @bp.route('/api/documents/upload', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @file_upload_required
    @enabled_required("enable_user_workspace")
    @documents_ready_required
    def api_user_upload_document():
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        if 'file' not in request.files:
            return jsonify({'error': 'No file part in the request'}), 400 # Changed error message slightly

        files = request.files.getlist('file') # Handle multiple files potentially
        if not files or all(not f.filename for f in files):
             return jsonify({'error': 'No file selected or files have no name'}), 400

        processed_docs = []
        upload_errors = []

        for file in files:
            if not file.filename:
                upload_errors.append(f"Skipped a file with no name.")
                continue

            # --- CHANGE: Use original filename directly ---
            original_filename = file.filename
            # Keep secure_filename ONLY for creating the temporary file path suffix
            # to avoid issues with OS path characters, BUT DO NOT use its output elsewhere.
            safe_suffix_filename = secure_filename(original_filename)
            file_ext = os.path.splitext(safe_suffix_filename)[1].lower() # Get extension from safely-suffixed name for temp file

            # --- CHANGE: Validate using the original filename ---
            if not allowed_file(original_filename):
                upload_errors.append(f"File type not allowed for: {original_filename}")
                continue

            # --- Check extension existence from original filename ---
            if not os.path.splitext(original_filename)[1]:
                 upload_errors.append(f"Could not determine file extension for: {original_filename}")
                 continue

            # 1) Save the file temporarily
            parent_document_id = str(uuid.uuid4())
            temp_file_path = None # Initialize
            try:
                # The user can configure the app service to use azure storage for temp files,
                # Check if the 'sc-temp-files' folder exists, and if so, use it.
                # Otherwise, use the default system temp directory.
                sc_temp_files_dir = "/sc-temp-files" if os.path.exists("/sc-temp-files") else ""

                # Use NamedTemporaryFile for automatic cleanup, generate safe suffix
                with tempfile.NamedTemporaryFile(delete=False, suffix=file_ext, dir=sc_temp_files_dir) as tmp_file:
                    temp_file_path = tmp_file.name
                    file.save(tmp_file.name)
            except Exception as e:
                 log_route_exception('api_user_upload_document', e)
                 upload_errors.append(f"Failed to save temporary file for {original_filename}.")
                 if temp_file_path and os.path.exists(temp_file_path):
                     os.remove(temp_file_path) # Clean up if partially created
                 continue # Skip this file

            try:
                # 2) Create the Cosmos metadata with status="Queued"
                # --- CHANGE: Use original_filename for file_name ---
                create_document(
                    file_name=original_filename,
                    user_id=user_id,
                    document_id=parent_document_id,
                    num_file_chunks=0, # This likely gets updated later
                    status="Queued for processing",
                    source_file_path=temp_file_path,
                )

                # (Optional) set initial percentage
                update_document(
                    document_id=parent_document_id,
                    user_id=user_id,
                    percentage_complete=0
                )

                # 3) Now run heavy-lifting in a background thread
                # --- CHANGE: Pass original_filename ---
                prepare_document_upload(
                    document_id=parent_document_id,
                    user_id=user_id,
                    temp_file_path=temp_file_path,
                    original_filename=original_filename,
                )
                current_app.extensions['executor'].submit_stored(
                    parent_document_id, 
                    process_document_upload_background, 
                    document_id=parent_document_id, 
                    user_id=user_id, 
                    temp_file_path=temp_file_path, 
                    original_filename=original_filename
                )

                processed_docs.append({'document_id': parent_document_id, 'filename': original_filename})
                
                # Log document upload activity
                try:
                    # Get file size from the original file object before it's processed
                    file_size = 0
                    try:
                        file.seek(0, 2)  # Seek to end
                        file_size = file.tell()
                        file.seek(0)  # Reset to beginning
                    except Exception as ex:
                        file_size = 0
                        
                    log_document_upload(
                        user_id=user_id,
                        container_type='personal',
                        document_id=parent_document_id,
                        file_size=file_size,
                        file_type=file_ext
                    )
                except Exception as log_error:
                    # Don't let activity logging errors interrupt upload flow
                    debug_print(f"Activity logging error for document upload: {log_error}")

            except Exception as e:
                log_event(
                    "[CONTENT_SCREENING] Workspace upload preparation or queueing failed.",
                    extra={"document_id": parent_document_id, "scope": "personal", "exception_type": type(e).__name__},
                    level=logging.ERROR,
                )
                message = e.public_message if isinstance(e, ScreeningError) else "Unable to prepare or queue this upload."
                upload_errors.append(f"Upload failed for {original_filename}: {message}")
                # Clean up temp file if queuing failed after saving
                if temp_file_path and os.path.exists(temp_file_path):
                    os.remove(temp_file_path)

        # 4) Return immediately to the user with doc IDs and any errors
        response_status = 200 if processed_docs and not upload_errors else 207 # Multi-Status if partial success/errors
        if not processed_docs and upload_errors: response_status = 400 # Bad Request if all failed

        # Invalidate search cache for this user since documents were added
        if processed_docs:
            invalidate_personal_search_cache(user_id)

        # NOTE: For workspace uploads, we do NOT create conversations or chat messages.
        # Files uploaded to workspaces are for document storage/management, not for immediate chat interaction.
        # Users can later search these documents in chat if needed.

        return jsonify({
            'message': f'Processed {len(processed_docs)} file(s). Check status periodically.',
            'document_ids': [doc['document_id'] for doc in processed_docs],
            'processed_filenames': [doc['filename'] for doc in processed_docs],
            'errors': upload_errors
        }), response_status


    @bp.route('/api/documents', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_user_workspace")
    def api_get_user_documents():
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        # --- 1) Read pagination and filter parameters ---
        page = request.args.get('page', default=1, type=int)
        page_size = request.args.get('page_size', default=10, type=int)
        search_term = request.args.get('search', default=None, type=str)
        classification_filter = request.args.get('classification', default=None, type=str)
        author_filter = request.args.get('author', default=None, type=str)
        keywords_filter = request.args.get('keywords', default=None, type=str)
        abstract_filter = request.args.get('abstract', default=None, type=str)
        tags_filter = request.args.get('tags', default=None, type=str)  # Comma-separated tags
        # Which of the workspace's standing views to narrow to. These describe the *state* of
        # a document rather than its content, so unlike the filters above they cannot be
        # expressed in the Cosmos query -- processing state and tag emptiness are derived, and
        # ownership is only known once the caller is compared against each document.
        place_filter = str(request.args.get('place', default='', type=str) or '').strip().lower()
        if place_filter not in DOCUMENT_PLACE_FILTERS:
            place_filter = 'all'
        sort_by = request.args.get('sort_by', default='_ts', type=str)
        sort_order = request.args.get('sort_order', default='desc', type=str)

        # Ensure page and page_size are positive
        if page < 1: page = 1
        if page_size < 1: page_size = 10

        # Validate sort parameters against the shared allow-list, which also decides
        # whether the field is compared as a number or as text.
        if sort_by not in ALLOWED_DOCUMENT_SORT_FIELDS:
            sort_by = DEFAULT_DOCUMENT_SORT_FIELD
        sort_order = sort_order.upper() if sort_order.lower() in ('asc', 'desc') else 'DESC'
        # Limit page size to prevent abuse? (Optional)
        # page_size = min(page_size, 100)

        # --- 2) Build dynamic WHERE clause and parameters ---
        # Include documents owned by user OR shared with user via shared_user_ids
        query_conditions = ["(c.user_id = @user_id OR ARRAY_CONTAINS(c.shared_user_ids, @user_id))"]
        query_params = [{"name": "@user_id", "value": user_id}]
        param_count = 0 # To generate unique parameter names

        # Add user_id prefix for shared_user_ids with status
        user_id_prefix = f"{user_id},"
        query_params.append({"name": "@user_id_prefix", "value": user_id_prefix})
        shadow_tags_filter = []

        # Replace the main ownership/shared condition
        query_conditions[0] = (
            "(c.user_id = @user_id "
            "OR ARRAY_CONTAINS(c.shared_user_ids, @user_id) "
            "OR EXISTS(SELECT VALUE s FROM s IN c.shared_user_ids WHERE STARTSWITH(s, @user_id_prefix)))"
        )
        # General Search (File Name / Title)
        if search_term:
            param_name = f"@search_term_{param_count}"
            # Case-insensitive search using LOWER and CONTAINS
            query_conditions.append(f"(CONTAINS(LOWER(c.file_name ?? ''), LOWER({param_name})) OR CONTAINS(LOWER(c.title ?? ''), LOWER({param_name})))")
            query_params.append({"name": param_name, "value": search_term})
            param_count += 1

        # Classification Filter
        if classification_filter:
            param_name = f"@classification_{param_count}"
            if classification_filter.lower() == 'none':
                # Filter for documents where classification is null, undefined, empty string, or the literal "None"
                query_conditions.append(f"(NOT IS_DEFINED(c.document_classification) OR c.document_classification = null OR c.document_classification = '' OR LOWER(c.document_classification) = 'none')")
                # No parameter needed for this specific condition
            else:
                query_conditions.append(f"c.document_classification = {param_name}")
                query_params.append({"name": param_name, "value": classification_filter})
                param_count += 1

        # Author Filter (Assuming 'authors' is an array of strings)
        if author_filter:
            param_name = f"@author_{param_count}"
            # Use ARRAY_CONTAINS for searching within the authors array (case-insensitive)
            # Note: This checks if the array *contains* the exact author string.
            # Case-insensitive substring match for any author
            query_conditions.append(f"EXISTS(SELECT VALUE a FROM a IN c.authors WHERE CONTAINS(LOWER(a), LOWER({param_name})))")
            query_params.append({"name": param_name, "value": author_filter})
            param_count += 1

        # Keywords Filter (Assuming 'keywords' is an array of strings)
        if keywords_filter:
            param_name = f"@keywords_{param_count}"
            # Case-insensitive substring match for any keyword
            query_conditions.append(f"EXISTS(SELECT VALUE k FROM k IN c.keywords WHERE CONTAINS(LOWER(k), LOWER({param_name})))")
            query_params.append({"name": param_name, "value": keywords_filter})
            param_count += 1

        # Abstract Filter
        if abstract_filter:
            param_name = f"@abstract_{param_count}"
            # Case-insensitive search using LOWER and CONTAINS
            query_conditions.append(f"CONTAINS(LOWER(c.abstract ?? ''), LOWER({param_name}))")
            query_params.append({"name": param_name, "value": abstract_filter})
            param_count += 1
        
        # Tags Filter (comma-separated, AND logic - document must have all specified tags)
        if tags_filter:
            from functions_document_tag_filters import sanitize_tags_for_filter
            tags_list = sanitize_tags_for_filter(tags_filter)

            if tags_list:
                shadow_tags_filter = tags_list
                # Each tag must exist in the document's tags array
                for idx, tag in enumerate(tags_list):
                    param_name = f"@tag_{param_count}_{idx}"
                    query_conditions.append(f"ARRAY_CONTAINS(c.tags, {param_name})")
                    query_params.append({"name": param_name, "value": tag})
                param_count += len(tags_list)

        # Origin filters (workflow, run, or conversation) are checked against what this user may
        # open, then appended as parameterized conditions inside the same ownership scope.
        try:
            origin_filter = origin_list_filter(user_id, request.args)
        except DocumentOriginFilterError as filter_error:
            return jsonify({'error': filter_error.public_message}), filter_error.status_code
        if origin_filter is not None:
            query_conditions.extend(origin_filter[0])
            query_params.extend(origin_filter[1])

        # Combine conditions into the WHERE clause
        where_clause = " AND ".join(query_conditions)
        shadow_filters = {
            'search': search_term,
            'classification': classification_filter,
            'classification_none_matches_literal': True,
            'author': author_filter,
            'keywords': keywords_filter,
            'abstract': abstract_filter,
            'tags': shadow_tags_filter,
            'array_match_mode': 'contains',
        }
        used_document_access_index = False

        # --- 3) Query matching documents, then collapse to current revisions before paginating ---
        try:
            offset = (page - 1) * page_size
            data_query_str = f"""
                SELECT *
                FROM c
                WHERE {where_clause}
            """
            # The document access index holds no origin fields, so origin-filtered lists read the
            # source container directly and skip shadow validation against the unfiltered index.
            if origin_filter is None:
                index_read_result = query_document_access_index_documents(
                    source_scope=DOCUMENT_ACCESS_SCOPE_PERSONAL,
                    user_id=user_id,
                    filters=shadow_filters,
                )
            else:
                index_read_result = {'success': False}

            if index_read_result.get('success'):
                used_document_access_index = True
                current_docs = sort_documents(
                    index_read_result.get('documents', []),
                    sort_by=sort_by,
                    sort_order=sort_order,
                )
                if is_document_access_shadow_validation_enabled():
                    try:
                        matching_docs, source_query_metrics = query_items_with_cosmos_diagnostics(
                            cosmos_user_documents_container,
                            diagnostics_label='source_documents',
                            query=data_query_str,
                            parameters=query_params,
                            enable_cross_partition_query=True
                        )
                        source_current_docs = sort_documents(
                            select_current_documents(matching_docs),
                            sort_by=sort_by,
                            sort_order=sort_order,
                        )
                        validate_document_access_index_shadow(
                            source_current_docs,
                            source_scope=DOCUMENT_ACCESS_SCOPE_PERSONAL,
                            user_id=user_id,
                            filters=shadow_filters,
                            source_query_metrics=source_query_metrics,
                            context='api_get_user_documents',
                        )
                    except Exception as shadow_error:
                        log_event(
                            '[DOCUMENT_ACCESS_INDEX] Shadow validation source query failed after DAI read succeeded.',
                            extra={'source_scope': DOCUMENT_ACCESS_SCOPE_PERSONAL, 'error': str(shadow_error)},
                            level=logging.WARNING,
                            exceptionTraceback=True,
                        )
            else:
                matching_docs, source_query_metrics = query_items_with_cosmos_diagnostics(
                    cosmos_user_documents_container,
                    diagnostics_label='source_documents',
                    collect_diagnostics=origin_filter is None and is_document_access_shadow_validation_enabled(),
                    query=data_query_str,
                    parameters=query_params,
                    enable_cross_partition_query=True
                )

                current_docs = sort_documents(
                    select_current_documents(matching_docs),
                    sort_by=sort_by,
                    sort_order=sort_order,
                )
                if origin_filter is None:
                    validate_document_access_index_shadow(
                        current_docs,
                        source_scope=DOCUMENT_ACCESS_SCOPE_PERSONAL,
                        user_id=user_id,
                        filters=shadow_filters,
                        source_query_metrics=source_query_metrics,
                        context='api_get_user_documents',
                    )
            # Narrow to the requested standing view before counting, so the total the client
            # paginates against describes the view it is actually looking at.
            current_docs = filter_documents_by_place(current_docs, place_filter, user_id)
            current_docs = without_saved_items_if_asked(current_docs, request.args)
            total_count = len(current_docs)
            docs = current_docs[offset:offset + page_size]

            # Add shared_approval_status and owner_id for each doc
            for doc in docs:
                doc["owner_id"] = doc.get("user_id")  # Always set owner_id to the original user_id
                if doc.get("user_id") == user_id:
                    doc["shared_approval_status"] = "owner"
                else:
                    status = None
                    for entry in doc.get("shared_user_ids", []):
                        if entry.startswith(f"{user_id},"):
                            status = entry.split(",", 1)[1]
                            break
                    doc["shared_approval_status"] = status or "none"
        except Exception as e:
            debug_print(f"Error executing data query: {e}")
            log_route_exception('api_get_user_documents', e)
            return jsonify({"error": "Error fetching documents."}), 500

        
        # --- new: do we have any legacy documents? ---
        legacy_count = 0
        if used_document_access_index:
            legacy_count_result = query_document_access_index_legacy_count(
                source_scope=DOCUMENT_ACCESS_SCOPE_PERSONAL,
                user_id=user_id,
            )
            if legacy_count_result.get('success'):
                legacy_count = legacy_count_result.get('legacy_count', 0)
        else:
            try:
                legacy_q = """
                    SELECT VALUE COUNT(1)
                    FROM c
                    WHERE c.user_id = @user_id
                        AND NOT IS_DEFINED(c.percentage_complete)
                """
                legacy_docs = list(
                    cosmos_user_documents_container.query_items(
                        query=legacy_q,
                        parameters=[{"name":"@user_id","value":user_id}],
                        enable_cross_partition_query=True
                    )
                )
                legacy_count = legacy_docs[0] if legacy_docs else 0
            except Exception as e:
                debug_print(f"Error executing legacy query: {e}")

        # --- 5) Return results ---
        file_downloads_enabled = is_personal_workspace_file_download_enabled(get_settings())
        return jsonify({
            "documents": docs,
            "page": page,
            "page_size": page_size,
            "total_count": total_count,
            "file_downloads_enabled": file_downloads_enabled,
            "needs_legacy_update_check": legacy_count > 0
        }), 200

    @bp.route('/api/documents/<document_id>', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_user_workspace")
    def api_get_user_document(document_id):
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401
        
        return get_document(
            user_id,
            document_id,
            origin_summary_reader=(
                remember_document_origin_summary if summary_requested(request.args) else None
            ),
        )

    @bp.route('/api/documents/<document_id>/versions', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_user_workspace")
    def api_get_user_document_versions(document_id):
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        versions = get_document_versions(user_id=user_id, document_id=document_id)
        if not versions:
            return jsonify({'error': 'Document versions not found'}), 404

        return jsonify({
            'document_id': document_id,
            'revision_family_id': versions[0].get('revision_family_id'),
            'versions': versions,
        }), 200

    @bp.route('/api/documents/<document_id>/usage', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_user_workspace")
    def api_get_user_document_usage(document_id):
        """Return the conversations that used this document and that the caller can open."""
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        if get_document_record(user_id, document_id) is None:
            return jsonify({'error': 'Document not found'}), 404
        # Older versions of a shared document may not be shared with this reader.
        document_ids = [document_id, *(
            version['id'] for version in get_document_versions(user_id=user_id, document_id=document_id)
            if version['id'] != document_id and get_document_record(user_id, version['id']) is not None
        )]
        return jsonify({
            'document_id': document_id,
            'usage': list_document_usage(user_id, document_ids),
        }), 200

    @bp.route('/api/documents/<document_id>/download', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_user_workspace")
    def api_download_user_document(document_id):
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401
        if not is_personal_workspace_file_download_enabled(get_settings()):
            return jsonify({'error': 'File downloads are disabled for personal workspaces'}), 403

        document_record = get_document_record(user_id=user_id, document_id=document_id)
        if not document_record:
            return jsonify({'error': 'Document not found or access denied'}), 404

        try:
            return build_document_download_response(document_record, user_id=user_id)
        except FileNotFoundError as exc:
            return jsonify({'error': str(exc)}), 404
        except Exception as exc:
            log_event(
                '[DOCUMENT_DOWNLOAD] Failed personal document download',
                {'document_id': document_id, 'error': str(exc)},
                debug_only=True,
            )
            return jsonify({'error': 'Unable to download document'}), 500

    @bp.route('/api/documents/download', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_user_workspace")
    def api_download_user_documents():
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401
        if not is_personal_workspace_file_download_enabled(get_settings()):
            return jsonify({'error': 'File downloads are disabled for personal workspaces'}), 403

        data = request.get_json(silent=True) or {}
        document_ids = data.get('document_ids') or []
        if not isinstance(document_ids, list):
            return jsonify({'error': 'document_ids must be a list'}), 400

        documents = []
        seen_ids = set()
        for document_id_value in document_ids:
            normalized_document_id = str(document_id_value or '').strip()
            if not normalized_document_id or normalized_document_id in seen_ids:
                continue
            seen_ids.add(normalized_document_id)
            document_record = get_document_record(user_id=user_id, document_id=normalized_document_id)
            if not document_record:
                return jsonify({'error': f'Document not found or access denied: {normalized_document_id}'}), 404
            documents.append(document_record)

        if not documents:
            return jsonify({'error': 'No documents selected'}), 400
        if len(documents) == 1:
            try:
                return build_document_download_response(documents[0], user_id=user_id)
            except FileNotFoundError as exc:
                return jsonify({'error': str(exc)}), 404

        try:
            return build_documents_zip_download_response(
                documents,
                'personal_documents.zip',
                user_id=user_id,
            )
        except FileNotFoundError as exc:
            return jsonify({'error': str(exc)}), 404
        except Exception as exc:
            log_event(
                '[DOCUMENT_DOWNLOAD] Failed personal document ZIP download',
                {'document_count': len(documents), 'error': str(exc)},
                debug_only=True,
            )
            return jsonify({'error': 'Unable to download selected documents'}), 500

    @bp.route('/api/documents/<document_id>', methods=['PATCH'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_user_workspace")
    def api_patch_user_document(document_id):
        """
        Update metadata fields (title, abstract, keywords, etc.) for a user document.
        """
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        data = request.get_json() or {}  # new metadata values from the client

        # Track which fields were updated
        updated_fields = {}
        document_updates = {}

        try:
            # Update allowed fields
            # You can decide which fields can be updated from the client
            if 'title' in data:
                document_updates['title'] = data['title']
                updated_fields['title'] = data['title']
            if 'abstract' in data:
                document_updates['abstract'] = data['abstract']
                updated_fields['abstract'] = data['abstract']
            if 'keywords' in data:
                # Expect a list or a comma-delimited string
                if isinstance(data['keywords'], list):
                    document_updates['keywords'] = data['keywords']
                    updated_fields['keywords'] = data['keywords']
                else:
                    # if client sends a comma-separated string of keywords
                    keywords_list = [kw.strip() for kw in data['keywords'].split(',')]
                    document_updates['keywords'] = keywords_list
                    updated_fields['keywords'] = keywords_list
            if 'publication_date' in data:
                document_updates['publication_date'] = data['publication_date']
                updated_fields['publication_date'] = data['publication_date']
            if 'document_classification' in data:
                document_updates['document_classification'] = data['document_classification']
                updated_fields['document_classification'] = data['document_classification']
            # Add authors if you want to allow editing that
            if 'authors' in data:
                # if you want a list, or just store a string
                # here is one approach:
                if isinstance(data['authors'], list):
                    document_updates['authors'] = data['authors']
                    updated_fields['authors'] = data['authors']
                else:
                    authors_list = [data['authors']]
                    document_updates['authors'] = authors_list
                    updated_fields['authors'] = authors_list

            # Handle tags with validation; chunk and blob propagation runs in the background sync
            if 'tags' in data:
                from functions_documents import validate_tags, get_or_create_tag_definition

                # Validate and normalize tags
                tags_input = data['tags'] if isinstance(data['tags'], list) else []
                is_valid, error_msg, normalized_tags = validate_tags(tags_input)

                if not is_valid:
                    return jsonify({'error': error_msg}), 400

                # Ensure tag definitions exist for new tags
                for tag in normalized_tags:
                    get_or_create_tag_definition(user_id, tag, workspace_type='personal')

                # Update document with normalized tags
                document_updates['tags'] = normalized_tags
                updated_fields['tags'] = normalized_tags

            # Save every change in one update; search chunks are synced in the background
            update_result = {}
            if document_updates:
                update_result = update_document(
                    document_id=document_id,
                    user_id=user_id,
                    **document_updates,
                ) or {}

            # Log the metadata update transaction if any fields were updated
            if updated_fields:
                # Get document details for logging
                doc_response = get_document(user_id, document_id)
                doc = None
                if isinstance(doc_response, tuple):
                    resp, status_code = doc_response
                    if status_code == 200 and hasattr(resp, 'get_json'):
                        doc = resp.get_json()
                elif hasattr(doc_response, 'get_json'):
                    doc = doc_response.get_json()
                else:
                    doc = doc_response

                if doc and isinstance(doc, dict):
                    log_document_metadata_update_transaction(
                        user_id=user_id,
                        document_id=document_id,
                        workspace_type='personal',
                        file_name=doc.get('file_name', 'Unknown'),
                        updated_fields=updated_fields,
                        file_type=doc.get('file_type')
                    )

            response_payload = {'message': 'Document metadata updated successfully'}
            if isinstance(update_result, dict) and update_result.get('search_sync'):
                response_payload['search_sync'] = update_result['search_sync']

            return jsonify(response_payload), 200
        except exceptions.CosmosResourceNotFoundError:
            return jsonify({'error': 'Document not found or access denied'}), 404
        except ArtifactOperationError as refusal:
            return jsonify({'error': refusal.public_message, 'error_code': refusal.code}), refusal.status_code
        except Exception as e:
            log_event(
                '[DOCUMENT_METADATA] Failed to update personal document metadata',
                {'document_id': document_id, 'error_type': type(e).__name__},
                level=logging.ERROR,
            )
            return jsonify({'error': 'Unable to update document metadata'}), 500

    @bp.route('/api/documents/<document_id>', methods=['DELETE'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_user_workspace")
    def api_delete_user_document(document_id):
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        delete_mode = request.args.get('delete_mode', 'all_versions')
        if delete_mode not in {'all_versions', 'current_only'}:
            return jsonify({'error': 'Invalid delete mode'}), 400
        conversation_linked_delete_confirmed = request.args.get('conversation_linked_delete_confirmed') == 'true'
        document_record = _load_personal_document_for_delete(user_id, document_id)
        if not document_record:
            return jsonify({'error': 'Document not found or access denied'}), 404

        file_sync_delete_action = request.args.get('file_sync_delete_action')
        delete_guard = _personal_document_delete_guard(
            document_record,
            document_id,
            user_id,
            conversation_linked_delete_confirmed=conversation_linked_delete_confirmed,
            file_sync_delete_action=file_sync_delete_action,
        )
        if delete_guard:
            return jsonify(delete_guard), 409
        
        try:
            apply_synced_document_delete_action(
                FILE_SYNC_SCOPE_PERSONAL,
                document_id,
                user_id,
                file_sync_delete_action,
            )
            delete_result = delete_document_revision(user_id, document_id, delete_mode=delete_mode)
            
            # Invalidate search cache since document was deleted
            invalidate_personal_search_cache(user_id)
            
            return jsonify({
                'message': 'Document deleted successfully',
                **delete_result,
            }), 200
        except ArtifactOperationError as refusal:
            return jsonify({'error': refusal.public_message, 'error_code': refusal.code}), refusal.status_code
        except Exception as e:
            log_route_exception('api_delete_user_document', e)
            return jsonify({'error': 'Error deleting document.'}), 500

    @bp.route('/api/documents/bulk-delete', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_user_workspace")
    def api_bulk_delete_user_documents():
        """Delete several documents in one request.

        Request body:
        {
            "document_ids": ["doc1", "doc2", ...],
            "delete_mode": "all_versions" | "current_only",
            "conversation_linked_delete_confirmed": false,
            "file_sync_delete_action": null
        }

        Reports per document instead of failing the batch, because the two delete guards
        apply to individual documents: one document uploaded through chat would otherwise
        block the deletion of everything selected alongside it. A guarded document comes back
        in ``errors`` carrying the same payload the single delete answers 409 with, so the
        client can ask about exactly those documents and resubmit them with the confirmation.
        """
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        data = request.get_json(silent=True) or {}
        document_ids = data.get('document_ids')
        if not isinstance(document_ids, list) or not document_ids:
            return jsonify({'error': 'document_ids must be a non-empty array'}), 400

        delete_mode = data.get('delete_mode', 'all_versions')
        if delete_mode not in {'all_versions', 'current_only'}:
            return jsonify({'error': 'Invalid delete mode'}), 400

        conversation_linked_delete_confirmed = bool(
            data.get('conversation_linked_delete_confirmed')
        )
        file_sync_delete_action = data.get('file_sync_delete_action')

        deleted = []
        errors = []
        seen_document_ids = set()

        for raw_document_id in document_ids:
            document_id = str(raw_document_id or '').strip()
            if not document_id or document_id in seen_document_ids:
                continue
            seen_document_ids.add(document_id)

            document_record = _load_personal_document_for_delete(user_id, document_id)
            if not document_record:
                errors.append({
                    'document_id': document_id,
                    'error': 'document_not_found',
                    'message': 'Document not found or access denied',
                    'needs_confirmation': False,
                })
                continue

            delete_guard = _personal_document_delete_guard(
                document_record,
                document_id,
                user_id,
                conversation_linked_delete_confirmed=conversation_linked_delete_confirmed,
                file_sync_delete_action=file_sync_delete_action,
            )
            if delete_guard:
                errors.append({
                    'document_id': document_id,
                    'needs_confirmation': True,
                    **delete_guard,
                })
                continue

            try:
                apply_synced_document_delete_action(
                    FILE_SYNC_SCOPE_PERSONAL,
                    document_id,
                    user_id,
                    file_sync_delete_action,
                )
                delete_result = delete_document_revision(
                    user_id, document_id, delete_mode=delete_mode
                )
                deleted.append({
                    'document_id': document_id,
                    **(delete_result or {}),
                })
            except ArtifactOperationError as refusal:
                errors.append({
                    'document_id': document_id,
                    'error': refusal.code,
                    'message': refusal.public_message,
                    'needs_confirmation': False,
                })
            except Exception as delete_error:
                log_route_exception('api_bulk_delete_user_documents', delete_error, extra={'document_id': document_id})
                errors.append({
                    'document_id': document_id,
                    'error': 'document_delete_failed',
                    'message': 'This document could not be deleted.',
                    'needs_confirmation': False,
                })

        # Once for the batch rather than per document: the cache is keyed by user, so
        # invalidating it inside the loop would repeat identical work for every document.
        if deleted:
            invalidate_personal_search_cache(user_id)

        return jsonify({
            'message': f'Deleted {len(deleted)} of {len(seen_document_ids)} documents',
            'deleted': deleted,
            'errors': errors,
            'deleted_count': len(deleted),
            'error_count': len(errors),
        }), 200

    @bp.route('/api/documents/facets', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_user_workspace")
    def api_get_user_document_facets():
        """Counts describing the caller's whole document workspace.

        Deliberately unfiltered. These counts drive a navigation rail, and a rail whose
        entries re-count themselves against the current filter would collapse to zeroes the
        moment a user selected anything in it.
        """
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        try:
            documents = _load_accessible_personal_documents(user_id)
        except Exception as facet_error:
            log_event(
                f"[DOCUMENT_FACETS] Failed to load documents for facets: {facet_error}",
                extra={'user_id': user_id},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Error building document facets'}), 500

        return jsonify(build_personal_document_facets(documents, user_id)), 200

    @bp.route('/api/documents/<document_id>/extract_metadata', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_user_workspace")
    def api_extract_user_metadata(document_id):
        """
        POST /api/documents/<document_id>/extract_metadata
        Queues a background job that calls extract_document_metadata() 
        and updates the document in Cosmos DB with the new metadata.
        """
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        settings = get_settings()
        if not settings.get('enable_extract_meta_data'):
            return jsonify({'error': 'Metadata extraction not enabled'}), 403

        # Queue the background task and store with tracking key
        current_app.extensions['executor'].submit_stored(
            f"{document_id}_metadata", 
            process_metadata_extraction_background, 
            document_id=document_id, 
            user_id=user_id
        )

        # Return an immediate response to the user
        return jsonify({
            'message': 'Metadata extraction has been queued. Check document status periodically.',
            'document_id': document_id
        }), 200

    @bp.route('/api/documents/extract_metadata', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_user_workspace")
    def api_extract_user_metadata_batch():
        """
        POST /api/documents/extract_metadata
        Queues background metadata extraction jobs for selected user documents.
        """
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        settings = get_settings()
        if not settings.get('enable_extract_meta_data'):
            return jsonify({'error': 'Metadata extraction not enabled'}), 403

        payload = request.get_json(silent=True) or {}
        document_ids = payload.get('document_ids')
        if not isinstance(document_ids, list):
            document_id = payload.get('document_id')
            document_ids = [document_id] if document_id else []
        document_ids = list(dict.fromkeys(
            str(document_id).strip()
            for document_id in document_ids
            if str(document_id or '').strip()
        ))
        if not document_ids:
            return jsonify({'error': 'At least one document ID is required.'}), 400

        queued = []
        errors = []
        for document_id in document_ids:
            try:
                document_item = get_document_metadata(document_id=document_id, user_id=user_id)
                if not document_item:
                    errors.append({'document_id': document_id, 'error': 'Document not found.'})
                    continue
                if document_item.get('user_id') != user_id:
                    errors.append({'document_id': document_id, 'error': 'Only the document owner can extract metadata for this document.'})
                    continue

                current_app.extensions['executor'].submit_stored(
                    f"{document_id}_metadata",
                    process_metadata_extraction_background,
                    document_id=document_id,
                    user_id=user_id
                )
                queued.append({'document_id': document_id})
            except Exception as e:
                log_route_exception('api_extract_user_metadata_batch', e, extra={'document_id': document_id})
                errors.append({'document_id': document_id, 'error': 'Metadata extraction could not be queued for this document.'})

        if queued:
            invalidate_personal_search_cache(user_id)

        status_code = 202 if queued and not errors else (207 if queued else 400)
        return jsonify({
            'message': f'Queued {len(queued)} document(s) for metadata extraction.',
            'queued': queued,
            'errors': errors,
        }), status_code

    @bp.route('/api/documents/reprocess_extraction', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_user_workspace")
    def api_reprocess_document_extraction():
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        payload = request.get_json(silent=True) or {}
        raw_mode = str(payload.get('extraction_mode') or payload.get('target_extraction_mode') or '').strip().lower()
        if raw_mode not in DOCUMENT_INTELLIGENCE_MANUAL_EXTRACTION_MODES:
            return jsonify({'error': 'Extraction mode must be Standard or Enhanced.'}), 400
        target_mode = normalize_document_intelligence_manual_extraction_mode(raw_mode)
        if target_mode == 'layout' and not is_enhanced_extraction_enabled(get_settings()):
            return jsonify({'error': 'Enhanced extraction is disabled. Enable it in Admin Settings first.'}), 400

        document_ids = payload.get('document_ids')
        if not isinstance(document_ids, list):
            document_id = payload.get('document_id')
            document_ids = [document_id] if document_id else []
        document_ids = [str(document_id).strip() for document_id in document_ids if str(document_id or '').strip()]
        if not document_ids:
            return jsonify({'error': 'At least one document ID is required.'}), 400

        queued = []
        errors = []
        for document_id in document_ids:
            try:
                document_item = get_document_metadata(document_id=document_id, user_id=user_id)
                if not document_item:
                    errors.append({'document_id': document_id, 'error': 'Document not found.'})
                    continue
                if document_item.get('user_id') != user_id:
                    errors.append({'document_id': document_id, 'error': 'Only the document owner can change extraction for this PDF.'})
                    continue

                is_valid, validation_message = validate_document_reprocess_source(document_item, user_id=user_id)
                if not is_valid:
                    errors.append({'document_id': document_id, 'error': validation_message})
                    continue

                current_app.extensions['executor'].submit_stored(
                    f"{document_id}_di_reprocess_{target_mode}",
                    process_document_reprocess_extraction_background,
                    document_id=document_id,
                    user_id=user_id,
                    target_extraction_mode=target_mode,
                )
                queued.append({'document_id': document_id, 'extraction_mode': target_mode})
            except Exception as e:
                log_route_exception('api_reprocess_document_extraction', e, extra={'document_id': document_id})
                errors.append({'document_id': document_id, 'error': 'Reprocessing could not be queued for this document.'})

        if queued:
            invalidate_personal_search_cache(user_id)

        status_code = 202 if queued and not errors else (207 if queued else 400)
        target_mode_label = "Enhanced" if target_mode == "layout" else "Standard"
        return jsonify({
            'message': f'Queued {len(queued)} document(s) to extract again with {target_mode_label}.',
            'queued': queued,
            'errors': errors,
        }), status_code

    @bp.route("/api/get_citation", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def get_citation():
        data = request.get_json(silent=True) or {}
        user_id = get_current_user_id()
        citation_id = data.get("citation_id")
        document_id = data.get("document_id")
        page_number = data.get("page_number")
        chunk_id = data.get("chunk_id")

        if not user_id:
            return jsonify({"error": "User not authenticated"}), 401
                
        if not citation_id:
            return jsonify({"error": "Missing citation_id"}), 400

        if data.get("native_evidence") is not None or (
            isinstance(citation_id, str) and ":native-comments:" in citation_id
        ):
            if not data.get("native_evidence") or not document_id or not data.get("conversation_id"):
                return jsonify({"error": "Retained native citation evidence is unavailable."}), 404
            try:
                reference = ResultRef.from_dict(data["native_evidence"])
                if (
                    reference.producer.user_id != user_id
                    or reference.producer.conversation_id != data["conversation_id"]
                ):
                    return jsonify({"error": "Unauthorized access to citation"}), 403
                # Bootstrap depends on initialized config; load only for native citation reads.
                from functions_orchestration_bootstrap import build_orchestration_services

                services = build_orchestration_services(user_id, data["conversation_id"])
                response = read_native_citation_evidence(
                    services.results, reference, citation_id=citation_id, document_id=document_id,
                )
                return jsonify(response), 200
            except ResultContractError:
                return jsonify({"error": "Invalid native citation reference."}), 400
            except (WorkflowResultIntegrityError, ResourceNotFoundError):
                return jsonify({"error": "Retained native citation evidence is unavailable."}), 404
            except ScreeningError as error:
                return jsonify({"error": error.public_message, "error_code": error.code}), error.status_code
            except (ResultUnavailableError, PermissionError):
                return jsonify({"error": "The cited workbook or retained evidence is no longer available."}), 403
            except Exception as error:
                log_event("[CITATION] Native citation lookup failed.", extra={"error_type": type(error).__name__}, level=logging.WARNING)
                return jsonify({"error": "Unable to load retained native citation evidence."}), 500

        def build_citation_response(chunk):
            return jsonify({
                "cited_text": chunk.get("chunk_text", ""),
                "file_name": chunk.get("file_name", ""),
                "page_number": chunk.get("chunk_sequence", 0)
            }), 200

        def get_citation_for_scope(search_client, scope_name):
            chunk = _resolve_citation_chunk(
                search_client,
                citation_id,
                document_id=document_id,
                page_number=page_number,
                chunk_id=chunk_id,
            )
            if not chunk:
                return None

            resolved_document_id = _extract_citation_document_id(chunk, citation_id)
            accessible_document = _find_accessible_citation_document(user_id, resolved_document_id, scope_name)

            if not accessible_document:
                return jsonify({"error": "Unauthorized access to citation"}), 403

            fresh_document = assert_document_available(
                {"document_id": resolved_document_id, "version": chunk.get("version")},
                user_id=user_id, purpose="citation",
            )
            chunk = assert_document_chunks_available([chunk], fresh_document, user_id=user_id)[0]
            return build_citation_response(chunk)

        for scope_name, client_key in (
            ('personal', 'search_client_user'),
            ('group', 'search_client_group'),
            ('public', 'search_client_public'),
        ):
            search_client = CLIENTS.get(client_key)
            if not search_client:
                continue

            try:
                citation_response = get_citation_for_scope(search_client, scope_name)
            except ScreeningError as error:
                return jsonify({"error": error.public_message, "error_code": error.code}), error.status_code
            except ResourceNotFoundError:
                continue
            except Exception as e:
                log_event("[CITATION] Citation lookup failed.", extra={"error_type": type(e).__name__}, level=logging.WARNING)
                return jsonify({"error": "Unable to load the cited passage."}), 500

            if citation_response:
                return citation_response

        return jsonify({"error": "Citation not found in user, group, or public docs"}), 404
        
    @bp.route('/api/documents/upgrade_legacy', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_user_workspace")
    def api_upgrade_legacy_user_documents():
        user_id = get_current_user_id()
        # returns how many docs were updated
        count = upgrade_legacy_documents(user_id)
        return jsonify({
            "message": f"Upgraded {count} document(s) to the new format."
        }), 200

    # ============= TAG MANAGEMENT API ENDPOINTS =============
    
    @bp.route('/api/documents/tags', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_user_workspace")
    def api_get_workspace_tags():
        """Get all tags used in personal workspace with document counts"""
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401
        
        from functions_documents import build_workspace_tags_from_counts, get_workspace_tags
        
        try:
            index_tag_result = query_document_access_index_tag_counts(
                DOCUMENT_ACCESS_SCOPE_PERSONAL,
                user_id=user_id,
            )
            if index_tag_result.get('success'):
                tags = build_workspace_tags_from_counts(
                    index_tag_result.get('tag_counts', {}),
                    user_id,
                )
            else:
                tags = get_workspace_tags(user_id)
            return jsonify({'tags': tags}), 200
        except Exception as e:
            log_route_exception('api_get_workspace_tags', e)
            return jsonify({'error': 'An unexpected error occurred. Try again, or contact an administrator if it continues.'}), 500
    
    @bp.route('/api/documents/tags', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_user_workspace")
    def api_create_tag():
        """
        Create a new tag in the workspace.
        
        Request body:
        {
            "tag_name": "new-tag",
            "color": "#3b82f6"  // optional
        }
        """
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401
        
        data = request.get_json()
        tag_name = data.get('tag_name')
        color = data.get('color')
        
        if not tag_name:
            return jsonify({'error': 'tag_name is required'}), 400
        
        from functions_documents import validate_tag_color, validate_tags
        from functions_document_tag_filters import normalize_tag
        from functions_settings import get_user_settings, update_user_settings
        from datetime import datetime, timezone
        
        try:
            # Validate and normalize tag name
            is_valid, error_msg, normalized_tags = validate_tags([tag_name])
            if not is_valid:
                return jsonify({'error': error_msg}), 400
            
            normalized_tag = normalized_tags[0]
            is_valid_color, color_error, normalized_color = validate_tag_color(color, normalized_tag)
            if not is_valid_color:
                return jsonify({'error': color_error}), 400
            
            # Get existing tag definitions from settings
            user_settings = get_user_settings(user_id)
            settings_dict = user_settings.get('settings', {})
            tag_defs = settings_dict.get('tag_definitions', {})
            personal_tags = tag_defs.get('personal', {})
            
            debug_print(f"[CREATE_TAG] Retrieved user_settings keys: {list(user_settings.keys())}")
            debug_print(f"[CREATE_TAG] Retrieved settings_dict keys: {list(settings_dict.keys())}")
            debug_print(f"[CREATE_TAG] Retrieved tag_defs keys: {list(tag_defs.keys())}")
            debug_print(f"[CREATE_TAG] Retrieved personal_tags: {personal_tags}")
            debug_print(f"[CREATE_TAG] Existing personal tag count: {len(personal_tags)}")
            
            # Check if tag already exists
            if normalized_tag in personal_tags:
                return jsonify({'error': 'Tag already exists'}), 409
            
            # Add new tag to existing tags (don't replace)
            personal_tags[normalized_tag] = {
                'color': normalized_color,
                'created_at': datetime.now(timezone.utc).isoformat()
            }
            
            debug_print(f"[CREATE_TAG] After adding new tag, personal_tags: {personal_tags}")
            debug_print(f"[CREATE_TAG] New personal tag count: {len(personal_tags)}")
            
            tag_defs['personal'] = personal_tags
            
            debug_print(f"[CREATE_TAG] Final tag_defs to save: {tag_defs}")
            debug_print(f"[CREATE_TAG] Calling update_user_settings with: {{'tag_definitions': tag_defs}}")
            
            # Only update the tag_definitions field, not the entire settings object
            update_user_settings(user_id, {'tag_definitions': tag_defs})
            
            return jsonify({
                'message': f'Tag "{normalized_tag}" created successfully',
                'tag': {
                    'name': normalized_tag,
                    'color': normalized_color
                }
            }), 201
            
        except Exception as e:
            log_route_exception('api_create_tag', e)
            return jsonify({'error': 'An unexpected error occurred. Try again, or contact an administrator if it continues.'}), 500
    
    @bp.route('/api/documents/bulk-tag', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_user_workspace")
    def api_bulk_tag_documents():
        """
        Apply tag operations to multiple documents.
        
        Request body:
        {
            "document_ids": ["doc1", "doc2", ...],
            "action": "add_tags" | "remove_tags" | "set_tags",
            "tags": ["tag1", "tag2", ...]
        }
        """
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401
        
        data = request.get_json()
        document_ids = data.get('document_ids', [])
        action = data.get('action')
        tags_input = data.get('tags', [])
        
        debug_print(f"[BULK_TAG] Received request: user_id={user_id}, action={action}, tags={tags_input}, doc_count={len(document_ids)}")
        
        if not document_ids or not isinstance(document_ids, list):
            return jsonify({'error': 'document_ids must be a non-empty array'}), 400
        
        if action not in ['add_tags', 'remove_tags', 'set_tags']:
            return jsonify({'error': 'action must be add_tags, remove_tags, or set_tags'}), 400
        
        from functions_documents import (
            validate_tags, get_document, update_document,
            get_or_create_tag_definition, summarize_document_search_sync
        )
        
        # Validate and normalize tags
        is_valid, error_msg, normalized_tags = validate_tags(tags_input)
        if not is_valid:
            return jsonify({'error': error_msg}), 400
        
        # Ensure tag definitions exist for new tags
        for tag in normalized_tags:
            get_or_create_tag_definition(user_id, tag, workspace_type='personal')
        
        results = {
            'success': [],
            'errors': []
        }
        search_syncs = []
        
        try:
            for doc_id in document_ids:
                try:
                    # Query Cosmos DB directly (get_document returns Flask response tuple)
                    query = """
                        SELECT TOP 1 *
                        FROM c
                        WHERE c.id = @document_id
                            AND (
                                c.user_id = @user_id
                                OR ARRAY_CONTAINS(c.shared_user_ids, @user_id)
                                OR EXISTS(SELECT VALUE s FROM s IN c.shared_user_ids WHERE STARTSWITH(s, @user_id_prefix))
                            )
                        ORDER BY c.version DESC
                    """
                    parameters = [
                        {"name": "@document_id", "value": doc_id},
                        {"name": "@user_id", "value": user_id},
                        {"name": "@user_id_prefix", "value": f"{user_id},"}
                    ]
                    
                    document_results = list(
                        cosmos_user_documents_container.query_items(
                            query=query,
                            parameters=parameters,
                            enable_cross_partition_query=True
                        )
                    )
                    
                    if not document_results:
                        error_msg = 'Document not found or access denied'
                        debug_print(f"[BULK_TAG] Error for doc {doc_id}: {error_msg}")
                        results['errors'].append({
                            'document_id': doc_id,
                            'error': error_msg
                        })
                        continue
                    
                    doc = document_results[0]
                    debug_print(f"[BULK_TAG] Processing doc {doc_id}, current tags: {doc.get('tags', [])}")
                    
                    current_tags = doc.get('tags', [])
                    new_tags = []
                    
                    if action == 'add_tags':
                        # Add new tags to existing (avoid duplicates)
                        new_tags = list(set(current_tags + normalized_tags))
                    elif action == 'remove_tags':
                        # Remove specified tags
                        new_tags = [t for t in current_tags if t not in normalized_tags]
                    elif action == 'set_tags':
                        # Replace all tags
                        new_tags = normalized_tags
                    new_tags = apply_system_tags(doc, new_tags)
                    
                    debug_print(f"[BULK_TAG] New tags for doc {doc_id}: {new_tags}")
                    
                    # Update document; search chunks and blob tags sync in the background
                    update_result = update_document(
                        document_id=doc_id,
                        user_id=user_id,
                        tags=new_tags
                    ) or {}
                    search_syncs.append(update_result.get('search_sync'))
                    
                    results['success'].append({
                        'document_id': doc_id,
                        'tags': new_tags
                    })
                    debug_print(f"[BULK_TAG] Successfully updated doc {doc_id}")
                    
                except Exception as doc_error:
                    log_event(
                        '[DOCUMENT_METADATA] Failed to update personal document tags',
                        {'document_id': doc_id, 'error_type': type(doc_error).__name__},
                        level=logging.WARNING,
                    )
                    results['errors'].append({
                        'document_id': doc_id,
                        'error': 'Unable to update tags for this document'
                    })
            
            # Invalidate cache
            if results['success']:
                invalidate_personal_search_cache(user_id)
            
            results['search_sync'] = summarize_document_search_sync(search_syncs)
            status_code = 200 if not results['errors'] else 207  # Multi-Status
            return jsonify(results), status_code
            
        except Exception as e:
            log_event(
                '[DOCUMENT_METADATA] Failed to apply personal bulk tag changes',
                {'error_type': type(e).__name__},
                level=logging.ERROR,
            )
            return jsonify({'error': 'Unable to update document tags'}), 500
    
    @bp.route('/api/documents/tags/<tag_name>', methods=['PATCH'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_user_workspace")
    def api_update_tag(tag_name):
        """
        Update a tag (rename or change color).
        
        Request body:
        {
            "new_name": "new-tag-name",  // optional
            "color": "#3b82f6"            // optional
        }
        """
        debug_print(f"[UPDATE_TAG] Starting update for tag: {tag_name}")
        
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401
        
        debug_print(f"[UPDATE_TAG] User ID: {user_id}")
        
        data = request.get_json()
        new_name = data.get('new_name')
        new_color = data.get('color')
        
        debug_print(f"[UPDATE_TAG] Request data - new_name: {new_name}, new_color: {new_color}")
        
        from functions_documents import (
            validate_tag_color,
            validate_tags,
            get_documents,
            update_document,
            summarize_document_search_sync,
        )
        from functions_document_tag_filters import normalize_tag
        from functions_settings import get_user_settings, update_user_settings
        from utils_cache import invalidate_personal_search_cache
        
        try:
            debug_print(f"[UPDATE_TAG] Normalizing tag name...")
            normalized_old_tag = normalize_tag(tag_name)
            debug_print(f"[UPDATE_TAG] Normalized old tag: {normalized_old_tag}")
            
            # Handle rename
            if new_name:
                debug_print(f"[UPDATE_TAG] Handling rename operation...")
                # Validate new name
                is_valid, error_msg, normalized_new = validate_tags([new_name])
                if not is_valid:
                    debug_print(f"[UPDATE_TAG] Validation failed: {error_msg}")
                    return jsonify({'error': error_msg}), 400
                
                normalized_new_tag = normalized_new[0]
                debug_print(f"[UPDATE_TAG] Normalized new tag: {normalized_new_tag}")
                
                # Query documents directly from Cosmos DB
                debug_print(f"[UPDATE_TAG] Querying documents from database...")
                
                query = """
                    SELECT *
                    FROM c
                    WHERE c.user_id = @user_id OR ARRAY_CONTAINS(c.shared_user_ids, @user_id)
                """
                parameters = [{"name": "@user_id", "value": user_id}]
                
                documents = list(
                    cosmos_user_documents_container.query_items(
                        query=query,
                        parameters=parameters,
                        enable_cross_partition_query=True
                    )
                )
                
                debug_print(f"[UPDATE_TAG] Found {len(documents)} total documents")
                
                # Get latest version of each document
                latest_documents = {}
                for doc in documents:
                    file_name = document_name_identity(doc)
                    if file_name not in latest_documents or doc['version'] > latest_documents[file_name]['version']:
                        latest_documents[file_name] = doc
                
                all_docs = list(latest_documents.values())
                debug_print(f"[UPDATE_TAG] Processing {len(all_docs)} unique documents")
                
                updated_count = 0
                kept_count = 0
                search_syncs = []
                
                for doc in all_docs:
                    if is_system_tag(doc, normalized_old_tag):
                        kept_count += 1
                    elif normalized_old_tag in doc.get('tags', []):
                        # Replace old tag with new tag
                        current_tags = doc['tags']
                        new_tags = [normalized_new_tag if t == normalized_old_tag else t for t in current_tags]
                        
                        # Search chunks and blob tags sync in the background
                        update_result = update_document(
                            document_id=doc['id'],
                            user_id=user_id,
                            tags=new_tags
                        ) or {}
                        search_syncs.append(update_result.get('search_sync'))
                        
                        updated_count += 1
                
                debug_print(f"[UPDATE_TAG] Updated {updated_count} documents")
                
                # Update tag definition
                debug_print(f"[UPDATE_TAG] Updating tag definition in settings...")
                user_settings = get_user_settings(user_id)
                settings_dict = user_settings.get('settings', {})
                tag_defs = settings_dict.get('tag_definitions', {})
                personal_tags = tag_defs.get('personal', {})
                
                debug_print(f"[UPDATE_TAG] Current personal_tags keys: {list(personal_tags.keys())}")
                
                if normalized_old_tag in personal_tags:
                    old_def = personal_tags.pop(normalized_old_tag)
                    personal_tags[normalized_new_tag] = old_def
                    debug_print(f"[UPDATE_TAG] Renamed tag in definitions")
                else:
                    debug_print(f"[UPDATE_TAG] WARNING: Old tag not found in personal_tags!")
                    
                tag_defs['personal'] = personal_tags
                debug_print(f"[UPDATE_TAG] Calling update_user_settings...")
                update_user_settings(user_id, {'tag_definitions': tag_defs})
                
                # Invalidate cache
                debug_print(f"[UPDATE_TAG] Invalidating search cache...")
                invalidate_personal_search_cache(user_id)
                
                debug_print(f"[UPDATE_TAG] Rename completed successfully")
                return jsonify({
                    'message': f'Tag renamed from "{normalized_old_tag}" to "{normalized_new_tag}"',
                    'documents_updated': updated_count,
                    **({'system_documents_kept': kept_count} if kept_count else {}),
                    'search_sync': summarize_document_search_sync(search_syncs),
                }), 200
            
            # Handle color change only
            if new_color:
                debug_print(f"[UPDATE_TAG] Handling color change operation...")
                is_valid_color, color_error, normalized_color = validate_tag_color(new_color, normalized_old_tag)
                if not is_valid_color:
                    return jsonify({'error': color_error}), 400

                user_settings = get_user_settings(user_id)
                settings_dict = user_settings.get('settings', {})
                tag_defs = settings_dict.get('tag_definitions', {})
                personal_tags = tag_defs.get('personal', {})
                
                debug_print(f"[UPDATE_TAG] Current personal_tags keys: {list(personal_tags.keys())}")
                debug_print(f"[UPDATE_TAG] Looking for tag: {normalized_old_tag}")
                
                if normalized_old_tag in personal_tags:
                    debug_print(f"[UPDATE_TAG] Found tag, updating color to: {normalized_color}")
                    personal_tags[normalized_old_tag]['color'] = normalized_color
                else:
                    debug_print(f"[UPDATE_TAG] Tag not found, creating new entry with color: {normalized_color}")
                    from datetime import datetime, timezone
                    personal_tags[normalized_old_tag] = {
                        'color': normalized_color,
                        'created_at': datetime.now(timezone.utc).isoformat()
                    }
                
                tag_defs['personal'] = personal_tags
                debug_print(f"[UPDATE_TAG] Final tag_defs to save: {tag_defs}")
                debug_print(f"[UPDATE_TAG] Calling update_user_settings...")
                update_user_settings(user_id, {'tag_definitions': tag_defs})
                
                debug_print(f"[UPDATE_TAG] Color change completed successfully")
                return jsonify({
                    'message': f'Tag color updated for "{normalized_old_tag}"',
                    'tag': {
                        'name': normalized_old_tag,
                        'color': normalized_color
                    }
                }), 200
            
            debug_print(f"[UPDATE_TAG] No updates specified!")
            return jsonify({'error': 'No updates specified'}), 400
            
        except Exception as e:
            log_event(
                '[DOCUMENT_METADATA] Failed to update a personal tag',
                {'error_type': type(e).__name__},
                level=logging.ERROR,
            )
            return jsonify({'error': 'Unable to update the tag'}), 500
    
    @bp.route('/api/documents/tags/<tag_name>', methods=['DELETE'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_user_workspace")
    def api_delete_tag(tag_name):
        """Delete a tag from all documents in workspace"""
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401
        
        from functions_documents import update_document, summarize_document_search_sync
        from functions_document_tag_filters import normalize_tag
        from functions_settings import get_user_settings, update_user_settings
        
        try:
            normalized_tag = normalize_tag(tag_name)
            
            # Query documents directly from Cosmos DB
            debug_print(f"[DELETE_TAG] Querying documents from database...")
            
            query = """
                SELECT *
                FROM c
                WHERE c.user_id = @user_id OR ARRAY_CONTAINS(c.shared_user_ids, @user_id)
            """
            parameters = [{"name": "@user_id", "value": user_id}]
            
            documents = list(
                cosmos_user_documents_container.query_items(
                    query=query,
                    parameters=parameters,
                    enable_cross_partition_query=True
                )
            )
            
            debug_print(f"[DELETE_TAG] Found {len(documents)} total documents")
            
            # Get latest version of each document
            latest_documents = {}
            for doc in documents:
                file_name = document_name_identity(doc)
                if file_name not in latest_documents or doc['version'] > latest_documents[file_name]['version']:
                    latest_documents[file_name] = doc
            
            all_docs = list(latest_documents.values())
            debug_print(f"[DELETE_TAG] Processing {len(all_docs)} unique documents")
            
            updated_count = 0
            kept_count = 0
            search_syncs = []
            
            for doc in all_docs:
                if is_system_tag(doc, normalized_tag):
                    kept_count += 1
                elif normalized_tag in doc.get('tags', []):
                    # Remove tag
                    new_tags = [t for t in doc['tags'] if t != normalized_tag]
                    
                    # Search chunks and blob tags sync in the background
                    update_result = update_document(
                        document_id=doc['id'],
                        user_id=user_id,
                        tags=new_tags
                    ) or {}
                    search_syncs.append(update_result.get('search_sync'))
                    
                    updated_count += 1
            
            # Remove tag definition
            user_settings = get_user_settings(user_id)
            settings_dict = user_settings.get('settings', {})
            tag_defs = settings_dict.get('tag_definitions', {})
            personal_tags = tag_defs.get('personal', {})
            
            if normalized_tag in personal_tags:
                personal_tags.pop(normalized_tag)
                tag_defs['personal'] = personal_tags
                update_user_settings(user_id, {'tag_definitions': tag_defs})
            
            # Invalidate cache
            if updated_count > 0:
                invalidate_personal_search_cache(user_id)
            
            return jsonify({
                'message': f'Tag "{normalized_tag}" deleted from {updated_count} document(s)',
                **({'system_documents_kept': kept_count} if kept_count else {}),
                'search_sync': summarize_document_search_sync(search_syncs),
            }), 200
            
        except Exception as e:
            log_event(
                '[DOCUMENT_METADATA] Failed to delete a personal tag',
                {'error_type': type(e).__name__},
                level=logging.ERROR,
            )
            return jsonify({'error': 'Unable to delete the tag'}), 500

    # ============= DOCUMENT SHARING API ENDPOINTS =============
    @bp.route('/api/documents/<document_id>/share', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_user_workspace")
    def api_share_document(document_id):
        """Share a document with a user"""
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401
        
        data = request.get_json()
        target_user_id = data.get('user_id')
        
        if not target_user_id:
            return jsonify({'error': 'user_id is required'}), 400
        
        try:
            document_item = cosmos_user_documents_container.read_item(
                item=document_id,
                partition_key=document_id,
            )
            if document_item.get('user_id') != user_id:
                return jsonify({'error': 'Document not found or access denied'}), 404

            already_shared = any(
                str(entry).startswith(f"{target_user_id},")
                for entry in document_item.get('shared_user_ids', [])
            )
            
            # Share the document
            success = share_document_with_user(document_id, user_id, target_user_id)
            if success:
                if not already_shared:
                    refreshed_document = cosmos_user_documents_container.read_item(
                        item=document_id,
                        partition_key=document_id,
                    )
                    _create_personal_document_share_pending_notification(
                        refreshed_document,
                        user_id,
                        target_user_id,
                    )
                # Invalidate cache for both owner and target user
                invalidate_personal_search_cache(user_id)
                invalidate_personal_search_cache(target_user_id)
                return jsonify({'message': 'Document shared successfully'}), 200
            else:
                return jsonify({'error': 'Failed to share document'}), 500
        except exceptions.CosmosResourceNotFoundError:
            return jsonify({'error': 'Document not found or access denied'}), 404
        except Exception as e:
            log_route_exception('api_share_document', e)
            return jsonify({'error': 'Error sharing document.'}), 500

    @bp.route('/api/documents/<document_id>/unshare', methods=['DELETE'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_user_workspace")
    def api_unshare_document(document_id):
        """Remove sharing of a document from a user"""
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401
        
        data = request.get_json()
        target_user_id = data.get('user_id')
        
        if not target_user_id:
            return jsonify({'error': 'user_id is required'}), 400
        
        try:
            document_item = cosmos_user_documents_container.read_item(
                item=document_id,
                partition_key=document_id,
            )
            if document_item.get('user_id') != user_id:
                return jsonify({'error': 'Document not found or access denied'}), 404
            
            # Unshare the document
            success = unshare_document_from_user(document_id, user_id, target_user_id)
            if success:
                _clear_personal_document_share_pending_notifications(document_id, target_user_id)
                # Invalidate cache for both owner and target user
                invalidate_personal_search_cache(user_id)
                invalidate_personal_search_cache(target_user_id)
                return jsonify({'message': 'Document unshared successfully'}), 200
            else:
                return jsonify({'error': 'Failed to unshare document'}), 500
        except (DocumentSearchAclProjectionDeferredError, DocumentSearchAclProjectionError) as exc:
            return _document_search_acl_error_response(exc)
        except exceptions.CosmosResourceNotFoundError:
            return jsonify({'error': 'Document not found or access denied'}), 404
        except Exception as e:
            log_event(
                '[DOCUMENT_SHARING] Failed to unshare a personal document',
                {'document_id': document_id, 'error_type': type(e).__name__},
                level=logging.ERROR,
            )
            return jsonify({'error': 'Unable to unshare the document'}), 500

    @bp.route('/api/documents/<document_id>/shared-users', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_user_workspace")
    def api_get_shared_users(document_id):
        """Get list of users a document is shared with, including approval status"""
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401
        
        try:
            # Check if user owns the document
            doc = get_document(user_id, document_id)
            if not doc:
                return jsonify({'error': 'Document not found or access denied'}), 404
            
            # Get shared users (now returns [{'id': oid, 'approval_status': status}, ...])
            shared_user_objs = get_shared_users_for_document(document_id, user_id)
            
            # Get user details from Microsoft Graph
            shared_users = []
            if shared_user_objs:
                access_token = get_valid_access_token()
                
                if access_token:
                    headers = {
                        'Authorization': f'Bearer {access_token}',
                        'Content-Type': 'application/json'
                    }
                    
                    for entry in shared_user_objs:
                        oid = entry['id']
                        approval_status = entry.get('approval_status', 'unknown')
                        try:
                            # Get user details from Microsoft Graph
                            graph_url = get_graph_endpoint(f"/users/{oid}")
                            response = requests.get(graph_url, headers=headers)
                            
                            if response.status_code == 200:
                                user_data = response.json()
                                shared_users.append({
                                    'id': oid,
                                    'approval_status': approval_status,
                                    'displayName': user_data.get('displayName', 'Unknown User'),
                                    'email': user_data.get('mail') or user_data.get('userPrincipalName', '')
                                })
                            else:
                                # If we can't get user details, still include the ID
                                shared_users.append({
                                    'id': oid,
                                    'approval_status': approval_status,
                                    'displayName': 'Unknown User',
                                    'email': ''
                                })
                        except Exception as e:
                            debug_print(f"Error fetching user details for {oid}: {e}")
                            shared_users.append({
                                'id': oid,
                                'approval_status': approval_status,
                                'displayName': 'Unknown User',
                                'email': ''
                            })
            
            return jsonify({'shared_users': shared_users}), 200
                
        except Exception as e:
            log_route_exception('api_get_shared_users', e)
            return jsonify({'error': 'Error getting shared users.'}), 500

    @bp.route('/api/documents/<document_id>/remove-self', methods=['DELETE'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_user_workspace")
    def api_remove_self_from_document(document_id):
        """Remove current user from shared document"""
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401
    
        try:
            doc = cosmos_user_documents_container.read_item(
                item=document_id,
                partition_key=document_id,
            )
    
            # Check if user is the owner - owners cannot remove themselves
            if doc.get('user_id') == user_id:
                return jsonify({'error': 'Document owners cannot remove themselves from their own documents'}), 400

            shared_entry = next(
                (
                    str(entry)
                    for entry in doc.get('shared_user_ids', [])
                    if str(entry).startswith(f"{user_id},")
                ),
                None,
            )
            if not shared_entry:
                return jsonify({'error': 'Document not found or access denied'}), 404

            was_pending = shared_entry.endswith(',not_approved')
    
            # Remove user from shared_user_ids (pass user_id as both requester and target for self-removal)
            success = unshare_document_from_user(document_id, user_id, user_id)
            if success:
                _clear_personal_document_share_pending_notifications(document_id, user_id)
                if was_pending:
                    _create_personal_document_share_decision_notification(doc, user_id, 'denied')
                # Invalidate cache for user who removed themselves
                invalidate_personal_search_cache(user_id)
                return jsonify({'message': 'Successfully removed from shared document'}), 200
            else:
                return jsonify({'error': 'Failed to remove from shared document'}), 500
        except (DocumentSearchAclProjectionDeferredError, DocumentSearchAclProjectionError) as exc:
            return _document_search_acl_error_response(exc)
        except exceptions.CosmosResourceNotFoundError:
            return jsonify({'error': 'Document not found or access denied'}), 404
        except Exception as e:
            log_event(
                '[DOCUMENT_SHARING] Failed to remove the user from a shared personal document',
                {'document_id': document_id, 'error_type': type(e).__name__},
                level=logging.ERROR,
            )
            return jsonify({'error': 'Unable to remove you from the shared document'}), 500

    @bp.route('/api/documents/<document_id>/approve-share', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_user_workspace")
    def api_approve_shared_document(document_id):
        """Approve a document that was shared with the current user."""
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        try:
            # Get the document
            document_item = cosmos_user_documents_container.read_item(
                item=document_id,
                partition_key=document_id
            )
            shared_user_ids = document_item.get('shared_user_ids', [])
            updated = False
            new_shared_user_ids = []
            for entry in shared_user_ids:
                if entry.startswith(f"{user_id},"):
                    if entry != f"{user_id},approved":
                        new_shared_user_ids.append(f"{user_id},approved")
                        updated = True
                    else:
                        new_shared_user_ids.append(entry)
                else:
                    new_shared_user_ids.append(entry)
            if updated:
                # Project the approval to every chunk before saving it, so a failed search update
                # leaves the share pending and a retry can complete it. A held document has no
                # released chunks; publication rebuilds them from the recorded list.
                if document_is_available(document_item):
                    project_document_acl_to_chunks(
                        document_id,
                        {'shared_user_ids': new_shared_user_ids},
                        document_item.get('user_id'),
                    )
                document_item['shared_user_ids'] = new_shared_user_ids
                document_item['last_updated'] = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
                persisted_document = cosmos_user_documents_container.upsert_item(document_item)
                document_for_sync = persisted_document if isinstance(persisted_document, dict) else document_item
                sync_document_access_index_for_document_fail_open(
                    document_for_sync,
                    operation='document_share_approved',
                )
            elif f"{user_id},approved" in shared_user_ids:
                # Approving again completes an approval that was saved before its search update finished.
                reproject_document_search_acl(document_item, user_id)
            
            # Invalidate cache for user who approved (their search results changed)
            if updated:
                _clear_personal_document_share_pending_notifications(document_id, user_id)
                _create_personal_document_share_decision_notification(document_item, user_id, 'approved')
                invalidate_personal_search_cache(user_id)
            
            return jsonify({'message': 'Share approved' if updated else 'Already approved'}), 200
        except (
            DocumentSearchAclProjectionDeferredError,
            DocumentSearchAclProjectionError,
            DocumentMutationPropagationError,
        ) as exc:
            return _document_search_acl_error_response(exc)
        except exceptions.CosmosResourceNotFoundError:
            return jsonify({'error': 'Document not found or access denied'}), 404
        except Exception as e:
            log_event(
                '[DOCUMENT_SHARING] Failed to approve a shared personal document',
                {'document_id': document_id, 'error_type': type(e).__name__},
                level=logging.ERROR,
            )
            return jsonify({'error': 'Unable to approve the shared document'}), 500
