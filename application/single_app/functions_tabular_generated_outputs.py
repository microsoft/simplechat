# functions_tabular_generated_outputs.py
"""Create files from tabular results, and gather the tabular evidence of a request that also has other sources.

Files come from rows read from the source, from entries a model writes, and from background runs. The
evidence functions decide whether to create one, so both live here.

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

from flask import (
    g,
    has_request_context,
)
from semantic_kernel.connectors.ai.open_ai.prompt_execution_settings.azure_chat_prompt_execution_settings import (
    AzureChatPromptExecutionSettings,
)

from config import TABULAR_EXTENSIONS
from content_screening.access import guard_chat_service
from functions_agent_document_citations import annotate_document_search_payload
from functions_appinsights import log_event
from functions_assistant_table_exports import (
    build_safe_csv_headers,
    neutralize_csv_spreadsheet_formula,
)
from functions_chart_operations import (
    CORE_CHART_PLUGIN_NAME,
    normalize_chart_kind,
    user_request_supports_proactive_charts,
    user_requested_chart_visualization,
)
from functions_chat_values import (
    _bounded_int,
    _safe_int,
)
from functions_excel_accessibility import (
    build_excel_native_chat_evidence,
    EXCEL_EVIDENCE_MARKER,
    excel_native_question_sections,
    has_excel_native_inspection_intent,
    is_excel_native_inspection_question,
    merge_excel_native_evidence,
)
from functions_generated_file_exports import (
    evaluate_generated_file_row_source,
    normalize_generated_output_format,
    serialize_generated_json,
    serialize_generated_xml,
)
from functions_message_artifacts import (
    build_agent_citation_tool_label,
    make_json_serializable,
)
from functions_mixed_source_orchestration import (
    EVIDENCE_STATUS_FAILED,
    EVIDENCE_STATUS_PENDING,
    MixedSourceCancellationError,
    raise_if_mixed_source_cancelled,
    build_tabular_file_contexts_from_manifest,
    execute_tabular_evidence_sources,
    should_run_tabular_evidence,
)
from functions_model_endpoint_runtime import build_semantic_kernel_chat_service_for_model
from functions_request_intent import (
    ACTION_BACKGROUND_RUN,
    ACTION_FILE_EXPORT,
    action_withheld,
    RequestIntentWithheldError,
)
from functions_saved_analysis import analysis_artifact_metadata
from functions_search_service import (
    get_document_accessibility_payload,
    search_documents,
)
from functions_settings import is_tabular_processing_enabled
from functions_simplechat_operations import (
    delete_generated_chat_artifact_for_current_user,
    upload_generated_analysis_artifact_for_current_user,
)
from functions_tabular_csv_query import validate_tabular_csv_query_expression
from functions_tabular_generated_exports import (
    _normalize_generated_batch_entries,
    _prepare_tabular_source_rows,
    _resolve_tabular_source_batch_capacity,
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
    get_tabular_invocation_error_message,
    get_tabular_invocation_result_payload,
    _normalize_tabular_generated_output_field_label,
    _extract_tabular_generated_output_attachment_names,
    _publish_tabular_response_token_usage,
    emit_tabular_post_processing_thought,
    dedupe_tabular_file_contexts,
)
from functions_tabular_orchestration import (
    direct_tabular_plan_queues_output,
    build_tabular_legacy_post_tool_fallback_decision as _shared_build_tabular_legacy_post_tool_fallback_decision,
    get_tabular_generated_output_format as _shared_get_tabular_generated_output_format,
    get_tabular_generated_output_task_type as _shared_get_tabular_generated_output_task_type,
    question_requests_tabular_exhaustive_row_output as _shared_question_requests_tabular_exhaustive_row_output,
    question_requests_tabular_generated_output as _shared_question_requests_tabular_generated_output,
    question_requests_tabular_hierarchical_analysis as _shared_question_requests_tabular_hierarchical_analysis,
    orchestrate_tabular_request as _shared_orchestrate_tabular_request,
    settings_flag_enabled as _shared_settings_flag_enabled,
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
    augment_tabular_invocations_with_related_document_evidence,
    build_tabular_related_document_evidence_summary,
)
from functions_tabular_sk_analysis import (
    filter_tabular_citation_invocations,
    get_new_plugin_invocations,
    get_tabular_invocation_compact_payload,
    get_tabular_tool_thought_payloads,
    is_tabular_entity_lookup_question,
    is_tabular_schema_summary_question,
    question_requests_tabular_exhaustive_results,
    bounded_earlier_turns,
    run_tabular_analysis_with_thought_tracking,
    split_tabular_analysis_invocations,
    summarize_tabular_invocation_errors,
)
from semantic_kernel_plugins.chart_plugin import ChartPlugin
from semantic_kernel_plugins.plugin_invocation_logger import get_plugin_logger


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
TABULAR_INLINE_CHART_MAX_POINTS = 12
TABULAR_INLINE_CHART_MAX_CHARTS = 2
TABULAR_INLINE_CHARTABLE_FUNCTIONS = {'group_by_aggregate', 'group_by_datetime_component'}
TABULAR_INLINE_CHART_SUPPORTED_GROUP_KINDS = {
    'bar',
    'line',
    'pie',
    'doughnut',
    'area',
    'radar',
    'stacked_bar',
    'stacked_line',
}
TABULAR_COMPUTED_RESULTS_HANDOFF_MAX_CHARS = 100000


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


def _tabular_analysis_answered_in_turn(task_type, action_mode, row_count, batch_count, settings):
    """Whether the turn's own reply answers an analysis, so no background run starts.

    An analysis with no file asked for is the reply itself. Up to the inline limits the table
    is read with the tools and the reply is written from it, whatever the request read called
    it: a 3-row table asked about in full is answered now, not by a job. The limits are the
    ones the job system and orchestration's table step already use. An Analyze document action
    follows its run to the end, and a run that writes a requested file is not an answer, so
    neither is decided here.
    """
    return (
        task_type == TABULAR_RUN_TASK_HIERARCHICAL_ANALYSIS
        and str(action_mode or '').strip().lower() != 'analyze'
        and not should_queue_tabular_generated_output_background(row_count, batch_count, settings)
    )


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
    # Wide rows fill a batch by size before they fill it by count, as when the run is queued.
    batch_row_capacity = _resolve_tabular_source_batch_capacity(
        batch_budget['max_rows'],
        batch_budget['max_chars'],
        source_descriptor['estimated_serialized_row_chars'],
    )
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
        'batch_count_estimate': max(1, math.ceil(row_count / batch_row_capacity)),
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

        if _tabular_analysis_answered_in_turn(
            direct_source.get('task_type'),
            planner_action_mode,
            direct_source['row_count'],
            direct_source['batch_count_estimate'],
            settings,
        ):
            emit_direct_parity_event(
                'durable_preflight_declined',
                metrics={
                    'source_count': len(file_contexts or []),
                    'row_count': direct_source['row_count'],
                    'batch_count_estimate': direct_source['batch_count_estimate'],
                },
                dimensions={'reason_code': 'within_inline_limits'},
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
    if _tabular_analysis_answered_in_turn(
        durable_task_type, mode, expected_row_count, threshold_batch_count, settings,
    ):
        emit_fallback_parity_event(
            'post_tool_generated_output_fallback_suppressed',
            metrics={'invocation_count': len(invocations or []), 'row_count': expected_row_count},
            dimensions={'reason_code': 'within_inline_limits'},
        )
        return None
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


def get_tabular_execution_mode(user_question):
    """Select the tabular orchestration mode for the user's question."""
    if is_tabular_schema_summary_question(user_question):
        return 'schema_summary'
    if is_tabular_entity_lookup_question(user_question):
        return 'entity_lookup'
    if question_requests_tabular_exhaustive_results(user_question):
        return 'exhaustive'
    return 'analysis'


