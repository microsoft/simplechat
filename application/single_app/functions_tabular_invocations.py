# functions_tabular_invocations.py
"""Read the results of tabular tool calls, and find the complete rows a file can be built from.

Chat, workflows and saved native analysis all read the same invocations, so these readers live
below them and import none of them.
"""

import json
import os

from config import TABULAR_EXTENSIONS
from functions_chat_values import _safe_int


def _is_tabular_related_document_candidate(file_name):
    normalized_file_name = str(file_name or '').strip()
    if not normalized_file_name:
        return False

    file_extension = os.path.splitext(normalized_file_name)[1].lower().lstrip('.')
    if not file_extension:
        return False

    return file_extension not in set(TABULAR_EXTENSIONS)


def _build_tabular_generated_output_candidate_diagnostic(invocation):
    function_name = str(getattr(invocation, 'function_name', '') or '').strip()
    plugin_name = str(getattr(invocation, 'plugin_name', '') or '').strip()
    error_message = get_tabular_invocation_error_message(invocation)
    result_payload = get_tabular_invocation_result_payload(invocation)

    data_rows = result_payload.get('data') if isinstance(result_payload, dict) else None
    data_row_count = len(data_rows) if isinstance(data_rows, list) else 0
    returned_rows = _safe_int(result_payload.get('returned_rows')) if isinstance(result_payload, dict) else 0
    total_matches = _safe_int(result_payload.get('total_matches')) if isinstance(result_payload, dict) else 0
    full_result_available = bool(
        returned_rows > 0
        and data_row_count == returned_rows
        and total_matches == returned_rows
    )
    function_rank = {
        'query_tabular_data': 3,
        'filter_rows': 2,
        'search_rows': 1,
    }.get(function_name, 0)

    skip_reason = None
    if error_message:
        skip_reason = 'invocation_error'
    elif not isinstance(result_payload, dict):
        skip_reason = 'missing_result_payload'
    elif not isinstance(data_rows, list) or not data_rows:
        skip_reason = 'no_data_rows'

    return {
        'plugin_name': plugin_name or None,
        'function_name': function_name or None,
        'file_name': result_payload.get('filename') if isinstance(result_payload, dict) else None,
        'selected_sheet': result_payload.get('selected_sheet') if isinstance(result_payload, dict) else None,
        'returned_rows': returned_rows,
        'total_matches': total_matches,
        'data_row_count': data_row_count,
        'full_result_available': full_result_available,
        'function_rank': function_rank,
        'max_rows': result_payload.get('max_rows') if isinstance(result_payload, dict) else None,
        'start_row': _safe_int(result_payload.get('start_row')) if isinstance(result_payload, dict) else 0,
        'has_more': bool(result_payload.get('has_more')) if isinstance(result_payload, dict) else False,
        'next_start_row': result_payload.get('next_start_row') if isinstance(result_payload, dict) else None,
        'filter_applied': result_payload.get('filter_applied') if isinstance(result_payload, dict) else None,
        'normalized_match': result_payload.get('normalize_match') if isinstance(result_payload, dict) else None,
        'skip_reason': skip_reason,
        'error_message': error_message,
    }


def _build_tabular_generated_output_source_signature(invocation, result_payload):
    invocation_parameters = getattr(invocation, 'parameters', {}) or {}
    invocation_internal_metadata = getattr(
        getattr(invocation, 'result', None),
        'internal_metadata',
        {},
    ) or {}
    source_descriptor = invocation_internal_metadata.get('tabular_generated_export_source') or {}
    source_authorization = invocation_internal_metadata.get('tabular_source_authorization') or {}
    source_identity = {
        'source': source_descriptor.get('source') or source_authorization.get('source'),
        'scope_id': source_descriptor.get('scope_id') or source_authorization.get('scope_id'),
        'container': source_descriptor.get('container') or source_authorization.get('container'),
        'blob_path': source_descriptor.get('blob_path') or source_authorization.get('blob_path'),
        'blob_etag': source_descriptor.get('blob_etag') or source_authorization.get('blob_etag'),
    }
    signature_parameters = {
        str(parameter_name): parameter_value
        for parameter_name, parameter_value in invocation_parameters.items()
        if str(parameter_name) not in {
            'user_id',
            'conversation_id',
            'start_row',
            'max_rows',
        }
    }
    signature_payload = {
        'plugin_name': str(getattr(invocation, 'plugin_name', '') or '').strip(),
        'function_name': str(getattr(invocation, 'function_name', '') or '').strip(),
        'filename': result_payload.get('filename'),
        'selected_sheet': result_payload.get('selected_sheet'),
        'parameters': signature_parameters,
        'source_identity': source_identity,
    }
    return json.dumps(signature_payload, sort_keys=True, default=str, separators=(',', ':'))


