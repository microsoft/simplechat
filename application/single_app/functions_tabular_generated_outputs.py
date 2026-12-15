# functions_tabular_generated_outputs.py
"""Create files from tabular results: rows read from the source, entries a model writes, and background runs.

Chat and workflow runs both use these functions, through ``functions_tabular_analysis`` in a workflow.
"""

import asyncio
import csv
import inspect
import io
import json
import logging
import math
import os
import re
from datetime import datetime
from typing import Mapping

from flask import g
from semantic_kernel.connectors.ai.open_ai.prompt_execution_settings.azure_chat_prompt_execution_settings import (
    AzureChatPromptExecutionSettings,
)

from config import TABULAR_EXTENSIONS
from content_screening.access import guard_chat_service
from functions_appinsights import log_event
from functions_assistant_table_exports import (
    build_safe_csv_headers,
    neutralize_csv_spreadsheet_formula,
)
from functions_chat_values import _bounded_int, _safe_int
from functions_generated_file_exports import (
    evaluate_generated_file_row_source,
    normalize_generated_output_format,
    serialize_generated_json,
    serialize_generated_xml,
)
from functions_mixed_source_orchestration import (
    MixedSourceCancellationError,
    raise_if_mixed_source_cancelled,
)
from functions_model_endpoint_runtime import build_semantic_kernel_chat_service_for_model
from functions_request_intent import (
    ACTION_BACKGROUND_RUN,
    ACTION_FILE_EXPORT,
    action_withheld,
    RequestIntentWithheldError,
)
from functions_saved_analysis import analysis_artifact_metadata
from functions_simplechat_operations import (
    delete_generated_chat_artifact_for_current_user,
    upload_generated_analysis_artifact_for_current_user,
)
from functions_tabular_csv_query import validate_tabular_csv_query_expression
from functions_tabular_generated_exports import (
    _normalize_generated_batch_entries,
    _prepare_tabular_source_rows,
    build_background_tabular_generated_output_metadata,
    build_tabular_generated_output_row_batches,
    cancel_tabular_generated_output_run,
    queue_tabular_generated_output_run,
    should_queue_tabular_generated_output_background,
    TABULAR_RUN_TASK_COMBINED,
    TABULAR_RUN_TASK_HIERARCHICAL_ANALYSIS,
)
from functions_tabular_invocations import (
    _build_tabular_generated_output_candidate_diagnostic,
    _build_tabular_generated_output_source_candidate,
    _is_tabular_related_document_candidate,
)
from functions_tabular_orchestration import (
    direct_tabular_plan_queues_output,
    build_tabular_legacy_post_tool_fallback_decision as _shared_build_tabular_legacy_post_tool_fallback_decision,
    get_tabular_generated_output_format as _shared_get_tabular_generated_output_format,
    get_tabular_generated_output_task_type as _shared_get_tabular_generated_output_task_type,
    question_requests_tabular_exhaustive_row_output as _shared_question_requests_tabular_exhaustive_row_output,
    question_requests_tabular_generated_output as _shared_question_requests_tabular_generated_output,
    question_requests_tabular_hierarchical_analysis as _shared_question_requests_tabular_hierarchical_analysis,
)
from functions_tabular_parity_contract import (
    build_tabular_parity_planner_result,
    classify_tabular_parity_request,
    emit_tabular_parity_event,
    TABULAR_PARITY_STATE_QUEUED,
)
from functions_tabular_related_documents import (
    _truncate_tabular_related_document_excerpt,
    TABULAR_RELATED_DOCUMENT_MAX_MATCHES_PER_ROW,
)


TABULAR_GENERATED_OUTPUT_PREVIEW_ROWS = 3
TABULAR_STRUCTURED_EXPORT_MAX_BATCH_ROWS = 50
TABULAR_STRUCTURED_EXPORT_MAX_BATCH_CHARS = 60000
TABULAR_STRUCTURED_EXPORT_MIN_BATCH_ROWS = 1
TABULAR_STRUCTURED_EXPORT_MIN_BATCH_CHARS = 6000
TABULAR_STRUCTURED_EXPORT_HARD_MAX_BATCH_ROWS = 100
TABULAR_STRUCTURED_EXPORT_HARD_MAX_BATCH_CHARS = 120000
TABULAR_STRUCTURED_EXPORT_MAX_RETRY_ATTEMPTS = 2
TABULAR_GENERATED_OUTPUT_INTERNAL_ROW_FIELDS = {
    '_matched_columns',
    '_matched_values',
    '_related_document_reference_values',
}
TABULAR_GENERATED_OUTPUT_REFERENCED_DOCUMENT_FIELDS = (
    'file_name',
    'title',
    'matched_column',
    'matched_reference',
    'page_number',
    'excerpt',
)


def get_tabular_generated_output_format(user_question):
    """Return the requested generated-output file format when the user asked for one."""
    return _shared_get_tabular_generated_output_format(user_question)


def question_requests_tabular_generated_output(user_question):
    """Return True when the prompt asks for a downloadable structured tabular export."""
    return _shared_question_requests_tabular_generated_output(user_question)


def question_requests_tabular_hierarchical_analysis(user_question):
    """Return True when the prompt asks for whole-dataset row-level synthesis."""
    return _shared_question_requests_tabular_hierarchical_analysis(user_question)


def question_requests_tabular_exhaustive_row_output(user_question):
    """Return True when the prompt requires one narrative result per source row."""
    return _shared_question_requests_tabular_exhaustive_row_output(user_question)


def _get_tabular_generated_output_task_type(
    generated_output_requested,
    hierarchical_analysis_requested,
    settings,
    action_mode=None,
    exhaustive_row_output_requested=False,
):
    return _shared_get_tabular_generated_output_task_type(
        generated_output_requested,
        hierarchical_analysis_requested,
        settings,
        action_mode=action_mode,
        exhaustive_row_output_requested=exhaustive_row_output_requested,
    )


def question_requests_tabular_structured_object_output(user_question):
    """Return True when the prompt wants one structured object per source row."""
    normalized_question = str(user_question or '').strip().lower()
    if not normalized_question or not get_tabular_generated_output_format(user_question):
        return False

    structured_markers = (
        'one object per comment',
        'one json object per comment',
        'one object per row',
        'one object per line',
        'one row per comment',
        'one line per comment',
        'one object per submission',
        'one object for each row',
        'one output row for each source row',
        'one output row per source row',
        'one output row for every source row',
        'one output row for each row',
        'exactly one output row',
        'for each row',
        'for every row',
        'for each line',
        'for every line',
        'every row',
        'each row',
        'every line',
        'each line',
        'one row per',
        'one line per',
        'line by line',
        'each object must contain',
        'exactly these fields',
    )
    return any(marker in normalized_question for marker in structured_markers)


def _clean_tabular_generated_json_code_fence(response_content):
    cleaned = str(response_content or '').strip()
    if not cleaned:
        return ''

    cleaned = re.sub(r'(?is)^```(?:json)?\s*', '', cleaned)
    cleaned = re.sub(r'(?is)\s*```$', '', cleaned)
    return cleaned.strip()


def _parse_tabular_generated_json_entries(response_content):
    cleaned = _clean_tabular_generated_json_code_fence(response_content)
    if not cleaned:
        return None

    decoder = json.JSONDecoder()
    parsed_value = None
    try:
        parsed_value, _ = decoder.raw_decode(cleaned)
    except (TypeError, ValueError, json.JSONDecodeError):
        parsed_value = None

    if parsed_value is None:
        for start_index, character in enumerate(cleaned):
            if character not in '[{':
                continue
            try:
                parsed_value, _ = decoder.raw_decode(cleaned[start_index:])
                break
            except (TypeError, ValueError, json.JSONDecodeError):
                continue

    if isinstance(parsed_value, dict):
        return [parsed_value]
    if isinstance(parsed_value, list) and all(isinstance(item, dict) for item in parsed_value):
        return parsed_value
    return None


def _serialize_tabular_generated_output_value(value):
    if value is None:
        return ''
    if isinstance(value, (dict, list)):
        return neutralize_csv_spreadsheet_formula(json.dumps(value, default=str, ensure_ascii=False))
    if hasattr(value, 'isoformat') and not isinstance(value, str):
        try:
            return neutralize_csv_spreadsheet_formula(value.isoformat())
        except TypeError:
            pass
    return neutralize_csv_spreadsheet_formula(value)


def _build_tabular_generated_output_csv(entries):
    ordered_columns = []
    seen_columns = set()
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        for key in entry.keys():
            normalized_key = str(key or '').strip()
            if not normalized_key or normalized_key in seen_columns:
                continue
            seen_columns.add(normalized_key)
            ordered_columns.append(normalized_key)

    if not ordered_columns:
        ordered_columns = ['value']

    safe_ordered_columns = build_safe_csv_headers(ordered_columns)
    output_buffer = io.StringIO()
    writer = csv.DictWriter(output_buffer, fieldnames=safe_ordered_columns)
    writer.writeheader()
    for entry in entries or []:
        serialized_row = {}
        if isinstance(entry, dict):
            for field_name, safe_field_name in zip(ordered_columns, safe_ordered_columns):
                serialized_row[safe_field_name] = _serialize_tabular_generated_output_value(entry.get(field_name))
        writer.writerow(serialized_row)
    return output_buffer.getvalue()


def _sanitize_tabular_generated_output_base_name(file_name):
    base_name = os.path.splitext(str(file_name or '').strip())[0]
    normalized_base_name = re.sub(r'[^A-Za-z0-9._-]+', '_', base_name).strip('._')
    return normalized_base_name or 'tabular_output'