def build_tabular_computed_results_system_message(source_label, tabular_analysis, related_document_evidence_summary=''):
    """Build the outer-model handoff message for successful tabular analysis."""
    rendered_analysis = str(tabular_analysis or '').strip()
    max_handoff_chars = TABULAR_COMPUTED_RESULTS_HANDOFF_MAX_CHARS
    if len(rendered_analysis) > max_handoff_chars:
        original_length = len(rendered_analysis)
        log_event(
            f"[TABULAR_SK_ANALYSIS] Computed results handoff truncated from {original_length} to {max_handoff_chars} chars",
            level=logging.WARNING,
        )
        rendered_analysis = (
            rendered_analysis[:max_handoff_chars]
            + "\n[Computed results handoff truncated for prompt budget.]"
        )

    rendered_related_document_evidence = str(related_document_evidence_summary or '').strip()
    related_document_handoff = ''
    if rendered_related_document_evidence:
        related_document_handoff = (
            "\n\nRelated document evidence resolved from explicit document references in the tabular rows:\n\n"
            f"{rendered_related_document_evidence}\n\n"
            "Treat these excerpts as tabular-adjacent source evidence because they were resolved from row-level document references in the source data. "
            "Use them when they materially support the user's request, while preserving the originating row identity. "
            "Do not say the attachment was not searched or that attachment text is unavailable when these row-linked excerpts are present. "
            "If the visible row text is only a cover note such as 'see attached', prefer the referenced document excerpt when summarizing or classifying that row."
        )

    return (
        f"The following tabular results were computed from {source_label} using "
        f"tabular_processing plugin functions:\n\n"
        f"{rendered_analysis}\n\n"
        "These are tool-backed results derived from the full underlying tabular data, not just retrieved schema excerpts. "
        "Treat them as authoritative for row-level facts, calculations, and numeric conclusions. "
        "Do not say that you lack direct access to the data if the answer is present in these computed results. "
        "If a tool summary includes a full scalar value list, you may enumerate those values directly in the final answer. "
        "If a tool summary includes the full matching rows from a row or text search, use the surrounding cell context in those rows when deciding which content is relevant to the user's question."
        f"{related_document_handoff}"
    )


def _settings_flag_enabled(settings, key, default=False):
    return _shared_settings_flag_enabled(settings, key, default=default)


def _build_search_shared_preflight_metrics(file_contexts, result=None, generated_output=None):
    metrics = {
        'source_count': len(file_contexts or []),
    }
    if isinstance(result, dict):
        metrics['planned_source_count'] = _safe_int(result.get('source_count'))
    if isinstance(generated_output, dict):
        metrics['generated_output_count'] = 1
        metrics['row_count'] = _safe_int(generated_output.get('row_count'))
    return metrics


