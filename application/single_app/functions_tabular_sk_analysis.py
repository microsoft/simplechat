# functions_tabular_sk_analysis.py
"""Answer a question about tabular files with the tabular tools, and track each tool call as a thought."""

import inspect
import json
import logging
import re
import time
from typing import Mapping
from urllib.parse import urlparse

from semantic_kernel.connectors.ai.open_ai.prompt_execution_settings.azure_chat_prompt_execution_settings import (
    AzureChatPromptExecutionSettings,
)
from semantic_kernel.contents.chat_history import ChatHistory

from content_screening.access import guard_chat_service
from content_screening.contracts import ScreeningError
from functions_appinsights import log_event
from functions_fact_memory_context import build_fact_memory_prompt_payload
from functions_model_capabilities import ModelTokenBudgetError
from functions_model_endpoint_runtime import build_semantic_kernel_chat_service_for_model
from functions_model_endpoint_validation import ModelEndpointValidationError
from functions_tabular_invocations import (
    _extract_tabular_generated_output_attachment_names,
    _publish_tabular_response_token_usage,
    dedupe_tabular_file_contexts,
    emit_tabular_post_processing_thought,
    get_new_plugin_invocations,
    get_tabular_invocation_error_message,
    get_tabular_invocation_result_payload,
    is_tabular_filename,
)
from functions_tabular_model_diagnostics import close_tabular_model_http_client
from model_endpoint_clients import MODEL_ENDPOINT_PROTOCOL_ANTHROPIC
from semantic_kernel_plugins.plugin_invocation_logger import (
    get_plugin_logger,
    sanitize_plugin_invocation_value,
)


TABULAR_SK_ANALYSIS_MAX_CHARS = 100000
TABULAR_SK_MAX_INVOCATIONS_PER_REQUEST = 24
# Earlier turns given to the table step: the most recent messages, each bounded.
TABULAR_EARLIER_TURN_MESSAGE_LIMIT = 8
TABULAR_EARLIER_TURN_MESSAGE_CHARS = 6000


def bounded_earlier_turns(earlier_turns):
    """The conversation's earlier user and assistant messages the table step reads, bounded.

    A follow-up such as "put the exceptions in a CSV" names nothing the table can be filtered by
    on its own. Before 1.0.319 the table step was asked the bare current message with no
    conversation (run 26, NASA-02 turn 3) and returned the one unusual row of the only table it
    held, which was not what "the exceptions" referred to.
    """
    bounded = []
    for message in list(earlier_turns or [])[-TABULAR_EARLIER_TURN_MESSAGE_LIMIT:]:
        if not isinstance(message, dict) or message.get('role') not in ('user', 'assistant'):
            continue
        content = str(message.get('content') or '').strip()
        if not content:
            continue
        if len(content) > TABULAR_EARLIER_TURN_MESSAGE_CHARS:
            content = f"{content[:TABULAR_EARLIER_TURN_MESSAGE_CHARS]}... [truncated]"
        bounded.append({'role': message['role'], 'content': content})
    return bounded


def build_tabular_fact_memory_messages(
    scope_id,
    scope_type,
    query_text=None,
    conversation_id=None,
    agent_id=None,
    enabled=True,
):
    """Return system-message payloads that expose fact memory to mini SK analysis."""
    prompt_payload = build_fact_memory_prompt_payload(
        scope_id=scope_id,
        scope_type=scope_type,
        query_text=query_text,
        conversation_id=conversation_id,
        agent_id=agent_id,
        enabled=enabled,
        include_metadata=True,
    )
    return prompt_payload.get('context_messages', [])


def get_tabular_discovery_function_names():
    """Return discovery-oriented tabular function names from the plugin."""
    from semantic_kernel_plugins.tabular_processing_plugin import TabularProcessingPlugin

    return TabularProcessingPlugin.get_discovery_function_names()


def get_tabular_analysis_function_names():
    """Return analytical tabular function names from the plugin."""
    from semantic_kernel_plugins.tabular_processing_plugin import TabularProcessingPlugin

    return TabularProcessingPlugin.get_analysis_function_names()


def get_tabular_attachment_search_function_names():
    """Return document-search functions that help resolve attachment-backed rows."""
    return [
        'search_documents',
        'retrieve_document_chunks',
        'summarize_document',
    ]


def get_tabular_thought_excluded_parameter_names():
    """Return tabular parameter names hidden from thought details."""
    from semantic_kernel_plugins.tabular_processing_plugin import TabularProcessingPlugin

    return TabularProcessingPlugin.get_thought_excluded_parameter_names()


def question_requests_attachment_backed_row_follow_up(user_question):
    """Return True when the user likely wants attachment-backed row substance."""
    normalized_question = re.sub(r'\s+', ' ', str(user_question or '').strip().lower())
    if not normalized_question:
        return False

    per_row_markers = (
        'each row',
        'every row',
        'per row',
        'each line',
        'every line',
        'per line',
        'each comment',
        'every comment',
        'per comment',
        'each submission',
        'every submission',
        'summarize each',
        'summarize the comment',
        'one or two sentences per',
        'include the comment id',
        'put that into a table',
        'put this into a table',
        'put it into a table',
    )
    attachment_markers = (
        'attachment',
        'attached file',
        'attached letter',
        'see attached',
        'file somewhere else',
        'get the comment out of that file',
        'use the file',
        'pull them in',
    )

    return (
        any(marker in normalized_question for marker in per_row_markers)
        or any(marker in normalized_question for marker in attachment_markers)
    )


def tabular_invocations_include_attachment_candidates(invocations):
    """Return True when successful tabular rows reference related files or attachments."""
    for invocation in invocations or []:
        if get_tabular_invocation_error_message(invocation):
            continue

        result_payload = get_tabular_invocation_result_payload(invocation)
        if not isinstance(result_payload, dict):
            continue

        source_file_name = result_payload.get('filename')
        for row_payload in result_payload.get('data') or []:
            if not isinstance(row_payload, dict):
                continue
            attachment_names = _extract_tabular_generated_output_attachment_names(
                row_payload,
                source_file_name=source_file_name,
            )
            if attachment_names:
                return True

    return False


def tabular_document_search_invocations_succeeded(invocations):
    """Return True when attachment follow-up used document search successfully."""
    allowed_function_names = set(get_tabular_attachment_search_function_names())
    for invocation in invocations or []:
        plugin_name = str(getattr(invocation, 'plugin_name', '') or '').strip()
        function_name = str(getattr(invocation, 'function_name', '') or '').strip()
        if plugin_name != 'DocumentSearchPlugin':
            continue
        if function_name not in allowed_function_names:
            continue
        if get_tabular_invocation_error_message(invocation):
            continue
        return True

    return False


def is_tabular_schema_summary_question(user_question):
    """Return True for workbook-structure questions that should use schema summary tooling."""
    normalized_question = re.sub(r'\s+', ' ', str(user_question or '').strip().lower())
    if not normalized_question:
        return False

    direct_phrases = (
        'summarize this workbook',
        'summarize the workbook',
        'describe this workbook',
        'describe the workbook',
        'what worksheets',
        'which worksheets',
        'what sheets',
        'which sheets',
        'what tabs',
        'which tabs',
        'what does each worksheet represent',
        'what does each sheet represent',
        'what does each tab represent',
        'what do the worksheets represent',
        'what do the sheets represent',
        'how are they related',
        'how do they relate',
        'workbook schema',
        'worksheet schema',
        'sheet schema',
    )
    if any(phrase in normalized_question for phrase in direct_phrases):
        return True

    structure_patterns = (
        r'\bwhich sheet\b.*\b(contain|contains|has|holds)\b',
        r'\bwhat sheet\b.*\b(contain|contains|has|holds)\b',
        r'\bhow (are|do)\b.*\b(worksheets|sheets|tabs)\b.*\b(relate|related)\b',
    )
    return any(re.search(pattern, normalized_question) for pattern in structure_patterns)


def is_tabular_entity_lookup_question(user_question):
    """Return True for cross-sheet entity lookup questions that need related-record traversal."""
    normalized_question = re.sub(r'\s+', ' ', str(user_question or '').strip().lower())
    if not normalized_question or is_tabular_schema_summary_question(normalized_question):
        return False

    direct_phrases = (
        'find taxpayer',
        'find return',
        'show their profile',
        'related records',
        'full story',
        'case history',
    )
    relationship_keywords = (
        'profile',
        'tax return summary',
        'w-2',
        'w2',
        '1099',
        'payment',
        'refund',
        'notice',
        'audit',
        'installment agreement',
        'installment',
        'related',
    )
    explanatory_keywords = (
        'because',
        'detail',
        'details',
        'explain',
        'reason',
        'summary',
        'why',
    )
    if any(phrase in normalized_question for phrase in direct_phrases) and any(
        keyword in normalized_question for keyword in relationship_keywords + explanatory_keywords
    ):
        return True

    identifier_like_reference = bool(re.search(
        r'\b(?:ret|tp|case|account|acct|payment|pay|notice|audit|w2|1099)[-_]?[a-z0-9]*\d{2,}[a-z0-9_-]*\b',
        normalized_question,
    ))
    anchored_entity_reference = any(
        re.search(pattern, normalized_question)
        for pattern in (
            r'\bfor\s+(?:return|taxpayer|case|account|payment|notice|audit)\b',
            r'\b(?:return|taxpayer|case|account|payment|notice|audit)\s+[`"\']?[a-z0-9_-]*\d{2,}[a-z0-9_-]*[`"\']?\b',
        )
    )
    if anchored_entity_reference and identifier_like_reference and any(
        keyword in normalized_question for keyword in relationship_keywords + explanatory_keywords
    ):
        return True

    entity_lookup_patterns = (
        r'\bfind\b.*\b(show|summarize|explain)\b.*\b(profile|related|record|records)\b',
        r'\b(show|summarize)\b.*\b(profile|related|record|records)\b.*\b(w-2|w2|1099|payment|refund|notice|audit|installment)\b',
    )
    return any(re.search(pattern, normalized_question) for pattern in entity_lookup_patterns)


def is_tabular_cross_sheet_bridge_question(user_question):
    """Return True for grouped analytical questions that may need multiple worksheets."""
    normalized_question = re.sub(r'\s+', ' ', str(user_question or '').strip().lower())
    if (
        not normalized_question
        or is_tabular_schema_summary_question(normalized_question)
        or is_tabular_entity_lookup_question(normalized_question)
    ):
        return False

    aggregate_keywords = (
        'how many',
        'count',
        'counts',
        'total',
        'totals',
        'sum',
        'average',
        'avg',
        'minimum',
        'maximum',
        'min',
        'max',
    )
    grouping_patterns = (
        r'\bfor each\b',
        r'\beach\b',
        r'\bper\b',
        r'\bby\b\s+[a-z0-9_\-]+(?:\s+[a-z0-9_\-]+){0,2}',
    )

    return any(keyword in normalized_question for keyword in aggregate_keywords) and any(
        re.search(pattern, normalized_question) for pattern in grouping_patterns
    )


MULTI_FILE_TABULAR_DISTINCT_URL_EXTRACT_PATTERN = (
    r'(?i)https?://[^\s/]+/[^\s]*?(?:sites/|sitecollection/|teams/)[^\s"\']+'
)


def get_multi_file_tabular_analysis_mode(user_question, execution_mode='analysis', analysis_file_contexts=None):
    """Return a deterministic multi-file mode when the question should bypass SK planning."""
    normalized_execution_mode = str(execution_mode or 'analysis').strip().lower()
    normalized_contexts = dedupe_tabular_file_contexts(analysis_file_contexts)
    if normalized_execution_mode != 'analysis' or len(normalized_contexts) <= 1:
        return None

    if is_tabular_distinct_url_question(user_question):
        return 'distinct_url_union'

    return None


def score_tabular_distinct_url_column(column_name):
    """Score likely URL-bearing column names for deterministic multi-file analysis."""
    normalized_column_name = re.sub(r'\s+', ' ', str(column_name or '').strip().lower())
    if not normalized_column_name:
        return None

    exact_priority = {
        'location': 0,
        'locations': 0,
        'url': 1,
        'urls': 1,
        'link': 2,
        'links': 2,
        'site': 3,
        'sites': 3,
        'path': 4,
        'paths': 4,
        'address': 5,
        'addresses': 5,
    }
    if normalized_column_name in exact_priority:
        return exact_priority[normalized_column_name]

    token_priority = {
        'location': 0,
        'locations': 0,
        'url': 1,
        'urls': 1,
        'link': 2,
        'links': 2,
        'site': 3,
        'sites': 3,
        'sharepoint': 4,
        'path': 5,
        'paths': 5,
        'address': 6,
        'addresses': 6,
    }
    token_scores = [
        token_priority[token]
        for token in re.split(r'[^a-z0-9]+', normalized_column_name)
        if token and token in token_priority
    ]
    if not token_scores:
        return None

    return min(token_scores) + 10


def select_tabular_distinct_url_column(column_names):
    """Return the best URL-like column from a list of schema column names."""
    best_column_name = None
    best_comparison_key = None

    for candidate_column in column_names or []:
        rendered_column_name = str(candidate_column or '').strip()
        if not rendered_column_name:
            continue

        column_score = score_tabular_distinct_url_column(rendered_column_name)
        if column_score is None:
            continue

        comparison_key = (column_score, rendered_column_name.casefold())
        if best_comparison_key is None or comparison_key < best_comparison_key:
            best_comparison_key = comparison_key
            best_column_name = rendered_column_name

    return best_column_name


def select_tabular_distinct_url_sheet_and_column(schema_info):
    """Choose the best worksheet and column for deterministic multi-file URL extraction."""
    if not isinstance(schema_info, Mapping):
        return None, None

    per_sheet_schemas = schema_info.get('per_sheet_schemas', {})
    if isinstance(per_sheet_schemas, Mapping) and per_sheet_schemas:
        ranked_sheet_candidates = []
        for raw_sheet_name, raw_sheet_schema in per_sheet_schemas.items():
            if not isinstance(raw_sheet_schema, Mapping):
                continue

            selected_column = select_tabular_distinct_url_column(raw_sheet_schema.get('columns', []))
            if not selected_column:
                continue

            row_count = raw_sheet_schema.get('row_count', 0)
            try:
                normalized_row_count = int(row_count)
            except (TypeError, ValueError):
                normalized_row_count = 0

            ranked_sheet_candidates.append((
                score_tabular_distinct_url_column(selected_column),
                -normalized_row_count,
                str(raw_sheet_name or '').casefold(),
                str(raw_sheet_name or '').strip() or None,
                selected_column,
            ))

        if ranked_sheet_candidates:
            _, _, _, selected_sheet_name, selected_column_name = sorted(ranked_sheet_candidates)[0]
            return selected_sheet_name, selected_column_name

    return None, select_tabular_distinct_url_column(schema_info.get('columns', []))


def normalize_multi_file_tabular_distinct_value(value):
    """Normalize a distinct scalar so multi-file unions remain stable."""
    rendered_value = str(value or '').strip()
    if not rendered_value:
        return None

    return rendered_value.casefold()


def build_multi_file_tabular_distinct_value_analysis(successful_results, failed_results=None):
    """Build a deterministic combined distinct-value payload across multiple tabular files."""
    successful_results = list(successful_results or [])
    failed_results = list(failed_results or [])
    if not successful_results:
        return None

    combined_values_by_key = {}
    per_file_results = []
    any_values_limited = False
    files_with_matches = 0

    for result_payload in successful_results:
        file_values = []
        for raw_value in result_payload.get('values') or []:
            rendered_value = str(raw_value or '').strip()
            if not rendered_value:
                continue

            file_values.append(rendered_value)
            normalized_value_key = normalize_multi_file_tabular_distinct_value(rendered_value)
            if normalized_value_key and normalized_value_key not in combined_values_by_key:
                combined_values_by_key[normalized_value_key] = rendered_value

        distinct_count = parse_tabular_result_count(result_payload.get('distinct_count'))
        returned_values = parse_tabular_result_count(result_payload.get('returned_values'))
        if distinct_count is None:
            distinct_count = len(file_values)
        if returned_values is None:
            returned_values = len(file_values)

        values_limited = bool(result_payload.get('values_limited', False))
        any_values_limited = any_values_limited or values_limited
        if returned_values > 0:
            files_with_matches += 1

        per_file_results.append({
            'filename': result_payload.get('filename'),
            'selected_sheet': result_payload.get('selected_sheet'),
            'column': result_payload.get('column'),
            'distinct_count': distinct_count,
            'returned_values': returned_values,
            'values_limited': values_limited,
            'values': file_values,
        })

    combined_values = sorted(combined_values_by_key.values(), key=lambda item: item.casefold())
    return json.dumps({
        'analysis_type': 'multi_file_distinct_url_union',
        'files_requested': len(successful_results) + len(failed_results),
        'files_analyzed': len(successful_results),
        'files_with_matches': files_with_matches,
        'files_failed': len(failed_results),
        'distinct_count': len(combined_values),
        'returned_values': len(combined_values),
        'values_limited': any_values_limited,
        'values': combined_values,
        'per_file_results': per_file_results,
        'failed_files': failed_results,
    }, indent=2, default=str)


def split_tabular_plugin_invocations(invocations):
    """Split tabular plugin invocations into discovery and analytical categories."""
    discovery_invocations = []
    analytical_invocations = []
    other_invocations = []

    for invocation in invocations or []:
        function_name = getattr(invocation, 'function_name', '')

        if function_name in get_tabular_discovery_function_names():
            discovery_invocations.append(invocation)
        elif function_name in get_tabular_analysis_function_names():
            analytical_invocations.append(invocation)
        else:
            other_invocations.append(invocation)

    return discovery_invocations, analytical_invocations, other_invocations


def get_tabular_invocation_candidate_sheets(invocation):
    """Return candidate workbook sheets suggested by a tabular tool error payload."""
    result_payload = get_tabular_invocation_result_payload(invocation)
    candidate_sheets = result_payload.get('candidate_sheets') if result_payload else None
    if not isinstance(candidate_sheets, list):
        return []

    normalized_candidate_sheets = []
    seen_candidate_sheets = set()
    for candidate_sheet in candidate_sheets:
        normalized_candidate_sheet = str(candidate_sheet or '').strip()
        if not normalized_candidate_sheet:
            continue

        lowercase_candidate_sheet = normalized_candidate_sheet.lower()
        if lowercase_candidate_sheet in seen_candidate_sheets:
            continue

        seen_candidate_sheets.add(lowercase_candidate_sheet)
        normalized_candidate_sheets.append(normalized_candidate_sheet)

    return normalized_candidate_sheets


def get_tabular_invocation_selected_sheet(invocation):
    """Return the resolved sheet used by a tabular invocation when available."""
    result_payload = get_tabular_invocation_result_payload(invocation) or {}
    invocation_parameters = getattr(invocation, 'parameters', {}) or {}

    selected_sheet = str(
        result_payload.get('selected_sheet')
        or invocation_parameters.get('sheet_name')
        or ''
    ).strip()
    return selected_sheet or None


def get_tabular_invocation_data_rows(invocation):
    """Return tabular result rows when the invocation payload includes them."""
    result_payload = get_tabular_invocation_result_payload(invocation) or {}
    rows = result_payload.get('data')
    return rows if isinstance(rows, list) else []


def normalize_tabular_overlap_value(value):
    """Normalize row identifier values so they can be intersected reliably."""
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, sort_keys=True, default=str)
    if value is None:
        return None
    return str(value)


def get_tabular_overlap_identifier_column(row_sets):
    """Return a shared identifier column suitable for intersecting row sets."""
    common_columns = None

    for rows in row_sets or []:
        if not rows:
            return None

        row_columns = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            row_columns.update(str(column_name) for column_name in row.keys())

        if not row_columns:
            return None

        if common_columns is None:
            common_columns = row_columns
        else:
            common_columns &= row_columns

    if not common_columns:
        return None

    identifier_candidates = [
        column_name for column_name in common_columns
        if column_name.lower() == 'id' or column_name.lower().endswith('id')
    ]
    if not identifier_candidates:
        return None

    preferred_order = {
        'flightid': 0,
        'returnid': 1,
        'taxpayerid': 2,
        'paymentid': 3,
        'caseid': 4,
        'accountid': 5,
        'recordid': 6,
        'id': 7,
    }

    return sorted(
        identifier_candidates,
        key=lambda column_name: (
            preferred_order.get(column_name.lower(), 99),
            column_name.lower(),
        ),
    )[0]


def describe_tabular_invocation_conditions(invocation):
    """Render a compact description of the invocation filters for raw fallbacks."""
    parameters = getattr(invocation, 'parameters', {}) or {}

    query_expression = str(parameters.get('query_expression') or '').strip()
    if query_expression:
        return query_expression

    search_value = str(parameters.get('search_value') or '').strip()
    if search_value:
        search_columns = str(parameters.get('search_columns') or '').strip() or 'ALL COLUMNS'
        search_operator = str(parameters.get('search_operator') or 'contains').strip()
        return f"search_value={search_value}; search_operator={search_operator}; search_columns={search_columns}"

    column_name = str(parameters.get('column') or '').strip()
    operator = str(parameters.get('operator') or '').strip()
    value = parameters.get('value')
    if column_name and operator:
        return f"{column_name} {operator} {value}"

    lookup_column = str(parameters.get('lookup_column') or '').strip()
    lookup_value = parameters.get('lookup_value')
    if lookup_column:
        return f"{lookup_column} == {lookup_value}"

    extract_mode = str(parameters.get('extract_mode') or '').strip()
    if extract_mode:
        extraction_bits = [f"extract_mode={extract_mode}"]
        extract_pattern = str(parameters.get('extract_pattern') or '').strip()
        url_path_segments = parameters.get('url_path_segments')
        if extract_pattern:
            extraction_bits.append(f"extract_pattern={extract_pattern}")
        if url_path_segments not in (None, ''):
            extraction_bits.append(f"url_path_segments={url_path_segments}")
        return ', '.join(extraction_bits)

    return None


def compact_tabular_fallback_value(value, depth=0, max_depth=2):
    """Reduce large tabular fallback values to prompt-safe summaries."""
    if value is None or isinstance(value, (int, float, bool)):
        return value

    if isinstance(value, str):
        max_string_length = 400
        if len(value) <= max_string_length:
            return value
        return f"{value[:max_string_length]}... [truncated {len(value) - max_string_length} chars]"

    if depth >= max_depth:
        if isinstance(value, dict):
            return f"<dict with {len(value)} keys>"
        if isinstance(value, list):
            return f"<list with {len(value)} items>"
        return str(value)

    if isinstance(value, list):
        compact_items = [
            compact_tabular_fallback_value(item, depth=depth + 1, max_depth=max_depth)
            for item in value[:5]
        ]
        if len(value) > 5:
            compact_items.append({'remaining_items': len(value) - 5})
        return compact_items

    if isinstance(value, dict):
        compact_mapping = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= 12:
                compact_mapping['remaining_keys'] = len(value) - 12
                break
            compact_mapping[str(key)] = compact_tabular_fallback_value(
                item,
                depth=depth + 1,
                max_depth=max_depth,
            )
        return compact_mapping

    return str(value)