def _normalize_tabular_generated_output_field_label(value):
    expanded_value = re.sub(r'([a-z0-9])([A-Z])', r'\1 \2', str(value or '').strip())
    return re.sub(r'[^a-z0-9]+', ' ', expanded_value.casefold()).strip()


def _select_tabular_generated_output_scalar_value(row, candidate_labels):
    normalized_candidate_labels = {
        _normalize_tabular_generated_output_field_label(candidate_label)
        for candidate_label in (candidate_labels or [])
        if _normalize_tabular_generated_output_field_label(candidate_label)
    }
    if not normalized_candidate_labels:
        return ''

    for column_name, column_value in (row or {}).items():
        if isinstance(column_value, (dict, list, tuple, set)):
            continue

        rendered_value = str(column_value or '').strip()
        if not rendered_value:
            continue

        normalized_column_name = _normalize_tabular_generated_output_field_label(column_name)
        if normalized_column_name in normalized_candidate_labels:
            return rendered_value

    return ''


def _is_tabular_generated_output_attachment_column_name(column_name):
    normalized_column_name = _normalize_tabular_generated_output_field_label(column_name)
    if not normalized_column_name:
        return False

    column_tokens = set(normalized_column_name.split())
    if column_tokens & {
        'attachment',
        'attachments',
        'appendix',
        'appendices',
        'document',
        'documents',
        'exhibit',
        'exhibits',
        'file',
        'files',
        'filename',
        'filenames',
        'pdf',
        'pdfs',
        'supporting',
    }:
        return True

    condensed_label = normalized_column_name.replace(' ', '')
    return any(
        keyword in condensed_label
        for keyword in (
            'attachedfile',
            'attachedfiles',
            'attachmentname',
            'attachmentnames',
            'documentfile',
            'documentfiles',
            'documentname',
            'documentnames',
            'referencefile',
            'referencefiles',
            'supportingfile',
            'supportingfiles',
            'supportingdocument',
            'supportingdocuments',
        )
    )


def _split_tabular_generated_output_attachment_names(value):
    if isinstance(value, list):
        raw_candidates = value
    else:
        rendered_value = str(value or '').strip()
        if not rendered_value:
            return []

        raw_candidates = None
        if rendered_value.startswith('['):
            try:
                parsed_value = json.loads(rendered_value)
            except (TypeError, ValueError, json.JSONDecodeError):
                parsed_value = None
            if isinstance(parsed_value, list):
                raw_candidates = parsed_value

        if raw_candidates is None:
            raw_candidates = re.split(r'[;|\n]+', rendered_value)

    attachment_names = []
    seen_attachment_names = set()
    for raw_candidate in raw_candidates:
        rendered_candidate = str(raw_candidate or '').strip().strip('"').strip("'")
        if not rendered_candidate:
            continue

        lowered_candidate = rendered_candidate.casefold()
        if lowered_candidate in seen_attachment_names:
            continue

        seen_attachment_names.add(lowered_candidate)
        attachment_names.append(rendered_candidate)

    return attachment_names


def _extract_tabular_generated_output_attachment_names(row, source_file_name=None):
    attachment_names = []
    seen_attachment_names = set()

    def add_attachment_name(candidate_name):
        rendered_candidate_name = str(candidate_name or '').strip()
        if not rendered_candidate_name:
            return
        if source_file_name and rendered_candidate_name.casefold() == str(source_file_name).strip().casefold():
            return

        lowered_candidate_name = rendered_candidate_name.casefold()
        if lowered_candidate_name in seen_attachment_names:
            return

        seen_attachment_names.add(lowered_candidate_name)
        attachment_names.append(rendered_candidate_name)

    existing_attachment_names = row.get('attachment_names') if isinstance(row, dict) else None
    for attachment_name in _split_tabular_generated_output_attachment_names(existing_attachment_names or []):
        add_attachment_name(attachment_name)

    if isinstance(row, dict):
        referenced_documents = row.get('referenced_documents')
        if isinstance(referenced_documents, list):
            for referenced_document in referenced_documents:
                if not isinstance(referenced_document, dict):
                    continue
                add_attachment_name(referenced_document.get('file_name'))

        direct_file_name = str(row.get('file_name') or '').strip()
        if direct_file_name and _is_tabular_related_document_candidate(direct_file_name):
            add_attachment_name(direct_file_name)

        related_reference_values = row.get('_related_document_reference_values')
        if isinstance(related_reference_values, dict):
            for column_name, column_value in related_reference_values.items():
                if not _is_tabular_generated_output_attachment_column_name(column_name):
                    continue
                for attachment_name in _split_tabular_generated_output_attachment_names(column_value):
                    add_attachment_name(attachment_name)

        for column_name, column_value in row.items():
            if not _is_tabular_generated_output_attachment_column_name(column_name):
                continue
            if isinstance(column_value, (dict, list, tuple, set)):
                continue
            for attachment_name in _split_tabular_generated_output_attachment_names(column_value):
                add_attachment_name(attachment_name)

    return attachment_names


def _build_tabular_generated_output_attachment_text(row):
    if not isinstance(row, dict):
        return ''

    return _select_tabular_generated_output_scalar_value(
        row,
        candidate_labels=('attachment_text', 'attachment text', 'letter_text', 'letter text'),
    )


def _compact_tabular_generated_output_referenced_documents(referenced_documents):
    compact_documents = []
    for referenced_document in referenced_documents or []:
        if not isinstance(referenced_document, dict):
            continue

        compact_document = {}
        for field_name in TABULAR_GENERATED_OUTPUT_REFERENCED_DOCUMENT_FIELDS:
            field_value = referenced_document.get(field_name)
            if field_value in (None, '', [], {}):
                continue
            if field_name == 'excerpt':
                field_value = _truncate_tabular_related_document_excerpt(field_value)
            compact_document[field_name] = field_value

        if not compact_document.get('file_name') and not compact_document.get('excerpt'):
            continue

        compact_documents.append(compact_document)
        if len(compact_documents) >= TABULAR_RELATED_DOCUMENT_MAX_MATCHES_PER_ROW:
            break

    return compact_documents


def _dump_tabular_generated_output_json(value):
    return json.dumps(value, default=str, ensure_ascii=False, separators=(',', ':'))


def _get_tabular_generated_output_batch_budget(settings=None):
    settings = settings or {}
    return {
        'max_rows': _bounded_int(
            settings.get('tabular_generated_output_max_batch_rows'),
            default=TABULAR_STRUCTURED_EXPORT_MAX_BATCH_ROWS,
            minimum=TABULAR_STRUCTURED_EXPORT_MIN_BATCH_ROWS,
            maximum=TABULAR_STRUCTURED_EXPORT_HARD_MAX_BATCH_ROWS,
        ),
        'max_chars': _bounded_int(
            settings.get('tabular_generated_output_max_batch_chars'),
            default=TABULAR_STRUCTURED_EXPORT_MAX_BATCH_CHARS,
            minimum=TABULAR_STRUCTURED_EXPORT_MIN_BATCH_CHARS,
            maximum=TABULAR_STRUCTURED_EXPORT_HARD_MAX_BATCH_CHARS,
        ),
    }


def _build_tabular_generated_output_input_row(row, source_file_name=None):
    if not isinstance(row, dict):
        return row

    normalized_row = dict(row)
    referenced_documents = row.get('referenced_documents')
    if isinstance(referenced_documents, list):
        compact_referenced_documents = _compact_tabular_generated_output_referenced_documents(referenced_documents)
        if compact_referenced_documents:
            normalized_row['referenced_documents'] = compact_referenced_documents
        else:
            normalized_row.pop('referenced_documents', None)

    comment_id = _select_tabular_generated_output_scalar_value(
        normalized_row,
        candidate_labels=('comment_id', 'comment id', 'id', 'submission_id', 'submission id'),
    )
    if comment_id and not str(normalized_row.get('comment_id') or '').strip():
        normalized_row['comment_id'] = comment_id

    body_text = _select_tabular_generated_output_scalar_value(
        normalized_row,
        candidate_labels=(
            'body_text',
            'body text',
            'comment_text',
            'comment text',
            'comment',
            'submission_text',
            'submission text',
            'public comment',
            'text',
        ),
    )
    if body_text and not str(normalized_row.get('body_text') or '').strip():
        normalized_row['body_text'] = body_text

    source_file = _select_tabular_generated_output_scalar_value(
        normalized_row,
        candidate_labels=('source_file', 'source file', 'source_name', 'source name', 'workbook_name', 'workbook name', 'csv_name', 'csv name'),
    ) or str(source_file_name or '').strip()
    if source_file and not str(normalized_row.get('source_file') or '').strip():
        normalized_row['source_file'] = source_file

    attachment_names = _extract_tabular_generated_output_attachment_names(
        normalized_row,
        source_file_name=source_file_name,
    )
    if attachment_names:
        normalized_row['attachment_names'] = attachment_names
        if not str(normalized_row.get('file_name') or '').strip():
            normalized_row['file_name'] = attachment_names[0]

    attachment_text = _build_tabular_generated_output_attachment_text(normalized_row)
    if attachment_text:
        normalized_row['attachment_text'] = attachment_text

    if attachment_names or attachment_text:
        normalized_row['attachment_present'] = True

    for internal_field in TABULAR_GENERATED_OUTPUT_INTERNAL_ROW_FIELDS:
        normalized_row.pop(internal_field, None)

    return normalized_row