def _coalesce_tabular_generated_output_pages(pages, total_matches):
    normalized_total_matches = _safe_int(total_matches)
    ordered_pages = sorted(pages or [], key=lambda page: page.get('start_row', 0))
    merged_rows = []
    next_expected_row = 0

    for page in ordered_pages:
        start_row = _safe_int(page.get('start_row'))
        page_rows = page.get('rows') if isinstance(page.get('rows'), list) else []
        returned_rows = _safe_int(page.get('returned_rows'))
        if returned_rows != len(page_rows):
            return {
                'rows': merged_rows,
                'row_count': len(merged_rows),
                'full_result_available': False,
                'validation_error': (
                    f'Page at row {start_row} declared {returned_rows} row(s) but contained {len(page_rows)}'
                ),
            }
        if start_row < next_expected_row:
            return {
                'rows': merged_rows,
                'row_count': len(merged_rows),
                'full_result_available': False,
                'validation_error': (
                    f'Page overlap at row {start_row}; next expected row was {next_expected_row}'
                ),
            }
        if start_row > next_expected_row:
            return {
                'rows': merged_rows,
                'row_count': len(merged_rows),
                'full_result_available': False,
                'validation_error': (
                    f'Page gap from row {next_expected_row} through {start_row - 1}'
                ),
            }

        merged_rows.extend(page_rows)
        next_expected_row += len(page_rows)

    full_result_available = normalized_total_matches > 0 and next_expected_row == normalized_total_matches
    validation_error = None
    if next_expected_row < normalized_total_matches:
        validation_error = (
            f'Page gap from row {next_expected_row} through {normalized_total_matches - 1}'
        )
    elif normalized_total_matches and next_expected_row > normalized_total_matches:
        validation_error = (
            f'Page coverage returned {next_expected_row} row(s) for {normalized_total_matches} total match(es)'
        )

    return {
        'rows': merged_rows,
        'row_count': len(merged_rows),
        'full_result_available': full_result_available,
        'validation_error': validation_error,
    }