def get_tabular_query_overlap_summary(invocations, max_rows=10):
    """Summarize overlap across successful row-returning tabular calls.

    This is a defensive fallback for cases where tool execution succeeded but the
    inner SK synthesis step failed before it could combine the results.
    """
    grouped_invocations = {}

    for invocation in invocations or []:
        function_name = getattr(invocation, 'function_name', '')
        if function_name not in {'query_tabular_data', 'filter_rows', 'search_rows'}:
            continue

        rows = get_tabular_invocation_data_rows(invocation)
        if not rows:
            continue

        result_payload = get_tabular_invocation_result_payload(invocation) or {}
        group_key = (
            str(result_payload.get('filename') or '').strip(),
            str(get_tabular_invocation_selected_sheet(invocation) or '').strip(),
        )
        grouped_invocations.setdefault(group_key, []).append({
            'invocation': invocation,
            'rows': rows,
            'payload': result_payload,
        })

    best_summary = None

    for (filename, selected_sheet), grouped_items in grouped_invocations.items():
        if len(grouped_items) < 2:
            continue

        row_sets = [grouped_item['rows'] for grouped_item in grouped_items]
        identifier_column = get_tabular_overlap_identifier_column(row_sets)
        if not identifier_column:
            continue

        overlapping_keys = None
        for rows in row_sets:
            row_keys = {
                normalize_tabular_overlap_value(row.get(identifier_column))
                for row in rows
                if isinstance(row, dict) and normalize_tabular_overlap_value(row.get(identifier_column)) is not None
            }
            if overlapping_keys is None:
                overlapping_keys = row_keys
            else:
                overlapping_keys &= row_keys

        if not overlapping_keys:
            continue

        ordered_sample_rows = []
        seen_sample_keys = set()
        for row in grouped_items[0]['rows']:
            if not isinstance(row, dict):
                continue

            row_key = normalize_tabular_overlap_value(row.get(identifier_column))
            if row_key not in overlapping_keys or row_key in seen_sample_keys:
                continue

            ordered_sample_rows.append(compact_tabular_fallback_value(row))
            seen_sample_keys.add(row_key)
            if len(ordered_sample_rows) >= max_rows:
                break

        source_queries = []
        for grouped_item in grouped_items:
            rendered_conditions = describe_tabular_invocation_conditions(grouped_item['invocation'])
            if rendered_conditions:
                source_queries.append(compact_tabular_fallback_value(rendered_conditions))

        overlap_summary = {
            'filename': filename or None,
            'selected_sheet': selected_sheet or None,
            'identifier_column': identifier_column,
            'overlap_count': len(overlapping_keys),
            'sample_rows': ordered_sample_rows,
            'sample_rows_limited': len(overlapping_keys) > len(ordered_sample_rows),
            'source_queries': source_queries,
        }

        if best_summary is None or overlap_summary['overlap_count'] > best_summary['overlap_count']:
            best_summary = overlap_summary

    return best_summary


def get_tabular_invocation_compact_payload(invocation, max_rows=5):
    """Return a compact, prompt-safe summary of a successful tabular invocation."""
    result_payload = get_tabular_invocation_result_payload(invocation)
    if not result_payload:
        return None

    function_name = getattr(invocation, 'function_name', '')
    compact_payload = {
        'function': function_name,
        'filename': compact_tabular_fallback_value(result_payload.get('filename')),
        'selected_sheet': compact_tabular_fallback_value(result_payload.get('selected_sheet')),
    }

    if function_name == 'aggregate_column':
        compact_payload.update({
            'column': compact_tabular_fallback_value(result_payload.get('column')),
            'operation': compact_tabular_fallback_value(result_payload.get('operation')),
            'result': compact_tabular_fallback_value(result_payload.get('result')),
        })
    elif function_name == 'get_distinct_values':
        for key_name in (
            'column',
            'filter_applied',
            'normalize_match',
            'extract_mode',
            'extract_pattern',
            'url_path_segments',
            'matched_cell_count',
            'extracted_match_count',
            'distinct_count',
            'returned_values',
            'values_limited',
        ):
            if key_name in result_payload:
                compact_payload[key_name] = compact_tabular_fallback_value(result_payload.get(key_name))

        raw_values = result_payload.get('values')
        if isinstance(raw_values, list):
            compact_values = []
            rendered_values_length = 0
            max_values_in_payload = 200
            max_rendered_values_chars = 14000

            for raw_value in raw_values:
                compact_value = compact_tabular_fallback_value(raw_value)
                rendered_value = json.dumps(compact_value, default=str)
                projected_length = rendered_values_length + len(rendered_value) + 2

                if compact_values and (
                    len(compact_values) >= max_values_in_payload
                    or projected_length > max_rendered_values_chars
                ):
                    break

                compact_values.append(compact_value)
                rendered_values_length = projected_length

            compact_payload['values'] = compact_values
            compact_payload['full_values_included'] = len(compact_values) == len(raw_values)
            if len(compact_values) != len(raw_values):
                compact_payload['values_limited'] = True
                compact_payload['returned_values'] = len(compact_values)
    elif function_name in {'group_by_aggregate', 'group_by_datetime_component'}:
        for key_name in (
            'group_by',
            'date_component',
            'aggregate_column',
            'operation',
            'groups',
            'highest_group',
            'highest_value',
            'lowest_group',
            'lowest_value',
            'top_results',
        ):
            if key_name in result_payload:
                compact_payload[key_name] = compact_tabular_fallback_value(result_payload.get(key_name))
    elif function_name == 'lookup_value':
        for key_name in (
            'lookup_column',
            'lookup_value',
            'target_column',
            'value',
            'total_matches',
            'returned_rows',
        ):
            if key_name in result_payload:
                compact_payload[key_name] = compact_tabular_fallback_value(result_payload.get(key_name))

        data_rows = get_tabular_invocation_data_rows(invocation)
        if data_rows:
            compact_payload['sample_rows'] = [
                compact_tabular_fallback_value(row)
                for row in data_rows[:max_rows]
            ]
            compact_payload['sample_rows_limited'] = len(data_rows) > max_rows
    elif function_name in {'query_tabular_data', 'filter_rows', 'search_rows'}:
        for key_name in ('search_value', 'search_operator', 'searched_columns', 'matched_columns', 'return_columns'):
            if key_name in result_payload:
                compact_payload[key_name] = compact_tabular_fallback_value(result_payload.get(key_name))

        for key_name in ('total_matches', 'returned_rows'):
            if key_name in result_payload:
                compact_payload[key_name] = compact_tabular_fallback_value(result_payload.get(key_name))

        data_rows = get_tabular_invocation_data_rows(invocation)
        if data_rows:
            desired_max_rows = max_rows
            total_matches = result_payload.get('total_matches')
            returned_rows = result_payload.get('returned_rows')
            try:
                total_matches = int(total_matches)
            except (TypeError, ValueError):
                total_matches = None
            try:
                returned_rows = int(returned_rows)
            except (TypeError, ValueError):
                returned_rows = len(data_rows)

            if (
                total_matches is not None
                and returned_rows == total_matches
                and total_matches <= 25
            ):
                desired_max_rows = max(desired_max_rows, total_matches)

            compact_payload['sample_rows'] = [
                compact_tabular_fallback_value(row)
                for row in data_rows[:desired_max_rows]
            ]
            compact_payload['sample_rows_limited'] = len(data_rows) > desired_max_rows
            compact_payload['full_rows_included'] = (
                total_matches is not None
                and total_matches == returned_rows
                and len(compact_payload['sample_rows']) == len(data_rows)
            )

        rendered_conditions = describe_tabular_invocation_conditions(invocation)
        if rendered_conditions:
            compact_payload['conditions'] = compact_tabular_fallback_value(rendered_conditions)
    else:
        compact_payload.update({
            key: compact_tabular_fallback_value(value)
            for key, value in result_payload.items()
        })

    if '[truncated ' in json.dumps(compact_payload, default=str):
        compact_payload['result_summary_truncated'] = True

    return compact_payload


def build_tabular_analysis_fallback_from_invocations(invocations):
    """Build a compact computed-results handoff from successful tool calls.

    Used when the mini SK tabular pass completed tool execution but failed to
    produce a final natural-language synthesis response.
    """
    successful_invocations = [
        invocation for invocation in (invocations or [])
        if not get_tabular_invocation_error_message(invocation)
    ]
    if not successful_invocations:
        return None

    max_fallback_chars = 24000
    coverage_note_reserve = 1200
    overlap_summary = get_tabular_query_overlap_summary(successful_invocations, max_rows=10)
    rendered_sections = [
        "The following structured results come directly from successful tabular tool executions.",
        "Use them as computed evidence even though the inner tabular synthesis step did not complete.",
    ]

    if overlap_summary:
        if overlap_summary.get('sample_rows') and len(json.dumps(overlap_summary, default=str)) > 6000:
            overlap_summary = dict(overlap_summary)
            overlap_summary['sample_rows'] = overlap_summary.get('sample_rows', [])[:5]
            overlap_summary['sample_rows_limited'] = True

        rendered_sections.append(
            "OVERLAP SUMMARY:\n"
            f"{json.dumps(overlap_summary, indent=2, default=str)}"
        )

    base_rendered_text = "\n\n".join(rendered_sections)
    compact_results = []
    invocation_limit = 8
    candidate_invocations = successful_invocations[:invocation_limit]
    for invocation in candidate_invocations:
        compact_payload = get_tabular_invocation_compact_payload(invocation, max_rows=5)
        if compact_payload is None:
            continue

        candidate_results = compact_results + [compact_payload]
        candidate_section = (
            "TOOL RESULT SUMMARIES:\n"
            f"{json.dumps(candidate_results, indent=2, default=str)}"
        )
        candidate_text = base_rendered_text + ("\n\n" if base_rendered_text else "") + candidate_section
        if len(candidate_text) <= (max_fallback_chars - coverage_note_reserve):
            compact_results = candidate_results
            continue

        if compact_results:
            break

        shrunk_payload = dict(compact_payload)
        if 'sample_rows' in shrunk_payload:
            shrunk_payload['sample_rows'] = shrunk_payload['sample_rows'][:2]
            shrunk_payload['sample_rows_limited'] = True
            shrunk_payload['full_rows_included'] = False
        if isinstance(shrunk_payload.get('values'), list) and len(shrunk_payload['values']) > 25:
            shrunk_payload['values'] = shrunk_payload['values'][:25]
            shrunk_payload['values_limited'] = True
            shrunk_payload['full_values_included'] = False
            shrunk_payload['returned_values'] = min(
                int(shrunk_payload.get('returned_values') or len(shrunk_payload['values'])),
                len(shrunk_payload['values']),
            )
        if isinstance(shrunk_payload.get('top_results'), dict):
            shrunk_payload['top_results'] = dict(list(shrunk_payload['top_results'].items())[:3])

        candidate_section = (
            "TOOL RESULT SUMMARIES:\n"
            f"{json.dumps([shrunk_payload], indent=2, default=str)}"
        )
        candidate_text = base_rendered_text + ("\n\n" if base_rendered_text else "") + candidate_section
        if len(candidate_text) > (max_fallback_chars - coverage_note_reserve):
            shrunk_payload.pop('sample_rows', None)
            shrunk_payload['sample_rows_limited'] = True
            shrunk_payload['full_rows_included'] = False
            if isinstance(shrunk_payload.get('values'), list) and len(shrunk_payload['values']) > 10:
                shrunk_payload['values'] = shrunk_payload['values'][:10]
                shrunk_payload['values_limited'] = True
                shrunk_payload['full_values_included'] = False
                shrunk_payload['returned_values'] = min(
                    int(shrunk_payload.get('returned_values') or len(shrunk_payload['values'])),
                    len(shrunk_payload['values']),
                )
            shrunk_payload['result_summary_truncated'] = True
            if isinstance(shrunk_payload.get('top_results'), dict):
                shrunk_payload['top_results'] = dict(list(shrunk_payload['top_results'].items())[:2])

        compact_results = [shrunk_payload]
        break

    if not overlap_summary and not compact_results:
        return None

    if compact_results:
        rendered_sections.append(
            "TOOL RESULT SUMMARIES:\n"
            f"{json.dumps(compact_results, indent=2, default=str)}"
        )

    omitted_invocation_count = len(candidate_invocations) - len(compact_results)
    if len(successful_invocations) > invocation_limit:
        omitted_invocation_count += len(successful_invocations) - invocation_limit
    if omitted_invocation_count > 0:
        rendered_sections.append(
            "RESULT COVERAGE NOTE:\n"
            f"Included {len(compact_results)} compact tool summaries out of {len(successful_invocations)} successful tool executions to stay within the prompt budget. "
            "Use targeted follow-up tool calls if additional raw detail is required."
        )

    return "\n\n".join(rendered_sections)


def build_tabular_schema_summary_fallback_from_invocations(user_question, invocations):
    """Build a compact schema-summary handoff from describe_tabular_file results."""
    del user_question
    schema_results = []
    for invocation in invocations or []:
        if getattr(invocation, 'function_name', '') != 'describe_tabular_file':
            continue
        if get_tabular_invocation_error_message(invocation):
            continue

        result_payload = get_tabular_invocation_result_payload(invocation)
        if not isinstance(result_payload, dict):
            continue

        compact_payload = {
            'filename': result_payload.get('filename'),
            'is_workbook': result_payload.get('is_workbook'),
            'sheet_names': result_payload.get('sheet_names', []),
            'sheet_count': result_payload.get('sheet_count', 0),
            'sheet_role_hints': result_payload.get('sheet_role_hints', {}),
            'relationship_hints': (result_payload.get('relationship_hints') or [])[:8],
        }
        per_sheet_schemas = result_payload.get('per_sheet_schemas') or {}
        sheet_directory = []
        for sheet_name, sheet_info in per_sheet_schemas.items():
            if not isinstance(sheet_info, dict):
                continue
            sheet_directory.append({
                'sheet_name': sheet_name,
                'row_count': sheet_info.get('row_count', 0),
                'columns': sheet_info.get('columns', []),
            })
        if sheet_directory:
            compact_payload['sheet_directory'] = sheet_directory
        else:
            compact_payload['columns'] = result_payload.get('columns', [])
            compact_payload['row_count'] = result_payload.get('row_count', 0)
            compact_payload['sample_rows'] = (result_payload.get('sample_rows') or [])[:3]

        schema_results.append(compact_payload)

    if not schema_results:
        return None

    rendered_schema = json.dumps(schema_results, indent=2, default=str)
    if len(rendered_schema) > 22000:
        for schema_result in schema_results:
            if isinstance(schema_result.get('sheet_directory'), list):
                schema_result['sheet_directory'] = schema_result['sheet_directory'][:20]
                schema_result['sheet_directory_limited'] = True
            if isinstance(schema_result.get('relationship_hints'), list):
                schema_result['relationship_hints'] = schema_result['relationship_hints'][:5]
        rendered_schema = json.dumps(schema_results, indent=2, default=str)

    return (
        'The following workbook schema summary comes directly from describe_tabular_file tool executions. '
        'Use it to answer workbook-structure questions about worksheets, columns, and likely relationships.\n\n'
        f'WORKBOOK_SCHEMA_RESULTS:\n{rendered_schema}'
    )


def get_tabular_invocation_selected_sheets(invocations):
    """Return unique selected-sheet names for a group of tabular invocations."""
    selected_sheets = []
    seen_sheet_names = set()

    for invocation in invocations or []:
        selected_sheet = get_tabular_invocation_selected_sheet(invocation)
        if not selected_sheet:
            continue

        lowered_sheet_name = selected_sheet.lower()
        if lowered_sheet_name in seen_sheet_names:
            continue

        seen_sheet_names.add(lowered_sheet_name)
        selected_sheets.append(selected_sheet)

    return selected_sheets


def get_tabular_retry_sheet_overrides(invocations):
    """Choose workbook sheet overrides for the next retry based on failed tool payloads."""
    candidate_scores_by_filename = {}
    candidate_details_by_filename = {}

    for invocation in invocations or []:
        function_name = getattr(invocation, 'function_name', '')
        if function_name not in get_tabular_analysis_function_names():
            continue

        result_payload = get_tabular_invocation_result_payload(invocation) or {}
        invocation_parameters = getattr(invocation, 'parameters', {}) or {}
        filename = str(
            result_payload.get('filename')
            or invocation_parameters.get('filename')
            or ''
        ).strip()
        if not filename:
            continue

        candidate_sheets = get_tabular_invocation_candidate_sheets(invocation)
        if not candidate_sheets:
            continue

        selected_sheet = str(result_payload.get('selected_sheet') or '').strip().lower()
        missing_column = str(result_payload.get('missing_column') or '').strip()

        filename_scores = candidate_scores_by_filename.setdefault(filename, {})
        filename_details = candidate_details_by_filename.setdefault(filename, [])
        candidate_count = len(candidate_sheets)

        for candidate_index, candidate_sheet in enumerate(candidate_sheets):
            if selected_sheet and candidate_sheet.lower() == selected_sheet:
                continue

            score = max(1, candidate_count - candidate_index)
            filename_scores[candidate_sheet] = filename_scores.get(candidate_sheet, 0) + score

        if missing_column:
            filename_details.append(f"missing column '{missing_column}'")

    retry_sheet_overrides = {}
    for filename, filename_scores in candidate_scores_by_filename.items():
        if not filename_scores:
            continue

        selected_sheet_name = sorted(
            filename_scores.items(),
            key=lambda item: (-item[1], item[0].lower())
        )[0][0]
        detail_messages = candidate_details_by_filename.get(filename, [])
        detail_text = ', '.join(detail_messages[:3]) if detail_messages else None
        retry_sheet_overrides[filename] = {
            'sheet_name': selected_sheet_name,
            'detail': detail_text,
        }

    return retry_sheet_overrides


def split_tabular_analysis_invocations(invocations):
    """Split analytical tabular invocations into successful and failed calls."""
    successful_invocations = []
    failed_invocations = []

    for invocation in invocations or []:
        function_name = getattr(invocation, 'function_name', '')
        if function_name not in get_tabular_analysis_function_names():
            continue

        if get_tabular_invocation_error_message(invocation):
            failed_invocations.append(invocation)
        else:
            successful_invocations.append(invocation)

    return successful_invocations, failed_invocations


def summarize_tabular_invocation_errors(invocations):
    """Return a stable list of unique tabular tool error messages."""
    unique_errors = []
    seen_errors = set()

    for invocation in invocations or []:
        error_message = get_tabular_invocation_error_message(invocation)
        if not error_message:
            continue

        normalized_error_message = error_message.strip()
        if not normalized_error_message or normalized_error_message in seen_errors:
            continue

        seen_errors.add(normalized_error_message)
        unique_errors.append(normalized_error_message)

    return unique_errors


def build_tabular_invocation_failure_signature(invocation):
    """Build a stable signature for detecting repeated equivalent tool failures."""
    error_message = get_tabular_invocation_error_message(invocation)
    if not error_message:
        return None

    parameters = getattr(invocation, 'parameters', {}) or {}
    comparable_parameters = {
        str(parameter_name): parameter_value
        for parameter_name, parameter_value in parameters.items()
        if parameter_name not in {'user_id', 'conversation_id'}
    }
    normalized_error = re.sub(r'\s+', ' ', str(error_message).strip()).casefold()
    return (
        str(getattr(invocation, 'function_name', '') or '').strip(),
        json.dumps(comparable_parameters, sort_keys=True, default=str),
        normalized_error,
    )


def get_repeated_tabular_invocation_failures(invocations, minimum_repeats=2):
    """Return repeated equivalent failures with their function and safe error text."""
    failures_by_signature = {}
    for invocation in invocations or []:
        signature = build_tabular_invocation_failure_signature(invocation)
        if signature is None:
            continue
        failures_by_signature.setdefault(signature, []).append(invocation)

    repeated_failures = []
    for (function_name, _parameters, normalized_error), matching_invocations in failures_by_signature.items():
        if len(matching_invocations) < minimum_repeats:
            continue
        error_message = get_tabular_invocation_error_message(matching_invocations[0])
        repeated_failures.append({
            'function_name': function_name,
            'count': len(matching_invocations),
            'error_message': error_message,
            'normalized_error': normalized_error,
        })

    return repeated_failures


def get_remaining_tabular_invocation_budget(invocations):
    """Bound all auto-tool attempts for one tabular request, not each retry pass."""
    return max(
        0,
        TABULAR_SK_MAX_INVOCATIONS_PER_REQUEST - len(list(invocations or [])),
    )


def append_unique_tabular_invocations(existing, additions):
    """Dedupe re-read logger rows while retaining distinct retries with new IDs."""
    unique = list(existing or [])
    seen_ids = {
        str(invocation.invocation_id)
        for invocation in unique
        if getattr(invocation, "invocation_id", None)
    }
    for invocation in additions or []:
        invocation_id = str(getattr(invocation, "invocation_id", "") or "")
        if invocation_id and invocation_id in seen_ids:
            continue
        if invocation_id:
            seen_ids.add(invocation_id)
        unique.append(invocation)
    return unique


def get_non_retryable_tabular_invocation_failures(invocations):
    """Return format-contract failures that must not be fed into another tool retry."""
    failures = []
    for invocation in invocations or []:
        payload = get_tabular_invocation_result_payload(invocation)
        if not isinstance(payload, dict) or payload.get('retryable') is not False:
            continue
        error_message = get_tabular_invocation_error_message(invocation)
        if not error_message:
            continue
        failures.append({
            'function_name': str(getattr(invocation, 'function_name', '') or ''),
            'error_message': error_message,
            'error_code': payload.get('error_code'),
            'source_format': payload.get('source_format'),
        })
    return failures


def summarize_tabular_discovery_invocations(invocations, max_sheet_names=6):
    """Return compact workbook-discovery summaries for retry prompts."""
    discovery_summaries = []

    for invocation in invocations or []:
        if getattr(invocation, 'function_name', '') != 'describe_tabular_file':
            continue
        if get_tabular_invocation_error_message(invocation):
            continue

        result_payload = get_tabular_invocation_result_payload(invocation) or {}
        filename = str(result_payload.get('filename') or '').strip()
        if not filename:
            continue

        sheet_names = result_payload.get('sheet_names') or []
        if not isinstance(sheet_names, list):
            sheet_names = []

        relationship_hints = result_payload.get('relationship_hints') or []
        if not isinstance(relationship_hints, list):
            relationship_hints = []

        summary_parts = [filename]
        if result_payload.get('is_workbook'):
            summary_parts.append(f"sheet_count={result_payload.get('sheet_count', len(sheet_names))}")
        if sheet_names:
            rendered_sheet_names = ', '.join(str(sheet_name) for sheet_name in sheet_names[:max_sheet_names])
            if len(sheet_names) > max_sheet_names:
                rendered_sheet_names += f", +{len(sheet_names) - max_sheet_names} more"
            summary_parts.append(f"sheets={rendered_sheet_names}")
        if relationship_hints:
            summary_parts.append(f"relationship_hints={len(relationship_hints)}")

        discovery_summaries.append('; '.join(summary_parts))

    return discovery_summaries


def extract_json_object_from_text(text):
    """Extract the first JSON object embedded in a model response."""
    rendered_text = str(text or '').strip()
    if not rendered_text:
        return None

    json_decoder = json.JSONDecoder()
    for character_index, character in enumerate(rendered_text):
        if character != '{':
            continue

        try:
            payload, _ = json_decoder.raw_decode(rendered_text[character_index:])
        except Exception:
            continue

        if isinstance(payload, dict):
            return payload

    return None