def _build_tabular_generated_output_file_name(source_file_name, output_format):
    timestamp_suffix = datetime.utcnow().strftime('%Y%m%d_%H%M%S')
    normalized_base_name = _sanitize_tabular_generated_output_base_name(source_file_name)
    normalized_extension = normalize_generated_output_format(output_format)
    return f"{normalized_base_name}_generated_{timestamp_suffix}.{normalized_extension}"


def _build_tabular_generated_output_row_batches(rows, settings=None):
    return build_tabular_generated_output_row_batches(rows, settings=settings)


def _build_tabular_generated_output_candidate_diagnostics(invocations):
    return [
        _build_tabular_generated_output_candidate_diagnostic(invocation)
        for invocation in (invocations or [])
    ]


def _build_tabular_generated_output_query_descriptor(
    source_candidate,
    user_id,
    conversation_id,
    settings,
):
    if not isinstance(source_candidate, dict):
        return None
    function_name = str(source_candidate.get('function_name') or '').strip()
    if function_name not in {'query_tabular_data', 'filter_rows', 'search_rows'}:
        return None

    source_parameters = source_candidate.get('source_parameters') or {}
    source_descriptor = source_candidate.get('source_descriptor') or {}
    source_descriptor_error = str(
        source_candidate.get('source_descriptor_error') or ''
    ).strip()
    if source_descriptor_error:
        raise ValueError(source_descriptor_error)

    query_expression = str(source_descriptor.get('query_expression') or '').strip()
    descriptor_source_function = str(
        source_descriptor.get('source_function') or 'query_tabular_data'
    ).strip()
    if (
        not query_expression
        or source_descriptor.get('kind') != 'query_tabular_data'
        or descriptor_source_function != function_name
        or str(source_descriptor.get('filename') or '') != str(source_candidate.get('filename') or '')
    ):
        return None
    if (
        function_name == 'query_tabular_data'
        and query_expression != str(source_parameters.get('query_expression') or '').strip()
    ):
        return None
    if str(source_descriptor.get('return_columns') or '').strip() != str(
        source_parameters.get('return_columns') or ''
    ).strip():
        return None
    validate_tabular_csv_query_expression(query_expression)

    batch_budget = _get_tabular_generated_output_batch_budget(settings)
    descriptor = dict(source_descriptor)
    descriptor['expected_row_count'] = _safe_int(source_candidate.get('total_matches'))
    descriptor['batch_max_rows'] = batch_budget['max_rows']
    descriptor['batch_max_chars'] = batch_budget['max_chars']
    return descriptor


def _build_direct_tabular_generated_output_source(
    user_question,
    file_contexts,
    user_id,
    conversation_id,
    settings,
    action_mode=None,
    planner_metadata=None,
):
    """Build a replayable full-tabular source descriptor without requiring a prior tool page."""
    generated_output_requested = question_requests_tabular_generated_output(user_question)
    hierarchical_analysis_requested = question_requests_tabular_hierarchical_analysis(user_question)
    exhaustive_row_output_requested = question_requests_tabular_exhaustive_row_output(user_question)
    durable_task_type = _get_tabular_generated_output_task_type(
        generated_output_requested,
        hierarchical_analysis_requested,
        settings,
        action_mode=action_mode,
        exhaustive_row_output_requested=exhaustive_row_output_requested,
    )
    analysis_only_requested = durable_task_type == TABULAR_RUN_TASK_HIERARCHICAL_ANALYSIS
    combined_requested = durable_task_type == TABULAR_RUN_TASK_COMBINED
    if generated_output_requested and str(action_mode or '').strip().lower() == 'analyze' and not durable_task_type:
        return None
    if not generated_output_requested and not analysis_only_requested and not exhaustive_row_output_requested:
        return None
    if (
        hierarchical_analysis_requested
        and not generated_output_requested
        and not analysis_only_requested
        and not exhaustive_row_output_requested
    ):
        return None

    normalized_contexts = dedupe_tabular_file_contexts(file_contexts)
    if len(normalized_contexts) != 1:
        return None

    file_context = normalized_contexts[0]
    file_name = str(file_context.get('file_name') or '').strip()
    source_format = os.path.splitext(file_name)[1].lower().lstrip('.')
    if source_format not in TABULAR_EXTENSIONS:
        return None

    from semantic_kernel_plugins.tabular_processing_plugin import TabularProcessingPlugin

    source_hint = str(file_context.get('source_hint') or 'workspace').strip().lower() or 'workspace'
    group_id = file_context.get('group_id')
    public_workspace_id = file_context.get('public_workspace_id')
    tabular_plugin = TabularProcessingPlugin()
    query_expression = 'index == index'
    container_name = None
    blob_path = None
    storage_locator = file_context.get('storage_locator') if isinstance(file_context.get('storage_locator'), dict) else {}
    if storage_locator.get('container') and storage_locator.get('blob_path'):
        container_name = str(storage_locator.get('container') or '').strip()
        blob_path = str(storage_locator.get('blob_path') or '').strip()
    else:
        container_name, blob_path = tabular_plugin._resolve_blob_location_with_fallback(
            user_id,
            conversation_id,
            file_name,
            source_hint,
            group_id=group_id,
            public_workspace_id=public_workspace_id,
        )

    selected_sheet = None
    sheet_names = []
    source_sample_rows = []
    if source_format == 'csv':
        query_result = tabular_plugin._query_csv_data_in_bounded_chunks(
            container_name,
            blob_path,
            file_name,
            query_expression,
            return_columns=None,
            start_row=0,
            max_rows=5,
        )
        result_payload = json.loads(str(query_result or '{}'))
        row_count = _safe_int(result_payload.get('total_matches'))
        source_sample_rows = [
            row
            for row in (result_payload.get('data') or [])
            if isinstance(row, dict)
        ][:5]
        internal_metadata = getattr(query_result, 'internal_metadata', {}) or {}
        source_descriptor = internal_metadata.get('tabular_generated_export_source') or {}
        source_authorization = internal_metadata.get('tabular_source_authorization') or {}
    else:
        requested_sheet = str(file_context.get('selected_sheet') or '').strip() or None
        workbook_metadata = tabular_plugin._get_workbook_metadata(container_name, blob_path)
        if requested_sheet:
            selected_sheet, _ = tabular_plugin._resolve_sheet_selection(
                container_name,
                blob_path,
                sheet_name=requested_sheet,
                require_explicit_sheet=True,
            )
            sheet_names = [selected_sheet]
        else:
            sheet_names = list(workbook_metadata.get('sheet_names') or [])
        if not sheet_names:
            raise ValueError('Direct tabular durable source had no readable worksheets')

        row_count = 0
        for sheet_name in sheet_names:
            source_dataframe = tabular_plugin._read_tabular_blob_to_dataframe(
                container_name,
                blob_path,
                sheet_name=sheet_name,
                require_explicit_sheet=True,
            )
            source_dataframe = tabular_plugin._try_numeric_conversion(source_dataframe)
            filtered_dataframe, _ = tabular_plugin._apply_query_expression_with_fallback(
                source_dataframe,
                query_expression=query_expression,
                normalize_match=False,
            )
            row_count += len(filtered_dataframe)
            remaining_sample_rows = 5 - len(source_sample_rows)
            if remaining_sample_rows > 0:
                sample_dataframe = filtered_dataframe.head(remaining_sample_rows)
                source_sample_rows.extend(
                    tabular_plugin._build_row_output_records(
                        sample_dataframe,
                        list(sample_dataframe.columns),
                    )
                )

        blob_version = tabular_plugin._get_tabular_blob_version(
            container_name,
            blob_path,
            refresh=True,
        )
        source_descriptor = tabular_plugin._build_generated_export_query_descriptor_from_location(
            container_name=container_name,
            blob_path=blob_path,
            filename=file_name,
            query_expression=query_expression,
            return_columns=None,
            expected_row_count=row_count,
            blob_version=blob_version,
            selected_sheet=selected_sheet,
            sheet_names=sheet_names,
        )
        source_authorization = tabular_plugin._build_source_authorization_from_location(
            container_name,
            blob_path,
            blob_version=blob_version,
        )
    if row_count <= 0:
        raise ValueError('Direct tabular durable source had no rows to process')
    if not source_descriptor:
        raise ValueError('Direct tabular durable source descriptor could not be created')

    batch_budget = _get_tabular_generated_output_batch_budget(settings)
    source_descriptor = dict(source_descriptor)
    serialized_sample_row_sizes = [
        len(_dump_tabular_generated_output_json(row))
        for row in source_sample_rows
        if isinstance(row, dict)
    ]
    source_descriptor.update({
        'expected_row_count': row_count,
        'batch_max_rows': batch_budget['max_rows'],
        'batch_max_chars': batch_budget['max_chars'],
        'estimated_serialized_row_chars': (
            max(
                [_safe_int(source_descriptor.get('estimated_serialized_row_chars'))]
                + serialized_sample_row_sizes
            )
        ),
    })
    output_format = (
        str((planner_metadata or {}).get('output_format') or '').strip().lower()
        or get_tabular_generated_output_format(user_question)
        or 'md'
    )
    queued_output_format = 'md' if analysis_only_requested else output_format
    return {
        'file_context': file_context,
        'source_candidate': {
            'function_name': 'query_tabular_data',
            'filename': file_name,
            'selected_sheet': selected_sheet or ('ALL (workbook order)' if len(sheet_names) > 1 else ''),
            'source_parameters': {
                'source': source_hint,
                'group_id': group_id,
                'public_workspace_id': public_workspace_id,
                'query_expression': query_expression,
                'return_columns': None,
                'sheet_name': selected_sheet,
            },
            'source_descriptor': source_descriptor,
            'source_authorization': source_authorization,
            'rows': [],
            'row_count': 0,
            'total_matches': row_count,
            'full_result_available': False,
            'page_count': 0,
            'diagnostics': [{
                'function_name': 'direct_source_descriptor',
                'file_name': file_name,
                'total_matches': row_count,
                'full_result_available': False,
            }],
        },
        'source_descriptor': source_descriptor,
        'task_type': durable_task_type,
        'analysis_objective': user_question if analysis_only_requested or combined_requested else None,
        'output_format': queued_output_format,
        'row_count': row_count,
        'batch_count_estimate': max(1, math.ceil(row_count / max(batch_budget['max_rows'], 1))),
        'analysis_only_requested': analysis_only_requested,
        'combined_requested': combined_requested,
        'exhaustive_row_output_requested': exhaustive_row_output_requested,
    }


