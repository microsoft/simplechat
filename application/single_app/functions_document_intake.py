# functions_document_intake.py
"""Entry points that take a workspace document into processing.

The upload and extraction change workers and the chat upload queue helpers decide, for each
document, whether it goes through content screening or straight to document processing. They
call both the document pipeline and the screening composer, so they sit above both.
"""

import logging
import os
import uuid
from functools import partial

from azure.core.exceptions import AzureError
from flask import current_app

from config import cosmos_group_documents_container, cosmos_user_documents_container
from content_screening.contracts import SCREENING_FIELD, subject_from_document
from content_screening.document_scans import (
    prepare_document_upload,
    process_screened_upload,
    reprocess_document,
)
from content_screening.service import document_requires_screening
from functions_appinsights import debug_print, log_event
from functions_artifact_publication_readiness import begin_publication_processing, PUBLICATION_BINDING
from functions_document_access_index import delete_document_access_index_for_document_fail_open
from functions_document_version_receipt import ARRIVAL_CHAT
from functions_documents import (
    _copy_workspace_upload_source,
    _merge_document_tags,
    _process_document_reprocess_extraction_background_impl,
    _process_document_upload_background_impl,
    allowed_file,
    create_document,
    get_document_metadata,
    get_or_create_tag_definition,
    resolve_unique_group_workspace_file_name,
    resolve_unique_personal_workspace_file_name,
    update_document,
)
from functions_settings import get_settings, normalize_document_intelligence_manual_extraction_mode


def process_document_upload_background(
    document_id, user_id, temp_file_path, original_filename, group_id=None, public_workspace_id=None,
    extraction_mode_override=None, *, operation_guard=None, safe_errors=False,
):
    """Keep screened intake private until its complete, revision-bound decision."""
    if operation_guard is not None:
        operation_guard()
    document = get_document_metadata(document_id, user_id, group_id, public_workspace_id)
    processor = _process_document_upload_background_impl
    if operation_guard is not None or safe_errors:
        processor = partial(processor, operation_guard=operation_guard, safe_errors=safe_errors)
    if document and document.get(PUBLICATION_BINDING):
        try:
            should_process = begin_publication_processing(document, temp_file_path)
        except (AzureError, OSError, ValueError, RuntimeError) as exc:
            log_event(
                "[SIMPLE_CHAT] Publication native processing could not start",
                extra={"document_id": document_id, "error_type": type(exc).__name__}, level=logging.WARNING,
            )
            if temp_file_path and os.path.exists(temp_file_path):
                os.remove(temp_file_path)
            raise
        if not should_process:
            if temp_file_path and os.path.exists(temp_file_path):
                os.remove(temp_file_path)
            return None
    if document_requires_screening(document, get_settings()):
        return process_screened_upload(
            document_id, user_id, temp_file_path, original_filename,
            processor,
            group_id=group_id, public_workspace_id=public_workspace_id,
            extraction_mode_override=extraction_mode_override,
        )
    if operation_guard is not None or safe_errors:
        return processor(
            document_id, user_id, temp_file_path, original_filename,
            group_id=group_id, public_workspace_id=public_workspace_id,
            extraction_mode_override=extraction_mode_override,
        )
    return _process_document_upload_background_impl(
        document_id, user_id, temp_file_path, original_filename,
        group_id=group_id, public_workspace_id=public_workspace_id,
        extraction_mode_override=extraction_mode_override,
    )


def process_document_reprocess_extraction_background(
    document_id, user_id, target_extraction_mode, group_id=None, public_workspace_id=None, *,
    operation_guard=None, safe_errors=False,
):
    """Extract a stored PDF or image again with an explicit Standard/Enhanced mode."""
    if operation_guard is not None:
        operation_guard()
    document = get_document_metadata(document_id, user_id, group_id, public_workspace_id)
    if document_requires_screening(document, get_settings()):
        return reprocess_document(
            subject_from_document(document), user_id,
            normalize_document_intelligence_manual_extraction_mode(target_extraction_mode),
        )
    _process_document_reprocess_extraction_background_impl(
        document_id, user_id, target_extraction_mode,
        group_id=group_id, public_workspace_id=public_workspace_id,
        operation_guard=operation_guard, safe_errors=safe_errors,
    )
    return None