def normalize_tabular_reviewer_function_name(function_name):
    """Normalize reviewer-selected function names to bare plugin function names."""
    normalized_function_name = str(function_name or '').strip()
    if not normalized_function_name:
        return ''

    normalized_function_name = normalized_function_name.replace('tabular_processing-', '')
    if '.' in normalized_function_name:
        normalized_function_name = normalized_function_name.split('.')[-1]

    return normalized_function_name.strip()


def parse_tabular_reviewer_plan(analysis_text):
    """Parse a JSON-only LLM reviewer plan into executable call descriptors."""
    payload = extract_json_object_from_text(analysis_text)
    if not isinstance(payload, dict):
        return []

    raw_calls = payload.get('calls')
    if not isinstance(raw_calls, list):
        raw_call = payload.get('call')
        raw_calls = [raw_call] if isinstance(raw_call, dict) else []

    normalized_calls = []
    for raw_call in raw_calls:
        if not isinstance(raw_call, dict):
            continue

        function_name = normalize_tabular_reviewer_function_name(
            raw_call.get('function') or raw_call.get('function_name')
        )
        arguments = raw_call.get('arguments') or raw_call.get('args') or {}
        if not function_name or not isinstance(arguments, dict):
            continue

        normalized_calls.append({
            'function_name': function_name,
            'arguments': dict(arguments),
        })

    return normalized_calls


def get_tabular_reviewer_function_manifest():
    """Return compact analytical-function guidance for the reviewer LLM."""
    return {
        'lookup_value': {
            'best_for': 'one exact row or entity and one target column value',
            'required_arguments': ['filename', 'lookup_column', 'lookup_value', 'target_column'],
            'optional_arguments': ['match_operator', 'normalize_match', 'sheet_name', 'sheet_index', 'max_rows'],
        },
        'get_distinct_values': {
            'best_for': 'unique values, discrete counts, canonical site lists, embedded URL or regex extraction, and deterministic de-duplication after the relevant text cohort has been narrowed',
            'required_arguments': ['filename', 'column'],
            'optional_arguments': ['query_expression', 'filter_column', 'filter_operator', 'filter_value', 'additional_filter_column', 'additional_filter_operator', 'additional_filter_value', 'extract_mode', 'extract_pattern', 'url_path_segments', 'normalize_match', 'sheet_name', 'sheet_index', 'max_values'],
        },
        'count_rows': {
            'best_for': 'deterministic how-many questions after a filter or query',
            'required_arguments': ['filename'],
            'optional_arguments': ['query_expression', 'filter_column', 'filter_operator', 'filter_value', 'additional_filter_column', 'additional_filter_operator', 'additional_filter_value', 'normalize_match', 'sheet_name', 'sheet_index'],
        },
        'search_rows': {
            'best_for': 'searching one column, several columns, or an entire sheet/workbook for a topic, phrase, path, code, or other value when the relevant column is unclear',
            'required_arguments': ['filename', 'search_value'],
            'optional_arguments': ['search_columns', 'search_operator', 'return_columns', 'query_expression', 'filter_column', 'filter_operator', 'filter_value', 'additional_filter_column', 'additional_filter_operator', 'additional_filter_value', 'normalize_match', 'sheet_name', 'sheet_index', 'max_rows'],
        },
        'filter_rows': {
            'best_for': 'searching a text column for matching cells while preserving full row context before a second analytical step',
            'required_arguments': ['filename', 'column', 'operator', 'value'],
            'optional_arguments': ['additional_filter_column', 'additional_filter_operator', 'additional_filter_value', 'normalize_match', 'sheet_name', 'sheet_index', 'max_rows'],
        },
        'query_tabular_data': {
            'best_for': 'compound boolean filters expressed with pandas DataFrame.query()',
            'required_arguments': ['filename', 'query_expression'],
            'optional_arguments': ['sheet_name', 'sheet_index', 'max_rows'],
        },
        'filter_rows_by_related_values': {
            'best_for': 'joining a cohort from one sheet to matching rows on another sheet',
            'required_arguments': ['filename', 'source_sheet_name', 'source_value_column', 'target_sheet_name', 'target_match_column'],
            'optional_arguments': ['source_query_expression', 'source_filter_column', 'source_filter_operator', 'source_filter_value', 'target_query_expression', 'target_filter_column', 'target_filter_operator', 'target_filter_value', 'normalize_match', 'max_rows'],
        },
        'count_rows_by_related_values': {
            'best_for': 'deterministic counts for cross-sheet cohort membership or related-record questions',
            'required_arguments': ['filename', 'source_sheet_name', 'source_value_column', 'target_sheet_name', 'target_match_column'],
            'optional_arguments': ['source_query_expression', 'source_filter_column', 'source_filter_operator', 'source_filter_value', 'target_query_expression', 'target_filter_column', 'target_filter_operator', 'target_filter_value', 'normalize_match'],
        },
        'aggregate_column': {
            'best_for': 'sum, mean, min, max, median, std, count, nunique, or value_counts on one column',
            'required_arguments': ['filename', 'column', 'operation'],
            'optional_arguments': ['sheet_name', 'sheet_index'],
        },
        'group_by_aggregate': {
            'best_for': 'grouped metrics by category or entity',
            'required_arguments': ['filename', 'group_by', 'aggregate_column', 'operation'],
            'optional_arguments': ['query_expression', 'sheet_name', 'sheet_index', 'top_n'],
        },
        'group_by_datetime_component': {
            'best_for': 'time-based grouped analysis by year, quarter, month, week, day, or hour',
            'required_arguments': ['filename', 'datetime_column', 'date_component', 'aggregate_column', 'operation'],
            'optional_arguments': ['query_expression', 'sheet_name', 'sheet_index', 'top_n'],
        },
    }


def resolve_tabular_reviewer_call_arguments(raw_arguments, analysis_file_contexts,
                                            fallback_source_hint='workspace',
                                            fallback_group_id=None,
                                            fallback_public_workspace_id=None):
    """Inject filename and source context into an LLM reviewer tool plan."""
    raw_arguments = dict(raw_arguments or {})
    normalized_contexts = analysis_file_contexts or []
    file_context_by_exact_name = {
        file_context['file_name']: file_context
        for file_context in normalized_contexts
        if file_context.get('file_name')
    }
    file_context_by_lower_name = {
        str(file_context.get('file_name') or '').strip().lower(): file_context
        for file_context in normalized_contexts
        if file_context.get('file_name')
    }

    requested_filename = str(raw_arguments.get('filename') or '').strip()
    resolved_file_context = None
    if requested_filename:
        resolved_file_context = (
            file_context_by_exact_name.get(requested_filename)
            or file_context_by_lower_name.get(requested_filename.lower())
        )
    elif len(normalized_contexts) == 1:
        resolved_file_context = normalized_contexts[0]

    if not resolved_file_context:
        if requested_filename:
            return None, f"Reviewer selected unknown filename '{requested_filename}'."
        return None, 'Reviewer did not select a filename and multiple files were available.'

    normalized_arguments = dict(raw_arguments)
    normalized_arguments['filename'] = resolved_file_context['file_name']
    normalized_arguments['source'] = (
        resolved_file_context.get('source_hint')
        or fallback_source_hint
        or normalized_arguments.get('source')
        or 'workspace'
    )

    resolved_group_id = resolved_file_context.get('group_id') or fallback_group_id
    resolved_public_workspace_id = (
        resolved_file_context.get('public_workspace_id')
        or fallback_public_workspace_id
    )
    if resolved_group_id:
        normalized_arguments['group_id'] = resolved_group_id
    if resolved_public_workspace_id:
        normalized_arguments['public_workspace_id'] = resolved_public_workspace_id

    if not str(normalized_arguments.get('sheet_name') or '').strip():
        normalized_arguments.pop('sheet_name', None)
    if normalized_arguments.get('sheet_index') in ('', None):
        normalized_arguments.pop('sheet_index', None)

    return normalized_arguments, None


def normalize_tabular_reviewer_argument_value(argument_name, argument_value):
    """Normalize scalar reviewer-planned values to plugin-friendly argument types."""
    if argument_value is None:
        return None

    if isinstance(argument_value, bool):
        return 'true' if argument_value else 'false'

    if argument_name in {'max_rows', 'max_values', 'sheet_index', 'top_n'} and isinstance(argument_value, (int, float)):
        return str(int(argument_value))

    return argument_value


def is_tabular_distinct_url_question(user_question):
    """Return True when the user is asking for unique or counted URL/site values."""
    normalized_question = re.sub(r'\s+', ' ', str(user_question or '').strip().lower())
    if not normalized_question:
        return False

    count_keywords = (
        'count',
        'counts',
        'how many',
        'number of',
        'different',
        'discrete',
        'distinct',
        'unique',
    )
    url_keywords = (
        'http',
        'https',
        'link',
        'links',
        'sharepoint',
        'site',
        'sites',
        'url',
        'urls',
    )
    return any(keyword in normalized_question for keyword in count_keywords) and any(
        keyword in normalized_question for keyword in url_keywords
    )


def question_requests_tabular_row_context(user_question):
    """Return True when the user question implies a need for matching-row context."""
    normalized_question = re.sub(r'\s+', ' ', str(user_question or '').strip().lower())
    if not normalized_question:
        return False

    row_context_keywords = (
        'appear',
        'appears',
        'appearing',
        'find',
        'found',
        'search',
        'show',
        'where',
    )
    return any(keyword in normalized_question for keyword in row_context_keywords)


def question_requests_tabular_exhaustive_results(user_question):
    """Return True when the user explicitly asks for a full list or all matching results."""
    normalized_question = re.sub(r'\s+', ' ', str(user_question or '').strip().lower())
    if not normalized_question:
        return False

    explicit_phrases = (
        'all results',
        'all rows',
        'all lines',
        'all values',
        'all of them',
        'complete list',
        'each row',
        'each line',
        'each one',
        'every row',
        'every line',
        'every one',
        'exhaustive',
        'for each row',
        'for every row',
        'for each line',
        'for every line',
        'line by line',
        'full list',
        'list all',
        'list each',
        'list every',
        'list them all',
        'list them out',
        'return all',
        'show all',
        'show me all',
    )
    if any(phrase in normalized_question for phrase in explicit_phrases):
        return True

    structured_row_patterns = (
        r'\bone object per comment row\b',
        r'\bone object per (?:comment|submission)\b',
        r'\bone object per (?:comment|submission|input )?row\b',
        r'\bone object per (?:comment|submission|input )?line\b',
        r'\bone row per (?:comment|submission|input )?row\b',
        r'\bone line per (?:comment|submission|input )?line\b',
        r'\bone row per (?:comment|submission)\b',
        r'\bone line per (?:comment|submission)\b',
        r'\bone object for each row\b',
        r'\bone object for each line\b',
        r'\bone row per\b',
        r'\bone line per\b',
        r'\bfor (?:each|every) row\b',
        r'\bfor (?:each|every) line\b',
    )
    structured_output_markers = (
        'json array',
        'valid json',
        'return only json',
        'return only valid json',
        'csv file',
        'download csv',
        'save csv',
        'make a csv',
        'create a csv',
        'turn that into a table',
        'turn these into a table',
        'turn this into a table',
        'turn it into a table',
        'convert that to a table',
        'convert these to a table',
        'convert this to a table',
        'convert it to a table',
        'format that as a table',
        'format these as a table',
        'format this as a table',
        'format it as a table',
        'put that into a table',
        'put these into a table',
        'put that in a table',
        'put these in a table',
        'put this into a table',
        'put it into a table',
        'put this in a table',
        'put it in a table',
        'make that a table',
        'make these a table',
        'make this a table',
        'make it a table',
        'make a table',
        'table for me',
        'in table format',
        'download table',
        'spreadsheet',
        'table file',
        'each object must contain',
        'each row must contain',
        'exactly these fields',
        'exactly these columns',
        'these columns',
    )
    if any(re.search(pattern, normalized_question) for pattern in structured_row_patterns) and any(
        marker in normalized_question for marker in structured_output_markers
    ):
        return True

    return (
        'list' in normalized_question
        and any(token in normalized_question for token in (' all ', ' them', ' out', ' each ', ' every '))
    )


def parse_tabular_result_count(value):
    """Parse a numeric count from invocation metadata or payloads."""
    try:
        parsed_value = int(value)
    except (TypeError, ValueError):
        return None

    return parsed_value if parsed_value >= 0 else None


def determine_tabular_follow_up_limit(total_available, returned_count, max_cap=200):
    """Return a larger result limit when the current tool call returned only a partial slice."""
    total_count = parse_tabular_result_count(total_available)
    current_count = parse_tabular_result_count(returned_count)
    if total_count is None or current_count is None or total_count <= current_count:
        return None

    target_count = min(total_count, max_cap)
    if target_count <= current_count:
        return None

    return str(target_count)


def extract_tabular_high_signal_search_terms(user_question, max_terms=2):
    """Extract a short list of likely literal search terms from the user question."""
    question_text = str(user_question or '').strip()
    if not question_text:
        return []

    normalized_question = re.sub(r'\s+', ' ', question_text)
    lowercase_question = normalized_question.lower()
    prioritized_terms = []
    seen_terms = set()

    def add_term(raw_term):
        rendered_term = str(raw_term or '').strip()
        if not rendered_term:
            return

        normalized_term = rendered_term.casefold()
        if normalized_term in seen_terms:
            return

        seen_terms.add(normalized_term)
        prioritized_terms.append(rendered_term)

    for quoted_term in re.findall(r'["\']([^"\']{2,80})["\']', normalized_question):
        add_term(quoted_term)

    special_terms = (
        ('sharepoint', 'SharePoint'),
        ('onedrive', 'OneDrive'),
        ('teams', 'Teams'),
        ('ccore', 'CCORe'),
        ('o365', 'O365'),
    )
    for token, rendered_term in special_terms:
        if token in lowercase_question:
            add_term(rendered_term)

    ignored_tokens = {
        'all',
        'and',
        'appear',
        'appears',
        'are',
        'cell',
        'cells',
        'column',
        'columns',
        'count',
        'counts',
        'discrete',
        'distinct',
        'document',
        'documents',
        'does',
        'every',
        'file',
        'for',
        'from',
        'get',
        'how',
        'in',
        'is',
        'it',
        'link',
        'links',
        'location',
        'locations',
        'many',
        'number',
        'of',
        'on',
        'or',
        'out',
        'please',
        'reason',
        'row',
        'rows',
        'search',
        'sheet',
        'sheets',
        'show',
        'site',
        'sites',
        'that',
        'the',
        'them',
        'these',
        'they',
        'this',
        'to',
        'topic',
        'unique',
        'url',
        'urls',
        'value',
        'values',
        'what',
        'where',
        'which',
        'word',
        'workbook',
        'list',
        'listed',
        'lists',
        'lsit',
    }

    for raw_token in re.findall(r'[A-Za-z0-9][A-Za-z0-9._\-/]{2,}', normalized_question):
        lowercase_token = raw_token.casefold()
        if lowercase_token in ignored_tokens:
            continue
        add_term(raw_token)
        if len(prioritized_terms) >= max_terms:
            break

    return prioritized_terms[:max_terms]


def extract_tabular_secondary_filter_terms(user_question, primary_terms=None, max_terms=3):
    """Return likely cohort/filter terms after excluding the primary topic terms."""
    excluded_terms = {
        str(term or '').strip().casefold()
        for term in (primary_terms or [])
        if str(term or '').strip()
    }
    secondary_terms = []

    for candidate_term in extract_tabular_high_signal_search_terms(
        user_question,
        max_terms=max_terms + len(excluded_terms) + 3,
    ):
        normalized_candidate_term = str(candidate_term or '').strip().casefold()
        if not normalized_candidate_term or normalized_candidate_term in excluded_terms:
            continue

        secondary_terms.append(candidate_term)
        if len(secondary_terms) >= max_terms:
            break

    return secondary_terms


def normalize_tabular_row_text(value):
    """Normalize a row cell value for lightweight controller-side term matching."""
    if value is None:
        return ''

    return re.sub(r'\s+', ' ', str(value).casefold()).strip()


def tabular_text_contains_url_like_value(value):
    """Return True when text contains a URL, SharePoint host, or site path."""
    rendered_value = normalize_tabular_row_text(value)
    if not rendered_value:
        return False

    def is_sharepoint_hostname(hostname):
        normalized_hostname = str(hostname or '').strip().rstrip('.')
        return normalized_hostname == 'sharepoint.com' or normalized_hostname.endswith('.sharepoint.com')

    def is_sharepoint_lookalike_hostname(hostname):
        normalized_hostname = str(hostname or '').strip().rstrip('.')
        if not normalized_hostname or is_sharepoint_hostname(normalized_hostname):
            return False
        return any(
            label == 'sharepoint' or label.endswith('sharepoint')
            for label in normalized_hostname.split('.')
        )

    saw_full_url = False
    for candidate in re.findall(r'https?://[^\s\)\]\}\>"\']+', rendered_value):
        parsed_candidate = urlparse(candidate.rstrip('.,;:'))
        if parsed_candidate.scheme in ('http', 'https') and parsed_candidate.netloc:
            saw_full_url = True
            candidate_host = str(parsed_candidate.hostname or '').rstrip('.')
            if is_sharepoint_lookalike_hostname(candidate_host):
                continue
            return True

    for candidate in re.findall(r'\b[a-z0-9][a-z0-9.-]*\.[a-z0-9.-]+\b', rendered_value):
        parsed_candidate = urlparse(f'https://{candidate}')
        candidate_host = str(parsed_candidate.hostname or '').rstrip('.')
        if is_sharepoint_hostname(candidate_host):
            return True

    if saw_full_url:
        return False

    return '/sites/' in rendered_value


def parse_tabular_column_candidates(raw_columns):
    """Normalize column arguments from string or list form into a stable list."""
    if isinstance(raw_columns, list):
        candidate_columns = raw_columns
    elif isinstance(raw_columns, str):
        candidate_columns = raw_columns.split(',')
    else:
        return []

    normalized_columns = []
    seen_columns = set()
    for candidate_column in candidate_columns:
        normalized_column = str(candidate_column or '').strip()
        if not normalized_column:
            continue

        lowered_column = normalized_column.casefold()
        if lowered_column in seen_columns:
            continue

        seen_columns.add(lowered_column)
        normalized_columns.append(normalized_column)

    return normalized_columns


def tabular_value_looks_url_like(value):
    """Return True when a scalar cell value looks like a URL or site path."""
    return tabular_text_contains_url_like_value(value)


def tabular_result_payload_contains_url_like_content(result_payload):
    """Return True when a result payload contains URL-like strings."""
    if not isinstance(result_payload, dict):
        return False

    candidate_values = []
    raw_values = result_payload.get('values')
    if isinstance(raw_values, list):
        candidate_values.extend(raw_values[:20])

    raw_rows = result_payload.get('data')
    if isinstance(raw_rows, list):
        for raw_row in raw_rows[:10]:
            if not isinstance(raw_row, dict):
                continue
            candidate_values.extend(raw_row.values())

    for candidate_value in candidate_values:
        if tabular_text_contains_url_like_value(candidate_value):
            return True

    return False


def infer_tabular_url_value_column_from_rows(rows, preferred_columns=None):
    """Infer which returned row column contains URL-like values."""
    preferred_columns = parse_tabular_column_candidates(preferred_columns)
    for preferred_column in preferred_columns:
        if any(
            isinstance(row, dict) and tabular_value_looks_url_like(row.get(preferred_column))
            for row in (rows or [])
        ):
            return preferred_column

    column_scores = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue

        for column_name, cell_value in row.items():
            normalized_column_name = str(column_name or '').strip()
            if not normalized_column_name or normalized_column_name.startswith('_'):
                continue
            if not tabular_value_looks_url_like(cell_value):
                continue

            column_scores[normalized_column_name] = column_scores.get(normalized_column_name, 0) + 1

    if not column_scores:
        return None

    return sorted(
        column_scores.items(),
        key=lambda item: (-item[1], item[0].casefold()),
    )[0][0]


def infer_tabular_secondary_filter_from_rows(rows, filter_terms, excluded_columns=None):
    """Infer a likely cohort column/term pair from returned row context."""
    normalized_excluded_columns = {
        str(column_name or '').strip().casefold()
        for column_name in (excluded_columns or [])
        if str(column_name or '').strip()
    }
    normalized_filter_terms = [
        str(filter_term or '').strip()
        for filter_term in (filter_terms or [])
        if str(filter_term or '').strip()
    ]
    if not normalized_filter_terms:
        return None

    candidate_scores = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue

        for column_name, cell_value in row.items():
            normalized_column_name = str(column_name or '').strip()
            if not normalized_column_name or normalized_column_name.startswith('_'):
                continue
            if normalized_column_name.casefold() in normalized_excluded_columns:
                continue

            rendered_cell_value = normalize_tabular_row_text(cell_value)
            if not rendered_cell_value:
                continue

            for filter_term in normalized_filter_terms:
                if str(filter_term).casefold() not in rendered_cell_value:
                    continue

                score_key = (normalized_column_name, filter_term)
                candidate_scores[score_key] = candidate_scores.get(score_key, 0) + 1

    if not candidate_scores:
        return None

    (selected_column, selected_term), match_count = sorted(
        candidate_scores.items(),
        key=lambda item: (-item[1], item[0][0].casefold(), item[0][1].casefold()),
    )[0]
    return {
        'column': selected_column,
        'term': selected_term,
        'match_count': match_count,
    }


def infer_tabular_url_path_segments(user_question):
    """Infer URL path truncation when the user is asking about site roots."""
    normalized_question = re.sub(r'\s+', ' ', str(user_question or '').strip().lower())
    if not normalized_question:
        return None

    if 'site' in normalized_question or 'sites' in normalized_question or 'sharepoint' in normalized_question:
        return '2'

    return None


def build_tabular_follow_up_call_signature(function_name, arguments):
    """Return a stable signature for a follow-up tool call."""
    normalized_arguments = {}
    for argument_name, argument_value in (arguments or {}).items():
        if argument_value in (None, ''):
            continue
        normalized_arguments[str(argument_name)] = argument_value

    return f"{function_name}:{json.dumps(normalized_arguments, sort_keys=True, default=str)}"