def _emit_search_shared_preflight_event(
    event_name,
    settings,
    file_contexts,
    result=None,
    generated_output=None,
    dimensions=None,
    level=logging.INFO,
):
    safe_dimensions = {
        'preflight_owner': 'shared',
    }
    if isinstance(result, dict):
        safe_dimensions.update({
            'planner_mode': str(result.get('planner_mode') or '').strip().lower()[:40],
            'execution_contract': str(result.get('execution_contract') or '').strip().lower()[:80],
            'execution_state': str(result.get('execution_state') or '').strip().lower()[:40],
            'reason_code': str(result.get('reason_code') or '').strip().lower()[:80],
            'planner_contract_version': str(result.get('planner_contract_version') or '').strip()[:80],
        })
        rollout_assignment = result.get('rollout_assignment') if isinstance(result.get('rollout_assignment'), dict) else {}
        if rollout_assignment:
            safe_dimensions.update({
                'rollout_contract_version': str(rollout_assignment.get('contract_version') or '').strip()[:80],
                'rollout_mode': str(rollout_assignment.get('mode') or '').strip().lower()[:40],
                'rollout_state': str(rollout_assignment.get('rollout_state') or 'active').strip().lower()[:40],
                'rollout_assigned': str(bool(rollout_assignment.get('assigned'))).lower(),
                'rollout_assignment_reason': str(
                    rollout_assignment.get('assignment_reason_code') or ''
                ).strip().lower()[:80],
                'rollout_percent': str(_safe_int(rollout_assignment.get('rollout_percent'))),
                'rollout_cohort_bucket': str(_safe_int(rollout_assignment.get('cohort_bucket'))),
                'legacy_post_tool_fallback_mode': str(
                    rollout_assignment.get('legacy_post_tool_fallback_mode') or 'enabled'
                ).strip().lower()[:40],
            })
        fallback_decision = (
            result.get('legacy_post_tool_fallback_decision')
            if isinstance(result.get('legacy_post_tool_fallback_decision'), dict)
            else {}
        )
        if fallback_decision:
            safe_dimensions.update({
                'legacy_post_tool_fallback_contract_version': str(
                    fallback_decision.get('contract_version') or ''
                ).strip()[:80],
                'legacy_post_tool_fallback_action': str(
                    fallback_decision.get('action') or ''
                ).strip().lower()[:40],
                'legacy_post_tool_fallback_reason': str(
                    fallback_decision.get('reason_code') or ''
                ).strip().lower()[:80],
                'legacy_post_tool_fallback_should_invoke': str(
                    bool(fallback_decision.get('should_invoke'))
                ).lower(),
            })
    if isinstance(generated_output, dict):
        safe_dimensions.update({
            'output_status': str(generated_output.get('status') or '').strip().lower()[:40],
            'task_type': str(generated_output.get('task_type') or '').strip().lower()[:80],
            'output_format': str(generated_output.get('output_format') or '').strip().lower()[:20],
        })
    for key, value in (dimensions or {}).items():
        safe_dimensions[str(key)[:60]] = str(value or '').strip().lower()[:80]

    log_event(
        f'[TABULAR_SHARED_PREFLIGHT] Search shared preflight {event_name}',
        {
            'event_name': event_name,
            **safe_dimensions,
            **_build_search_shared_preflight_metrics(
                file_contexts,
                result=result,
                generated_output=generated_output,
            ),
        },
        level=level,
        debug_only=True,
    )


def maybe_queue_search_tabular_generated_output(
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
    """Queue Search durable tabular work through the shared preflight when enabled."""
    legacy_direct_preflight = lambda: maybe_queue_direct_tabular_generated_output(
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
    )

    if not _settings_flag_enabled(settings, 'enable_tabular_search_shared_preflight', False):
        return legacy_direct_preflight()

    planner_mode = str((settings or {}).get('tabular_request_planner_mode') or '').strip().lower()
    if planner_mode not in {'shadow', 'active'}:
        return legacy_direct_preflight()

    try:
        _emit_search_shared_preflight_event(
            'attempted',
            settings,
            file_contexts,
            dimensions={'planner_mode': planner_mode},
        )
        result = _shared_orchestrate_tabular_request(
            user_question,
            file_contexts,
            action_mode='search',
            caller='search',
            settings=settings,
            planner_mode=planner_mode,
            durable_execution_callback=queue_direct_tabular_generated_output_from_plan,
            user_id=user_id,
            conversation_id=conversation_id,
            gpt_model=gpt_model,
            thought_callback=thought_callback,
            model_context=model_context,
            cancel_requested=cancel_requested,
            request_correlation_id=request_correlation_id,
        )
    except MixedSourceCancellationError:
        raise
    except Exception as exc:
        _emit_search_shared_preflight_event(
            'failed',
            settings,
            file_contexts,
            dimensions={'error_type': exc.__class__.__name__},
            level=logging.WARNING,
        )
        return legacy_direct_preflight()

    planner_mode = str((result or {}).get('planner_mode') or '').strip().lower()
    generated_output = (result or {}).get('generated_output_metadata') if isinstance(result, dict) else None
    if planner_mode == 'shadow':
        _emit_search_shared_preflight_event(
            'shadow_compared',
            settings,
            file_contexts,
            result=result,
        )
        return legacy_direct_preflight()

    if planner_mode == 'active' and generated_output:
        output_status = str(generated_output.get('status') or '').strip().lower()
        event_name = 'failed' if output_status == 'failed' else 'accepted'
        _emit_search_shared_preflight_event(
            event_name,
            settings,
            file_contexts,
            result=result,
            generated_output=generated_output,
            level=logging.WARNING if event_name == 'failed' else logging.INFO,
        )
        return generated_output

    _emit_search_shared_preflight_event(
        'declined',
        settings,
        file_contexts,
        result=result,
    )
    return None


def _is_active_tabular_background_handoff(output_metadata):
    """Return True when metadata represents a queued or running background tabular handoff."""
    if not isinstance(output_metadata, dict) or not output_metadata.get('background_export'):
        return False

    output_status = str(output_metadata.get('status') or '').strip().lower()
    return output_status not in {'failed', 'canceled', 'cancelled', 'completed'}


def _tabular_background_handoff_has_preview(output_metadata):
    if not isinstance(output_metadata, dict):
        return False

    preview_fields = (
        output_metadata.get('preview_rows'),
        output_metadata.get('preview_items'),
        output_metadata.get('preview_lines'),
    )
    if any(isinstance(value, list) and value for value in preview_fields):
        return True
    if str(output_metadata.get('preview_text') or output_metadata.get('analysis_text') or '').strip():
        return True
    if output_metadata.get('preview_available'):
        return True
    return _safe_int(output_metadata.get('preview_row_count')) > 0


def _format_tabular_background_handoff_row_phrase(row_count):
    normalized_row_count = _safe_int(row_count)
    if normalized_row_count > 0:
        return f"all {normalized_row_count:,} rows"
    return 'all requested rows'


def _build_tabular_background_handoff_content(output_metadata):
    """Build the user-facing status for an accepted background tabular run.

    The text is saved at the end of the turn's reply, so it is worded as an application status.
    Worded as the assistant agreeing, it reads in later turns as something the model promised.
    """
    if not _is_active_tabular_background_handoff(output_metadata):
        return ''

    output_format = str(output_metadata.get('output_format') or 'csv').strip().upper() or 'CSV'
    task_type = str(output_metadata.get('task_type') or '').strip().lower()
    row_phrase = _format_tabular_background_handoff_row_phrase(output_metadata.get('row_count'))
    has_preview = _tabular_background_handoff_has_preview(output_metadata)

    if task_type == TABULAR_RUN_TASK_COMBINED:
        if has_preview:
            return (
                f'The app started a background job to generate the complete {output_format} and analysis for {row_phrase}. '
                'The rows shown here are a sample; both completed results will appear in this chat when ready.'
            )
        return (
            f'The app started a background job to generate the complete {output_format} and analysis for {row_phrase}. '
            'Both completed results will appear in this chat when ready.'
        )

    if task_type == TABULAR_RUN_TASK_HIERARCHICAL_ANALYSIS:
        if has_preview:
            return (
                f'The app started a background job to analyze {row_phrase}. '
                'Any content shown here is a sample; the complete analysis is continuing in the background and will appear in this chat when ready.'
            )
        return (
            f'The app started a background job to analyze {row_phrase}. '
            'The complete analysis is continuing in the background and will appear in this chat when ready.'
        )

    if has_preview:
        return (
            f'The app started a background job to generate the complete {output_format} for {row_phrase}. '
            'The rows shown here are a sample; the rest is being generated in the background, and the complete file will appear in this chat when ready.'
        )
    return (
        f'The app started a background job to generate the complete {output_format} for {row_phrase}. '
        'Processing continues in the background, and the complete file will appear in this chat when ready.'
    )


def _build_tabular_generated_output_system_message(output_metadata):
    output_format = str(output_metadata.get('output_format') or 'json').upper()
    file_name = str(output_metadata.get('file_name') or 'generated output').strip() or 'generated output'
    row_count = _safe_int(output_metadata.get('row_count'))
    output_status = str(output_metadata.get('status') or '').strip().lower()

    if output_status == 'failed':
        failure_detail = str(
            output_metadata.get('status_detail')
            or output_metadata.get('summary')
            or 'The exhaustive export failed validation.'
        ).strip()
        return (
            f'The requested exhaustive {output_format} export for {row_count} row(s) failed. '
            f'{failure_detail} Do not claim that a full or partial export is attached, and do not recreate '
            'the assistant summary table as a CSV. Do not inline source or generated rows. Briefly report the failure '
            'and preserve any other requested analysis.'
        )

    if output_status == 'canceled':
        return (
            f'The requested exhaustive {output_format} export for {row_count} row(s) was canceled. '
            'Do not claim that the full export is attached, and do not recreate a partial assistant-table CSV.'
        )

    background_handoff = _build_tabular_background_handoff_content(output_metadata)
    if background_handoff:
        return (
            'The application started background work on this table and adds the status below to the end of your reply. '
            'Do not repeat or reword it. Write the answer the other evidence and your own actions support. '
            'The background result is not available to you: do not describe its findings or say it is finished. '
            'Leave out internal identifiers, storage locations and duplicate CSV blocks.\n\n'
            f'{background_handoff}'
        )

    return (
        f'A full downloadable {output_format} export containing {row_count} row(s) has already been prepared '
        f'for the user and attached to this chat as "{file_name}". '
        'Do not inline the full dataset in the assistant reply. Give a concise summary, mention that the full export is attached in the UI, '
        'and rely on the attached preview/download controls for the exhaustive output.'
    )


def _coerce_tabular_chart_number(value):
    if value in (None, '') or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)

    candidate = str(value).strip().replace(',', '')
    if not candidate:
        return None

    try:
        return float(candidate)
    except ValueError:
        return None


