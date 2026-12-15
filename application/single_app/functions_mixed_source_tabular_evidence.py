# functions_mixed_source_tabular_evidence.py
"""Gather the tabular evidence of a request that also has other sources.

Built on the tabular analysis, the related documents and the generated files.
"""

import asyncio
import json
import logging
import re
from datetime import datetime

from flask import g, has_request_context

from functions_agent_document_citations import annotate_document_search_payload
from functions_appinsights import log_event
from functions_chart_operations import (
    CORE_CHART_PLUGIN_NAME,
    normalize_chart_kind,
    user_request_supports_proactive_charts,
    user_requested_chart_visualization,
)
from functions_chat_values import _safe_int
from functions_excel_accessibility import (
    build_excel_native_chat_evidence,
    EXCEL_EVIDENCE_MARKER,
    excel_native_question_sections,
    has_excel_native_inspection_intent,
    is_excel_native_inspection_question,
    merge_excel_native_evidence,
)
from functions_message_artifacts import build_agent_citation_tool_label, make_json_serializable
from functions_mixed_source_orchestration import (
    build_tabular_file_contexts_from_manifest,
    execute_tabular_evidence_sources,
    MixedSourceCancellationError,
    should_run_tabular_evidence,
)
from functions_search_service import get_document_accessibility_payload, search_documents
from functions_settings import is_tabular_processing_enabled
from functions_tabular_generated_exports import (
    TABULAR_RUN_TASK_COMBINED,
    TABULAR_RUN_TASK_HIERARCHICAL_ANALYSIS,
)
from functions_tabular_generated_outputs import (
    maybe_create_tabular_generated_output,
    maybe_queue_direct_tabular_generated_output,
    queue_direct_tabular_generated_output_from_plan as _shared_queue_direct_tabular_generated_output_from_plan,
)
from functions_tabular_invocations import (
    get_tabular_invocation_error_message,
    get_tabular_invocation_result_payload,
)
from functions_tabular_orchestration import (
    orchestrate_tabular_request as _shared_orchestrate_tabular_request,
    settings_flag_enabled as _shared_settings_flag_enabled,
)
from functions_tabular_related_documents import (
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
    run_tabular_analysis_with_thought_tracking,
    split_tabular_analysis_invocations,
    summarize_tabular_invocation_errors,
)
from semantic_kernel_plugins.chart_plugin import ChartPlugin
from semantic_kernel_plugins.plugin_invocation_logger import get_plugin_logger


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
            durable_execution_callback=_shared_queue_direct_tabular_generated_output_from_plan,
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

    The text is saved as the reply for the turn, so it is worded as an application status.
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
            'Use this exact concise response for the accepted background tabular work. '
            'Do not add limitation language, internal identifiers, storage locations, internal progress details, tool names, '
            'duplicate CSV blocks, or follow-up offers.\n\n'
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
):
    """Run the existing tabular engine once per manifest source with terminal coverage."""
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
            return {
                'summary': (
                    'Queued a durable exhaustive tabular generated-output run from the authorized tabular source. '
                    'The final artifact will be published after checkpointed background processing completes.'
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