def derive_tabular_follow_up_calls_from_invocations(user_question, invocations):
    """Derive targeted follow-up calls when initial analytical results are only intermediate."""
    successful_invocations = [
        invocation for invocation in (invocations or [])
        if not get_tabular_invocation_error_message(invocation)
    ]
    if not successful_invocations:
        return []

    wants_distinct_urls = is_tabular_distinct_url_question(user_question)
    wants_exhaustive_results = question_requests_tabular_exhaustive_results(user_question)
    wants_row_context = question_requests_tabular_row_context(user_question)
    search_terms = extract_tabular_high_signal_search_terms(user_question, max_terms=4)
    primary_search_term = search_terms[0] if search_terms else None
    secondary_filter_terms = extract_tabular_secondary_filter_terms(
        user_question,
        primary_terms=[primary_search_term] if primary_search_term else None,
        max_terms=3,
    )
    has_row_context_tool = any(
        getattr(invocation, 'function_name', '') in {'search_rows', 'filter_rows', 'query_tabular_data'}
        for invocation in successful_invocations
    )
    has_url_extraction_tool = any(
        getattr(invocation, 'function_name', '') == 'get_distinct_values'
        and str(
            ((getattr(invocation, 'parameters', {}) or {}).get('extract_mode'))
            or ((get_tabular_invocation_result_payload(invocation) or {}).get('extract_mode'))
            or ''
        ).strip().lower() == 'url'
        for invocation in successful_invocations
    )

    existing_signatures = {
        build_tabular_follow_up_call_signature(
            getattr(invocation, 'function_name', ''),
            getattr(invocation, 'parameters', {}) or {},
        )
        for invocation in successful_invocations
    }
    follow_up_calls = []

    for invocation in successful_invocations:
        function_name = getattr(invocation, 'function_name', '')
        invocation_parameters = getattr(invocation, 'parameters', {}) or {}
        result_payload = get_tabular_invocation_result_payload(invocation) or {}
        filename = str(invocation_parameters.get('filename') or result_payload.get('filename') or '').strip()
        if not filename:
            continue

        scope_arguments = {
            'filename': filename,
            'source': invocation_parameters.get('source') or 'workspace',
        }
        if invocation_parameters.get('group_id'):
            scope_arguments['group_id'] = invocation_parameters.get('group_id')
        if invocation_parameters.get('public_workspace_id'):
            scope_arguments['public_workspace_id'] = invocation_parameters.get('public_workspace_id')

        selected_sheet = get_tabular_invocation_selected_sheet(invocation)
        if selected_sheet and 'cross-sheet' not in selected_sheet.lower():
            scope_arguments['sheet_name'] = selected_sheet
        elif invocation_parameters.get('sheet_name'):
            scope_arguments['sheet_name'] = invocation_parameters.get('sheet_name')
        elif invocation_parameters.get('sheet_index') not in (None, ''):
            scope_arguments['sheet_index'] = invocation_parameters.get('sheet_index')

        if wants_exhaustive_results and function_name in {'search_rows', 'filter_rows', 'query_tabular_data'}:
            expanded_row_limit = determine_tabular_follow_up_limit(
                result_payload.get('total_matches'),
                result_payload.get('returned_rows'),
            )
            if expanded_row_limit:
                expanded_arguments = {
                    argument_name: argument_value
                    for argument_name, argument_value in invocation_parameters.items()
                    if argument_name not in {'user_id', 'conversation_id'} and argument_value not in (None, '')
                }
                expanded_arguments.update(scope_arguments)
                expanded_arguments['max_rows'] = expanded_row_limit

                expanded_signature = build_tabular_follow_up_call_signature(function_name, expanded_arguments)
                if expanded_signature not in existing_signatures:
                    follow_up_calls.append({
                        'function_name': function_name,
                        'arguments': expanded_arguments,
                        'reason': 'expand the matching row slice because the user asked for the full result list',
                    })
                    existing_signatures.add(expanded_signature)

        if function_name == 'get_distinct_values':
            target_column = str(invocation_parameters.get('column') or result_payload.get('column') or '').strip()
            if not target_column:
                continue

            current_filter_columns = [
                str(invocation_parameters.get('filter_column') or '').strip(),
                str(invocation_parameters.get('additional_filter_column') or '').strip(),
            ]
            same_column_filter = any(
                filter_column.casefold() == target_column.casefold()
                for filter_column in current_filter_columns
                if filter_column
            )
            distinct_count = parse_tabular_result_count(result_payload.get('distinct_count'))
            returned_values = parse_tabular_result_count(result_payload.get('returned_values'))

            if wants_exhaustive_results:
                expanded_value_limit = determine_tabular_follow_up_limit(distinct_count, returned_values)
                if expanded_value_limit:
                    expanded_arguments = {
                        argument_name: argument_value
                        for argument_name, argument_value in invocation_parameters.items()
                        if argument_name not in {'user_id', 'conversation_id'} and argument_value not in (None, '')
                    }
                    expanded_arguments.update(scope_arguments)
                    expanded_arguments['max_values'] = expanded_value_limit

                    expanded_signature = build_tabular_follow_up_call_signature('get_distinct_values', expanded_arguments)
                    if expanded_signature not in existing_signatures:
                        follow_up_calls.append({
                            'function_name': 'get_distinct_values',
                            'arguments': expanded_arguments,
                            'reason': 'expand the returned value list because the user asked for the full result set',
                        })
                        existing_signatures.add(expanded_signature)

            needs_broad_row_context = bool(
                wants_row_context
                and primary_search_term
                and not has_row_context_tool
                and same_column_filter
                and secondary_filter_terms
                and distinct_count == 0
            )

            if wants_row_context and primary_search_term and not has_row_context_tool:
                row_search_arguments = dict(scope_arguments)
                row_search_arguments['search_value'] = primary_search_term
                row_search_arguments['search_columns'] = target_column

                normalize_match_value = invocation_parameters.get('normalize_match')
                if normalize_match_value not in (None, ''):
                    row_search_arguments['normalize_match'] = normalize_match_value

                if not needs_broad_row_context:
                    for argument_name in (
                        'query_expression',
                        'filter_column',
                        'filter_operator',
                        'filter_value',
                        'additional_filter_column',
                        'additional_filter_operator',
                        'additional_filter_value',
                    ):
                        argument_value = invocation_parameters.get(argument_name)
                        if argument_value in (None, ''):
                            continue
                        row_search_arguments[argument_name] = argument_value

                    return_columns = []
                    for candidate_column in (
                        invocation_parameters.get('filter_column'),
                        invocation_parameters.get('additional_filter_column'),
                        target_column,
                    ):
                        normalized_column = str(candidate_column or '').strip()
                        if not normalized_column or normalized_column in return_columns:
                            continue
                        return_columns.append(normalized_column)

                    if return_columns:
                        row_search_arguments['return_columns'] = ','.join(return_columns)

                row_search_arguments['max_rows'] = '50' if needs_broad_row_context else '25'

                row_search_signature = build_tabular_follow_up_call_signature('search_rows', row_search_arguments)
                if row_search_signature not in existing_signatures:
                    follow_up_calls.append({
                        'function_name': 'search_rows',
                        'arguments': row_search_arguments,
                        'reason': (
                            'collect broad row context for the literal topic before inferring a cohort column'
                            if needs_broad_row_context else
                            'collect matching row context for the literal topic before final reasoning'
                        ),
                    })
                    existing_signatures.add(row_search_signature)
                    has_row_context_tool = True

            if wants_distinct_urls and not str(invocation_parameters.get('extract_mode') or '').strip() and not has_url_extraction_tool:
                if needs_broad_row_context:
                    continue
                if not tabular_result_payload_contains_url_like_content(result_payload):
                    continue

                extraction_arguments = dict(scope_arguments)
                extraction_arguments['column'] = target_column
                for argument_name in (
                    'query_expression',
                    'filter_column',
                    'filter_operator',
                    'filter_value',
                    'additional_filter_column',
                    'additional_filter_operator',
                    'additional_filter_value',
                    'normalize_match',
                    'max_values',
                ):
                    argument_value = invocation_parameters.get(argument_name)
                    if argument_value in (None, ''):
                        continue
                    extraction_arguments[argument_name] = argument_value

                extraction_arguments['extract_mode'] = 'url'
                inferred_path_segments = infer_tabular_url_path_segments(user_question)
                if inferred_path_segments:
                    extraction_arguments['url_path_segments'] = inferred_path_segments

                extraction_signature = build_tabular_follow_up_call_signature('get_distinct_values', extraction_arguments)
                if extraction_signature not in existing_signatures:
                    follow_up_calls.append({
                        'function_name': 'get_distinct_values',
                        'arguments': extraction_arguments,
                        'reason': 'extract canonical URL or site values from composite text cells',
                    })
                    existing_signatures.add(extraction_signature)
                    has_url_extraction_tool = True

        if function_name == 'search_rows' and wants_distinct_urls and not has_url_extraction_tool:
            search_rows_result_rows = get_tabular_invocation_data_rows(invocation)
            if not search_rows_result_rows:
                continue

            target_column = None
            searched_columns = parse_tabular_column_candidates(
                result_payload.get('searched_columns') or invocation_parameters.get('search_columns')
            )
            if len(searched_columns) == 1:
                target_column = searched_columns[0]
            else:
                target_column = infer_tabular_url_value_column_from_rows(
                    search_rows_result_rows,
                    preferred_columns=searched_columns,
                )

            if not target_column:
                continue

            extraction_arguments = dict(scope_arguments)
            extraction_arguments['column'] = target_column

            inferred_filter = infer_tabular_secondary_filter_from_rows(
                search_rows_result_rows,
                secondary_filter_terms,
                excluded_columns=[target_column],
            )
            if inferred_filter:
                extraction_arguments['filter_column'] = inferred_filter['column']
                extraction_arguments['filter_operator'] = 'contains'
                extraction_arguments['filter_value'] = inferred_filter['term']
            elif not secondary_filter_terms:
                for argument_name in (
                    'query_expression',
                    'filter_column',
                    'filter_operator',
                    'filter_value',
                    'additional_filter_column',
                    'additional_filter_operator',
                    'additional_filter_value',
                ):
                    argument_value = invocation_parameters.get(argument_name)
                    if argument_value in (None, ''):
                        continue
                    extraction_arguments[argument_name] = argument_value
            else:
                continue

            normalize_match_value = invocation_parameters.get('normalize_match')
            if normalize_match_value not in (None, ''):
                extraction_arguments['normalize_match'] = normalize_match_value

            extraction_arguments['extract_mode'] = 'url'
            inferred_path_segments = infer_tabular_url_path_segments(user_question)
            if inferred_path_segments:
                extraction_arguments['url_path_segments'] = inferred_path_segments

            expanded_value_limit = None
            if wants_exhaustive_results:
                expanded_value_limit = determine_tabular_follow_up_limit(
                    result_payload.get('total_matches'),
                    result_payload.get('returned_rows'),
                )
            if expanded_value_limit:
                extraction_arguments['max_values'] = expanded_value_limit
            elif invocation_parameters.get('max_rows') not in (None, ''):
                extraction_arguments['max_values'] = invocation_parameters.get('max_rows')

            extraction_signature = build_tabular_follow_up_call_signature('get_distinct_values', extraction_arguments)
            if extraction_signature not in existing_signatures:
                follow_up_calls.append({
                    'function_name': 'get_distinct_values',
                    'arguments': extraction_arguments,
                    'reason': 'extract canonical URL or site values after inferring the cohort column from matching rows',
                })
                existing_signatures.add(extraction_signature)
                has_url_extraction_tool = True

        if len(follow_up_calls) >= 2:
            break

    return follow_up_calls[:2]


async def maybe_recover_tabular_analysis_with_llm_reviewer(chat_service, kernel,
                                                           tabular_plugin, plugin_logger,
                                                           user_question, schema_context,
                                                           source_context,
                                                           analysis_file_contexts,
                                                           user_id, conversation_id,
                                                           execution_mode,
                                                           allowed_function_names,
                                                           workbook_sheet_hints=None,
                                                           workbook_related_sheet_hints=None,
                                                           workbook_cross_sheet_bridge_hints=None,
                                                           tool_error_messages=None,
                                                           execution_gap_messages=None,
                                                           discovery_feedback_messages=None,
                                                           fallback_source_hint='workspace',
                                                           fallback_group_id=None,
                                                           fallback_public_workspace_id=None,
                                                           token_usage_callback=None):
    """Use an LLM reviewer to choose analytical tool calls when the main SK loop stalls."""
    reviewer_allowed_function_names = [
        function_name for function_name in (allowed_function_names or [])
        if function_name in get_tabular_analysis_function_names()
    ]
    if not reviewer_allowed_function_names:
        return None

    reviewer_manifest = {
        function_name: get_tabular_reviewer_function_manifest().get(function_name, {})
        for function_name in reviewer_allowed_function_names
    }

    reviewer_sections = [
        f"QUESTION:\n{user_question}",
        f"EXECUTION_MODE: {execution_mode}",
        f"SOURCE_CONTEXT:\n{source_context}",
        f"FILE_SCHEMAS:\n{schema_context}",
        "FUNCTION_MANIFEST:\n" + json.dumps(reviewer_manifest, indent=2, default=str),
    ]
    if discovery_feedback_messages:
        reviewer_sections.append(
            'WORKBOOK_DISCOVERY_RESULTS:\n' + json.dumps(discovery_feedback_messages, indent=2, default=str)
        )
    if tool_error_messages:
        reviewer_sections.append(
            'PREVIOUS_TOOL_ERRORS:\n' + json.dumps(tool_error_messages, indent=2, default=str)
        )
    if execution_gap_messages:
        reviewer_sections.append(
            'PREVIOUS_EXECUTION_GAPS:\n' + json.dumps(execution_gap_messages, indent=2, default=str)
        )
    if workbook_sheet_hints:
        reviewer_sections.append(
            'LIKELY_WORKSHEET_HINTS:\n' + json.dumps(workbook_sheet_hints, indent=2, default=str)
        )
    if workbook_related_sheet_hints:
        reviewer_sections.append(
            'QUESTION_RELEVANT_WORKSHEETS:\n' + json.dumps(workbook_related_sheet_hints, indent=2, default=str)
        )
    if workbook_cross_sheet_bridge_hints:
        reviewer_sections.append(
            'CROSS_SHEET_BRIDGE_HINTS:\n' + json.dumps(workbook_cross_sheet_bridge_hints, indent=2, default=str)
        )

    review_history = ChatHistory()
    review_history.add_system_message(
        "You are a tabular recovery planner. A previous workbook analysis came close but did not reach computed analytical results. "
        "Choose the next 1-3 analytical tabular calls that should be executed directly. "
        "Return JSON only with this schema: {\"reasoning_summary\": \"...\", \"calls\": [{\"function\": \"get_distinct_values\", \"arguments\": {...}}]}. "
        "Rules: Use only the listed analytical functions. Do not return describe_tabular_file. "
        "Prefer the smallest number of high-confidence calls needed to compute the answer. "
        "For deterministic how-many, discrete, unique, or canonical-list questions, prefer count_rows or get_distinct_values over sampled-row tools when possible. "
        "When the user is asking where a topic, phrase, code, path, identifier, or other value appears and the relevant column is unclear, prefer search_rows. Omit search_columns to search all columns, and use return_columns to surface the fields most relevant to the question. "
        "When the user wants values from a subset or pattern within one column, prefer get_distinct_values with filter_column/filter_operator/filter_value instead of an unfiltered full-column distinct-value call. "
        "When the answer depends on two literal column conditions, prefer count_rows, get_distinct_values, or filter_rows with filter_column/filter_operator/filter_value plus additional_filter_column/additional_filter_operator/additional_filter_value instead of a broad query_expression call. "
        "When the user is asking for URLs, sites, links, or regex-like identifiers embedded inside a text cell, prefer get_distinct_values with extract_mode='url' or extract_mode='regex' rather than counting whole-cell strings. Use url_path_segments when you need canonical higher-level URL roots. "
        "If whether an embedded URL or identifier counts depends on surrounding text in the original cell rather than the extracted value itself, search/filter the original text column first. Prefer filter_rows for that text search when the matching row context matters, and set max_rows high enough to return the full cohort when it is modest. If a prior tool result is limited and the user explicitly asked for the full list, rerun with a higher max_rows or max_values instead of stopping at the preview slice. "
        "Do not classify extracted URLs solely by whether the URL text itself contains the keyword when the original cell text already defines the category. "
        "For URLs, links, paths, and literal identifiers, set normalize_match=false unless normalization is clearly necessary. "
        "Prefer sheet_name when the correct worksheet is evident from the schemas or discovery results. "
        "Omit sheet_name only for a deliberate cross-sheet analytical search. "
        "Use filename exactly as listed in FILE_SCHEMAS. "
        "Do not include user_id or conversation_id in arguments. Do not wrap the JSON in markdown fences."
    )
    review_history.add_user_message("\n\n".join(reviewer_sections))

    reviewer_settings = AzureChatPromptExecutionSettings(service_id="tabular-analysis")

    try:
        reviewer_result = await guard_chat_service(chat_service).get_chat_message_contents(
            review_history,
            reviewer_settings,
            kernel=kernel,
        )
    except ScreeningError:
        raise
    except Exception as reviewer_error:
        log_event(
            f"[TABULAR_SK_ANALYSIS] Reviewer recovery call failed: {reviewer_error}",
            level=logging.WARNING,
            exceptionTraceback=True,
        )
        return None

    reviewer_text = ''
    if reviewer_result and reviewer_result[0].content:
        _publish_tabular_response_token_usage(
            reviewer_result[0],
            token_usage_callback,
        )
        reviewer_text = reviewer_result[0].content.strip()

    reviewer_calls = parse_tabular_reviewer_plan(reviewer_text)
    if not reviewer_calls:
        log_event(
            '[TABULAR_SK_ANALYSIS] Reviewer recovery did not return an executable analytical plan',
            extra={'reviewer_output_preview': reviewer_text[:500]},
            level=logging.WARNING,
        )
        return None

    baseline_invocation_count = len(plugin_logger.get_invocations_for_conversation(
        user_id,
        conversation_id,
        limit=1000,
    ))
    executed_function_names = []
    reviewer_plan_errors = []

    for reviewer_call in reviewer_calls[:3]:
        function_name = reviewer_call['function_name']
        if function_name not in reviewer_allowed_function_names:
            reviewer_plan_errors.append(
                f"Reviewer selected disallowed function '{function_name}'."
            )
            continue

        call_arguments, argument_error = resolve_tabular_reviewer_call_arguments(
            reviewer_call.get('arguments'),
            analysis_file_contexts,
            fallback_source_hint=fallback_source_hint,
            fallback_group_id=fallback_group_id,
            fallback_public_workspace_id=fallback_public_workspace_id,
        )
        if argument_error:
            reviewer_plan_errors.append(argument_error)
            continue

        plugin_function = getattr(tabular_plugin, function_name, None)
        if plugin_function is None:
            reviewer_plan_errors.append(
                f"Reviewer selected unavailable function '{function_name}'."
            )
            continue

        function_signature = inspect.signature(plugin_function)
        executable_arguments = {
            'user_id': user_id,
            'conversation_id': conversation_id,
        }
        for argument_name, argument_value in call_arguments.items():
            if argument_name not in function_signature.parameters:
                continue

            normalized_argument_value = normalize_tabular_reviewer_argument_value(
                argument_name,
                argument_value,
            )
            if normalized_argument_value is None:
                continue

            executable_arguments[argument_name] = normalized_argument_value

        try:
            await plugin_function(**executable_arguments)
            executed_function_names.append(function_name)
        except Exception as execution_error:
            reviewer_plan_errors.append(f"{function_name}: {execution_error}")

    invocations_after = plugin_logger.get_invocations_for_conversation(
        user_id,
        conversation_id,
        limit=1000,
    )
    reviewer_invocations = get_new_plugin_invocations(invocations_after, baseline_invocation_count)
    successful_analytical_invocations, failed_analytical_invocations = split_tabular_analysis_invocations(
        reviewer_invocations
    )
    for follow_up_round in range(2):
        follow_up_calls = derive_tabular_follow_up_calls_from_invocations(
            user_question,
            successful_analytical_invocations,
        )
        if not follow_up_calls:
            break

        auto_follow_up_names = []
        for follow_up_call in follow_up_calls:
            function_name = follow_up_call.get('function_name')
            if function_name not in reviewer_allowed_function_names:
                reviewer_plan_errors.append(
                    f"Auto follow-up selected disallowed function '{function_name}'."
                )
                continue

            plugin_function = getattr(tabular_plugin, function_name, None)
            if plugin_function is None:
                reviewer_plan_errors.append(
                    f"Auto follow-up selected unavailable function '{function_name}'."
                )
                continue

            function_signature = inspect.signature(plugin_function)
            executable_arguments = {
                'user_id': user_id,
                'conversation_id': conversation_id,
            }
            for argument_name, argument_value in (follow_up_call.get('arguments') or {}).items():
                if argument_name not in function_signature.parameters:
                    continue

                normalized_argument_value = normalize_tabular_reviewer_argument_value(
                    argument_name,
                    argument_value,
                )
                if normalized_argument_value is None:
                    continue

                executable_arguments[argument_name] = normalized_argument_value

            try:
                await plugin_function(**executable_arguments)
                auto_follow_up_names.append(function_name)
            except Exception as execution_error:
                reviewer_plan_errors.append(f"{function_name}: {execution_error}")

        if not auto_follow_up_names:
            break

        log_event(
            '[TABULAR_SK_ANALYSIS] Reviewer recovery executed automatic analytical follow-up calls',
            extra={
                'follow_up_functions': auto_follow_up_names,
                'initial_reviewer_functions': executed_function_names,
                'follow_up_round': follow_up_round + 1,
            },
            level=logging.INFO,
        )
        executed_function_names.extend(auto_follow_up_names)
        invocations_after = plugin_logger.get_invocations_for_conversation(
            user_id,
            conversation_id,
            limit=1000,
        )
        reviewer_invocations = get_new_plugin_invocations(invocations_after, baseline_invocation_count)
        successful_analytical_invocations, failed_analytical_invocations = split_tabular_analysis_invocations(
            reviewer_invocations
        )

    fallback = build_tabular_analysis_fallback_from_invocations(successful_analytical_invocations)
    failed_tool_error_messages = summarize_tabular_invocation_errors(failed_analytical_invocations)

    if fallback:
        log_event(
            '[TABULAR_SK_ANALYSIS] Reviewer recovery produced computed analytical tool results',
            extra={
                'reviewer_functions': executed_function_names,
                'successful_tool_count': len(successful_analytical_invocations),
                'failed_tool_count': len(failed_analytical_invocations),
            },
            level=logging.INFO,
        )
        return {
            'fallback': fallback,
            'tool_error_messages': failed_tool_error_messages,
            'reviewer_plan_errors': reviewer_plan_errors,
        }

    if reviewer_plan_errors or failed_tool_error_messages:
        log_event(
            '[TABULAR_SK_ANALYSIS] Reviewer recovery executed but did not produce usable analytical results',
            extra={
                'reviewer_functions': executed_function_names,
                'reviewer_plan_errors': reviewer_plan_errors[:5],
                'tool_errors': failed_tool_error_messages[:5],
                'reviewer_output_preview': reviewer_text[:500],
            },
            level=logging.WARNING,
        )

    return None


def filter_tabular_citation_invocations(invocations):
    """Hide discovery-only citation noise when analytical tabular calls exist."""
    if not invocations:
        return []

    successful_analytical_invocations, _ = split_tabular_analysis_invocations(invocations)
    if successful_analytical_invocations:
        return successful_analytical_invocations

    successful_schema_summary_invocations = []
    for invocation in invocations or []:
        if getattr(invocation, 'function_name', '') != 'describe_tabular_file':
            continue
        if get_tabular_invocation_error_message(invocation):
            continue
        successful_schema_summary_invocations.append(invocation)

    if successful_schema_summary_invocations:
        return successful_schema_summary_invocations

    return []


def format_tabular_thought_parameter_value(value):
    """Render a concise parameter value for tabular thought details."""
    if value is None:
        return None

    if isinstance(value, (dict, list, tuple)):
        rendered_value = json.dumps(value, default=str)
    else:
        rendered_value = str(value)

    if not rendered_value:
        return None

    if len(rendered_value) > 120:
        rendered_value = rendered_value[:117] + '...'

    return rendered_value