def _humanize_tabular_chart_label(value, fallback='Value'):
    candidate = str(value or '').strip().replace('_', ' ')
    if not candidate:
        candidate = fallback
    return candidate[:80]


def _get_requested_tabular_chart_kind(user_message):
    normalized_message = re.sub(r'\s+', ' ', str(user_message or '').strip().lower())
    if not normalized_message:
        return ''

    chart_kind_patterns = (
        ('stacked_bar', r'\bstacked\s+bar\s+chart\b'),
        ('stacked_line', r'\bstacked\s+line\s+chart\b'),
        ('doughnut', r'\b(?:doughnut|donut)\s+chart\b|\b(?:doughnut|donut)\b'),
        ('pie', r'\bpie\s+chart\b|\bpie\b'),
        ('area', r'\barea\s+chart\b|\barea\b'),
        ('line', r'\bline\s+chart\b|\btrend\s+chart\b|\bline\b'),
        ('bar', r'\bbar\s+chart\b|\bbar\b'),
        ('radar', r'\bradar\s+chart\b|\bradar\b'),
    )

    for chart_kind, pattern in chart_kind_patterns:
        if re.search(pattern, normalized_message):
            normalized_kind = normalize_chart_kind(chart_kind)
            if normalized_kind in TABULAR_INLINE_CHART_SUPPORTED_GROUP_KINDS:
                return normalized_kind

    if re.search(r'\b(?:histogram|heatmap|scatter|bubble)\s+chart\b', normalized_message):
        return 'bar'

    return ''


def _select_tabular_inline_chart_kind(user_message, invocation_function_name, result_payload, value_items):
    requested_kind = _get_requested_tabular_chart_kind(user_message)
    if requested_kind:
        chart_kind = requested_kind
    elif invocation_function_name == 'group_by_datetime_component':
        chart_kind = 'line'
    else:
        chart_kind = 'bar'

    values = [item[1] for item in value_items]
    if chart_kind in {'pie', 'doughnut'}:
        if any(value < 0 for value in values) or sum(values) <= 0:
            chart_kind = 'bar'

    if chart_kind in {'stacked_bar', 'stacked_line'} and len(value_items) <= 1:
        chart_kind = 'bar' if chart_kind == 'stacked_bar' else 'line'

    if chart_kind not in TABULAR_INLINE_CHART_SUPPORTED_GROUP_KINDS:
        chart_kind = 'bar'

    return chart_kind