def maybe_queue_direct_tabular_generated_output(
    user_question,
    file_contexts,
    user_id,
    conversation_id,
    gpt_model,
    settings,
    thought_callback=None,
    model_context=None,
    cancel_requested=None,
    request_correlation_id=None,
    planner_metadata=None,
):
    """Queue an exhaustive tabular generated-output run directly from an authorized source."""
    if action_withheld(user_question, ACTION_BACKGROUND_RUN, conversation_id=conversation_id):
        return None
    parity_classifier = classify_tabular_parity_request
    parity_emitter = emit_tabular_parity_event
    parity_result_builder = build_tabular_parity_planner_result
    parity_result = parity_classifier(user_question) if callable(parity_classifier) else None
    planner_action_mode = str((planner_metadata or {}).get('action_mode') or '').strip().lower()
    parity_mode = planner_action_mode if planner_action_mode in {'search', 'analyze'} else 'search'

    def emit_direct_parity_event(event_name, planner_result=None, metrics=None, dimensions=None, level=None):
        if not callable(parity_emitter):
            return None
        kwargs = {
            'planner_result': planner_result or parity_result,
            'metrics': metrics,
            'dimensions': dimensions,
        }
        if level is not None:
            kwargs['level'] = level
        return parity_emitter(settings, event_name, parity_mode, **kwargs)

    emit_direct_parity_event(
        'classification_started',
        metrics={'source_count': len(file_contexts or [])},
    )
    emit_direct_parity_event(
        'classification_completed',
        metrics={'source_count': len(file_contexts or [])},
    )
    emit_direct_parity_event(
        'durable_preflight_attempted',
        metrics={'source_count': len(file_contexts or [])},
    )
    try:
        direct_source = _build_direct_tabular_generated_output_source(
            user_question,
            file_contexts,
            user_id,
            conversation_id,
            settings,
            action_mode=planner_action_mode,
            planner_metadata=planner_metadata,
        )
        if not direct_source:
            emit_direct_parity_event(
                'durable_preflight_declined',
                metrics={'source_count': len(file_contexts or [])},
                dimensions={'reason_code': 'no_direct_source'},
            )
            return None

        raise_if_mixed_source_cancelled(
            cancel_requested,
            'export',
            request_correlation_id=request_correlation_id,
        )
        background_run = queue_tabular_generated_output_run(
            user_id=user_id,
            conversation_id=conversation_id,
            user_question=user_question,
            source_candidate=direct_source['source_candidate'],
            output_format=direct_source['output_format'],
            row_batches=None,
            gpt_model=gpt_model,
            settings=settings,
            model_context=model_context,
            source_descriptor=direct_source['source_descriptor'],
            task_type=direct_source.get('task_type') or None,
            analysis_objective=direct_source.get('analysis_objective'),
            planner_metadata=planner_metadata,
        )
        background_metadata = build_background_tabular_generated_output_metadata(background_run)
        actual_batch_count = (
            _safe_int(background_metadata.get('batch_count'))
            or direct_source['batch_count_estimate']
        )
        accepted_parity_result = parity_result
        if callable(parity_result_builder):
            accepted_parity_result = parity_result_builder(
                direct_source.get('task_type') or getattr(parity_result, 'execution_contract', 'structured_export'),
                execution_state=TABULAR_PARITY_STATE_QUEUED,
                requires_full_source=True,
                requires_structured_artifact=not direct_source.get('analysis_only_requested'),
                requested_output_format=direct_source.get('output_format'),
                decision_reason_code=getattr(parity_result, 'decision_reason_code', 'direct_source_backed_preflight'),
                generated_tabular_outputs=[background_metadata],
            )
        emit_direct_parity_event(
            'durable_preflight_accepted',
            planner_result=accepted_parity_result,
            metrics={
                'source_count': len(file_contexts or []),
                'row_count': direct_source.get('row_count'),
                'batch_count_estimate': actual_batch_count,
            },
        )
        emit_direct_parity_event(
            'response_metadata_emitted',
            planner_result=accepted_parity_result,
            metrics={'generated_output_count': 1},
        )
        if callable(thought_callback):
            output_label = str(direct_source['output_format'] or 'json').upper()
            if direct_source.get('combined_requested'):
                title = 'Queued exhaustive tabular analysis and export from the selected tabular source'
            elif direct_source.get('analysis_only_requested'):
                title = 'Queued exhaustive tabular analysis from the selected tabular source'
            else:
                title = f'Queued exhaustive {output_label} export from the selected tabular source'
            thought_payload = {
                'step_type': 'tabular_analysis',
                'content': title,
                'detail': (
                    f"run_id={background_metadata.get('export_run_id')}; "
                    f"rows={direct_source['row_count']}; batches={actual_batch_count}; checkpointed=true"
                ),
                'activity': build_tabular_post_processing_activity_payload(
                    'tabular.generated_output',
                    title,
                    'running',
                    phase='queued',
                    output_format=direct_source['output_format'],
                    file_name=direct_source['source_candidate'].get('filename'),
                    batch_index=0,
                    batch_count=actual_batch_count,
                ),
            }
            maybe_callback_result = thought_callback(thought_payload)
            if inspect.isawaitable(maybe_callback_result):
                asyncio.run(maybe_callback_result)

        log_event(
            '[TABULAR_GENERATED_OUTPUT] Queued direct source-backed generated output run',
            {
                'conversation_id': conversation_id,
                'source_file_name': direct_source['source_candidate'].get('filename'),
                'row_count': direct_source['row_count'],
                'batch_count_estimate': actual_batch_count,
                'task_type': direct_source.get('task_type') or 'structured_export',
                'output_format': direct_source['output_format'],
                'export_run_id': background_metadata.get('export_run_id'),
            },
            level=logging.INFO,
        )
        return background_metadata
    except MixedSourceCancellationError:
        raise
    except RequestIntentWithheldError:
        return None
    except Exception as exc:
        emit_direct_parity_event(
            'durable_preflight_failed',
            metrics={'source_count': len(file_contexts or [])},
            dimensions={'error_type': exc.__class__.__name__},
            level=logging.WARNING,
        )
        log_event(
            '[TABULAR_GENERATED_OUTPUT] Direct source-backed generated output queueing skipped',
            {
                'conversation_id': conversation_id,
                'file_count': len(file_contexts or []),
                'error_type': exc.__class__.__name__,
                'error': str(exc)[:500],
            },
            level=logging.WARNING,
            exceptionTraceback=True,
        )
        normalized_contexts = dedupe_tabular_file_contexts(file_contexts)
        if question_requests_tabular_generated_output(user_question) and len(normalized_contexts) == 1:
            file_context = normalized_contexts[0]
            file_name = str(file_context.get('file_name') or '').strip()
            source_format = os.path.splitext(file_name)[1].lower().lstrip('.')
            if source_format in TABULAR_EXTENSIONS:
                return _build_failed_tabular_generated_output_metadata(
                    {
                        'filename': file_name,
                        'selected_sheet': file_context.get('selected_sheet'),
                        'total_matches': 0,
                    },
                    get_tabular_generated_output_format(user_question) or 'csv',
                    'The downloadable tabular artifact could not be queued. No inline row output was generated.',
                )
        return None


def _build_tabular_generated_output_source_authorization(source_candidate):
    exact_source_authorization = (source_candidate or {}).get('source_authorization') or {}
    if (
        exact_source_authorization.get('source')
        and exact_source_authorization.get('container')
        and exact_source_authorization.get('blob_path')
    ):
        return dict(exact_source_authorization)

    source_parameters = (source_candidate or {}).get('source_parameters') or {}
    source = str(source_parameters.get('source') or 'chat').strip().lower()
    if source not in {'chat', 'workspace', 'group', 'public'}:
        source = 'chat'

    authorized_context = dict(getattr(g, 'authorized_chat_context', {}) or {})
    scope_id = None
    if source == 'group':
        scope_id = str(
            source_parameters.get('group_id')
            or authorized_context.get('active_group_id')
            or ''
        ).strip() or None
    elif source == 'public':
        scope_id = str(
            source_parameters.get('public_workspace_id')
            or authorized_context.get('active_public_workspace_id')
            or ''
        ).strip() or None
    return {
        'source': source,
        'scope_id': scope_id,
    }


def _build_failed_tabular_generated_output_metadata(source_candidate, output_format, reason):
    normalized_output_format = str(output_format or 'json').strip().lower() or 'json'
    row_count = _safe_int((source_candidate or {}).get('total_matches'))
    failure_reason = str(reason or 'The exhaustive export could not be prepared.').strip()
    return {
        'capability': 'tabular',
        'background_export': True,
        'status': 'failed',
        'status_label': 'Failed',
        'status_tone': 'danger',
        'status_detail': failure_reason,
        'retryable_failure': False,
        'can_resume': False,
        'can_cancel': False,
        'suppress_assistant_table_export': True,
        'file_name': _build_tabular_generated_output_file_name(
            (source_candidate or {}).get('filename'),
            normalized_output_format,
        ),
        'output_format': normalized_output_format,
        'row_count': row_count,
        'processed_rows': 0,
        'source_file_name': (source_candidate or {}).get('filename'),
        'selected_sheet': (source_candidate or {}).get('selected_sheet'),
        'summary': failure_reason,
    }