def queue_personal_workspace_upload_from_temp_file(
    *,
    user_id,
    temp_file_path,
    original_filename,
    document_id=None,
    tags=None,
    source_metadata=None,
    copy_source_file=False,
    extraction_mode_override=None,
    ensure_unique_file_name=False,
    unique_file_name_suffix=None,
    origin=None,
):
    if not user_id:
        raise ValueError("user_id is required")
    if not temp_file_path or not os.path.exists(temp_file_path):
        raise ValueError("temp_file_path must point to an existing file")

    safe_original_filename = str(original_filename or '').strip()
    if not safe_original_filename:
        raise ValueError("original_filename is required")
    if not allowed_file(safe_original_filename):
        raise ValueError(f"Unsupported workspace file type for {safe_original_filename}")

    workspace_document_id = document_id or str(uuid.uuid4())
    workspace_file_name = safe_original_filename
    if ensure_unique_file_name:
        workspace_file_name = resolve_unique_personal_workspace_file_name(
            user_id,
            safe_original_filename,
            identity_suffix=unique_file_name_suffix or workspace_document_id[:8],
        )

    workspace_temp_file_path = temp_file_path
    temp_file_queued = False
    document_created = False

    if copy_source_file:
        workspace_temp_file_path = _copy_workspace_upload_source(temp_file_path, workspace_file_name)

    try:
        create_document(
            workspace_file_name,
            user_id,
            workspace_document_id,
            num_file_chunks=0,
            status="Queued for processing",
            source_file_path=workspace_temp_file_path,
            origin=origin,
            arrival=ARRIVAL_CHAT,
        )
        document_created = True

        document_metadata = get_document_metadata(workspace_document_id, user_id) or {}
        merged_tags = _merge_document_tags(document_metadata.get('tags', []), tags or [])
        for tag in merged_tags:
            get_or_create_tag_definition(user_id, tag, workspace_type='personal')

        update_fields = {
            **(source_metadata or {}),
            "tags": merged_tags,
            "status": "Queued for processing",
            "percentage_complete": 0,
        }
        if ensure_unique_file_name:
            update_fields["source_original_file_name"] = safe_original_filename
            update_fields["chat_upload_workspace_filename"] = workspace_file_name
        update_document(
            document_id=workspace_document_id,
            user_id=user_id,
            **update_fields
        )

        executor = current_app.extensions.get('executor')
        if not executor:
            executor = getattr(current_app, 'executor', None)
        if not executor:
            raise RuntimeError("Background executor is not configured")

        task_kwargs = {
            'document_id': workspace_document_id,
            'user_id': user_id,
            'temp_file_path': workspace_temp_file_path,
            'original_filename': workspace_file_name,
            'extraction_mode_override': extraction_mode_override,
        }
        if get_settings().get("enable_content_screening") is True:
            prepare_document_upload(**task_kwargs)
        if hasattr(executor, 'submit_stored'):
            executor.submit_stored(
                workspace_document_id,
                process_document_upload_background,
                **task_kwargs,
            )
        elif hasattr(executor, 'submit'):
            executor.submit(
                process_document_upload_background,
                **task_kwargs,
            )
        else:
            raise RuntimeError("Background executor does not support task submission")
        temp_file_queued = True

        try:
            from functions_activity_logging import log_document_upload

            file_size = os.path.getsize(workspace_temp_file_path)
            file_ext = os.path.splitext(workspace_file_name)[-1].lower()
            log_document_upload(
                user_id=user_id,
                document_id=workspace_document_id,
                container_type='personal',
                file_size=file_size,
                file_type=file_ext,
            )
        except Exception as log_error:
            debug_print(f"Activity logging error for chat workspace upload: {log_error}")

        return {
            'document_id': workspace_document_id,
            'file_name': workspace_file_name,
            'original_file_name': safe_original_filename,
            'tags': merged_tags,
            'status': 'Queued for processing',
            'percentage_complete': 0,
        }
    except Exception:
        cleanup_document = (
            get_document_metadata(workspace_document_id, user_id)
            if document_created and not temp_file_queued else None
        )
        if cleanup_document and SCREENING_FIELD not in cleanup_document:
            try:
                cosmos_user_documents_container.delete_item(
                    item=workspace_document_id,
                    partition_key=workspace_document_id,
                )
                delete_document_access_index_for_document_fail_open(
                    {
                        'id': workspace_document_id,
                        'user_id': user_id,
                    },
                    operation='queued_personal_document_cleanup',
                )
            except Exception as cleanup_error:
                debug_print(f"Failed to clean up queued workspace document metadata: {cleanup_error}")
        if workspace_temp_file_path and os.path.exists(workspace_temp_file_path) and not temp_file_queued:
            try:
                os.remove(workspace_temp_file_path)
            except Exception as cleanup_error:
                debug_print(f"Failed to clean up queued workspace temp file: {cleanup_error}")
        raise