def _get_tabular_inline_chart_result_items(function_name, result_payload, chart_kind):
    if not isinstance(result_payload, dict):
        return []

    result_mapping = None
    if function_name == 'group_by_datetime_component' and chart_kind in {'line', 'area', 'stacked_line', 'bar', 'stacked_bar'}:
        result_mapping = result_payload.get('result')
    if not isinstance(result_mapping, dict) or not result_mapping:
        result_mapping = result_payload.get('top_results')
    if not isinstance(result_mapping, dict) or not result_mapping:
        result_mapping = result_payload.get('result')
    if not isinstance(result_mapping, dict) or not result_mapping:
        return []

    value_items = []
    for label, raw_value in result_mapping.items():
        numeric_value = _coerce_tabular_chart_number(raw_value)
        if numeric_value is None:
            continue

        value_items.append((
            _humanize_tabular_chart_label(label, fallback=f'Item {len(value_items) + 1}'),
            numeric_value,
        ))
        if len(value_items) >= TABULAR_INLINE_CHART_MAX_POINTS:
            break

    return value_items


def _build_tabular_inline_chart_title(function_name, result_payload):
    aggregate_column = result_payload.get('aggregate_column') or 'Rows'
    operation = str(result_payload.get('operation') or '').strip().lower()
    if operation and operation != 'count':
        metric_label = f"{operation.title()} {_humanize_tabular_chart_label(aggregate_column)}"
    elif operation == 'count':
        metric_label = 'Count'
    else:
        metric_label = _humanize_tabular_chart_label(aggregate_column)

    if function_name == 'group_by_datetime_component':
        group_label = _humanize_tabular_chart_label(result_payload.get('datetime_component'), fallback='Time')
    else:
        group_label = _humanize_tabular_chart_label(result_payload.get('group_by'), fallback='Group')

    return f'{metric_label} by {group_label}'


def _build_tabular_inline_chart_subtitle(result_payload):
    filename = str(result_payload.get('filename') or '').strip()
    selected_sheet = str(result_payload.get('selected_sheet') or '').strip()
    subtitle_parts = [part for part in (filename, selected_sheet) if part]
    return ' - '.join(subtitle_parts)[:160]


def build_tabular_inline_chart_citations(user_message, invocations, max_charts=TABULAR_INLINE_CHART_MAX_CHARTS):
    """Create SimpleChat inline chart citations from grouped tabular tool results."""
    if max_charts <= 0:
        return []
    if not (user_requested_chart_visualization(user_message) or user_request_supports_proactive_charts(user_message)):
        return []

    chart_plugin = ChartPlugin()
    chart_citations = []
    seen_chart_sources = set()

    for invocation in invocations or []:
        if len(chart_citations) >= max_charts:
            break

        function_name = str(getattr(invocation, 'function_name', '') or '').strip()
        if function_name not in TABULAR_INLINE_CHARTABLE_FUNCTIONS:
            continue
        if get_tabular_invocation_error_message(invocation):
            continue

        result_payload = get_tabular_invocation_result_payload(invocation) or {}
        preliminary_kind = _select_tabular_inline_chart_kind(user_message, function_name, result_payload, [])
        value_items = _get_tabular_inline_chart_result_items(function_name, result_payload, preliminary_kind)
        if len(value_items) < 2:
            continue

        chart_kind = _select_tabular_inline_chart_kind(user_message, function_name, result_payload, value_items)
        source_key = json.dumps({
            'function_name': function_name,
            'filename': result_payload.get('filename'),
            'selected_sheet': result_payload.get('selected_sheet'),
            'group_by': result_payload.get('group_by') or result_payload.get('datetime_component'),
            'aggregate_column': result_payload.get('aggregate_column'),
            'operation': result_payload.get('operation'),
            'chart_kind': chart_kind,
            'items': value_items,
        }, sort_keys=True, default=str)
        if source_key in seen_chart_sources:
            continue
        seen_chart_sources.add(source_key)

        group_label = result_payload.get('group_by') or result_payload.get('datetime_component') or 'Group'
        metric_label = result_payload.get('aggregate_column') or result_payload.get('operation') or 'Value'
        chart_data = {
            'labels': [label for label, _ in value_items],
            'datasets': [{
                'label': _humanize_tabular_chart_label(metric_label),
                'data': [value for _, value in value_items],
            }],
        }
        options = {
            'showDataTable': True,
            'beginAtZero': True,
        }

        chart_result = chart_plugin.create_chart(
            chart_kind,
            json.dumps(chart_data, separators=(',', ':'), default=str),
            title=_build_tabular_inline_chart_title(function_name, result_payload),
            subtitle=_build_tabular_inline_chart_subtitle(result_payload),
            description='Generated from computed tabular analysis results.',
            x_axis_label=_humanize_tabular_chart_label(group_label),
            y_axis_label=_humanize_tabular_chart_label(metric_label),
            options_json=json.dumps(options, separators=(',', ':')),
        )
        if not isinstance(chart_result, dict) or not chart_result.get('success'):
            log_event(
                '[TABULAR_CHARTS] Failed to create inline chart from grouped tabular result.',
                extra={
                    'function_name': function_name,
                    'chart_kind': chart_kind,
                    'error': chart_result.get('error') if isinstance(chart_result, dict) else None,
                },
                level=logging.WARNING,
            )
            continue

        chart_citations.append({
            'tool_name': 'Conversation Charts',
            'function_name': 'create_chart',
            'plugin_name': CORE_CHART_PLUGIN_NAME,
            'function_arguments': make_json_serializable({
                'chart_type': chart_kind,
                'chart_data_json': chart_data,
                'title': _build_tabular_inline_chart_title(function_name, result_payload),
                'source_function': function_name,
            }),
            'function_result': make_json_serializable(chart_result),
            'duration_ms': None,
            'timestamp': datetime.utcnow().isoformat(),
            'success': True,
            'error_message': None,
            'user_id': getattr(invocation, 'user_id', None),
        })

    if chart_citations:
        log_event(
            f'[TABULAR_CHARTS] Prepared {len(chart_citations)} inline chart(s) from tabular results.',
            level=logging.INFO,
        )

    return chart_citations