def _build_tabular_generated_output_batch_prompt(
    user_question,
    batch_rows,
    batch_index,
    total_batches,
    source_candidate,
    output_schema=None,
):
    source_file_name = str(source_candidate.get('filename') or 'unknown file').strip() or 'unknown file'
    selected_sheet = str(source_candidate.get('selected_sheet') or '').strip()
    batch_rows_json = _dump_tabular_generated_output_json(batch_rows)
    selected_sheet_line = f"Worksheet: {selected_sheet}\n" if selected_sheet else ''
    model_output_schema = [
        field_name
        for field_name in (output_schema or [])
        if field_name not in {'source_row_number', 'source_row_identity'}
    ]
    output_schema_line = (
        f'Use exactly these output fields for every object, in this order: '
        f'{json.dumps(model_output_schema, ensure_ascii=False)}.\n'
        if model_output_schema
        else ''
    )

    return (
        'Transform the tabular input rows below into structured output for the user.\n\n'
        f'User instructions:\n{user_question}\n\n'
        'Return ONLY a valid JSON array.\n'
        f'Return exactly {len(batch_rows)} JSON object(s), one per input row, in the same order.\n'
        f'{output_schema_line}'
        'Copy __simplechat_source_row_token exactly from each input row into its matching output object. '
        'Do not include the other fields beginning with __simplechat_source_ in generated objects.\n'
        'Do not drop, merge, summarize, or cap rows.\n'
        'Input rows may include normalized helper fields such as comment_id, body_text, source_file, attachment_present, attachment_names, and attachment_text. Use those normalized fields when they are present.\n'
        'Input rows may include a referenced_documents array containing row-linked evidence from explicitly referenced non-tabular documents. Use that evidence as part of the source row context when it is relevant to the requested output.\n'
        'If referenced_documents contains excerpt text or attachment_text is present, treat that excerpt content as available attachment text. Do not say attachment text is unavailable when such excerpts are present.\n'
        'If a requested field cannot be derived, include the field with null or an empty string instead of omitting the row.\n'
        'Do not wrap the JSON in markdown fences.\n\n'
        f'Source file: {source_file_name}\n'
        f'{selected_sheet_line}'
        f'Batch: {batch_index + 1}/{total_batches}\n\n'
        f'Input rows:\n{batch_rows_json}'
    )


def _truncate_tabular_generated_output_response_preview(response_content, max_chars=400):
    cleaned = _clean_tabular_generated_json_code_fence(response_content)
    normalized = re.sub(r'\s+', ' ', cleaned).strip()
    if not normalized:
        return ''
    if len(normalized) <= max_chars:
        return normalized
    return f"{normalized[:max_chars]}..."


async def _generate_tabular_structured_output_entries(
    user_question,
    source_candidate,
    gpt_model,
    settings,
    output_format='json',
    thought_callback=None,
    user_id=None,
    conversation_id=None,
    model_context=None,
    token_usage_callback=None,
):
    from semantic_kernel.contents.chat_history import ChatHistory as SKChatHistory

    normalized_rows = [
        _build_tabular_generated_output_input_row(
            row,
            source_file_name=source_candidate.get('filename'),
        )
        for row in (source_candidate.get('rows') or [])
    ]
    rows = _prepare_tabular_source_rows(normalized_rows)
    if not rows:
        return None

    chat_service, _ = build_semantic_kernel_chat_service_for_model(
        gpt_model,
        settings,
        service_id='tabular-generated-output',
        model_context=model_context,
    )

    normalized_output_format = normalize_generated_output_format(output_format)
    output_format_label = normalized_output_format.upper()
    batch_budget = _get_tabular_generated_output_batch_budget(settings)
    row_batches = _build_tabular_generated_output_row_batches(rows, settings=settings)
    total_batches = len(row_batches)
    log_event(
        '[TABULAR_GENERATED_OUTPUT] Preparing structured export batches',
        {
            'source_file_name': source_candidate.get('filename'),
            'output_format': normalized_output_format,
            'row_count': len(rows),
            'batch_count': total_batches,
            'batch_row_budget': batch_budget['max_rows'],
            'batch_char_budget': batch_budget['max_chars'],
        },
        debug_only=True,
    )
    await emit_tabular_post_processing_thought(
        thought_callback,
        f"Preparing structured {output_format_label} export from tabular results",
        detail=f"rows={len(rows)}; batches={total_batches}",
        activity=build_tabular_post_processing_activity_payload(
            'tabular.generated_output',
            f"Preparing structured {output_format_label} export",
            'running',
            phase='structuring',
            output_format=normalized_output_format,
            file_name=source_candidate.get('filename'),
            batch_index=0,
            batch_count=total_batches,
        ),
    )

    if should_queue_tabular_generated_output_background(len(rows), total_batches, settings):
        if user_id and conversation_id:
            background_run = queue_tabular_generated_output_run(
                user_id=user_id,
                conversation_id=conversation_id,
                user_question=user_question,
                source_candidate=source_candidate,
                output_format=normalized_output_format,
                row_batches=row_batches,
                gpt_model=gpt_model,
                settings=settings,
                model_context=model_context,
            )
            background_metadata = build_background_tabular_generated_output_metadata(background_run)
            await emit_tabular_post_processing_thought(
                thought_callback,
                f"Queued structured {output_format_label} export to continue in the background",
                detail=(
                    f"run_id={background_metadata.get('export_run_id')}; "
                    f"rows={len(rows)}; batches={total_batches}; checkpointed=true"
                ),
                activity=build_tabular_post_processing_activity_payload(
                    'tabular.generated_output',
                    f"Structured {output_format_label} export queued",
                    'running',
                    phase='queued',
                    output_format=normalized_output_format,
                    file_name=source_candidate.get('filename'),
                    batch_index=0,
                    batch_count=total_batches,
                ),
            )
            return background_metadata

        log_event(
            '[TABULAR_GENERATED_OUTPUT] Background export was eligible but lacked user or conversation context',
            {
                'source_file_name': source_candidate.get('filename'),
                'output_format': normalized_output_format,
                'row_count': len(rows),
                'batch_count': total_batches,
                'has_user_id': bool(user_id),
                'has_conversation_id': bool(conversation_id),
            },
            level=logging.WARNING,
        )

    merged_entries = []
    output_schema = None
    for batch_index, batch_rows in enumerate(row_batches):
        batch_number = batch_index + 1
        log_event(
            '[TABULAR_GENERATED_OUTPUT] Building structured export batch',
            {
                'source_file_name': source_candidate.get('filename'),
                'output_format': normalized_output_format,
                'batch_number': batch_number,
                'batch_count': total_batches,
                'row_count': len(batch_rows),
            },
            debug_only=True,
        )
        await emit_tabular_post_processing_thought(
            thought_callback,
            f"Building structured {output_format_label} export batch {batch_number} of {total_batches}",
            detail=f"batch={batch_number}/{total_batches}; rows={len(batch_rows)}",
            activity=build_tabular_post_processing_activity_payload(
                'tabular.generated_output',
                f"Structured {output_format_label} export (batch {batch_number} of {total_batches})",
                'running',
                phase='structuring',
                output_format=normalized_output_format,
                file_name=source_candidate.get('filename'),
                batch_index=batch_number,
                batch_count=total_batches,
            ),
        )
        batch_prompt = _build_tabular_generated_output_batch_prompt(
            user_question,
            batch_rows,
            batch_index,
            total_batches,
            source_candidate,
            output_schema=output_schema,
        )

        parsed_entries = None
        for attempt_number in range(1, TABULAR_STRUCTURED_EXPORT_MAX_RETRY_ATTEMPTS + 1):
            chat_history = SKChatHistory()
            chat_history.add_system_message(
                'You transform tabular input rows into deterministic structured output. '
                'Return only a valid JSON array with one object per input row. '
                'Never add markdown, explanation text, or omit rows.'
            )
            if attempt_number > 1:
                await emit_tabular_post_processing_thought(
                    thought_callback,
                    f"Retrying structured {output_format_label} export batch {batch_number} of {total_batches}",
                    detail=f"batch={batch_number}/{total_batches}; attempt={attempt_number}",
                    activity=build_tabular_post_processing_activity_payload(
                        'tabular.generated_output',
                        f"Structured {output_format_label} export retry (batch {batch_number} of {total_batches})",
                        'running',
                        phase='structuring',
                        output_format=normalized_output_format,
                        file_name=source_candidate.get('filename'),
                        batch_index=batch_number,
                        batch_count=total_batches,
                    ),
                )
                chat_history.add_system_message(
                    f'The previous attempt did not return the required {len(batch_rows)} JSON object(s). '
                    'Retry now and preserve the input row count exactly.'
                )
            chat_history.add_user_message(batch_prompt)

            execution_settings = AzureChatPromptExecutionSettings(service_id='tabular-generated-output')
            result = await guard_chat_service(chat_service).get_chat_message_contents(chat_history, execution_settings)
            if result:
                _publish_tabular_response_token_usage(
                    result[0],
                    token_usage_callback,
                )
            raw_response_content = result[0].content if result and result[0].content else ''
            if result and result[0].content:
                parsed_entries = _parse_tabular_generated_json_entries(raw_response_content)
            parsed_entry_count = len(parsed_entries) if parsed_entries is not None else 0
            validation_error = None
            if parsed_entries is not None and parsed_entry_count == len(batch_rows):
                try:
                    parsed_entries, candidate_output_schema = _normalize_generated_batch_entries(
                        batch_rows,
                        parsed_entries,
                        expected_output_schema=output_schema,
                    )
                    output_schema = candidate_output_schema
                except ValueError as exc:
                    validation_error = str(exc)
                    parsed_entries = None
            if parsed_entries is None or parsed_entry_count != len(batch_rows):
                log_event(
                    '[TABULAR_GENERATED_OUTPUT] Structured export batch attempt mismatch',
                    {
                        'source_file_name': source_candidate.get('filename'),
                        'output_format': normalized_output_format,
                        'batch_number': batch_number,
                        'batch_count': total_batches,
                        'attempt_number': attempt_number,
                        'expected_row_count': len(batch_rows),
                        'parsed_row_count': parsed_entry_count,
                        'validation_error': validation_error,
                        'response_char_count': len(raw_response_content),
                        'response_preview': _truncate_tabular_generated_output_response_preview(raw_response_content),
                    },
                    debug_only=True,
                )
            if parsed_entries is not None and len(parsed_entries) == len(batch_rows):
                break

        if parsed_entries is None or len(parsed_entries) != len(batch_rows):
            await emit_tabular_post_processing_thought(
                thought_callback,
                f"Structured {output_format_label} export failed on batch {batch_number} of {total_batches}",
                detail=f"batch={batch_number}/{total_batches}; rows={len(batch_rows)}",
                activity=build_tabular_post_processing_activity_payload(
                    'tabular.generated_output',
                    f"Structured {output_format_label} export failed",
                    'failed',
                    phase='structuring',
                    output_format=normalized_output_format,
                    file_name=source_candidate.get('filename'),
                    batch_index=batch_number,
                    batch_count=total_batches,
                ),
            )
            log_event(
                '[TABULAR_GENERATED_OUTPUT] Structured export batch failed',
                {
                    'source_file_name': source_candidate.get('filename'),
                    'output_format': normalized_output_format,
                    'batch_number': batch_number,
                    'batch_count': total_batches,
                    'row_count': len(batch_rows),
                },
                debug_only=True,
            )
            return None

        merged_entries.extend(parsed_entries)

    return merged_entries