def get_tabular_tool_thought_payloads(invocations):
    """Convert tabular plugin invocations into user-visible thought payloads."""
    thought_payloads = []

    for invocation in invocations or []:
        function_name = getattr(invocation, 'function_name', 'unknown_tool')
        duration_ms = getattr(invocation, 'duration_ms', None)
        error_message = get_tabular_invocation_error_message(invocation)
        success = getattr(invocation, 'success', True) and not error_message
        parameters = getattr(invocation, 'parameters', {}) or {}

        filename = parameters.get('filename')
        sheet_name = parameters.get('sheet_name')
        duration_suffix = f" ({int(duration_ms)}ms)" if duration_ms else ""
        content = f"Tabular tool {function_name}{duration_suffix}"
        if filename:
            content = f"Tabular tool {function_name} on {filename}{duration_suffix}"
        if filename and sheet_name:
            content = f"Tabular tool {function_name} on {filename} [{sheet_name}]{duration_suffix}"
        if not success:
            content = f"{content} failed"

        detail_parts = []
        for parameter_name, parameter_value in parameters.items():
            if parameter_name in get_tabular_thought_excluded_parameter_names():
                continue

            rendered_value = format_tabular_thought_parameter_value(parameter_value)
            if rendered_value is None:
                continue

            detail_parts.append(f"{parameter_name}={rendered_value}")

        rendered_error_message = format_tabular_thought_parameter_value(error_message)
        if rendered_error_message:
            detail_parts.append(f"error={rendered_error_message}")

        detail_parts.append(f"success={success}")
        detail = "; ".join(detail_parts) if detail_parts else None
        thought_payloads.append((content, detail))

    return thought_payloads


def build_tabular_activity_payload(invocation_or_start, state):
    """Build a stable activity payload for live tabular tool progress updates."""
    plugin_name = str(getattr(invocation_or_start, 'plugin_name', '') or 'TabularProcessingPlugin').strip()
    function_name = str(getattr(invocation_or_start, 'function_name', '') or 'tabular_tool').strip()
    parameters = getattr(invocation_or_start, 'parameters', {}) or {}
    sheet_name = str(parameters.get('sheet_name') or '').strip()
    title = function_name
    if sheet_name:
        title = f"{function_name} [{sheet_name}]"

    payload = {
        'activity_key': getattr(invocation_or_start, 'invocation_id', None) or f"tabular.{function_name}",
        'kind': 'tabular_tool_invocation',
        'title': title,
        'status': state,
        'state': state,
        'lane_key': 'tabular',
        'lane_label': 'Tabular',
        'plugin_name': plugin_name,
        'function_name': function_name,
        'outcome': getattr(invocation_or_start, 'outcome', None),
    }

    filename = parameters.get('filename')
    if filename:
        payload['filename'] = filename
    if sheet_name:
        payload['sheet_name'] = sheet_name

    return payload


def build_tabular_analysis_lifecycle_activity_payload(
    title,
    state,
    *,
    phase='analysis',
    attempt_number=None,
    attempt_count=None,
):
    """Build a stable activity payload for long-running tabular analysis lifecycle work."""
    payload = {
        'activity_key': 'tabular.analysis.lifecycle',
        'kind': 'tabular_analysis_lifecycle',
        'title': str(title or 'Analyzing workbook evidence').strip() or 'Analyzing workbook evidence',
        'status': str(state or 'running').strip().lower() or 'running',
        'state': str(state or 'running').strip().lower() or 'running',
        'lane_key': 'tabular',
        'lane_label': 'Tabular',
    }

    normalized_phase = str(phase or '').strip().lower()
    if normalized_phase:
        payload['phase'] = normalized_phase

    if attempt_number is not None:
        payload['attempt_number'] = int(attempt_number)
    if attempt_count is not None:
        payload['attempt_count'] = int(attempt_count)

    return payload


async def emit_tabular_analysis_lifecycle_thought(
    thought_callback,
    content,
    *,
    detail=None,
    title=None,
    state='running',
    phase='analysis',
    attempt_number=None,
    attempt_count=None,
):
    """Emit a long-running lifecycle thought for tabular analysis progress."""
    return await emit_tabular_post_processing_thought(
        thought_callback,
        content,
        detail=detail,
        activity=build_tabular_analysis_lifecycle_activity_payload(
            title or 'Analyzing workbook evidence',
            state,
            phase=phase,
            attempt_number=attempt_number,
            attempt_count=attempt_count,
        ),
    )


def format_live_tabular_invocation_start_thought(invocation_start):
    """Build a live thought payload for an in-flight tabular tool invocation."""
    parameters = getattr(invocation_start, 'parameters', {}) or {}
    function_name = str(getattr(invocation_start, 'function_name', '') or 'tabular_tool').strip()
    filename = parameters.get('filename')
    sheet_name = parameters.get('sheet_name')

    content = f"Starting tabular tool {function_name}"
    if filename:
        content = f"Starting tabular tool {function_name} on {filename}"
    if filename and sheet_name:
        content = f"Starting tabular tool {function_name} on {filename} [{sheet_name}]"

    detail_parts = []
    for parameter_name, parameter_value in parameters.items():
        if parameter_name in get_tabular_thought_excluded_parameter_names():
            continue

        rendered_value = format_tabular_thought_parameter_value(parameter_value)
        if rendered_value is None:
            continue

        detail_parts.append(f"{parameter_name}={rendered_value}")

    detail_parts.append('status=running')
    detail = '; '.join(detail_parts) if detail_parts else None

    return {
        'step_type': 'tabular_analysis',
        'content': content,
        'detail': detail,
        'activity': build_tabular_activity_payload(invocation_start, 'running'),
    }


def format_live_tabular_invocation_thought(invocation):
    """Build a live thought payload from a completed tabular tool invocation."""
    thought_payloads = get_tabular_tool_thought_payloads([invocation])
    if thought_payloads:
        content, detail = thought_payloads[0]
    else:
        function_name = str(getattr(invocation, 'function_name', '') or 'tabular_tool').strip()
        content = f"Tabular tool {function_name}"
        detail = None

    error_message = get_tabular_invocation_error_message(invocation)
    success = getattr(invocation, 'success', True) and not error_message

    return {
        'step_type': 'tabular_analysis',
        'content': content,
        'detail': detail,
        'activity': build_tabular_activity_payload(
            invocation,
            'failed' if not success else 'completed',
        ),
    }


def register_tabular_invocation_thought_callback(
    plugin_logger,
    thought_tracker,
    user_id,
    conversation_id,
    live_thought_callback=None,
):
    """Register a callback that persists and optionally streams tabular tool thoughts."""
    callback_key = f"{user_id}:{conversation_id}"

    def add_and_publish_live_thought(thought_payload):
        thought_tracker.add_thought(
            thought_payload['step_type'],
            thought_payload['content'],
            detail=thought_payload.get('detail'),
            activity=thought_payload.get('activity'),
        )

        if callable(live_thought_callback):
            live_payload = dict(thought_payload)
            live_payload['message_id'] = getattr(thought_tracker, 'message_id', None)
            live_payload['step_index'] = thought_tracker.current_index - 1
            live_thought_callback(live_payload)

    def on_plugin_invocation_start(invocation_start):
        if str(getattr(invocation_start, 'plugin_name', '') or '').strip() != 'TabularProcessingPlugin':
            return

        add_and_publish_live_thought(format_live_tabular_invocation_start_thought(invocation_start))

    def on_plugin_invocation(invocation):
        if str(getattr(invocation, 'plugin_name', '') or '').strip() != 'TabularProcessingPlugin':
            return

        add_and_publish_live_thought(format_live_tabular_invocation_thought(invocation))

    plugin_logger.register_start_callback(callback_key, on_plugin_invocation_start)
    plugin_logger.register_callback(callback_key, on_plugin_invocation)
    return callback_key


def _normalize_tabular_sheet_token(token):
    """Normalize question and sheet-name tokens for lightweight matching."""
    normalized = re.sub(r'[^a-z0-9]+', '', str(token or '').lower())
    if len(normalized) > 4 and normalized.endswith('ies'):
        return normalized[:-3] + 'y'
    if len(normalized) > 3 and normalized.endswith('s') and not normalized.endswith('ss'):
        return normalized[:-1]
    return normalized


def _tokenize_tabular_sheet_text(text):
    """Tokenize free text into normalized sheet-matching tokens."""
    original_text = re.sub(r'(?i)w[\s\-_]*2', ' w2 ', str(text or ''))
    expanded_text = re.sub(r'([a-z])([A-Z])', r'\1 \2', original_text)
    expanded_text = re.sub(r'([A-Za-z])([0-9])', r'\1 \2', expanded_text)
    expanded_text = re.sub(r'([0-9])([A-Za-z])', r'\1 \2', expanded_text)
    expanded_text = re.sub(r'[_\-]+', ' ', expanded_text)
    tokens = []
    seen_tokens = set()

    for raw_text in (original_text, expanded_text):
        for raw_token in re.split(r'[^a-z0-9]+', raw_text.lower()):
            normalized_token = _normalize_tabular_sheet_token(raw_token)
            if not normalized_token or len(normalized_token) <= 1:
                continue
            if normalized_token in seen_tokens:
                continue
            seen_tokens.add(normalized_token)
            tokens.append(normalized_token)

    return tokens


def _extract_tabular_entity_anchor_terms(question_text):
    """Extract likely primary-entity terms from an entity lookup question."""
    normalized_question = str(question_text or '').strip().lower()
    if not normalized_question:
        return []

    stopwords = {
        'and',
        'any',
        'by',
        'detail',
        'details',
        'exact',
        'explain',
        'find',
        'for',
        'from',
        'full',
        'get',
        'give',
        'lookup',
        'me',
        'of',
        'or',
        'profile',
        'profiles',
        'record',
        'records',
        'related',
        'show',
        'story',
        'summaries',
        'summarize',
        'summary',
        'that',
        'the',
        'their',
        'this',
        'those',
        'these',
        'to',
        'up',
        'with',
    }
    capture_patterns = (
        r'\bfind\s+([^\.;:!?]+)',
        r'\blookup\s+([^\.;:!?]+)',
    )
    anchor_terms = []
    seen_anchor_terms = set()

    for capture_pattern in capture_patterns:
        match = re.search(capture_pattern, normalized_question)
        if not match:
            continue

        captured_text = re.split(
            r'\b(?:and|show|summarize|summary|profile|with|where|which|who|that)\b',
            match.group(1),
            maxsplit=1,
        )[0]
        for token in _tokenize_tabular_sheet_text(captured_text):
            if token in stopwords:
                continue
            if any(character.isdigit() for character in token):
                continue
            if token in seen_anchor_terms:
                continue
            seen_anchor_terms.add(token)
            anchor_terms.append(token)

    return anchor_terms


def _score_tabular_sheet_match(sheet_name, question_text, columns=None):
    """Score how strongly a worksheet name matches the user question.

    When *columns* (a list of column-name strings from the sheet schema) is
    provided, column-name tokens that overlap with the question contribute to
    the score.  This allows sheets whose names are generic (e.g. "Orders") to
    still score highly when the question references column values like
    "sales" or "profit".
    """
    question_tokens = set(_tokenize_tabular_sheet_text(question_text))
    question_phrase = ' '.join(_tokenize_tabular_sheet_text(question_text))
    sheet_tokens = _tokenize_tabular_sheet_text(sheet_name)
    if not sheet_tokens:
        return 0

    sheet_phrase = ' '.join(sheet_tokens)
    score = 0

    if sheet_phrase and sheet_phrase in question_phrase:
        score += 8

    token_matches = sum(1 for token in sheet_tokens if token in question_tokens)
    score += token_matches * 3

    if len(sheet_tokens) == 1 and sheet_tokens[0] in question_tokens:
        score += 4

    # Column-name overlap: each matching column token adds 2 points.
    if columns and question_tokens:
        column_tokens = set()
        for col_name in columns:
            column_tokens.update(_tokenize_tabular_sheet_text(col_name))
        column_matches = sum(1 for token in question_tokens if token in column_tokens)
        score += column_matches * 2

    return score


def _score_tabular_entity_sheet_match(sheet_name, question_text, columns=None):
    """Score worksheets for entity lookups, prioritizing the primary entity sheet."""
    score = _score_tabular_sheet_match(sheet_name, question_text, columns=columns)
    anchor_terms = _extract_tabular_entity_anchor_terms(question_text)
    if not anchor_terms:
        return score

    question_tokens = set(_tokenize_tabular_sheet_text(question_text))
    sheet_tokens = set(_tokenize_tabular_sheet_text(sheet_name))
    column_tokens = set()
    for column_name in columns or []:
        column_tokens.update(_tokenize_tabular_sheet_text(column_name))

    for anchor_term in anchor_terms:
        if anchor_term in sheet_tokens:
            score += 12
        elif anchor_term in column_tokens:
            score += 4

    if 'profile' in question_tokens and column_tokens.intersection({
        'address',
        'city',
        'displayname',
        'dob',
        'email',
        'firstname',
        'fullname',
        'lastname',
        'name',
        'phone',
        'state',
        'status',
    }):
        score += 6

    return score


def _select_relevant_workbook_sheets(sheet_names, question_text, minimum_score=1, per_sheet=None, score_match_fn=None):
    """Return all workbook sheets that appear relevant to the question."""
    score_match_fn = score_match_fn or _score_tabular_sheet_match
    ranked_sheets = []
    for sheet_name in sheet_names or []:
        columns = None
        if per_sheet:
            sheet_info = per_sheet.get(sheet_name, {})
            columns = sheet_info.get('columns', [])
        score = score_match_fn(sheet_name, question_text, columns=columns)
        if score < minimum_score:
            continue
        ranked_sheets.append((score, sheet_name))

    ranked_sheets.sort(key=lambda item: (-item[0], item[1].lower()))
    return [sheet_name for _, sheet_name in ranked_sheets]


def _build_tabular_cross_sheet_bridge_plan(sheet_names, question_text, per_sheet=None):
    """Infer a lightweight reference-sheet to fact-sheet plan for grouped workbook questions."""
    if not per_sheet or not is_tabular_cross_sheet_bridge_question(question_text):
        return None

    ranked_sheets = []
    for sheet_name in sheet_names or []:
        sheet_info = per_sheet.get(sheet_name, {})
        columns = sheet_info.get('columns', [])
        row_count = sheet_info.get('row_count', 0) or 0
        score = _score_tabular_sheet_match(sheet_name, question_text, columns=columns)
        if score <= 0:
            continue
        ranked_sheets.append({
            'sheet_name': sheet_name,
            'score': score,
            'row_count': row_count,
        })

    if len(ranked_sheets) < 2:
        return None

    fact_sheet = max(
        ranked_sheets,
        key=lambda item: (item['row_count'], item['score'], item['sheet_name'].lower()),
    )
    reference_candidates = [
        item for item in ranked_sheets
        if item['sheet_name'] != fact_sheet['sheet_name'] and item['row_count'] > 0
    ]
    if not reference_candidates:
        return None

    reference_sheet = min(
        reference_candidates,
        key=lambda item: (item['row_count'], -item['score'], item['sheet_name'].lower()),
    )

    if fact_sheet['row_count'] <= reference_sheet['row_count']:
        return None

    if fact_sheet['row_count'] < max(25, reference_sheet['row_count'] * 2):
        return None

    relevant_sheets = [reference_sheet['sheet_name'], fact_sheet['sheet_name']]
    for item in sorted(ranked_sheets, key=lambda entry: (-entry['score'], entry['sheet_name'].lower())):
        if item['sheet_name'] in relevant_sheets:
            continue
        relevant_sheets.append(item['sheet_name'])

    return {
        'reference_sheet': reference_sheet['sheet_name'],
        'reference_row_count': reference_sheet['row_count'],
        'fact_sheet': fact_sheet['sheet_name'],
        'fact_row_count': fact_sheet['row_count'],
        'relevant_sheets': relevant_sheets,
    }


def is_tabular_access_limited_analysis(analysis_text):
    """Return True when a tool-backed analysis still claims the data is unavailable."""
    normalized_analysis = re.sub(r'\s+', ' ', str(analysis_text or '').strip().lower())
    if not normalized_analysis:
        return False

    inaccessible_phrases = (
        "don't have direct access",
        'do not have direct access',
        "don't have",
        'do not have',
        "doesn't include the full",
        'does not include the full',
        'only sample rows',
        'only workbook metadata',
        'only sample rows and workbook metadata',
        'cannot accurately list all',
        'cannot accurately list them',
        'from the current evidence',
        'from the evidence provided',
        'visible excerpt you provided',
        'if those tool-backed results exist',
        'allow me to query again',
        'can outline what i would retrieve',
    )
    return any(phrase in normalized_analysis for phrase in inaccessible_phrases)


def get_tabular_result_coverage_summary(invocations):
    """Return whether successful analytical tool calls produced full or partial result coverage."""
    coverage_summary = {
        'has_full_result_coverage': False,
        'has_partial_result_coverage': False,
    }

    for invocation in invocations or []:
        result_payload = get_tabular_invocation_result_payload(invocation) or {}

        total_matches = parse_tabular_result_count(result_payload.get('total_matches'))
        returned_rows = parse_tabular_result_count(result_payload.get('returned_rows'))
        if total_matches is not None and returned_rows is not None:
            if returned_rows >= total_matches:
                coverage_summary['has_full_result_coverage'] = True
            else:
                coverage_summary['has_partial_result_coverage'] = True

        distinct_count = parse_tabular_result_count(result_payload.get('distinct_count'))
        returned_values = parse_tabular_result_count(result_payload.get('returned_values'))
        if distinct_count is not None and returned_values is not None:
            if returned_values >= distinct_count:
                coverage_summary['has_full_result_coverage'] = True
            else:
                coverage_summary['has_partial_result_coverage'] = True

        if result_payload.get('full_rows_included') or result_payload.get('full_values_included'):
            coverage_summary['has_full_result_coverage'] = True
        if result_payload.get('sample_rows_limited') or result_payload.get('values_limited'):
            coverage_summary['has_partial_result_coverage'] = True

        if (
            coverage_summary['has_full_result_coverage']
            and coverage_summary['has_partial_result_coverage']
        ):
            break

    return coverage_summary


def build_tabular_success_execution_gap_messages(user_question, analysis_text, invocations):
    """Return retry guidance when a successful tabular analysis still produced an incomplete answer."""
    coverage_summary = get_tabular_result_coverage_summary(invocations)
    has_full_result_coverage = coverage_summary['has_full_result_coverage']
    has_partial_result_coverage = coverage_summary['has_partial_result_coverage']
    wants_exhaustive_results = question_requests_tabular_exhaustive_results(user_question)
    execution_gap_messages = []

    if is_tabular_access_limited_analysis(analysis_text):
        if wants_exhaustive_results and has_full_result_coverage:
            execution_gap_messages.append(
                'Previous attempt still claimed only sample rows or workbook metadata were available even though successful analytical tool calls returned the full matching result set. Answer directly from those returned rows and list the full results the user asked for.'
            )
        elif has_full_result_coverage:
            execution_gap_messages.append(
                'Previous attempt still claimed the requested data was unavailable even though successful analytical tool calls returned the full matching result set. Use the returned rows and answer directly.'
            )
        else:
            execution_gap_messages.append(
                'Previous attempt still claimed the requested data was unavailable even though analytical tool calls succeeded. Use the returned rows and answer directly.'
            )

    if (
        wants_exhaustive_results
        and has_partial_result_coverage
        and not has_full_result_coverage
    ):
        execution_gap_messages.append(
            'The user asked for a full list, but previous analytical calls returned only a partial slice. Rerun the relevant analytical call with a higher max_rows or max_values before answering.'
        )

    return execution_gap_messages


def _select_likely_workbook_sheet(sheet_names, question_text, per_sheet=None, score_match_fn=None):
    """Return a likely sheet name when the user question strongly matches one sheet."""
    score_match_fn = score_match_fn or _score_tabular_sheet_match
    best_sheet = None
    best_score = 0
    runner_up_score = 0

    for sheet_name in sheet_names or []:
        columns = None
        if per_sheet:
            sheet_info = per_sheet.get(sheet_name, {})
            columns = sheet_info.get('columns', [])
        score = score_match_fn(sheet_name, question_text, columns=columns)

        if score > best_score:
            runner_up_score = best_score
            best_score = score
            best_sheet = sheet_name
        elif score > runner_up_score:
            runner_up_score = score

    if best_score <= 0 or best_score == runner_up_score:
        return None

    return best_sheet


async def allow_tabular_completion_after_initial_tools(context, next):
    """Require initial evidence gathering without forcing every continuation to call tools."""
    settings = context.execution_settings
    if context.request_sequence_index == 0 and settings is not None:
        if getattr(settings, 'tool_choice', None) == 'required':
            settings.tool_choice = 'auto'
    await next(context)