def _build_tabular_generated_output_source_candidate(invocations):
    candidate_groups = {}
    logical_source_identities = {}

    for invocation in invocations or []:
        diagnostic = _build_tabular_generated_output_candidate_diagnostic(invocation)
        if diagnostic.get('skip_reason'):
            continue

        result_payload = get_tabular_invocation_result_payload(invocation)
        invocation_internal_metadata = getattr(
            getattr(invocation, 'result', None),
            'internal_metadata',
            {},
        ) or {}
        source_signature = _build_tabular_generated_output_source_signature(invocation, result_payload)
        logical_signature = json.dumps({
            'plugin_name': str(getattr(invocation, 'plugin_name', '') or '').strip(),
            'function_name': str(getattr(invocation, 'function_name', '') or '').strip(),
            'filename': result_payload.get('filename'),
            'selected_sheet': result_payload.get('selected_sheet'),
            'parameters': {
                str(parameter_name): parameter_value
                for parameter_name, parameter_value in (getattr(invocation, 'parameters', {}) or {}).items()
                if str(parameter_name) not in {
                    'user_id',
                    'conversation_id',
                    'start_row',
                    'max_rows',
                }
            },
        }, sort_keys=True, default=str, separators=(',', ':'))
        logical_source_identities.setdefault(logical_signature, set()).add(source_signature)
        candidate_group = candidate_groups.setdefault(source_signature, {
            'function_name': diagnostic.get('function_name'),
            'filename': result_payload.get('filename'),
            'selected_sheet': result_payload.get('selected_sheet'),
            'source_parameters': dict(getattr(invocation, 'parameters', {}) or {}),
            'source_descriptor': invocation_internal_metadata.get('tabular_generated_export_source'),
            'source_descriptor_error': invocation_internal_metadata.get(
                'tabular_generated_export_source_error'
            ),
            'source_authorization': invocation_internal_metadata.get('tabular_source_authorization'),
            'function_rank': diagnostic.get('function_rank') or 0,
            'total_matches': diagnostic.get('total_matches') or 0,
            'pages': [],
            'diagnostics': [],
            'logical_signature': logical_signature,
        })
        candidate_group['diagnostics'].append(diagnostic)
        candidate_group['pages'].append({
            'start_row': diagnostic.get('start_row') or 0,
            'returned_rows': diagnostic.get('returned_rows') or diagnostic.get('data_row_count') or 0,
            'rows': result_payload.get('data'),
        })
        if diagnostic.get('total_matches') != candidate_group['total_matches']:
            candidate_group['total_count_mismatch'] = True

    best_candidate = None
    best_score = None
    for candidate_group in candidate_groups.values():
        coalesced_result = _coalesce_tabular_generated_output_pages(
            candidate_group.get('pages'),
            candidate_group.get('total_matches'),
        )
        if candidate_group.get('total_count_mismatch'):
            coalesced_result['full_result_available'] = False
            coalesced_result['validation_error'] = 'Compatible pages reported inconsistent total row counts'
        if len(logical_source_identities.get(candidate_group.get('logical_signature'), set())) > 1:
            coalesced_result['full_result_available'] = False
            coalesced_result['validation_error'] = (
                'Compatible pages resolved to different source blobs or versions'
            )

        score = (
            1 if coalesced_result.get('full_result_available') else 0,
            coalesced_result.get('row_count') or 0,
            candidate_group.get('function_rank') or 0,
        )
        if best_score is not None and score <= best_score:
            continue

        best_candidate = {
            'function_name': candidate_group.get('function_name'),
            'filename': candidate_group.get('filename'),
            'selected_sheet': candidate_group.get('selected_sheet'),
            'source_parameters': candidate_group.get('source_parameters'),
            'source_descriptor': candidate_group.get('source_descriptor'),
            'source_descriptor_error': candidate_group.get('source_descriptor_error'),
            'source_authorization': candidate_group.get('source_authorization'),
            'rows': coalesced_result.get('rows'),
            'row_count': coalesced_result.get('row_count'),
            'total_matches': candidate_group.get('total_matches'),
            'full_result_available': coalesced_result.get('full_result_available'),
            'validation_error': coalesced_result.get('validation_error'),
            'page_count': len(candidate_group.get('pages') or []),
            'diagnostics': candidate_group.get('diagnostics'),
        }
        best_score = score

    return best_candidate


def get_tabular_invocation_result_payload(invocation):
    """Parse a tabular invocation result payload when it is JSON-like."""
    result = getattr(invocation, 'result', None)
    if isinstance(result, dict):
        return result
    if not isinstance(result, str):
        return None

    try:
        payload = json.loads(result)
    except Exception:
        return None

    return payload if isinstance(payload, dict) else None


def get_tabular_invocation_error_message(invocation):
    """Return an error message for a tabular invocation, including JSON error payloads."""
    explicit_error_message = getattr(invocation, 'error_message', None)
    if explicit_error_message:
        return str(explicit_error_message)

    result_payload = get_tabular_invocation_result_payload(invocation)
    if result_payload and result_payload.get('error'):
        return str(result_payload['error'])

    return None


def is_tabular_filename(filename):
    """Return True when the filename has a supported tabular extension."""
    if not filename or not isinstance(filename, str):
        return False

    _, extension = os.path.splitext(filename.strip().lower())
    return extension.lstrip('.') in TABULAR_EXTENSIONS


def get_new_plugin_invocations(invocations, baseline_count):
    """Return only the plugin invocations created after the baseline count."""
    if not invocations:
        return []

    if baseline_count <= 0:
        return list(invocations)

    if baseline_count >= len(invocations):
        return []

    return list(invocations[baseline_count:])