def queue_group_workspace_upload_from_temp_file(
    *,
    user_id,
    group_id,
    temp_file_path,
    original_filename,
    document_id=None,
    tags=None,
    source_metadata=None,
    copy_source_file=False,
    extraction_mode_override=None,
    ensure_unique_file_name=False,
    unique_file_name_suffix=None,
    origin=None,
):
    if not user_id:
        raise ValueError("user_id is required")
    if not group_id:
        raise ValueError("group_id is required")
    if not temp_file_path or not os.path.exists(temp_file_path):
        raise ValueError("temp_file_path must point to an existing file")

    safe_original_filename = str(original_filename or '').strip()
    if not safe_original_filename:
        raise ValueError("original_filename is required")
    if not allowed_file(safe_original_filename):
        raise ValueError(f"Unsupported workspace file type for {safe_original_filename}")

    workspace_document_id = document_id or str(uuid.uuid4())
    workspace_file_name = safe_original_filename
    if ensure_unique_file_name:
        workspace_file_name = resolve_unique_group_workspace_file_name(
            group_id,
            safe_original_filename,
            identity_suffix=unique_file_name_suffix or workspace_document_id[:8],
        )

    workspace_temp_file_path = temp_file_path
    temp_file_queued = False
    document_created = False

    if copy_source_file:
        workspace_temp_file_path = _copy_workspace_upload_source(temp_file_path, workspace_file_name)

    try:
        create_document(
            workspace_file_name,
            user_id,
            workspace_document_id,
            num_file_chunks=0,
            status="Queued for processing",
            group_id=group_id,
            source_file_path=workspace_temp_file_path,
            origin=origin,
            arrival=ARRIVAL_CHAT,
        )
        document_created = True

        document_metadata = get_document_metadata(workspace_document_id, user_id, group_id=group_id) or {}
        merged_tags = _merge_document_tags(document_metadata.get('tags', []), tags or [])
        for tag in merged_tags:
            get_or_create_tag_definition(
                user_id,
                tag,
                workspace_type='group',
                group_id=group_id,
            )

        update_fields = {
            **(source_metadata or {}),
            "tags": merged_tags,
            "status": "Queued for processing",
            "percentage_complete": 0,
        }
        if ensure_unique_file_name:
            update_fields["source_original_file_name"] = safe_original_filename
            update_fields["chat_upload_workspace_filename"] = workspace_file_name
        update_document(
            document_id=workspace_document_id,
            user_id=user_id,
            group_id=group_id,
            **update_fields,
        )

        executor = current_app.extensions.get('executor')
        if not executor:
            executor = getattr(current_app, 'executor', None)
        if not executor:
            raise RuntimeError("Background executor is not configured")

        task_kwargs = {
            'document_id': workspace_document_id,
            'user_id': user_id,
            'group_id': group_id,
            'temp_file_path': workspace_temp_file_path,
            'original_filename': workspace_file_name,
            'extraction_mode_override': extraction_mode_override,
        }
        if get_settings().get("enable_content_screening") is True:
            prepare_document_upload(**task_kwargs)
        if hasattr(executor, 'submit_stored'):
            executor.submit_stored(
                workspace_document_id,
                process_document_upload_background,
                **task_kwargs,
            )
        elif hasattr(executor, 'submit'):
            executor.submit(
                process_document_upload_background,
                **task_kwargs,
            )
        else:
            raise RuntimeError("Background executor does not support task submission")
        temp_file_queued = True

        try:
            from functions_activity_logging import log_document_upload

            file_size = os.path.getsize(workspace_temp_file_path)
            file_ext = os.path.splitext(workspace_file_name)[-1].lower()
            log_document_upload(
                user_id=user_id,
                document_id=workspace_document_id,
                container_type='group',
                file_size=file_size,
                file_type=file_ext,
            )
        except Exception as log_error:
            debug_print(f"Activity logging error for group chat workspace upload: {log_error}")

        return {
            'document_id': workspace_document_id,
            'file_name': workspace_file_name,
            'original_file_name': safe_original_filename,
            'group_id': group_id,
            'tags': merged_tags,
            'status': 'Queued for processing',
            'percentage_complete': 0,
        }
    except Exception:
        cleanup_document = (
            get_document_metadata(workspace_document_id, user_id, group_id=group_id)
            if document_created and not temp_file_queued else None
        )
        if cleanup_document and SCREENING_FIELD not in cleanup_document:
            try:
                cosmos_group_documents_container.delete_item(
                    item=workspace_document_id,
                    partition_key=workspace_document_id,
                )
                delete_document_access_index_for_document_fail_open(
                    {
                        'id': workspace_document_id,
                        'group_id': group_id,
                    },
                    operation='queued_group_document_cleanup',
                )
            except Exception as cleanup_error:
                debug_print(f"Failed to clean up queued group workspace document metadata: {cleanup_error}")
        if workspace_temp_file_path and os.path.exists(workspace_temp_file_path) and not temp_file_queued:
            try:
                os.remove(workspace_temp_file_path)
            except Exception as cleanup_error:
                debug_print(f"Failed to clean up queued group workspace temp file: {cleanup_error}")
        raise