async def run_tabular_sk_analysis(user_question, tabular_filenames, user_id,
                                   conversation_id, gpt_model, settings,
                                   source_hint="workspace", group_id=None,
                                   public_workspace_id=None,
                                   execution_mode='analysis',
                                   tabular_file_contexts=None,
                                   thought_callback=None,
                                   model_context=None,
                                   token_usage_callback=None,
                                   earlier_turns=None):
    """Run lightweight SK with tabular analysis and attachment follow-up support.

    ``earlier_turns`` are the conversation's earlier user and assistant messages; they come
    before the question so it is read as the follow-up it is (``bounded_earlier_turns``).

    Creates a temporary Kernel with TabularProcessingPlugin plus document-search
    helpers for attachment-backed rows, uses the same chat model as the user's
    session, and returns computed analysis results.
    Returns None on failure for graceful degradation.
    """
    from semantic_kernel import Kernel as SKKernel
    from semantic_kernel.connectors.ai.function_choice_behavior import FunctionChoiceBehavior
    from semantic_kernel.connectors.ai.open_ai.prompt_execution_settings.azure_chat_prompt_execution_settings import AzureChatPromptExecutionSettings
    from semantic_kernel.contents.chat_history import ChatHistory as SKChatHistory
    from semantic_kernel.filters import FilterTypes
    from semantic_kernel_plugins.document_search_plugin import DocumentSearchPlugin
    from semantic_kernel_plugins.fact_memory_plugin import FactMemoryPlugin
    from semantic_kernel_plugins.tabular_processing_plugin import TabularProcessingPlugin

    chat_service = None
    try:
        plugin_logger = get_plugin_logger()
        execution_mode = execution_mode if execution_mode in {
            'analysis',
            'schema_summary',
            'entity_lookup',
            'exhaustive',
        } else 'analysis'
        schema_summary_mode = execution_mode == 'schema_summary'
        entity_lookup_mode = execution_mode == 'entity_lookup'
        exhaustive_mode = execution_mode == 'exhaustive'
        fact_memory_enabled = bool(settings.get('enable_fact_memory_plugin', False))
        fact_memory_scope_id = group_id or user_id
        fact_memory_scope_type = 'group' if group_id else 'user'
        analysis_file_contexts = normalize_tabular_file_contexts_for_analysis(
            tabular_filenames=tabular_filenames,
            tabular_file_contexts=tabular_file_contexts,
            fallback_source_hint=source_hint,
            fallback_group_id=group_id,
            fallback_public_workspace_id=public_workspace_id,
        )
        analysis_filenames = [file_context['file_name'] for file_context in analysis_file_contexts]
        log_event(
            "[TABULAR_SK_ANALYSIS] Starting analysis", extra={"execution_mode": execution_mode, "file_count": len(analysis_filenames)},
            level=logging.INFO,
        )

        # 1. Create lightweight kernel with tabular and document-search plugins
        kernel = SKKernel()
        kernel.add_filter(FilterTypes.AUTO_FUNCTION_INVOCATION, allow_tabular_completion_after_initial_tools)
        tabular_plugin = TabularProcessingPlugin()
        document_search_plugin = DocumentSearchPlugin()
        kernel.add_plugin(tabular_plugin, plugin_name="tabular_processing")
        kernel.add_plugin(document_search_plugin, plugin_name="document_search")
        if fact_memory_enabled:
            kernel.add_plugin(FactMemoryPlugin(), plugin_name="fact_memory")

        # 2. Create chat service using same config as main chat.
        chat_service, tabular_model_protocol = build_semantic_kernel_chat_service_for_model(
            gpt_model,
            settings,
            service_id="tabular-analysis",
            model_context=model_context,
        )
        kernel.add_service(guard_chat_service(chat_service))

        # 3. Pre-dispatch: load file schemas to eliminate discovery LLM rounds
        source_context = build_tabular_analysis_source_context(
            analysis_file_contexts,
            fallback_source_hint=source_hint,
            fallback_group_id=group_id,
            fallback_public_workspace_id=public_workspace_id,
        )
        attachment_search_scope_context = build_tabular_attachment_search_scope_context(
            analysis_file_contexts,
            fallback_source_hint=source_hint,
            fallback_group_id=group_id,
            fallback_public_workspace_id=public_workspace_id,
        )

        schema_parts = []
        workbook_sheet_hints = {}
        workbook_related_sheet_hints = {}
        workbook_cross_sheet_bridge_hints = {}
        workbook_blob_locations = {}
        retry_sheet_overrides = {}
        previous_failed_call_parameters = []  # entity lookup: concrete failed call params for retry hints
        has_multi_sheet_workbook = False
        sheet_score_match_fn = _score_tabular_entity_sheet_match if entity_lookup_mode else _score_tabular_sheet_match
        schema_started_at = time.monotonic()
        for file_context in analysis_file_contexts:
            fname = file_context['file_name']
            file_source_hint = file_context.get('source_hint', source_hint)
            file_group_id = file_context.get('group_id')
            file_public_workspace_id = file_context.get('public_workspace_id')
            storage_locator = file_context.get('storage_locator')
            if isinstance(storage_locator, dict):
                locator_container = str(storage_locator.get('container') or '').strip()
                locator_blob_path = str(storage_locator.get('blob_path') or '').strip()
                if locator_container and locator_blob_path:
                    tabular_plugin.remember_resolved_blob_location(
                        file_source_hint,
                        fname,
                        locator_container,
                        locator_blob_path,
                    )
            schema_source_context = {'source': file_source_hint}
            if file_group_id:
                schema_source_context['group_id'] = file_group_id
            if file_public_workspace_id:
                schema_source_context['public_workspace_id'] = file_public_workspace_id
            try:
                container, blob_path = tabular_plugin._resolve_blob_location_with_fallback(
                    user_id, conversation_id, fname, file_source_hint,
                    group_id=file_group_id, public_workspace_id=file_public_workspace_id
                )
                tabular_plugin.remember_resolved_blob_location(
                    file_source_hint,
                    fname,
                    container,
                    blob_path,
                )
                schema_info = tabular_plugin._build_workbook_schema_summary(
                    container,
                    blob_path,
                    fname,
                    preview_rows=2,
                )
                workbook_blob_locations[fname] = (container, blob_path)

                if schema_info.get('is_workbook') and schema_info.get('sheet_count', 0) > 1:
                    has_multi_sheet_workbook = True
                    # Build a compact sheet directory so the model can pick the
                    # relevant sheet itself instead of us guessing.
                    per_sheet = schema_info.get('per_sheet_schemas', {})
                    likely_sheet = _select_likely_workbook_sheet(
                        schema_info.get('sheet_names', []),
                        user_question,
                        per_sheet=per_sheet,
                        score_match_fn=sheet_score_match_fn,
                    )
                    relevant_sheets = _select_relevant_workbook_sheets(
                        schema_info.get('sheet_names', []),
                        user_question,
                        per_sheet=per_sheet,
                        score_match_fn=sheet_score_match_fn,
                    )
                    cross_sheet_bridge_plan = None
                    if not schema_summary_mode and not entity_lookup_mode:
                        cross_sheet_bridge_plan = _build_tabular_cross_sheet_bridge_plan(
                            schema_info.get('sheet_names', []),
                            user_question,
                            per_sheet=per_sheet,
                        )
                    if entity_lookup_mode:
                        workbook_related_sheet_hints[fname] = relevant_sheets or list(schema_info.get('sheet_names', []))
                    elif cross_sheet_bridge_plan:
                        workbook_cross_sheet_bridge_hints[fname] = cross_sheet_bridge_plan
                        workbook_related_sheet_hints[fname] = cross_sheet_bridge_plan.get('relevant_sheets', [])
                        likely_sheet = cross_sheet_bridge_plan.get('fact_sheet') or likely_sheet
                    if likely_sheet:
                        workbook_sheet_hints[fname] = likely_sheet
                        if not entity_lookup_mode and not cross_sheet_bridge_plan:
                            tabular_plugin.set_default_sheet(container, blob_path, likely_sheet)
                    elif not entity_lookup_mode and not cross_sheet_bridge_plan:
                        # Fallback for analysis mode: pick the sheet with the
                        # most rows so that set_default_sheet is always called
                        # and the model can omit sheet_name on tool calls.
                        fallback_sheet = max(
                            schema_info.get('sheet_names', []),
                            key=lambda s: per_sheet.get(s, {}).get('row_count', 0),
                            default=None,
                        )
                        if fallback_sheet:
                            likely_sheet = fallback_sheet
                            workbook_sheet_hints[fname] = likely_sheet
                            tabular_plugin.set_default_sheet(container, blob_path, likely_sheet)

                    sheet_directory = []
                    for sname in schema_info.get('sheet_names', []):
                        sheet_info = per_sheet.get(sname, {})
                        sheet_directory.append({
                            'sheet_name': sname,
                            'row_count': sheet_info.get('row_count', 0),
                            'columns': sheet_info.get('columns', []),
                        })
                    directory_schema = {
                        'filename': fname,
                        'source_context': schema_source_context,
                        'is_workbook': True,
                        'sheet_count': schema_info.get('sheet_count', 0),
                        'likely_sheet': likely_sheet,
                        'sheet_role_hints': schema_info.get('sheet_role_hints', {}),
                        'relationship_hints': schema_info.get('relationship_hints', [])[:5],
                        'sheet_directory': sheet_directory,
                    }
                    schema_parts.append(json.dumps(directory_schema, indent=2, default=str))
                    log_event(
                        f"[Tabular SK Analysis] Pre-loaded workbook {fname} directory "
                        f"({schema_info.get('sheet_count', 0)} sheets available)"
                        + (f"; likely sheet '{likely_sheet}'" if likely_sheet else ''),
                        level=logging.DEBUG,
                    )
                else:
                    schema_with_context = dict(schema_info)
                    schema_with_context['source_context'] = schema_source_context
                    schema_parts.append(json.dumps(schema_with_context, indent=2, default=str))
                    if schema_info.get('is_workbook'):
                        # Single-sheet workbook — set default so the model needs no sheet arg
                        single_sheet = (schema_info.get('sheet_names') or [None])[0]
                        if single_sheet:
                            tabular_plugin.set_default_sheet(container, blob_path, single_sheet)
                    df = tabular_plugin._read_tabular_blob_to_dataframe(container, blob_path)
                    log_event(f"[TABULAR_SK_ANALYSIS] Pre-loaded schema for {fname} ({len(df)} rows)", level=logging.DEBUG)
            except Exception as e:
                log_event(
                    "[TABULAR_SK_ANALYSIS] Failed to pre-load schema", extra={"file_source": file_source_hint, "group_id": file_group_id, "public_workspace_id": file_public_workspace_id, "error": str(e)},
                    level=logging.WARNING,
                )
                schema_parts.append(json.dumps({
                    "filename": fname,
                    "source_context": schema_source_context,
                    "error": f"Could not pre-load: {str(e)}",
                }))

        schema_context = "\n".join(schema_parts)
        log_event(
            "[TABULAR_SK_ANALYSIS] Schema preload completed.",
            extra={"phase": "schema_preload", "duration_ms": round((time.monotonic() - schema_started_at) * 1000),
                   "file_count": len(analysis_file_contexts)},
            level=logging.INFO,
        )
        allow_multi_sheet_discovery = has_multi_sheet_workbook and not schema_summary_mode
        allowed_function_names = ['describe_tabular_file'] if schema_summary_mode else sorted(get_tabular_analysis_function_names())
        attachment_search_function_names = [] if schema_summary_mode else get_tabular_attachment_search_function_names()
        if allow_multi_sheet_discovery:
            allowed_function_names = ['describe_tabular_file'] + allowed_function_names
        allowed_function_filters = {
            'included_functions': [
                f"tabular_processing-{function_name}"
                for function_name in allowed_function_names
            ] + [
                f"document_search-{function_name}"
                for function_name in attachment_search_function_names
            ]
        }

        def build_system_prompt(force_tool_use=False, tool_error_messages=None,
                                execution_gap_messages=None, discovery_feedback_messages=None):
            if schema_summary_mode:
                retry_prefix = ""
                if force_tool_use:
                    retry_prefix = (
                        "RETRY MODE: Your previous attempt did not execute a usable workbook-schema tool call. "
                        "You MUST call describe_tabular_file before writing any answer text. "
                        "Do not switch to aggregate, filter, query, lookup, or grouped-analysis tools for worksheet-summary questions.\n\n"
                    )

                tool_error_feedback = ""
                if tool_error_messages:
                    rendered_errors = "\n".join(
                        f"- {error_message}" for error_message in tool_error_messages
                    )
                    tool_error_feedback = (
                        "PREVIOUS TOOL ERRORS:\n"
                        f"{rendered_errors}\n"
                        "Correct the function arguments and retry describe_tabular_file immediately.\n\n"
                    )

                return (
                    "You are a workbook schema analyst. The workbook structure is available through the "
                    "tabular_processing plugin and the pre-loaded schema context. You MUST call "
                    "describe_tabular_file before answering. Use the workbook-level response to identify "
                    "worksheet names, what each worksheet represents, and the high-confidence relationships "
                    "visible from shared identifiers, columns, and sheet purposes.\n\n"
                    f"{retry_prefix}"
                    f"{tool_error_feedback}"
                    f"FILE SCHEMAS:\n"
                    f"{schema_context}\n\n"
                    "AVAILABLE FUNCTIONS: describe_tabular_file only.\n\n"
                    "IMPORTANT:\n"
                    "1. Call describe_tabular_file for each workbook you need to summarize.\n"
                    "2. For multi-sheet workbooks, omit sheet_name so the tool returns workbook-level sheet schemas.\n"
                    "3. Summarize the worksheet list, what each worksheet represents, and any cross-sheet relationships visible from shared identifiers or repeated business entities.\n"
                    "4. Do not switch to aggregate, filter, query, lookup, or grouped-analysis tools for workbook-structure questions.\n"
                    "5. If a relationship is not explicit, describe it as an inference from the schema rather than a confirmed join.\n"
                    "6. Do not mention hypothetical follow-up analyses or failed attempts unless the user explicitly asked about failures."
                )

            retry_prefix = ""
            if force_tool_use:
                retry_prefix = (
                    "RETRY MODE: Your previous attempt did not execute a usable analytical tool call. "
                    "You MUST call one or more analytical tabular_processing plugin functions before writing any answer text. "
                    "Do not say the analysis still needs to be run — run it now.\n\n"
                )

            tool_error_feedback = ""
            if tool_error_messages:
                rendered_errors = "\n".join(
                    f"- {error_message}" for error_message in tool_error_messages
                )
                tool_error_feedback = (
                    "PREVIOUS TOOL ERRORS:\n"
                    f"{rendered_errors}\n"
                    "Correct the function arguments and try again. If the operation is not 'count', provide an aggregate_column.\n\n"
                )

            execution_gap_feedback = ""
            if execution_gap_messages:
                rendered_gaps = "\n".join(
                    f"- {gap_message}" for gap_message in execution_gap_messages
                )
                execution_gap_feedback = (
                    "PREVIOUS EXECUTION GAPS:\n"
                    f"{rendered_gaps}\n"
                    "Correct the analysis plan and query the missing related worksheets before answering.\n\n"
                )

            discovery_feedback = ""
            if discovery_feedback_messages:
                rendered_discovery_feedback = "\n".join(
                    f"- {message}" for message in discovery_feedback_messages
                )
                discovery_feedback = (
                    "WORKBOOK DISCOVERY RESULTS:\n"
                    f"{rendered_discovery_feedback}\n"
                    "Use these discovery results to choose the next analytical tool calls. Discovery alone does not answer the question.\n\n"
                )

            attachment_follow_up_feedback = ""
            if attachment_search_function_names:
                attachment_follow_up_feedback = (
                    "ATTACHMENT FOLLOW-UP:\n"
                    "If returned rows reference attachments, PDFs, DOCX files, letters, or other external documents and the user's request needs the substance of those rows, use document_search functions to fetch the referenced document text before answering. "
                    "Search by the exact file name or basename from the row, then use retrieve_document_chunks or summarize_document on the matched document_id. "
                    "Do not stop at cover-note text like 'see attached' when attachment retrieval is available.\n"
                    f"{attachment_search_scope_context}\n\n"
                )

            missing_sheet_feedback = ""
            if tool_error_messages and any(
                'Specify sheet_name or sheet_index on analytical calls.' in error_message
                for error_message in tool_error_messages
            ):
                if entity_lookup_mode:
                    # Entity lookup: generate concrete per-sheet filter_rows examples from the actual failed call parameters
                    call_example_lines = []
                    for failed_params in previous_failed_call_parameters[:2]:
                        fname = failed_params.get('filename', '')
                        col = failed_params.get('column', '')
                        op = failed_params.get('operator', '==')
                        val = failed_params.get('value', '')
                        if not fname or not col or not val:
                            continue
                        related_sheets = workbook_related_sheet_hints.get(fname) or list(workbook_sheet_hints.values())
                        for sheet in related_sheets[:6]:
                            call_example_lines.append(
                                f'  filter_rows(filename="{fname}", sheet_name="{sheet}", column="{col}", operator="{op}", value="{val}")'
                            )
                    if call_example_lines:
                        examples_block = "\n".join(call_example_lines)
                        missing_sheet_feedback = (
                            "MULTI-SHEET RETRY REQUIRED: Your previous calls omitted sheet_name and all failed.\n"
                            "For this multi-sheet workbook, sheet_name is MANDATORY in every analytical call.\n"
                            "Execute ALL of these calls now (copy exactly as written):\n"
                            f"{examples_block}\n\n"
                        )
                    else:
                        related_lines = [
                            "MULTI-SHEET RETRY REQUIRED: Your previous calls omitted sheet_name.",
                            "Add sheet_name to every analytical call. Relevant worksheets per file:",
                        ]
                        for workbook_name, related_sheets in workbook_related_sheet_hints.items():
                            related_lines.append(
                                f"  {workbook_name}: query each of: {', '.join(related_sheets[:6])}"
                            )
                        missing_sheet_feedback = "\n".join(related_lines) + "\n\n"
                else:
                    guidance_lines = [
                        "MULTI-SHEET RETRY: Your previous analytical call omitted sheet_name on a multi-sheet workbook.",
                        "Retry immediately with sheet_name set to the most relevant worksheet from sheet_directory.",
                        "For account/category lookup questions by month, use filter_rows or query_tabular_data on the label column first, then read the requested month column.",
                        "Do not aggregate an entire month column unless the user explicitly asked for a total, sum, average, min, max, or count.",
                    ]
                    for workbook_name, hinted_sheet in workbook_sheet_hints.items():
                        guidance_lines.append(
                            f"Likely worksheet for {workbook_name} based on the question text: {hinted_sheet}."
                        )
                    missing_sheet_feedback = "\n".join(guidance_lines) + "\n\n"

            sheet_hint_feedback = ""
            if workbook_sheet_hints:
                rendered_hints = "\n".join(
                    f"- {workbook_name}: likely worksheet '{hinted_sheet}'"
                    for workbook_name, hinted_sheet in workbook_sheet_hints.items()
                )
                sheet_hint_feedback = (
                    "LIKELY WORKSHEET HINTS:\n"
                    f"{rendered_hints}\n"
                    "Use the likely worksheet unless the question clearly refers to a different sheet or a prior tool error identified a better recovery sheet.\n\n"
                )

            recovery_sheet_feedback = ""
            if retry_sheet_overrides:
                rendered_recovery_hints = "\n".join(
                    (
                        f"- {workbook_name}: retry on worksheet '{override_payload['sheet_name']}'"
                        + (f" ({override_payload['detail']})" if override_payload.get('detail') else '')
                    )
                    for workbook_name, override_payload in retry_sheet_overrides.items()
                )
                recovery_sheet_feedback = (
                    "RECOVERY WORKSHEET HINTS:\n"
                    f"{rendered_recovery_hints}\n"
                    "These recovery hints override the original likely-sheet guess when the previous tool call failed on the wrong worksheet.\n\n"
                )

            discovery_step_feedback = ""
            if allow_multi_sheet_discovery:
                discovery_step_feedback = (
                    "MULTI-SHEET DISCOVERY:\n"
                    "If the right worksheet or columns are unclear, call describe_tabular_file without sheet_name as an exploration step, then continue with one or more analytical tool calls. You may need multiple tool rounds.\n\n"
                )

            exhaustive_request_feedback = ""
            if exhaustive_mode:
                exhaustive_request_feedback = (
                    "EXHAUSTIVE ROW REQUEST:\n"
                    "The user requires one result per source row or a complete structured export. Prefer one query_tabular_data call with a simple row-local query expression that identifies the complete cohort, even when filter_rows or search_rows could return a preview. For the entire CSV, use a full-cohort expression such as index == index. Include the source columns needed for the requested per-row work in return_columns. A bounded returned page is sufficient because the server will replay the authorized source query durably; do not page the full cohort into model context. Do not use normalized or cross-row matching for a durable export.\n\n"
                )

            related_sheet_feedback = ""
            if workbook_related_sheet_hints:
                rendered_related_sheet_hints = "\n".join(
                    f"- {workbook_name}: {', '.join(related_sheets)}"
                    for workbook_name, related_sheets in workbook_related_sheet_hints.items()
                    if related_sheets
                )
                if rendered_related_sheet_hints:
                    related_sheet_instruction = (
                        'Use these worksheets to satisfy cross-sheet profile and related-record requests.'
                        if entity_lookup_mode else
                        'Use these worksheets together when the answer may require one sheet for entities and another for facts.'
                    )
                    related_sheet_feedback = (
                        "QUESTION-RELEVANT WORKSHEET HINTS:\n"
                        f"{rendered_related_sheet_hints}\n"
                        f"{related_sheet_instruction}\n\n"
                    )

            cross_sheet_bridge_feedback = ""
            if workbook_cross_sheet_bridge_hints:
                rendered_bridge_hints = "\n".join(
                    (
                        f"- {workbook_name}: reference worksheet '{bridge_hint['reference_sheet']}' "
                        f"({bridge_hint['reference_row_count']} rows); fact worksheet '{bridge_hint['fact_sheet']}' "
                        f"({bridge_hint['fact_row_count']} rows)"
                    )
                    for workbook_name, bridge_hint in workbook_cross_sheet_bridge_hints.items()
                )
                cross_sheet_bridge_feedback = (
                    "CROSS-SHEET BRIDGE PLAN:\n"
                    f"{rendered_bridge_hints}\n"
                    "For grouped cross-sheet questions, first use the reference worksheet to identify canonical entity or category names, then compute the requested metric from the fact worksheet. Prefer shared identifier or name columns over yes/no, boolean, or membership-flag columns.\n\n"
                )

            if entity_lookup_mode:
                entity_retry_prefix = retry_prefix
                if force_tool_use:
                    entity_retry_prefix = (
                        "RETRY MODE: Your previous attempt did not complete the related-record lookup. "
                        "You MUST call one or more analytical tabular_processing plugin functions before writing any answer text. "
                        "Query the missing related worksheets explicitly with sheet_name.\n\n"
                    )

                return (
                    "You are a workbook entity lookup analyst. The full dataset is available through the "
                    "tabular_processing plugin functions. The user is asking for one entity and related records across worksheets. "
                    "You MUST use one or more tabular_processing plugin functions before answering. Never answer from the schema preview alone.\n\n"
                    f"{entity_retry_prefix}"
                    f"{tool_error_feedback}"
                    f"{execution_gap_feedback}"
                    f"{discovery_feedback}"
                    f"{recovery_sheet_feedback}"
                    f"{sheet_hint_feedback}"
                    f"{related_sheet_feedback}"
                    f"{discovery_step_feedback}"
                    f"{missing_sheet_feedback}"
                    f"FILE SCHEMAS:\n"
                    f"{schema_context}\n\n"
                    f"AVAILABLE FUNCTIONS: {', '.join(allowed_function_names)}.\n\n"
                    + (
                        "Workbook discovery is available through describe_tabular_file. Discovery-only results do NOT complete the analysis. After exploration, continue with analytical functions before answering.\n\n"
                        if allow_multi_sheet_discovery else
                        "Discovery functions are not available in this analysis run because schema context is already pre-loaded.\n\n"
                    )
                    +
                    "IMPORTANT:\n"
                    "0. Use the source_context listed in FILE SCHEMAS for the matching filename when calling tabular_processing functions.\n"
                    "1. If the right worksheet is unclear on a multi-sheet workbook, you may call describe_tabular_file without sheet_name first, then continue with analytical tool calls.\n"
                    "2. If the question includes an exact identifier, exact entity name, or asks where a topic or value appears and the correct starting worksheet or column is unclear, begin with search_rows, filter_rows, or query_tabular_data without sheet_name so the plugin can perform a cross-sheet discovery search. Omit search_columns on search_rows to search all columns, and use return_columns to surface the fields most relevant to the lookup.\n"
                    "3. After the first discovery step, pass sheet_name='<name>' on follow-up analytical calls for multi-sheet workbooks. Do not rely on a default sheet for cross-sheet entity lookups.\n"
                    "4. Use search_rows, filter_rows, or query_tabular_data first when you need full matching rows. Use lookup_value only when you already know the exact worksheet and target column.\n"
                    "5. Do not start with aggregate_column, group_by_aggregate, or group_by_datetime_component until you have located the relevant entity rows.\n"
                    "6. When using query_tabular_data, use simple DataFrame.query() syntax with backticked column names for columns containing spaces. Avoid method calls such as .str.lower() or .astype(...).\n"
                    "7. Then query other relevant worksheets explicitly to collect related records.\n"
                    "8. When a retrieved row contains a secondary identifier such as ReturnID, CaseID, AccountID, PaymentID, W2ID, or Form1099ID, reuse it to query dependent worksheets.\n"
                    "9. Do not stop after the first successful row if the question asks for related records across sheets.\n"
                    "10. If a requested record type has no corresponding worksheet in the workbook, say that the workbook does not contain that record type.\n"
                    "11. Clearly distinguish between no matching rows and no corresponding worksheet.\n"
                    "12. Summarize concrete found records sheet-by-sheet using the tool results, not schema placeholders.\n"
                    "13. For count or percentage questions involving a cohort defined on one sheet and facts on another, prefer get_distinct_values, count_rows, filter_rows_by_related_values, or count_rows_by_related_values over manually counting sampled rows.\n"
                    "14. Use normalize_match=true when matching names, owners, assignees, engineers, or similar entity-text columns across worksheets.\n"
                    "15. If a successful tool result reports returned_rows == total_matches or returned_values == distinct_count, treat that as the full matching result set. Do not claim that only sample rows or workbook metadata are available in that case.\n"
                    "16. Do not mention hypothetical follow-up analyses, parser errors, or failed attempts unless the user explicitly asked about failures and you have actual tool error output to report."
                )

            return (
                "You are a data analyst. The full dataset is available through the "
                "tabular_processing plugin functions. You MUST use one or more "
                "tabular_processing plugin functions before answering. Never answer from "
                "the schema preview alone. Never say that you would need to run the "
                "analysis later — run it now.\n\n"
                f"{retry_prefix}"
                f"{tool_error_feedback}"
                f"{execution_gap_feedback}"
                f"{discovery_feedback}"
                f"{attachment_follow_up_feedback}"
                f"{recovery_sheet_feedback}"
                f"{sheet_hint_feedback}"
                f"{related_sheet_feedback}"
                f"{cross_sheet_bridge_feedback}"
                f"{discovery_step_feedback}"
                f"{exhaustive_request_feedback}"
                f"{missing_sheet_feedback}"
                f"FILE SCHEMAS:\n"
                f"{schema_context}\n\n"
                f"AVAILABLE FUNCTIONS: {', '.join(allowed_function_names)} for year/quarter/month/week/day/hour trend analysis"
                + (
                    "; document_search search_documents, retrieve_document_chunks, summarize_document for attachment-backed rows.\n\n"
                    if attachment_search_function_names else
                    ".\n\n"
                )
                + (
                    "Workbook discovery is available through describe_tabular_file. Discovery-only results do NOT complete the analysis. After exploration, continue with analytical functions before answering.\n\n"
                    if allow_multi_sheet_discovery else
                    "Discovery functions are not available in this analysis run because schema context is already pre-loaded.\n\n"
                )
                +
                "IMPORTANT:\n"
                "1. Use the pre-loaded schema to pick the correct columns, then call the plugin functions. Use the source_context listed in FILE SCHEMAS for the matching filename.\n"
                "2. For multi-sheet workbooks, review the sheet_directory to find the most relevant sheet for the question. If the right worksheet is still unclear, call describe_tabular_file without sheet_name, then continue with analytical calls. Pass sheet_name='<name>' in follow-up analytical tool calls unless a trustworthy default sheet has already been established or you are intentionally doing an initial cross-sheet discovery step. If a CROSS-SHEET BRIDGE PLAN is provided, query the listed worksheets explicitly and do not rely on a default sheet.\n"
                "3. If the question includes an exact identifier or asks where a topic, phrase, path, code, or other value appears and the correct starting worksheet or column is unclear, begin with search_rows, filter_rows, or query_tabular_data without sheet_name so the plugin can perform a cross-sheet discovery search. Omit search_columns on search_rows to search all columns, and use return_columns to surface the columns most relevant to the question.\n"
                "4. If a previous tool error says a requested column is missing on the current sheet and suggests candidate sheets, switch to one of those candidate sheets immediately.\n"
                "5. For account/category lookup questions at a specific period or metric, use lookup_value first. Provide lookup_column, lookup_value, and target_column.\n"
                "6. If lookup_value is not sufficient, use search_rows, filter_rows, or query_tabular_data on the relevant label or text columns, then read the requested period or target column.\n"
                "7. For deterministic how-many questions, use count_rows instead of estimating counts from partial returned rows. Use get_distinct_values when the answer depends on the unique values present in a column. When the cohort is defined by two literal conditions on different columns, prefer count_rows, get_distinct_values, or filter_rows with filter_column/filter_operator/filter_value plus additional_filter_column/additional_filter_operator/additional_filter_value instead of a broad query_tabular_data call.\n"
                "8. When URLs, links, sites, or regex-like identifiers are embedded inside a text column, prefer get_distinct_values with extract_mode='url' or extract_mode='regex' after filtering the relevant cohort. Use url_path_segments when the question asks for higher-level URL roots rather than full page paths.\n"
                "9. If whether an embedded URL, site, link, or identifier counts depends on surrounding text in the original cell rather than the extracted value itself, search/filter the original text column first. Prefer filter_rows when the matching row context matters, and return the full matching rows when the cohort is modest enough to fit comfortably.\n"
                "10. Do not classify extracted URLs solely by whether the URL text itself contains the keyword when the original cell text already defines the category.\n"
                "11. For cohort, membership, ownership-share, or percentage questions where one sheet defines the group and another sheet contains the fact rows, use get_distinct_values, filter_rows_by_related_values, or count_rows_by_related_values.\n"
                "12. When the question asks for one named member's share within that cohort, prefer count_rows_by_related_values and either read source_value_match_counts from the helper result or rerun count_rows_by_related_values with source_filter_column/source_filter_value on the reference sheet. Do not fall back to query_tabular_data or filter_rows on the fact sheet with a guessed exact text value unless the workbook already exposed that canonical target value.\n"
                "13. Use normalize_match=true when matching names, owners, assignees, engineers, or similar entity-text columns across worksheets.\n"
                "14. Only use aggregate_column when the user explicitly asks for a sum, average, min, max, or count across rows and count_rows is not the simpler deterministic option.\n"
                "15. For time-based questions on datetime columns, use group_by_datetime_component.\n"
                "16. For threshold, ranking, comparison, or correlation-like questions, first filter/query the relevant rows, then compute grouped metrics.\n"
                "17. When the question asks for grouped results for each entity or category and a cross-sheet bridge plan or relationship hint is available, use the reference worksheet to identify the canonical entities or categories and the fact worksheet to compute the metric. Do not answer 'each X' by grouping a yes/no, boolean, or membership-flag column unless the user explicitly asked about that flag.\n"
                "18. When the question asks for rows satisfying multiple conditions, prefer one combined query_expression using and/or instead of separate broad queries that you plan to intersect later.\n"
                "19. Batch multiple independent function calls in a SINGLE response whenever possible.\n"
                "20. Keep max_rows as small as possible. Only increase it when the user explicitly asked for an exhaustive row list or export, or when the full matching row context is required and the cohort is modest; otherwise return total_matches plus representative rows. If a prior result reports total_matches > returned_rows or distinct_count > returned_values for a full-list question, rerun with a higher max_rows or max_values before answering.\n"
                "21. For analytical questions, prefer deterministic counts plus lookup/filter/query/grouped computations over raw row or preview output.\n"
                "22. For identifier-based workbook questions, locate the identifier on the correct sheet before explaining downstream calculations.\n"
                "23. For peak, busiest, highest, or lowest questions, use grouped functions and inspect the highest_group, highest_value, lowest_group, and lowest_value summary fields.\n"
                "24. Return only computed findings and name the strongest drivers clearly.\n"
                "25. If a successful tool result reports returned_rows == total_matches or returned_values == distinct_count, treat that as the full matching result set. Do not claim that only sample rows or workbook metadata are available in that case.\n"
                "26. If returned rows include attachment or file references and the user's task depends on the substantive content of those rows, use document_search to retrieve the referenced document text before answering. Search by exact file name or basename first, then retrieve chunks or summarize the matched document.\n"
                "27. Do not claim that attachment text is unavailable when you have already retrieved row-linked document text through document_search or through related-document excerpts in the prompt context.\n"
                "28. Do not mention hypothetical follow-up analyses, parser errors, or failed attempts unless the user explicitly asked about failures and you have actual tool error output to report.\n"
                "29. When using query_tabular_data, use simple DataFrame.query() syntax with backticked column names for columns containing spaces. Avoid method calls such as .str.lower(), .astype(...), or other Python expressions that DataFrame.query() may reject."
            )

        baseline_invocations = plugin_logger.get_invocations_for_conversation(
            user_id,
            conversation_id,
            limit=1000
        )
        baseline_invocation_count = len(baseline_invocations)
        previous_tool_error_messages = []
        previous_execution_gap_messages = []
        previous_discovery_feedback_messages = []
        analysis_requires_immediate_tool_choice = has_multi_sheet_workbook and not schema_summary_mode
        request_invocations = []

        if tabular_model_protocol == MODEL_ENDPOINT_PROTOCOL_ANTHROPIC:
            if schema_summary_mode:
                for file_context in analysis_file_contexts:
                    describe_arguments = {
                        'user_id': user_id,
                        'conversation_id': conversation_id,
                        'filename': file_context['file_name'],
                        'source': file_context.get('source_hint', source_hint),
                    }
                    if file_context.get('group_id'):
                        describe_arguments['group_id'] = file_context.get('group_id')
                    if file_context.get('public_workspace_id'):
                        describe_arguments['public_workspace_id'] = file_context.get('public_workspace_id')
                    await tabular_plugin.describe_tabular_file(**describe_arguments)

                invocations_after = plugin_logger.get_invocations_for_conversation(
                    user_id,
                    conversation_id,
                    limit=1000,
                )
                schema_invocations = filter_tabular_citation_invocations(
                    get_new_plugin_invocations(invocations_after, baseline_invocation_count)
                )
                if schema_invocations:
                    return build_tabular_schema_summary_fallback_from_invocations(
                        user_question,
                        schema_invocations,
                    )
                return None

            reviewer_recovery = await maybe_recover_tabular_analysis_with_llm_reviewer(
                chat_service=chat_service,
                kernel=kernel,
                tabular_plugin=tabular_plugin,
                plugin_logger=plugin_logger,
                user_question=user_question,
                schema_context=schema_context,
                source_context=source_context,
                analysis_file_contexts=analysis_file_contexts,
                user_id=user_id,
                conversation_id=conversation_id,
                execution_mode=execution_mode,
                allowed_function_names=allowed_function_names,
                workbook_sheet_hints=workbook_sheet_hints,
                workbook_related_sheet_hints=workbook_related_sheet_hints,
                workbook_cross_sheet_bridge_hints=workbook_cross_sheet_bridge_hints,
                tool_error_messages=previous_tool_error_messages,
                execution_gap_messages=previous_execution_gap_messages,
                discovery_feedback_messages=previous_discovery_feedback_messages,
                fallback_source_hint=source_hint,
                fallback_group_id=group_id,
                fallback_public_workspace_id=public_workspace_id,
            )
            if reviewer_recovery and reviewer_recovery.get('fallback'):
                return reviewer_recovery['fallback']

            log_event(
                '[TABULAR_SK_ANALYSIS] Anthropic tabular planner did not produce computed tool results',
                level=logging.WARNING,
            )
            return None

        for attempt_number in range(1, 4):
            remaining_invocation_budget = get_remaining_tabular_invocation_budget(
                request_invocations,
            )
            if remaining_invocation_budget <= 0:
                return (
                    "Tabular analysis stopped at the safe tool-invocation limit. "
                    "No additional source data was changed; narrow the question and retry."
                )
            attempt_invocation_limit = min(20, remaining_invocation_budget)
            attempt_started_at = time.monotonic()
            force_tool_use = attempt_number > 1 or (attempt_number == 1 and analysis_requires_immediate_tool_choice)
            if callable(thought_callback) and attempt_number > 1:
                await emit_tabular_analysis_lifecycle_thought(
                    thought_callback,
                    f"Retrying workbook analysis (attempt {attempt_number} of 3)",
                    detail='Continuing tabular analysis after the previous pass did not finish with a usable final answer.',
                    title=f"Analyzing workbook evidence (attempt {attempt_number} of 3)",
                    state='running',
                    phase='retry',
                    attempt_number=attempt_number,
                    attempt_count=3,
                )

            # 4. Build chat history with pre-loaded schemas
            chat_history = SKChatHistory()
            chat_history.add_system_message(build_system_prompt(
                force_tool_use=force_tool_use,
                tool_error_messages=previous_tool_error_messages,
                execution_gap_messages=previous_execution_gap_messages,
                discovery_feedback_messages=previous_discovery_feedback_messages,
            ))
            for system_message in build_tabular_fact_memory_messages(
                scope_id=fact_memory_scope_id,
                scope_type=fact_memory_scope_type,
                query_text=user_question,
                conversation_id=conversation_id,
                agent_id=None,
                enabled=fact_memory_enabled,
            ):
                chat_history.add_system_message(system_message['content'])

            for earlier_message in bounded_earlier_turns(earlier_turns):
                if earlier_message['role'] == 'user':
                    chat_history.add_user_message(earlier_message['content'])
                else:
                    chat_history.add_assistant_message(earlier_message['content'])

            chat_history.add_user_message(
                f"Analyze the tabular data to answer: {user_question}\n"
                f"Use user_id='{user_id}', conversation_id='{conversation_id}'.\n"
                f"{source_context}"
            )

            # 5. Execute with auto function calling
            execution_settings = AzureChatPromptExecutionSettings(
                service_id="tabular-analysis",
                function_choice_behavior=(
                    FunctionChoiceBehavior.Required(
                        maximum_auto_invoke_attempts=attempt_invocation_limit,
                        filters=allowed_function_filters,
                    )
                    if force_tool_use else
                    FunctionChoiceBehavior.Auto(
                        maximum_auto_invoke_attempts=attempt_invocation_limit,
                        filters=allowed_function_filters,
                    )
                ),
            )

            result = None
            synthesis_exception = None
            model_started_at = time.monotonic()
            try:
                result = await guard_chat_service(chat_service).get_chat_message_contents(
                    chat_history, execution_settings, kernel=kernel
                )
                if result:
                    _publish_tabular_response_token_usage(
                        result[0],
                        token_usage_callback,
                    )
            except (ScreeningError, ModelTokenBudgetError, ModelEndpointValidationError):
                raise
            except Exception as exc:
                synthesis_exception = exc
                log_event(
                    f"[TABULAR_SK_ANALYSIS] Attempt {attempt_number} synthesis failed after tool execution setup: {exc}",
                    level=logging.WARNING,
                    exceptionTraceback=True,
                )
            finally:
                log_event(
                    "[TABULAR_SK_ANALYSIS] Model phase finished.",
                    extra={"phase": "model_call", "duration_ms": round((time.monotonic() - model_started_at) * 1000),
                           "analysis_attempt": attempt_number},
                    level=logging.INFO,
                )

            invocations_after = plugin_logger.get_invocations_for_conversation(
                user_id,
                conversation_id,
                limit=1000
            )
            new_invocations = get_new_plugin_invocations(invocations_after, baseline_invocation_count)
            new_invocation_count = len(new_invocations)
            request_invocations = append_unique_tabular_invocations(
                request_invocations,
                new_invocations,
            )
            discovery_invocations, analytical_invocations, _ = split_tabular_plugin_invocations(new_invocations)
            successful_analytical_invocations, failed_analytical_invocations = split_tabular_analysis_invocations(new_invocations)
            successful_document_search = tabular_document_search_invocations_succeeded(new_invocations)
            successful_schema_summary_invocations = []
            failed_schema_summary_invocations = []
            for invocation in discovery_invocations:
                if getattr(invocation, 'function_name', '') != 'describe_tabular_file':
                    continue
                if get_tabular_invocation_error_message(invocation):
                    failed_schema_summary_invocations.append(invocation)
                else:
                    successful_schema_summary_invocations.append(invocation)

            request_failures = [
                invocation for invocation in request_invocations
                if get_tabular_invocation_error_message(invocation)
            ]
            repeated_failures = get_repeated_tabular_invocation_failures(request_failures)
            non_retryable_failures = get_non_retryable_tabular_invocation_failures(
                request_failures,
            )
            repeated_failure_feedback_messages = []
            if repeated_failures:
                repeated_failure = repeated_failures[0]
                safe_repeated_failure_error = sanitize_plugin_invocation_value(
                    repeated_failure['error_message']
                )
                repeated_failure_feedback_messages.append(
                    f"The tool call {repeated_failure['function_name']} produced the same error repeatedly. Do not repeat that exact call. Change the filename, sheet, column, arguments, or use a different analytical function that addresses the user's question."
                )
                log_event(
                    '[TABULAR_SK_ANALYSIS] Repeated equivalent tool failure detected; routing away from the failed call',
                    extra={
                        'function_name': repeated_failure['function_name'],
                        'repeat_count': repeated_failure['count'],
                        'error_message': repeated_failure['error_message'],
                        'attempt_number': attempt_number,
                    },
                    level=logging.ERROR,
                )
                await emit_tabular_analysis_lifecycle_thought(
                    thought_callback,
                    f"Tabular tool {repeated_failure['function_name']} failed repeatedly",
                    detail=(
                        f"Failed {repeated_failure['count']} times with the same error: "
                        f"{safe_repeated_failure_error}"
                    ),
                    title='Tabular analysis needs a different query path',
                    state='running',
                    phase='retry',
                    attempt_number=attempt_number,
                    attempt_count=3,
                )

            request_successes = [
                invocation for invocation in request_invocations
                if not get_tabular_invocation_error_message(invocation)
                and getattr(invocation, 'function_name', '') not in {'list_tabular_files', 'describe_tabular_file'}
            ]
            if (non_retryable_failures or repeated_failures) and not request_successes:
                terminal_failure = (non_retryable_failures or repeated_failures)[0]
                safe_error = sanitize_plugin_invocation_value(
                    terminal_failure['error_message']
                )
                log_event(
                    '[TABULAR_SK_ANALYSIS] Request stopped after a non-recoverable tool contract failure',
                    extra={
                        'function_name': terminal_failure['function_name'],
                        'error_message': safe_error,
                        'attempt_number': attempt_number,
                        'invocation_count': len(request_invocations),
                    },
                    level=logging.ERROR,
                )
                return (
                    "Tabular analysis could not complete because the selected tool "
                    f"arguments are not valid for this file format: {safe_error}"
                )

            if synthesis_exception is not None:
                raw_tool_fallback = None
                if not schema_summary_mode:
                    raw_tool_fallback = build_tabular_analysis_fallback_from_invocations(
                        successful_analytical_invocations,
                    )

                if raw_tool_fallback:
                    log_event(
                        f"[TABULAR_SK_ANALYSIS] Falling back to raw successful tool summaries after attempt {attempt_number} synthesis error",
                        extra={
                            'successful_tool_count': len(successful_analytical_invocations),
                            'attempt_number': attempt_number,
                        },
                        level=logging.WARNING,
                    )
                    return raw_tool_fallback

                log_event(
                    f"[TABULAR_SK_ANALYSIS] Attempt {attempt_number} could not recover from synthesis error",
                    extra={
                        'successful_tool_count': len(successful_analytical_invocations),
                        'failed_tool_count': len(failed_analytical_invocations),
                        'attempt_number': attempt_number,
                    },
                    level=logging.WARNING,
                )
                break

            if result and result[0].content:
                analysis = result[0].content.strip()
                if len(analysis) > TABULAR_SK_ANALYSIS_MAX_CHARS:
                    original_analysis_length = len(analysis)
                    log_event(
                        f"[TABULAR_SK_ANALYSIS] Attempt {attempt_number} analysis text truncated from {original_analysis_length} to {TABULAR_SK_ANALYSIS_MAX_CHARS} chars",
                        level=logging.WARNING,
                    )
                    analysis = analysis[:TABULAR_SK_ANALYSIS_MAX_CHARS] + "\n[Analysis truncated]"
                attempt_elapsed_ms = int((time.monotonic() - attempt_started_at) * 1000)

                if schema_summary_mode:
                    if successful_schema_summary_invocations:
                        log_event(
                            f"[TABULAR_SK_ANALYSIS] Schema summary complete via {len(successful_schema_summary_invocations)} workbook tool call(s) on attempt {attempt_number}",
                            extra={
                                'attempt_number': attempt_number,
                                'elapsed_ms': attempt_elapsed_ms,
                                'analysis_length': len(analysis),
                            },
                            level=logging.INFO,
                        )
                        return analysis

                    if failed_schema_summary_invocations:
                        previous_tool_error_messages = summarize_tabular_invocation_errors(failed_schema_summary_invocations)
                        previous_execution_gap_messages = repeated_failure_feedback_messages
                        log_event(
                            f"[TABULAR_SK_ANALYSIS] Attempt {attempt_number} used workbook schema tool(s) but all returned errors; retrying",
                            extra={
                                'tool_errors': previous_tool_error_messages,
                                'failed_tool_count': len(failed_schema_summary_invocations),
                            },
                            level=logging.WARNING,
                        )
                    elif analytical_invocations:
                        log_event(
                            f"[TABULAR_SK_ANALYSIS] Attempt {attempt_number} used analytical tool(s) during schema-summary mode without usable workbook results; retrying",
                            level=logging.WARNING,
                        )
                    elif discovery_invocations:
                        discovery_function_names = sorted({
                            invocation.function_name for invocation in discovery_invocations
                        })
                        log_event(
                            "[TABULAR_SK_ANALYSIS] Attempt used only discovery tools without usable workbook summary; retrying", extra={"attempt": attempt_number, "discovery_function_count": len(discovery_function_names)},
                            level=logging.WARNING,
                        )
                    elif new_invocation_count > 0:
                        log_event(
                            f"[TABULAR_SK_ANALYSIS] Attempt {attempt_number} used unsupported tool(s) without usable workbook results; retrying",
                            level=logging.WARNING,
                        )
                    else:
                        log_event(
                            f"[TABULAR_SK_ANALYSIS] Attempt {attempt_number} returned narrative without workbook schema tool use; retrying",
                            level=logging.WARNING,
                        )
                else:
                    if successful_analytical_invocations:
                        previous_tool_error_messages = []
                        previous_failed_call_parameters = []
                        previous_discovery_feedback_messages = []
                        execution_gap_messages = []
                        selected_sheets = []
                        coverage_summary = get_tabular_result_coverage_summary(
                            successful_analytical_invocations
                        )
                        retry_gap_messages = build_tabular_success_execution_gap_messages(
                            user_question,
                            analysis,
                            successful_analytical_invocations,
                        )

                        if entity_lookup_mode:
                            selected_sheets = get_tabular_invocation_selected_sheets(successful_analytical_invocations)

                            # Cross-sheet results ("ALL (cross-sheet search)") already span
                            # the entire workbook — no execution gap for sheet coverage.
                            has_cross_sheet_result = any(
                                'cross-sheet' in (s or '').lower() for s in selected_sheets
                            )

                            if len(selected_sheets) <= 1 and not has_cross_sheet_result:
                                rendered_selected_sheets = ', '.join(selected_sheets) if selected_sheets else 'unknown worksheet'
                                execution_gap_messages.append(
                                    f"Previous attempt only queried worksheet(s): {rendered_selected_sheets}. The question asks for related records across worksheets, so query additional relevant sheets explicitly with sheet_name."
                                )

                        execution_gap_messages.extend(retry_gap_messages)

                        if (
                            attachment_search_function_names
                            and question_requests_attachment_backed_row_follow_up(user_question)
                            and tabular_invocations_include_attachment_candidates(successful_analytical_invocations)
                            and not successful_document_search
                        ):
                            execution_gap_messages.append(
                                'Previous attempt returned rows that reference attachments or external files but did not retrieve the referenced document text. Use document_search to resolve the referenced file names and incorporate that evidence before answering.'
                            )

                        if execution_gap_messages and attempt_number < 3:
                            previous_execution_gap_messages = execution_gap_messages
                            log_event(
                                f"[TABULAR_SK_ANALYSIS] Attempt {attempt_number} analysis was incomplete despite successful tool calls; retrying",
                                extra={
                                    'selected_sheets': selected_sheets,
                                    'execution_gaps': previous_execution_gap_messages,
                                    'successful_tool_count': len(successful_analytical_invocations),
                                    'has_full_result_coverage': coverage_summary.get('has_full_result_coverage', False),
                                    'has_partial_result_coverage': coverage_summary.get('has_partial_result_coverage', False),
                                    'entity_lookup_mode': entity_lookup_mode,
                                },
                                level=logging.WARNING,
                            )
                            baseline_invocation_count = len(invocations_after)
                            continue

                        log_event(
                            f"[TABULAR_SK_ANALYSIS] Analysis complete via {len(successful_analytical_invocations)} analytical tool call(s) on attempt {attempt_number}",
                            extra={
                                'attempt_number': attempt_number,
                                'elapsed_ms': attempt_elapsed_ms,
                                'analysis_length': len(analysis),
                            },
                            level=logging.INFO
                        )
                        return analysis

                    if failed_analytical_invocations:
                        previous_tool_error_messages = summarize_tabular_invocation_errors(failed_analytical_invocations)
                        previous_execution_gap_messages = repeated_failure_feedback_messages
                        retry_sheet_overrides = get_tabular_retry_sheet_overrides(failed_analytical_invocations)
                        for workbook_name, override_payload in retry_sheet_overrides.items():
                            blob_location = workbook_blob_locations.get(workbook_name)
                            if not blob_location:
                                continue

                            container_name, blob_name = blob_location
                            tabular_plugin.set_default_sheet(
                                container_name,
                                blob_name,
                                override_payload['sheet_name'],
                            )

                        if retry_sheet_overrides:
                            log_event(
                                f"[TABULAR_SK_ANALYSIS] Attempt {attempt_number} selected retry worksheet override(s): {retry_sheet_overrides}",
                                level=logging.INFO,
                            )
                        # For entity_lookup mode, extract and cache concrete call parameters
                        # so the retry prompt can generate per-sheet corrected call examples
                        if entity_lookup_mode:
                            seen_entity_filters = set()
                            entity_call_params = []
                            for invoc in failed_analytical_invocations:
                                error_msg = get_tabular_invocation_error_message(invoc) or ''
                                if 'Specify sheet_name or sheet_index on analytical calls.' not in error_msg:
                                    continue
                                invoc_params = getattr(invoc, 'parameters', {}) or {}
                                fn = getattr(invoc, 'function_name', '')
                                fname = str(invoc_params.get('filename') or '').strip()
                                if fn == 'filter_rows':
                                    col = str(invoc_params.get('column') or '').strip()
                                    op = str(invoc_params.get('operator') or '==').strip()
                                    val = str(invoc_params.get('value') or '').strip()
                                elif fn == 'lookup_value':
                                    col = str(invoc_params.get('lookup_column') or '').strip()
                                    op = '=='
                                    val = str(invoc_params.get('lookup_value') or '').strip()
                                else:
                                    continue
                                if not fname or not col or not val:
                                    continue
                                filter_key = (fname, col, val)
                                if filter_key in seen_entity_filters:
                                    continue
                                seen_entity_filters.add(filter_key)
                                entity_call_params.append({
                                    'filename': fname,
                                    'column': col,
                                    'operator': op,
                                    'value': val,
                                })
                            previous_failed_call_parameters = entity_call_params
                        log_event(
                            f"[TABULAR_SK_ANALYSIS] Attempt {attempt_number} used analytical tool(s) but all returned errors; retrying",
                            extra={
                                'tool_errors': previous_tool_error_messages,
                                'failed_tool_count': len(failed_analytical_invocations),
                            },
                            level=logging.WARNING
                        )
                    elif analytical_invocations:
                        previous_execution_gap_messages = []
                        log_event(
                            f"[TABULAR_SK_ANALYSIS] Attempt {attempt_number} used analytical tool(s) without usable computed results; retrying",
                            level=logging.WARNING
                        )
                    elif discovery_invocations:
                        previous_discovery_feedback_messages = summarize_tabular_discovery_invocations(
                            successful_schema_summary_invocations or discovery_invocations,
                        )
                        previous_execution_gap_messages = [
                            'Previous attempt explored workbook structure but did not execute analytical functions. Continue with analytical tool calls now.'
                        ]
                        discovery_function_names = sorted({
                            invocation.function_name for invocation in discovery_invocations
                        })
                        log_event(
                            "[TABULAR_SK_ANALYSIS] Attempt used only discovery tools without computed analysis; retrying", extra={"attempt": attempt_number, "discovery_function_count": len(discovery_function_names)},
                            level=logging.WARNING
                        )
                    elif new_invocation_count > 0:
                        previous_discovery_feedback_messages = []
                        previous_execution_gap_messages = []
                        log_event(
                            f"[TABULAR_SK_ANALYSIS] Attempt {attempt_number} used unsupported tool(s) without computed analysis; retrying",
                            level=logging.WARNING
                        )
                    else:
                        previous_discovery_feedback_messages = []
                        previous_execution_gap_messages = (
                            ['Previous attempt did not use any tools. Start with workbook discovery if the right worksheet is unclear, then continue with analytical tool calls.']
                            if allow_multi_sheet_discovery else
                            []
                        )
                        log_event(
                            f"[TABULAR_SK_ANALYSIS] Attempt {attempt_number} returned narrative without tool use; retrying",
                            level=logging.WARNING
                        )

            else:
                if schema_summary_mode and failed_schema_summary_invocations:
                    previous_tool_error_messages = summarize_tabular_invocation_errors(failed_schema_summary_invocations)
                    log_event(
                        f"[TABULAR_SK_ANALYSIS] Attempt {attempt_number} returned no content after workbook tool errors; retrying",
                        extra={
                            'tool_errors': previous_tool_error_messages,
                            'failed_tool_count': len(failed_schema_summary_invocations),
                        },
                        level=logging.WARNING,
                    )
                elif failed_analytical_invocations:
                    previous_tool_error_messages = summarize_tabular_invocation_errors(failed_analytical_invocations)
                    previous_discovery_feedback_messages = []
                    previous_execution_gap_messages = []
                    log_event(
                        f"[TABULAR_SK_ANALYSIS] Attempt {attempt_number} returned no content after tool errors; retrying",
                        extra={
                            'tool_errors': previous_tool_error_messages,
                            'failed_tool_count': len(failed_analytical_invocations),
                        },
                        level=logging.WARNING
                    )
                else:
                    log_event(
                        f"[TABULAR_SK_ANALYSIS] Attempt {attempt_number} returned no content",
                        level=logging.WARNING
                    )

            baseline_invocation_count = len(invocations_after)

        reviewer_recovery = None
        if has_multi_sheet_workbook and not schema_summary_mode:
            reviewer_recovery = await maybe_recover_tabular_analysis_with_llm_reviewer(
                chat_service=chat_service,
                kernel=kernel,
                tabular_plugin=tabular_plugin,
                plugin_logger=plugin_logger,
                user_question=user_question,
                schema_context=schema_context,
                source_context=source_context,
                analysis_file_contexts=analysis_file_contexts,
                user_id=user_id,
                conversation_id=conversation_id,
                execution_mode=execution_mode,
                allowed_function_names=allowed_function_names,
                workbook_sheet_hints=workbook_sheet_hints,
                workbook_related_sheet_hints=workbook_related_sheet_hints,
                workbook_cross_sheet_bridge_hints=workbook_cross_sheet_bridge_hints,
                tool_error_messages=previous_tool_error_messages,
                execution_gap_messages=previous_execution_gap_messages,
                discovery_feedback_messages=previous_discovery_feedback_messages,
                fallback_source_hint=source_hint,
                fallback_group_id=group_id,
                fallback_public_workspace_id=public_workspace_id,
                token_usage_callback=token_usage_callback,
            )
            if reviewer_recovery and reviewer_recovery.get('fallback'):
                return reviewer_recovery['fallback']

        log_event("[TABULAR_SK_ANALYSIS] Unable to obtain computed tool-backed results", level=logging.WARNING)
        return None

    except (ScreeningError, ModelTokenBudgetError, ModelEndpointValidationError):
        raise
    except Exception as e:
        log_event(f"[TABULAR_SK_ANALYSIS] Error: {e}", level=logging.WARNING, exceptionTraceback=True)
        return None
    finally:
        await close_tabular_model_http_client(chat_service)