def get_tabular_status_thought_payloads(invocations, analysis_succeeded):
    """Return additional tabular status thoughts for retries and fallbacks."""
    successful_analytical_invocations, failed_analytical_invocations = split_tabular_analysis_invocations(invocations)
    if not failed_analytical_invocations:
        return []

    error_messages = summarize_tabular_invocation_errors(failed_analytical_invocations)
    detail = "; ".join(error_messages) if error_messages else None

    if analysis_succeeded and successful_analytical_invocations:
        return [(
            "Tabular analysis recovered after retrying tool errors",
            detail,
        )]

    if analysis_succeeded:
        return [(
            "Tabular analysis recovered via internal fallback after tool errors",
            detail,
        )]

    return [(
        "Tabular analysis encountered tool errors before fallback",
        detail,
    )]


def _build_tabular_sk_citations_from_invocations(plugin_invocations):
    """Convert selected tabular invocations to the existing tool-citation shape."""
    plugin_invocations = filter_tabular_citation_invocations(plugin_invocations)

    if not plugin_invocations:
        return []

    citations = []
    for inv in plugin_invocations:
        timestamp_str = None
        if inv.timestamp:
            if hasattr(inv.timestamp, 'isoformat'):
                timestamp_str = inv.timestamp.isoformat()
            else:
                timestamp_str = str(inv.timestamp)

        parameters = getattr(inv, 'parameters', {}) or {}
        sheet_name = parameters.get('sheet_name')
        sheet_index = parameters.get('sheet_index')
        tool_name = build_agent_citation_tool_label(
            inv.plugin_name,
            inv.function_name,
            parameters,
            inv.result,
        )
        if sheet_name:
            tool_name = f"{tool_name} [{sheet_name}]"
        elif sheet_index not in (None, ''):
            tool_name = f"{tool_name} [sheet #{sheet_index}]"

        citation = {
            'tool_name': tool_name,
            'function_name': inv.function_name,
            'plugin_name': inv.plugin_name,
            'function_arguments': make_json_serializable(parameters),
            'function_result': make_json_serializable(inv.result),
            'duration_ms': inv.duration_ms,
            'timestamp': timestamp_str,
            'success': inv.success,
            'outcome': getattr(inv, 'outcome', None),
            'error_message': make_json_serializable(inv.error_message),
            'user_id': inv.user_id,
            'sheet_name': sheet_name,
            'sheet_index': sheet_index,
        }
        citations.append(citation)

    return citations


def _execute_excel_native_inspection_evidence(
    sources, question, user_id, conversation_id, selection_mode,
    cancel_requested=None, request_correlation_id=None,
):
    """Read native evidence through the existing authorized Document Search boundaries."""
    citations = []

    def execute_source(source):
        scope = {
            'doc_scope': source.get('scope') or 'all',
            'active_group_ids': [source['group_id']] if source.get('group_id') else None,
            'active_public_workspace_id': source.get('public_workspace_id'),
        }
        sections = excel_native_question_sections(question)
        report = get_document_accessibility_payload(
            source['document_id'], user_id, conversation_id=conversation_id,
            native_section=sections[0], _native_max_bytes=10000, **scope,
        )
        metadata = report.get('accessibility_metadata') or {}
        if metadata.get('format') not in ('xlsx', 'xlsm', 'xls'):
            raise ValueError('This source has no native Excel inspection metadata')
        pages = []
        if (report.get('excel_inspection') or {}).get('page'):
            pages.append(report['excel_inspection']['page'])
        for section in sections[1:]:
            section_report = get_document_accessibility_payload(
                source['document_id'], user_id, conversation_id=conversation_id,
                native_section=section, _native_max_bytes=10000, **scope,
            )
            section_page = (section_report.get('excel_inspection') or {}).get('page')
            if section_page:
                pages.append(section_page)
        if pages:
            report.setdefault('excel_inspection', {})['pages'] = pages
        reference = annotate_document_search_payload(report, 'get_document_accessibility_report')
        native_evidence = build_excel_native_chat_evidence(reference, question)
        text = f"{native_evidence['summary']}\n{reference.get('citation', '')}"
        native_results = []
        if not native_evidence['returned_records']:
            excerpts = search_documents(
                query=f"Excel native inspection {question}", user_id=user_id,
                document_ids=[source['document_id']], top_n=5, **scope,
            )
            native_results = [
                item for item in excerpts.get('results', [])
                if EXCEL_EVIDENCE_MARKER in str(item.get('chunk_text') or '')
            ]
            excerpts = annotate_document_search_payload({'results': native_results}, 'search_documents')
            for item in excerpts['results']:
                content = str(item.get('chunk_text') or '')
                addition = f"\n\n{content}\n{item.get('citation', '')}"
                if len((text + addition).encode('utf-8')) > 16000:
                    native_evidence['partial'] = True
                    continue
                text += addition
        source_citations = [{
            'tool_name': 'document_search.get_document_accessibility_report',
            'plugin_name': 'document_search', 'function_name': 'get_document_accessibility_report',
            'function_arguments': {'document_id': source['document_id'], 'native_section': sections[0]},
            'function_result': reference, 'success': True,
        }]
        if native_results:
            source_citations.append({
                'tool_name': 'document_search.search_documents',
                'plugin_name': 'document_search', 'function_name': 'search_documents',
                'function_arguments': {'document_ids': [source['document_id']]},
                'function_result': {'results': [
                    {key: value for key, value in item.items() if key != 'chunk_text'}
                    for item in excerpts['results']
                ]}, 'success': True,
            })
        citations.extend(source_citations)
        return {
            'summary': text, 'citations': source_citations,
            'coverage': {
                'execution_mode': 'native_inspection', 'worksheet_data_computed': False,
                'worksheet_data_read': native_evidence['worksheet_data_read'],
                'native_coverage': metadata.get('coverage'),
                'native_records_returned': native_evidence['returned_records'],
                'native_records_partial': native_evidence['partial'],
                'native_next_cursor': native_evidence['next_cursor'],
                'matched_evidence_segments': len(native_results),
            },
        }

    envelopes = execute_tabular_evidence_sources(
        sources, execute_source, selection_mode, user_id=user_id,
        cancel_requested=cancel_requested,
        request_correlation_id=request_correlation_id,
    )
    return {
        'evidence_envelopes': envelopes, 'system_messages': [],
        'agent_citations': citations, 'generated_outputs': [],
        'invocations': [], 'executed': True, 'token_usage': None,
    }