async def maybe_create_tabular_generated_output(
    user_question,
    invocations,
    gpt_model,
    settings,
    conversation_id,
    thought_callback=None,
    user_id=None,
    model_context=None,
    cancel_requested=None,
    request_correlation_id=None,
    token_usage_callback=None,
    mode='search',
    final_result_callback=None,
    analysis_producer=None,
):
    """Build, upload, or queue generated tabular exports and analysis artifacts when requested."""
    raise_if_mixed_source_cancelled(
        cancel_requested,
        'export',
        request_correlation_id=request_correlation_id,
    )
    if action_withheld(user_question, ACTION_BACKGROUND_RUN, conversation_id=conversation_id):
        return None
    generated_output_requested = (
        not action_withheld(user_question, ACTION_FILE_EXPORT, conversation_id=conversation_id)
        and question_requests_tabular_generated_output(user_question)
    )
    hierarchical_analysis_requested = question_requests_tabular_hierarchical_analysis(user_question)
    durable_task_type = _get_tabular_generated_output_task_type(
        generated_output_requested,
        hierarchical_analysis_requested,
        settings,
        action_mode=mode,
    )
    analysis_only_requested = durable_task_type == TABULAR_RUN_TASK_HIERARCHICAL_ANALYSIS
    combined_requested = durable_task_type == TABULAR_RUN_TASK_COMBINED
    if generated_output_requested and str(mode or '').strip().lower() == 'analyze' and not durable_task_type:
        return None
    if hierarchical_analysis_requested and not generated_output_requested and not analysis_only_requested:
        return None
    if not generated_output_requested and not hierarchical_analysis_requested:
        return None

    parity_classifier = classify_tabular_parity_request
    parity_emitter = emit_tabular_parity_event
    parity_result_builder = build_tabular_parity_planner_result
    parity_result = parity_classifier(user_question) if callable(parity_classifier) else None
    fallback_decision = _shared_build_tabular_legacy_post_tool_fallback_decision(
        settings=settings,
        fallback_source='post_tool_generated_output',
    )
    fallback_dimensions = {
        'legacy_post_tool_fallback_contract_version': fallback_decision.get('contract_version'),
        'legacy_post_tool_fallback_mode': fallback_decision.get('mode'),
        'legacy_post_tool_fallback_action': fallback_decision.get('action'),
        'legacy_post_tool_fallback_reason': fallback_decision.get('reason_code'),
        'legacy_post_tool_fallback_should_invoke': str(bool(fallback_decision.get('should_invoke'))).lower(),
    }

    def emit_fallback_parity_event(event_name, planner_result=None, metrics=None, dimensions=None, level=None):
        if not callable(parity_emitter):
            return None
        kwargs = {
            'planner_result': planner_result or parity_result,
            'metrics': metrics,
            'dimensions': dimensions,
        }
        if level is not None:
            kwargs['level'] = level
        return parity_emitter(settings, event_name, mode, **kwargs)

    emit_fallback_parity_event(
        'classification_started',
        metrics={'invocation_count': len(invocations or [])},
    )
    emit_fallback_parity_event(
        'classification_completed',
        metrics={'invocation_count': len(invocations or [])},
    )
    if not fallback_decision.get('should_invoke'):
        emit_fallback_parity_event(
            'post_tool_generated_output_fallback_suppressed',
            metrics={'invocation_count': len(invocations or [])},
            dimensions=fallback_dimensions,
        )
        log_event(
            '[TABULAR_GENERATED_OUTPUT] Legacy post-tool generated output fallback suppressed',
            {
                'conversation_id': conversation_id,
                'mode': mode,
                'invocation_count': len(invocations or []),
                **fallback_dimensions,
            },
            debug_only=True,
        )
        return None

    emit_fallback_parity_event(
        'post_tool_generated_output_fallback_attempted',
        metrics={'invocation_count': len(invocations or [])},
        dimensions=fallback_dimensions,
    )

    output_format = get_tabular_generated_output_format(user_question) or 'md'
    candidate_diagnostics = _build_tabular_generated_output_candidate_diagnostics(invocations)
    source_candidate = _build_tabular_generated_output_source_candidate(invocations)
    if candidate_diagnostics:
        log_event(
            '[TABULAR_GENERATED_OUTPUT] Evaluated source candidates',
            {
                'conversation_id': conversation_id,
                'output_format': output_format,
                'candidate_count': len(candidate_diagnostics),
                'candidates': candidate_diagnostics,
                'analysis_only_requested': analysis_only_requested,
                'combined_requested': combined_requested,
            },
            debug_only=True,
        )
    if not source_candidate:
        log_event(
            '[TABULAR_GENERATED_OUTPUT] No eligible source candidate selected',
            {
                'conversation_id': conversation_id,
                'output_format': output_format,
                'candidate_count': len(candidate_diagnostics),
                'structured_output_requested': question_requests_tabular_structured_object_output(user_question),
                'analysis_only_requested': analysis_only_requested,
                'combined_requested': combined_requested,
            },
            debug_only=True,
        )
        return None

    source_candidate['source_authorization'] = _build_tabular_generated_output_source_authorization(
        source_candidate
    )
    source_descriptor = None
    source_descriptor_error = None
    if (
        user_id
        and conversation_id
        and (
            question_requests_tabular_structured_object_output(user_question)
            or analysis_only_requested
            or combined_requested
        )
    ):
        try:
            source_descriptor = _build_tabular_generated_output_query_descriptor(
                source_candidate,
                user_id,
                conversation_id,
                settings,
            )
        except Exception as exc:
            source_descriptor_error = str(exc)
            log_event(
                '[TABULAR_GENERATED_OUTPUT] Could not build durable source query descriptor',
                {
                    'conversation_id': conversation_id,
                    'source_file_name': source_candidate.get('filename'),
                    'function_name': source_candidate.get('function_name'),
                    'error': str(exc),
                },
                level=logging.WARNING,
            )
    if source_descriptor:
        source_candidate['source_authorization'] = {
            field_name: source_descriptor.get(field_name)
            for field_name in ('source', 'scope_id', 'container', 'blob_path')
        }

    expected_row_count = _safe_int(source_candidate.get('total_matches'))
    source_batch_rows = _safe_int((source_descriptor or {}).get('batch_max_rows')) or 1
    estimated_batch_count = max(
        1,
        (expected_row_count + source_batch_rows - 1) // source_batch_rows,
    )
    materialized_rows = None
    materialized_batches = None
    if (
        source_candidate.get('full_result_available')
        and _safe_int(source_candidate.get('page_count')) > 1
    ):
        materialized_rows = [
            _build_tabular_generated_output_input_row(
                row,
                source_file_name=source_candidate.get('filename'),
            )
            for row in (source_candidate.get('rows') or [])
        ]
        materialized_batches = _build_tabular_generated_output_row_batches(
            materialized_rows,
            settings=settings,
        )
    threshold_batch_count = len(materialized_batches) if materialized_batches else estimated_batch_count
    exceeds_background_threshold = should_queue_tabular_generated_output_background(
        expected_row_count,
        threshold_batch_count,
        settings,
    )
    should_queue_materialized_pages = bool(
        user_id
        and conversation_id
        and (
            question_requests_tabular_structured_object_output(user_question)
            or analysis_only_requested
            or combined_requested
        )
        and source_candidate.get('full_result_available')
        and _safe_int(source_candidate.get('page_count')) > 1
        and (analysis_only_requested or combined_requested or not exceeds_background_threshold)
    )
    if should_queue_materialized_pages:
        queued_task_type = durable_task_type
        queued_output_format = 'md' if analysis_only_requested else output_format
        raise_if_mixed_source_cancelled(
            cancel_requested,
            'export',
            request_correlation_id=request_correlation_id,
        )
        background_run = queue_tabular_generated_output_run(
            user_id=user_id,
            conversation_id=conversation_id,
            user_question=user_question,
            source_candidate=source_candidate,
            output_format=queued_output_format,
            row_batches=materialized_batches,
            gpt_model=gpt_model,
            settings=settings,
            model_context=model_context,
            task_type=queued_task_type or None,
            analysis_objective=user_question if analysis_only_requested or combined_requested else None,
        )
        background_metadata = build_background_tabular_generated_output_metadata(background_run)
        try:
            raise_if_mixed_source_cancelled(
                cancel_requested,
                'export',
                request_correlation_id=request_correlation_id,
            )
        except MixedSourceCancellationError:
            cancel_tabular_generated_output_run(
                user_id,
                background_metadata.get('export_run_id'),
            )
            raise
        await emit_tabular_post_processing_thought(
            thought_callback,
            (
                'Queued exhaustive tabular analysis and export from validated tabular pages'
                if combined_requested
                else
                'Queued exhaustive tabular analysis from validated tabular pages'
                if analysis_only_requested
                else f"Queued exhaustive {str(output_format or 'json').upper()} export from validated tabular pages"
            ),
            detail=(
                f"run_id={background_metadata.get('export_run_id')}; "
                f"rows={expected_row_count}; batches={len(materialized_batches)}; checkpointed=true"
            ),
            activity=build_tabular_post_processing_activity_payload(
                'tabular.generated_output',
                (
                    'Exhaustive tabular analysis and export queued'
                    if combined_requested
                    else
                    'Exhaustive tabular analysis queued'
                    if analysis_only_requested
                    else f"Exhaustive {str(output_format or 'json').upper()} export queued"
                ),
                'running',
                phase='queued',
                output_format=queued_output_format,
                file_name=source_candidate.get('filename'),
                batch_index=0,
                batch_count=len(materialized_batches),
            ),
        )
        queued_parity_result = parity_result
        if callable(parity_result_builder):
            queued_parity_result = parity_result_builder(
                queued_task_type or getattr(parity_result, 'execution_contract', 'structured_export'),
                execution_state=TABULAR_PARITY_STATE_QUEUED,
                requires_full_source=True,
                requires_structured_artifact=not analysis_only_requested,
                requested_output_format=queued_output_format,
                decision_reason_code=getattr(parity_result, 'decision_reason_code', 'post_tool_fallback'),
                generated_tabular_outputs=[background_metadata],
            )
        emit_fallback_parity_event(
            'post_tool_generated_output_fallback_used',
            planner_result=queued_parity_result,
            metrics={'generated_output_count': 1, 'row_count': expected_row_count},
        )
        emit_fallback_parity_event(
            'response_metadata_emitted',
            planner_result=queued_parity_result,
            metrics={'generated_output_count': 1},
        )
        return background_metadata

    should_queue_source_backed_run = bool(
        source_descriptor
        and expected_row_count > 0
        and (
            not source_candidate.get('full_result_available')
            or exceeds_background_threshold
        )
    )
    if should_queue_source_backed_run:
        try:
            queued_task_type = durable_task_type
            queued_output_format = 'md' if analysis_only_requested else output_format
            raise_if_mixed_source_cancelled(
                cancel_requested,
                'export',
                request_correlation_id=request_correlation_id,
            )
            background_run = queue_tabular_generated_output_run(
                user_id=user_id,
                conversation_id=conversation_id,
                user_question=user_question,
                source_candidate=source_candidate,
                output_format=queued_output_format,
                row_batches=None,
                gpt_model=gpt_model,
                settings=settings,
                model_context=model_context,
                source_descriptor=source_descriptor,
                task_type=queued_task_type or None,
                analysis_objective=user_question if analysis_only_requested or combined_requested else None,
            )
        except MixedSourceCancellationError:
            raise
        except RequestIntentWithheldError:
            return None
        except Exception as exc:
            log_event(
                '[TABULAR_GENERATED_OUTPUT] Durable source-backed export queueing failed',
                {
                    'conversation_id': conversation_id,
                    'source_file_name': source_candidate.get('filename'),
                    'row_count': expected_row_count,
                    'error': str(exc),
                },
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return _build_failed_tabular_generated_output_metadata(
                source_candidate,
                output_format,
                'The exhaustive export could not be queued. No partial CSV was created.',
            )
        background_metadata = build_background_tabular_generated_output_metadata(background_run)
        try:
            raise_if_mixed_source_cancelled(
                cancel_requested,
                'export',
                request_correlation_id=request_correlation_id,
            )
        except MixedSourceCancellationError:
            cancel_tabular_generated_output_run(
                user_id,
                background_metadata.get('export_run_id'),
            )
            raise
        await emit_tabular_post_processing_thought(
            thought_callback,
            (
                'Queued exhaustive tabular analysis and export from the authorized source query'
                if combined_requested
                else
                'Queued exhaustive tabular analysis from the authorized source query'
                if analysis_only_requested
                else f"Queued exhaustive {str(output_format or 'json').upper()} export from the authorized source query"
            ),
            detail=(
                f"run_id={background_metadata.get('export_run_id')}; "
                f"rows={expected_row_count}; batches~={estimated_batch_count}; checkpointed=true"
            ),
            activity=build_tabular_post_processing_activity_payload(
                'tabular.generated_output',
                (
                    'Exhaustive tabular analysis and export queued'
                    if combined_requested
                    else
                    'Exhaustive tabular analysis queued'
                    if analysis_only_requested
                    else f"Exhaustive {str(output_format or 'json').upper()} export queued"
                ),
                'running',
                phase='queued',
                output_format=queued_output_format,
                file_name=source_candidate.get('filename'),
                batch_index=0,
                batch_count=estimated_batch_count,
            ),
        )
        queued_parity_result = parity_result
        if callable(parity_result_builder):
            queued_parity_result = parity_result_builder(
                queued_task_type or getattr(parity_result, 'execution_contract', 'structured_export'),
                execution_state=TABULAR_PARITY_STATE_QUEUED,
                requires_full_source=True,
                requires_structured_artifact=not analysis_only_requested,
                requested_output_format=queued_output_format,
                decision_reason_code=getattr(parity_result, 'decision_reason_code', 'post_tool_fallback'),
                generated_tabular_outputs=[background_metadata],
            )
        emit_fallback_parity_event(
            'post_tool_generated_output_fallback_used',
            planner_result=queued_parity_result,
            metrics={'generated_output_count': 1, 'row_count': expected_row_count},
        )
        emit_fallback_parity_event(
            'response_metadata_emitted',
            planner_result=queued_parity_result,
            metrics={'generated_output_count': 1},
        )
        return background_metadata

    if not source_candidate.get('full_result_available'):
        log_event(
            '[TABULAR_GENERATED_OUTPUT] Selected source candidate is incomplete; skipping export',
            {
                'conversation_id': conversation_id,
                'output_format': output_format,
                'selected_candidate': source_candidate.get('diagnostics'),
                'validation_error': source_candidate.get('validation_error'),
                'source_replay_available': bool(source_descriptor),
            },
            debug_only=True,
        )
        failure_detail = source_descriptor_error or source_candidate.get('validation_error')
        return _build_failed_tabular_generated_output_metadata(
            source_candidate,
            output_format,
            (
                f'The exhaustive export source could not be validated: {failure_detail}. '
                'No partial CSV was created.'
                if failure_detail
                else 'The exhaustive export source was incomplete. No partial CSV was created.'
            ),
        )
    log_event(
        '[TABULAR_GENERATED_OUTPUT] Selected source candidate',
        {
            'conversation_id': conversation_id,
            'output_format': output_format,
            'selected_candidate': source_candidate.get('diagnostics'),
        },
        debug_only=True,
    )
    rows = source_candidate.get('rows') or []
    if not output_format or not rows:
        return None

    passthrough_reason_code = None
    if question_requests_tabular_structured_object_output(user_question):
        raise_if_mixed_source_cancelled(
            cancel_requested,
            'export',
            request_correlation_id=request_correlation_id,
        )
        output_entries = await _generate_tabular_structured_output_entries(
            user_question,
            source_candidate,
            gpt_model,
            settings,
            output_format=output_format,
            thought_callback=thought_callback,
            user_id=user_id,
            conversation_id=conversation_id,
            model_context=model_context,
        )
        raise_if_mixed_source_cancelled(
            cancel_requested,
            'export',
            request_correlation_id=request_correlation_id,
        )
        if output_entries is None:
            return _build_failed_tabular_generated_output_metadata(
                source_candidate,
                output_format,
                'The exhaustive export failed output validation. No partial CSV was created.',
            )
        if isinstance(output_entries, dict) and output_entries.get('background_export'):
            return output_entries
    else:
        # The analysis's own complete row result is the file's rows. Typed checks only (from
        # 1.0.90): the request's wording no longer decides whether these rows may be written.
        row_source_check = evaluate_generated_file_row_source(rows=rows)
        if not row_source_check.get('allowed'):
            reason_code = str(row_source_check.get('reason_code') or 'source_result_incomplete').strip()
            log_event(
                '[TABULAR_GENERATED_OUTPUT] Refused source-row passthrough for generated export',
                {
                    'conversation_id': conversation_id,
                    'source_file_name': source_candidate.get('filename'),
                    'output_format': output_format,
                    'row_count': len(rows),
                    'passthrough_reason_code': reason_code,
                },
                level=logging.WARNING,
            )
            return _build_failed_tabular_generated_output_metadata(
                source_candidate,
                output_format,
                'The requested export could not be created from the analysis rows. No partial file was created.',
            )
        passthrough_reason_code = str(row_source_check['reason_code']).strip()[:80]
        output_entries = rows

    if output_format == 'csv':
        serialized_output = _build_tabular_generated_output_csv(output_entries)
    elif output_format == 'xml':
        serialized_output = serialize_generated_xml(
            output_entries,
            root_name='GeneratedRows',
            item_name='Row',
        )
    else:
        serialized_output = serialize_generated_json(output_entries)

    generated_file_name = _build_tabular_generated_output_file_name(
        source_candidate.get('filename'),
        output_format,
    )
    output_format_label = str(output_format or 'json').upper()
    await emit_tabular_post_processing_thought(
        thought_callback,
        f"Uploading generated {output_format_label} export to this chat",
        detail=f"file={generated_file_name}; rows={len(output_entries)}",
        activity=build_tabular_post_processing_activity_payload(
            'tabular.generated_output',
            f"Uploading generated {output_format_label} export",
            'running',
            phase='uploading',
            output_format=output_format,
            file_name=generated_file_name,
        ),
    )
    log_event(
        '[TABULAR_GENERATED_OUTPUT] Uploading generated export artifact',
        {
            'conversation_id': conversation_id,
            'source_file_name': source_candidate.get('filename'),
            'generated_file_name': generated_file_name,
            'output_format': output_format,
            'row_count': len(output_entries),
            'passthrough_reason_code': passthrough_reason_code,
        },
        debug_only=True,
    )
    upload_result = upload_generated_analysis_artifact_for_current_user(
        conversation_id=conversation_id,
        file_name=generated_file_name,
        file_content=serialized_output,
        capability='tabular',
        output_format=output_format,
        summary=(
            f"Saved {len(output_entries)} row(s) to {generated_file_name} "
            'in this chat as a downloadable export.'
        ),
        **({'analysis_producer': analysis_producer} if analysis_producer else {}),
    )
    try:
        raise_if_mixed_source_cancelled(
            cancel_requested,
            'artifact_publication',
            request_correlation_id=request_correlation_id,
        )
    except MixedSourceCancellationError:
        delete_generated_chat_artifact_for_current_user(
            conversation_id,
            (upload_result.get('message') or {}).get('id'),
        )
        raise

    preview_rows = output_entries[:TABULAR_GENERATED_OUTPUT_PREVIEW_ROWS]
    uploaded_file_name = upload_result.get('message', {}).get('file_name') or generated_file_name
    await emit_tabular_post_processing_thought(
        thought_callback,
        f"Prepared downloadable {output_format_label} export",
        detail=f"file={uploaded_file_name}; rows={len(output_entries)}",
        activity=build_tabular_post_processing_activity_payload(
            'tabular.generated_output',
            f"Generated {output_format_label} export ready",
            'completed',
            phase='completed',
            output_format=output_format,
            file_name=uploaded_file_name,
        ),
    )
    log_event(
        '[TABULAR_GENERATED_OUTPUT] Generated export ready',
        {
            'conversation_id': conversation_id,
            'source_file_name': source_candidate.get('filename'),
            'generated_file_name': uploaded_file_name,
            'output_format': output_format,
            'row_count': len(output_entries),
            'passthrough_reason_code': passthrough_reason_code,
        },
        debug_only=True,
    )
    if callable(final_result_callback):
        final_result_callback({
            'status': 'completed', 'kind': 'records', 'value': output_entries,
            'source_row_count': len(output_entries), 'source_file_name': source_candidate.get('filename'),
            'source_authorization': source_candidate.get('source_authorization') or source_candidate.get('source_descriptor'),
        })
    return {
        'capability': 'tabular',
        'suppress_assistant_table_export': True,
        'artifact_message_id': upload_result.get('message', {}).get('id'),
        'conversation_id': conversation_id,
        'storage_scope': 'chat',
        'file_name': uploaded_file_name,
        'output_format': output_format,
        'row_count': len(output_entries),
        'source_file_name': source_candidate.get('filename'),
        'selected_sheet': source_candidate.get('selected_sheet'),
        'preview_rows': preview_rows,
        'passthrough_reason_code': passthrough_reason_code,
        **analysis_artifact_metadata(analysis_producer),
        'summary': (
            f"Saved {len(output_entries)} row(s) to {uploaded_file_name} "
            'in this chat as a downloadable export.'
        ),
    }


def _extract_tabular_response_token_usage(response):
    """Return observed token usage from a Semantic Kernel response metadata payload."""
    metadata = getattr(response, 'metadata', None)
    metadata = metadata if isinstance(metadata, dict) else {}
    usage = metadata.get('usage') or metadata.get('token_usage')
    usage = usage if isinstance(usage, dict) else {}

    def as_nonnegative_int(value):
        try:
            return max(0, int(value or 0))
        except (TypeError, ValueError):
            return 0

    prompt_tokens = as_nonnegative_int(usage.get('prompt_tokens'))
    completion_tokens = as_nonnegative_int(usage.get('completion_tokens'))
    total_tokens = as_nonnegative_int(usage.get('total_tokens'))
    if not total_tokens and (prompt_tokens or completion_tokens):
        total_tokens = prompt_tokens + completion_tokens
    if not any((prompt_tokens, completion_tokens, total_tokens)):
        return None
    return {
        'prompt_tokens': prompt_tokens,
        'completion_tokens': completion_tokens,
        'total_tokens': total_tokens,
        'request_count': 1,
    }


def _publish_tabular_response_token_usage(response, token_usage_callback=None):
    """Publish observed native model usage without changing existing return contracts."""
    token_usage = _extract_tabular_response_token_usage(response)
    if token_usage and callable(token_usage_callback):
        token_usage_callback(token_usage)
    return token_usage


def build_tabular_post_processing_activity_payload(
    activity_key,
    title,
    state,
    *,
    phase=None,
    output_format=None,
    file_name=None,
    batch_index=None,
    batch_count=None,
):
    """Build a stable activity payload for non-tool tabular post-processing work."""
    payload = {
        'activity_key': str(activity_key or 'tabular.post_processing').strip() or 'tabular.post_processing',
        'kind': 'tabular_post_processing',
        'title': str(title or 'Tabular post-processing').strip() or 'Tabular post-processing',
        'status': str(state or 'running').strip().lower() or 'running',
        'state': str(state or 'running').strip().lower() or 'running',
        'lane_key': 'tabular',
        'lane_label': 'Tabular',
    }

    normalized_phase = str(phase or '').strip().lower()
    if normalized_phase:
        payload['phase'] = normalized_phase

    normalized_output_format = str(output_format or '').strip().lower()
    if normalized_output_format:
        payload['output_format'] = normalized_output_format

    normalized_file_name = str(file_name or '').strip()
    if normalized_file_name:
        payload['file_name'] = normalized_file_name

    if batch_index is not None:
        payload['batch_index'] = int(batch_index)
    if batch_count is not None:
        payload['batch_count'] = int(batch_count)

    return payload


async def emit_tabular_post_processing_thought(thought_callback, content, detail=None, activity=None):
    """Emit a tabular post-processing thought through an optional callback."""
    if not callable(thought_callback):
        return None

    thought_payload = {
        'step_type': 'tabular_analysis',
        'content': str(content or '').strip(),
    }
    if detail is not None:
        thought_payload['detail'] = detail
    if isinstance(activity, dict) and activity:
        thought_payload['activity'] = activity

    callback_result = thought_callback(thought_payload)
    if inspect.isawaitable(callback_result):
        return await callback_result

    return callback_result


def dedupe_tabular_file_contexts(file_contexts=None):
    """Return unique tabular file contexts while preserving the first-seen order."""
    unique_contexts = []
    seen_contexts = set()

    for file_context in file_contexts or []:
        if not isinstance(file_context, Mapping):
            continue

        context_key = (
            str(file_context.get('file_name') or '').strip(),
            str(file_context.get('source_hint') or 'workspace').strip().lower(),
            str(file_context.get('group_id') or '').strip(),
            str(file_context.get('public_workspace_id') or '').strip(),
        )
        if not context_key[0] or context_key in seen_contexts:
            continue

        seen_contexts.add(context_key)
        unique_contexts.append(dict(file_context))

    return unique_contexts


def queue_direct_tabular_generated_output_from_plan(
    plan,
    user_question,
    file_contexts,
    user_id,
    conversation_id,
    gpt_model,
    settings,
    thought_callback=None,
    model_context=None,
    cancel_requested=None,
    request_correlation_id=None,
):
    """Invoke the existing source-backed durable preflight for an accepted plan."""
    if not direct_tabular_plan_queues_output(plan):
        return None

    return maybe_queue_direct_tabular_generated_output(
        user_question=user_question,
        file_contexts=file_contexts,
        user_id=user_id,
        conversation_id=conversation_id,
        gpt_model=gpt_model,
        settings=settings,
        thought_callback=thought_callback,
        model_context=model_context,
        cancel_requested=cancel_requested,
        request_correlation_id=request_correlation_id,
        planner_metadata=plan,
    )