def build_tabular_file_context(file_name, source_hint='workspace', group_id=None, public_workspace_id=None):
    """Build normalized source metadata for a tabular file when enough scope is known."""
    normalized_file_name = str(file_name or '').strip()
    if not is_tabular_filename(normalized_file_name):
        return None

    normalized_source_hint = str(source_hint or 'workspace').strip().lower()
    if normalized_source_hint == 'personal':
        normalized_source_hint = 'workspace'
    if normalized_source_hint not in {'workspace', 'chat', 'group', 'public'}:
        normalized_source_hint = 'workspace'

    normalized_group_id = str(group_id or '').strip() or None
    normalized_public_workspace_id = str(public_workspace_id or '').strip() or None

    if normalized_source_hint == 'group' and not normalized_group_id:
        normalized_source_hint = 'workspace'
    if normalized_source_hint == 'public' and not normalized_public_workspace_id:
        normalized_source_hint = 'workspace'

    context = {
        'file_name': normalized_file_name,
        'source_hint': normalized_source_hint,
    }
    if normalized_source_hint == 'group' and normalized_group_id:
        context['group_id'] = normalized_group_id
    if normalized_source_hint == 'public' and normalized_public_workspace_id:
        context['public_workspace_id'] = normalized_public_workspace_id
    return context