def _execute_mixed_source_tabular_evidence(
    *,
    tabular_sources,
    selection_mode,
    has_narrative_sources,
    user_question,
    user_id,
    conversation_id,
    gpt_model,
    settings,
    thought_tracker=None,
    live_thought_callback=None,
    model_context=None,
    cancel_requested=None,
    request_correlation_id=None,
    suppress_generated_output=False,
    earlier_turns=None,
):
    """Run the existing tabular engine once per manifest source with terminal coverage.

    ``earlier_turns`` are the conversation's earlier messages, read before the question so a
    follow-up is analysed as one. Each computed envelope's coverage says what it was computed for
    (``computed_for``): the current message, with how many earlier messages.
    """
    table_step_turns = bounded_earlier_turns(earlier_turns)
    computed_for = {'question': 'current_message', 'earlier_turns_included': len(table_step_turns)}
    if is_excel_native_inspection_question(
        user_question, file_names=[source.get('file_name') for source in tabular_sources],
    ):
        return _execute_excel_native_inspection_evidence(
            tabular_sources, user_question, user_id, conversation_id, selection_mode,
            cancel_requested=cancel_requested,
            request_correlation_id=request_correlation_id,
        )
    excel_native_sources = [
        source for source in tabular_sources
        if str(source.get('file_name') or '').lower().endswith(('.xlsx', '.xlsm', '.xls'))
    ]
    native_result = None
    if excel_native_sources and has_excel_native_inspection_intent(
        user_question, file_names=[source.get('file_name') for source in excel_native_sources],
    ):
        native_result = _execute_excel_native_inspection_evidence(
            excel_native_sources, user_question, user_id, conversation_id, selection_mode,
            cancel_requested=cancel_requested, request_correlation_id=request_correlation_id,
        )
    source_contexts = build_tabular_file_contexts_from_manifest(tabular_sources)
    if has_request_context():
        authorized_context = dict(getattr(g, 'authorized_chat_context', {}) or {})
        authorized_blob_locations = []
        for file_context in source_contexts:
            storage_locator = file_context.get('storage_locator')
            if not isinstance(storage_locator, dict):
                continue
            locator_container = str(storage_locator.get('container') or '').strip()
            locator_blob_path = str(storage_locator.get('blob_path') or '').strip()
            if locator_container and locator_blob_path:
                authorized_blob_locations.append([locator_container, locator_blob_path])
        authorized_context['authorized_blob_locations'] = authorized_blob_locations
        g.authorized_chat_context = authorized_context
    context_by_document_id = {
        context['document_id']: context
        for context in source_contexts
    }
    system_messages = []
    agent_citations = []
    generated_outputs = []
    all_invocations = []
    token_usage = {
        'prompt_tokens': 0,
        'completion_tokens': 0,
        'total_tokens': 0,
        'request_count': 0,
    }

    def record_token_usage(usage):
        if not isinstance(usage, dict):
            return
        for key in ('prompt_tokens', 'completion_tokens', 'total_tokens', 'request_count'):
            try:
                token_usage[key] += max(0, int(usage.get(key) or 0))
            except (TypeError, ValueError):
                continue
    if not is_tabular_processing_enabled(settings):
        def fail_unavailable_tabular_source(source):
            del source
            raise RuntimeError('Tabular processing is unavailable')

        return merge_excel_native_evidence({
            'evidence_envelopes': execute_tabular_evidence_sources(
                tabular_sources,
                fail_unavailable_tabular_source,
                selection_mode,
                cancel_requested=cancel_requested,
                request_correlation_id=request_correlation_id,
                user_id=user_id,
            ),
            'system_messages': [],
            'agent_citations': [],
            'generated_outputs': [],
            'invocations': [],
            'executed': False,
            'token_usage': None,
        }, native_result, user_question)

    execute_tabular = should_run_tabular_evidence(
        user_question,
        has_narrative_sources=has_narrative_sources,
    )
    plugin_logger = get_plugin_logger()

    def publish_post_processing_thought(thought_payload):
        payload = thought_payload if isinstance(thought_payload, dict) else {}
        if thought_tracker is not None:
            thought_tracker.add_thought(
                payload.get('step_type', 'tabular_analysis'),
                payload.get('content', ''),
                detail=payload.get('detail'),
                activity=payload.get('activity'),
            )
        if callable(live_thought_callback):
            live_payload = dict(payload)
            if thought_tracker is not None:
                live_payload['message_id'] = getattr(thought_tracker, 'message_id', None)
                live_payload['step_index'] = thought_tracker.current_index - 1
            live_thought_callback(live_payload)

    def execute_source(source):
        document_id = str(source.get('document_id') or '').strip()
        file_context = context_by_document_id.get(document_id)
        if not file_context:
            raise ValueError('Authorized tabular source context is unavailable')

        direct_generated_output = None
        if not suppress_generated_output:
            direct_generated_output = maybe_queue_search_tabular_generated_output(
                user_question=user_question,
                file_contexts=[file_context],
                user_id=user_id,
                conversation_id=conversation_id,
                gpt_model=gpt_model,
                settings=settings,
                thought_callback=publish_post_processing_thought,
                model_context=model_context,
                cancel_requested=cancel_requested,
                request_correlation_id=request_correlation_id,
            )
        if direct_generated_output:
            generated_outputs.append(direct_generated_output)
            system_messages.append({
                'role': 'system',
                'content': _build_tabular_generated_output_system_message(direct_generated_output),
            })
            run_failed = str(direct_generated_output.get('status') or '').strip().lower() == 'failed'
            return {
                # A queued run has read nothing for this answer, and one that could not start never
                # will. Saved as a completed read, it let a later turn treat the table as read.
                'status': EVIDENCE_STATUS_FAILED if run_failed else EVIDENCE_STATUS_PENDING,
                'summary': (
                    'The background run over this table could not be started. The table was not read for this answer.'
                    if run_failed else
                    'The application started a background run over this whole table, and states that itself at the '
                    'end of the reply. The table has not been read for this answer.'
                ),
                'evidence': [],
                'citations': [],
                'generated_artifacts': [direct_generated_output],
                'coverage': {
                    'tool_call_count': 0,
                    'execution_mode': 'direct_durable_source',
                    'direct_source_backed': True,
                },
            }

        baseline_invocation_count = len(
            plugin_logger.get_invocations_for_conversation(
                user_id,
                conversation_id,
                limit=1000,
            )
        )
        execution_mode = get_tabular_execution_mode(user_question)
        tabular_analysis, streamed_tool_thoughts = asyncio.run(
            run_tabular_analysis_with_thought_tracking(
                user_question=user_question,
                tabular_filenames={file_context['file_name']},
                tabular_file_contexts=[file_context],
                user_id=user_id,
                conversation_id=conversation_id,
                gpt_model=gpt_model,
                settings=settings,
                source_hint=file_context.get('source_hint', 'workspace'),
                group_id=file_context.get('group_id'),
                public_workspace_id=file_context.get('public_workspace_id'),
                execution_mode=execution_mode,
                thought_tracker=thought_tracker,
                live_thought_callback=live_thought_callback,
                model_context=model_context,
                token_usage_callback=record_token_usage,
                earlier_turns=table_step_turns,
            )
        )
        if not str(tabular_analysis or '').strip():
            raise ValueError('Tabular execution returned no computed results')

        invocations_after = plugin_logger.get_invocations_for_conversation(
            user_id,
            conversation_id,
            limit=1000,
        )
        source_invocations = get_new_plugin_invocations(
            invocations_after,
            baseline_invocation_count,
        )
        if execution_mode == 'schema_summary':
            successful_source_invocations = [
                invocation
                for invocation in source_invocations
                if getattr(invocation, 'function_name', '') == 'describe_tabular_file'
                and not get_tabular_invocation_error_message(invocation)
            ]
        else:
            successful_source_invocations, _ = split_tabular_analysis_invocations(
                source_invocations
            )
        if not successful_source_invocations:
            raise ValueError('Tabular execution returned no successful native tool calls')
        all_invocations.extend(source_invocations)
        related_document_summary = ''
        related_document_stats = augment_tabular_invocations_with_related_document_evidence(
            source_invocations,
            user_question,
            user_id,
            conversation_id=conversation_id,
        )
        if related_document_stats.get('augmented_row_count'):
            related_document_summary = build_tabular_related_document_evidence_summary(
                source_invocations,
            )

        if thought_tracker is not None and not streamed_tool_thoughts:
            for thought_content, thought_detail in get_tabular_tool_thought_payloads(
                source_invocations
            ):
                thought_tracker.add_thought(
                    'tabular_analysis',
                    thought_content,
                    thought_detail,
                )
        if thought_tracker is not None:
            for thought_content, thought_detail in get_tabular_status_thought_payloads(
                source_invocations,
                analysis_succeeded=True,
            ):
                thought_tracker.add_thought(
                    'tabular_analysis',
                    thought_content,
                    thought_detail,
                )

        generated_output = None
        if not suppress_generated_output:
            generated_output = asyncio.run(maybe_create_tabular_generated_output(
                user_question=user_question,
                invocations=source_invocations,
                gpt_model=gpt_model,
                settings=settings,
                conversation_id=conversation_id,
                thought_callback=publish_post_processing_thought,
                user_id=user_id,
                model_context=model_context,
                cancel_requested=cancel_requested,
                request_correlation_id=request_correlation_id,
                token_usage_callback=record_token_usage,
            ))
        if generated_output:
            generated_outputs.append(generated_output)

        source_citations = _build_tabular_sk_citations_from_invocations(
            source_invocations
        )
        agent_citations.extend(source_citations)
        chart_citations = build_tabular_inline_chart_citations(
            user_question,
            source_invocations,
        )
        agent_citations.extend(chart_citations)
        system_messages.append({
            'role': 'system',
            'content': build_tabular_computed_results_system_message(
                'an authorized selected tabular source',
                str(tabular_analysis).strip(),
                related_document_evidence_summary=related_document_summary,
            ),
        })
        if generated_output:
            system_messages.append({
                'role': 'system',
                'content': _build_tabular_generated_output_system_message(generated_output),
            })

        return {
            'summary': str(tabular_analysis).strip(),
            'evidence': [
                get_tabular_invocation_compact_payload(invocation, max_rows=5)
                for invocation in source_invocations
            ],
            'citations': source_citations,
            'generated_artifacts': [generated_output] if generated_output else [],
            'coverage': {
                'tool_call_count': len(source_invocations),
                'execution_mode': execution_mode,
                'computed_for': dict(computed_for),
            },
        }

    evidence_envelopes = execute_tabular_evidence_sources(
        tabular_sources,
        execute_source,
        selection_mode,
        execute=execute_tabular,
        cancel_requested=cancel_requested,
        request_correlation_id=request_correlation_id,
        user_id=user_id,
    )
    return merge_excel_native_evidence({
        'evidence_envelopes': evidence_envelopes,
        'system_messages': system_messages,
        'agent_citations': agent_citations,
        'generated_outputs': generated_outputs,
        'invocations': all_invocations,
        'executed': execute_tabular,
        'token_usage': token_usage if token_usage['request_count'] else None,
    }, native_result, user_question)