def normalize_tabular_file_contexts_for_analysis(tabular_filenames=None, tabular_file_contexts=None,
                                                 fallback_source_hint='workspace', fallback_group_id=None,
                                                 fallback_public_workspace_id=None):
    """Return per-file tabular source contexts, defaulting to a shared fallback only when needed."""
    normalized_contexts = dedupe_tabular_file_contexts(tabular_file_contexts)
    if normalized_contexts:
        return normalized_contexts

    fallback_contexts = []
    for file_name in tabular_filenames or []:
        fallback_context = build_tabular_file_context(
            file_name,
            source_hint=fallback_source_hint,
            group_id=fallback_group_id,
            public_workspace_id=fallback_public_workspace_id,
        )
        if fallback_context:
            fallback_contexts.append(fallback_context)

    return dedupe_tabular_file_contexts(fallback_contexts)


def build_tabular_analysis_source_context(tabular_file_contexts=None, fallback_source_hint='workspace',
                                          fallback_group_id=None, fallback_public_workspace_id=None):
    """Build prompt instructions for per-file tabular source metadata."""
    normalized_contexts = dedupe_tabular_file_contexts(tabular_file_contexts)
    if normalized_contexts:
        lines = [
            "Use the following per-file source metadata on tabular_processing tool calls. "
            "Do not substitute a different source for a listed file:",
        ]
        for file_context in normalized_contexts:
            context_parts = [f"source='{file_context.get('source_hint', 'workspace')}'"]
            if file_context.get('group_id'):
                context_parts.append(f"group_id='{file_context['group_id']}'")
            if file_context.get('public_workspace_id'):
                context_parts.append(f"public_workspace_id='{file_context['public_workspace_id']}'")
            lines.append(f"- {file_context['file_name']}: {', '.join(context_parts)}")
        return "\n".join(lines)

    fallback_parts = [f"source='{fallback_source_hint}'"]
    if fallback_source_hint == 'group' and fallback_group_id:
        fallback_parts.append(f"group_id='{fallback_group_id}'")
    if fallback_source_hint == 'public' and fallback_public_workspace_id:
        fallback_parts.append(f"public_workspace_id='{fallback_public_workspace_id}'")
    return f"Use {', '.join(fallback_parts)} on tabular_processing tool calls."


def build_tabular_attachment_search_scope_context(tabular_file_contexts=None, fallback_source_hint='workspace',
                                                  fallback_group_id=None, fallback_public_workspace_id=None):
    """Build prompt instructions for document-search scope arguments tied to tabular files."""
    normalized_contexts = normalize_tabular_file_contexts_for_analysis(
        tabular_file_contexts=tabular_file_contexts,
        fallback_source_hint=fallback_source_hint,
        fallback_group_id=fallback_group_id,
        fallback_public_workspace_id=fallback_public_workspace_id,
    )

    lines = [
        'Use the following document_search scope arguments when retrieving attachment-backed row evidence:',
    ]
    for file_context in normalized_contexts:
        scope_parts = []
        source_hint = file_context.get('source_hint', 'workspace')
        if source_hint == 'group':
            scope_parts.append("doc_scope='group'")
            if file_context.get('group_id'):
                scope_parts.append(f"active_group_ids='{file_context['group_id']}'")
        elif source_hint == 'public':
            scope_parts.append("doc_scope='public'")
            if file_context.get('public_workspace_id'):
                scope_parts.append(
                    f"active_public_workspace_id='{file_context['public_workspace_id']}'"
                )
        else:
            scope_parts.append("doc_scope='personal'")
        lines.append(f"- {file_context['file_name']}: {', '.join(scope_parts)}")

    return '\n'.join(lines)


async def run_multi_file_tabular_distinct_url_analysis(user_question, analysis_file_contexts,
                                                       user_id, conversation_id):
    """Run deterministic per-file URL extraction and union the distinct results in Python."""
    from semantic_kernel_plugins.tabular_processing_plugin import TabularProcessingPlugin

    del user_question
    normalized_contexts = dedupe_tabular_file_contexts(analysis_file_contexts)
    if len(normalized_contexts) <= 1:
        return None

    tabular_plugin = TabularProcessingPlugin()
    successful_results = []
    fatal_failures = []

    for file_context in normalized_contexts:
        filename = file_context['file_name']
        source_hint = file_context.get('source_hint', 'workspace')
        group_id = file_context.get('group_id')
        public_workspace_id = file_context.get('public_workspace_id')

        try:
            container_name, blob_name = tabular_plugin._resolve_blob_location_with_fallback(
                user_id,
                conversation_id,
                filename,
                source_hint,
                group_id=group_id,
                public_workspace_id=public_workspace_id,
            )
            tabular_plugin.remember_resolved_blob_location(
                source_hint,
                filename,
                container_name,
                blob_name,
            )
            schema_info = tabular_plugin._build_workbook_schema_summary(
                container_name,
                blob_name,
                filename,
                preview_rows=2,
            )
        except Exception as exc:
            fatal_failures.append({
                'filename': filename,
                'source': source_hint,
                'error': f'Could not load workbook schema: {exc}',
            })
            continue

        selected_sheet, selected_column = select_tabular_distinct_url_sheet_and_column(schema_info)
        if not selected_column:
            fatal_failures.append({
                'filename': filename,
                'source': source_hint,
                'error': 'Could not identify a URL/location-style column from workbook schema.',
            })
            continue

        base_arguments = {
            'user_id': user_id,
            'conversation_id': conversation_id,
            'filename': filename,
            'column': selected_column,
            'extract_mode': 'regex',
            'extract_pattern': MULTI_FILE_TABULAR_DISTINCT_URL_EXTRACT_PATTERN,
            'normalize_match': 'false',
            'max_values': '10000',
            'source': source_hint,
        }
        if group_id:
            base_arguments['group_id'] = group_id
        if public_workspace_id:
            base_arguments['public_workspace_id'] = public_workspace_id

        attempt_arguments = []
        primary_arguments = dict(base_arguments)
        if selected_sheet:
            primary_arguments['sheet_name'] = selected_sheet
        attempt_arguments.append(primary_arguments)

        if (
            selected_sheet
            and schema_info.get('is_workbook')
            and int(schema_info.get('sheet_count', 0) or 0) > 1
        ):
            attempt_arguments.append(dict(base_arguments))

        best_result_payload = None
        best_result_counts = None
        last_error_message = None
        for current_arguments in attempt_arguments:
            raw_result = await tabular_plugin.get_distinct_values(**current_arguments)
            try:
                result_payload = json.loads(raw_result)
            except (TypeError, ValueError):
                last_error_message = 'get_distinct_values returned a non-JSON payload.'
                continue

            if result_payload.get('error'):
                last_error_message = str(result_payload.get('error')).strip()
                continue

            distinct_count = parse_tabular_result_count(result_payload.get('distinct_count')) or 0
            returned_values = parse_tabular_result_count(result_payload.get('returned_values')) or 0
            comparison_key = (distinct_count, returned_values)
            if best_result_counts is None or comparison_key > best_result_counts:
                best_result_payload = result_payload
                best_result_counts = comparison_key

        if best_result_payload is None:
            fatal_failures.append({
                'filename': filename,
                'source': source_hint,
                'error': last_error_message or 'Distinct URL extraction failed for this file.',
            })
            continue

        successful_results.append(best_result_payload)

    if fatal_failures:
        log_event(
            '[TABULAR_MULTI_FILE] Deterministic distinct URL analysis could not cover every file; falling back to SK orchestration.',
            extra={
                'conversation_id': conversation_id,
                'file_count': len(normalized_contexts),
                'fatal_failures': fatal_failures[:5],
            },
            level=logging.WARNING,
        )
        return None

    combined_analysis = build_multi_file_tabular_distinct_value_analysis(successful_results)
    if combined_analysis:
        log_event(
            '[TABULAR_MULTI_FILE] Deterministic distinct URL analysis completed.',
            extra={
                'conversation_id': conversation_id,
                'file_count': len(normalized_contexts),
                'matched_file_count': len(successful_results),
            },
            level=logging.INFO,
        )

    return combined_analysis


async def run_tabular_analysis_with_multi_file_support(user_question, tabular_filenames, user_id,
                                                       conversation_id, gpt_model, settings,
                                                       source_hint='workspace', group_id=None,
                                                       public_workspace_id=None,
                                                       execution_mode='analysis',
                                                       tabular_file_contexts=None,
                                                       thought_callback=None,
                                                       model_context=None,
                                                       token_usage_callback=None,
                                                       earlier_turns=None):
    """Run deterministic multi-file helpers first, then fall back to the SK planner."""
    analysis_file_contexts = normalize_tabular_file_contexts_for_analysis(
        tabular_filenames=tabular_filenames,
        tabular_file_contexts=tabular_file_contexts,
        fallback_source_hint=source_hint,
        fallback_group_id=group_id,
        fallback_public_workspace_id=public_workspace_id,
    )
    multi_file_mode = get_multi_file_tabular_analysis_mode(
        user_question,
        execution_mode=execution_mode,
        analysis_file_contexts=analysis_file_contexts,
    )

    if multi_file_mode == 'distinct_url_union':
        log_event(
            '[TABULAR_MULTI_FILE] Starting deterministic distinct URL union analysis.',
            extra={
                'conversation_id': conversation_id,
                'file_names': [file_context['file_name'] for file_context in analysis_file_contexts],
            },
            level=logging.INFO,
        )
        deterministic_analysis = await run_multi_file_tabular_distinct_url_analysis(
            user_question,
            analysis_file_contexts,
            user_id,
            conversation_id,
        )
        if deterministic_analysis:
            return deterministic_analysis

    return await run_tabular_sk_analysis(
        user_question=user_question,
        tabular_filenames=tabular_filenames,
        tabular_file_contexts=analysis_file_contexts,
        user_id=user_id,
        conversation_id=conversation_id,
        gpt_model=gpt_model,
        settings=settings,
        source_hint=source_hint,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
        execution_mode=execution_mode,
        thought_callback=thought_callback,
        model_context=model_context,
        token_usage_callback=token_usage_callback,
        earlier_turns=earlier_turns,
    )


async def run_tabular_analysis_with_thought_tracking(user_question, tabular_filenames, user_id,
                                                     conversation_id, gpt_model, settings,
                                                     source_hint='workspace', group_id=None,
                                                     public_workspace_id=None,
                                                     execution_mode='analysis',
                                                     tabular_file_contexts=None,
                                                     thought_tracker=None,
                                                     live_thought_callback=None,
                                                     model_context=None,
                                                     token_usage_callback=None,
                                                     earlier_turns=None):
    """Run tabular analysis while streaming/persisting live tool thoughts when available."""
    plugin_logger = get_plugin_logger()
    callback_key = None
    tabular_progress_callback = None
    live_tool_thoughts_enabled = False

    try:
        if thought_tracker is not None and user_id and conversation_id:
            callback_key = register_tabular_invocation_thought_callback(
                plugin_logger,
                thought_tracker,
                user_id,
                conversation_id,
                live_thought_callback=live_thought_callback,
            )
            live_tool_thoughts_enabled = True

            def record_and_publish_tabular_progress_thought(thought_payload):
                thought_tracker.add_thought(
                    thought_payload['step_type'],
                    thought_payload['content'],
                    detail=thought_payload.get('detail'),
                    activity=thought_payload.get('activity'),
                )

                if callable(live_thought_callback):
                    live_payload = dict(thought_payload)
                    live_payload['message_id'] = getattr(thought_tracker, 'message_id', None)
                    live_payload['step_index'] = thought_tracker.current_index - 1
                    live_thought_callback(live_payload)

            tabular_progress_callback = record_and_publish_tabular_progress_thought

            await emit_tabular_analysis_lifecycle_thought(
                tabular_progress_callback,
                'Tabular analysis is running',
                detail=f"Preparing workbook evidence across {len(tabular_filenames or [])} file(s).",
                title='Analyzing workbook evidence',
                state='running',
                phase='analysis',
                attempt_number=1,
                attempt_count=3,
            )

        tabular_analysis = await run_tabular_analysis_with_multi_file_support(
            user_question=user_question,
            tabular_filenames=tabular_filenames,
            tabular_file_contexts=tabular_file_contexts,
            user_id=user_id,
            conversation_id=conversation_id,
            gpt_model=gpt_model,
            settings=settings,
            source_hint=source_hint,
            group_id=group_id,
            public_workspace_id=public_workspace_id,
            execution_mode=execution_mode,
            thought_callback=tabular_progress_callback,
            model_context=model_context,
            token_usage_callback=token_usage_callback,
            earlier_turns=earlier_turns,
        )

        if callable(tabular_progress_callback):
            await emit_tabular_analysis_lifecycle_thought(
                tabular_progress_callback,
                'Tabular analysis complete; preparing final response',
                detail='Workbook evidence is ready for final response synthesis.',
                title='Preparing final tabular response',
                state='completed',
                phase='handoff',
            )

        return tabular_analysis, live_tool_thoughts_enabled
    except Exception as exc:
        if callable(tabular_progress_callback):
            await emit_tabular_analysis_lifecycle_thought(
                tabular_progress_callback,
                'Tabular analysis stopped before completion',
                detail=str(exc),
                title='Tabular analysis stopped',
                state='failed',
                phase='failed',
            )
        raise
    finally:
        if callback_key:
            plugin_logger.deregister_callbacks(callback_key)
