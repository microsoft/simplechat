# functions_tabular_related_documents.py
"""Find the documents that tabular rows mention, and summarize the evidence they hold."""

import json
import logging
import os
import re

from flask import g, has_request_context

from config import (
    cosmos_group_documents_container,
    cosmos_public_documents_container,
    cosmos_user_documents_container,
)
from functions_appinsights import log_event
from functions_chat_values import _truncate_log_text
from functions_tabular_invocations import (
    _is_tabular_related_document_candidate,
    get_tabular_invocation_error_message,
    get_tabular_invocation_result_payload,
)
from semantic_kernel_plugins.plugin_invocation_logger import PluginInvocationResult


TABULAR_RELATED_DOCUMENT_MAX_MATCHES_PER_ROW = 3
TABULAR_RELATED_DOCUMENT_MAX_SUMMARY_ROWS = 8
TABULAR_RELATED_DOCUMENT_MAX_EXCERPT_CHARS = 500


def _normalize_requested_scope_ids(*scope_values):
    """Normalize single-value and list-based scope ids into a de-duplicated list."""
    normalized_values = []
    for scope_value in scope_values:
        if scope_value is None:
            continue

        if isinstance(scope_value, (list, tuple, set)):
            candidates = list(scope_value)
        else:
            candidates = [scope_value]

        for candidate in candidates:
            normalized_candidate = str(candidate or '').strip()
            if not normalized_candidate or normalized_candidate in normalized_values:
                continue
            normalized_values.append(normalized_candidate)

    return normalized_values


def _normalize_tabular_related_document_text(value):
    normalized_value = str(value or '').strip().lower()
    if not normalized_value:
        return ''

    return re.sub(r'\s+', ' ', normalized_value).strip()


def _normalize_tabular_related_document_basename(file_name):
    normalized_file_name = str(file_name or '').strip()
    if not normalized_file_name:
        return ''

    return _normalize_tabular_related_document_text(os.path.splitext(normalized_file_name)[0])


def _tabular_text_mentions_related_document_reference(cell_text, reference_name):
    normalized_text = _normalize_tabular_related_document_text(cell_text)
    normalized_reference = _normalize_tabular_related_document_text(reference_name)
    if not normalized_text or not normalized_reference:
        return False

    reference_pattern = rf'(?<![a-z0-9]){re.escape(normalized_reference)}(?![a-z0-9])'
    return re.search(reference_pattern, normalized_text) is not None


def _select_tabular_related_document_scope_query(source_hint, user_id, group_id=None, public_workspace_id=None):
    normalized_source_hint = str(source_hint or 'workspace').strip().lower() or 'workspace'
    active_visibility_clause = "(NOT IS_DEFINED(c.search_visibility_state) OR c.search_visibility_state = 'active')"
    current_version_clause = "(NOT IS_DEFINED(c.is_current_version) OR c.is_current_version = true)"

    if normalized_source_hint == 'workspace' and user_id:
        return {
            'doc_scope': 'personal',
            'group_id': None,
            'public_workspace_id': None,
            'cosmos_container': cosmos_user_documents_container,
            'query': f"""
                SELECT c.id, c.file_name, c.title
                FROM c
                WHERE {active_visibility_clause}
                    AND {current_version_clause}
                    AND (
                        c.user_id = @user_id
                        OR ARRAY_CONTAINS(c.shared_user_ids, @user_id)
                        OR EXISTS(SELECT VALUE s FROM s IN c.shared_user_ids WHERE STARTSWITH(s, @user_id_prefix))
                    )
            """,
            'parameters': [
                {'name': '@user_id', 'value': user_id},
                {'name': '@user_id_prefix', 'value': f"{user_id},"},
            ],
        }

    if normalized_source_hint == 'group' and group_id:
        return {
            'doc_scope': 'group',
            'group_id': group_id,
            'public_workspace_id': None,
            'cosmos_container': cosmos_group_documents_container,
            'query': f"""
                SELECT c.id, c.file_name, c.title
                FROM c
                WHERE {active_visibility_clause}
                    AND {current_version_clause}
                    AND (
                        c.group_id = @group_id
                        OR ARRAY_CONTAINS(c.shared_group_ids, @group_id)
                        OR ARRAY_CONTAINS(c.shared_group_ids, @group_id_approved)
                    )
            """,
            'parameters': [
                {'name': '@group_id', 'value': group_id},
                {'name': '@group_id_approved', 'value': f"{group_id},approved"},
            ],
        }

    if normalized_source_hint == 'public' and public_workspace_id:
        return {
            'doc_scope': 'public',
            'group_id': None,
            'public_workspace_id': public_workspace_id,
            'cosmos_container': cosmos_public_documents_container,
            'query': f"""
                SELECT c.id, c.file_name, c.title
                FROM c
                WHERE {active_visibility_clause}
                    AND {current_version_clause}
                    AND c.public_workspace_id = @public_workspace_id
            """,
            'parameters': [
                {'name': '@public_workspace_id', 'value': public_workspace_id},
            ],
        }

    return None


def _resolve_tabular_related_document_scope_ids(
    source_hint,
    user_id,
    group_id=None,
    public_workspace_id=None,
    conversation_id=None,
):
    normalized_source_hint = str(source_hint or 'workspace').strip().lower() or 'workspace'
    resolved_group_id = str(group_id or '').strip() or None
    resolved_public_workspace_id = str(public_workspace_id or '').strip() or None

    if normalized_source_hint not in {'group', 'public'}:
        return {
            'group_id': resolved_group_id,
            'public_workspace_id': resolved_public_workspace_id,
        }

    if not has_request_context():
        return {'group_id': None, 'public_workspace_id': None}

    authorized_context = getattr(g, 'authorized_chat_context', None)
    if not isinstance(authorized_context, dict):
        return {'group_id': None, 'public_workspace_id': None}

    authorized_user_id = str(authorized_context.get('user_id') or '').strip()
    if authorized_user_id and authorized_user_id != str(user_id or '').strip():
        return {'group_id': None, 'public_workspace_id': None}

    normalized_conversation_id = str(conversation_id or '').strip()
    authorized_conversation_id = str(authorized_context.get('conversation_id') or '').strip()
    if normalized_conversation_id and authorized_conversation_id and authorized_conversation_id != normalized_conversation_id:
        return {'group_id': None, 'public_workspace_id': None}

    authorized_group_ids = _normalize_requested_scope_ids(authorized_context.get('active_group_ids'))
    authorized_public_workspace_ids = _normalize_requested_scope_ids(
        authorized_context.get('active_public_workspace_ids')
    )

    if normalized_source_hint == 'group' and resolved_group_id:
        if resolved_group_id not in authorized_group_ids:
            return {'group_id': None, 'public_workspace_id': None}
        return {
            'group_id': resolved_group_id,
            'public_workspace_id': None,
        }

    if normalized_source_hint == 'public' and resolved_public_workspace_id:
        if resolved_public_workspace_id not in authorized_public_workspace_ids:
            return {'group_id': None, 'public_workspace_id': None}
        return {
            'group_id': None,
            'public_workspace_id': resolved_public_workspace_id,
        }

    if normalized_source_hint == 'group' and not resolved_group_id:
        resolved_group_id = str(
            authorized_context.get('active_group_id')
            or ((authorized_context.get('active_group_ids') or [None])[0])
            or ''
        ).strip() or None
    elif normalized_source_hint == 'public' and not resolved_public_workspace_id:
        resolved_public_workspace_id = str(
            authorized_context.get('active_public_workspace_id')
            or ((authorized_context.get('active_public_workspace_ids') or [None])[0])
            or ''
        ).strip() or None

    return {
        'group_id': resolved_group_id if resolved_group_id in authorized_group_ids else None,
        'public_workspace_id': (
            resolved_public_workspace_id
            if resolved_public_workspace_id in authorized_public_workspace_ids
            else None
        ),
    }


def _build_tabular_related_document_catalog(user_id, source_hint, group_id=None, public_workspace_id=None):
    scope_query = _select_tabular_related_document_scope_query(
        source_hint,
        user_id,
        group_id=group_id,
        public_workspace_id=public_workspace_id,
    )
    if not scope_query:
        return {
            'doc_scope': None,
            'group_id': None,
            'public_workspace_id': None,
            'documents': [],
        }

    try:
        raw_documents = list(scope_query['cosmos_container'].query_items(
            query=scope_query['query'],
            parameters=scope_query['parameters'],
            enable_cross_partition_query=True,
        ))
    except Exception as exc:
        log_event(
            '[TABULAR_RELATED_DOCUMENTS] Failed to build related-document catalog',
            extra={
                'source_hint': source_hint,
                'group_id': group_id,
                'public_workspace_id': public_workspace_id,
                'error_message': str(exc),
            },
            level=logging.WARNING,
        )
        raw_documents = []

    normalized_documents = []
    seen_document_ids = set()
    for raw_document in raw_documents:
        document_id = str(raw_document.get('id') or '').strip()
        file_name = str(raw_document.get('file_name') or '').strip()
        if not document_id or not file_name or document_id in seen_document_ids:
            continue
        if not _is_tabular_related_document_candidate(file_name):
            continue

        seen_document_ids.add(document_id)
        normalized_documents.append({
            'document_id': document_id,
            'file_name': file_name,
            'title': str(raw_document.get('title') or '').strip(),
            'normalized_file_name': _normalize_tabular_related_document_text(file_name),
            'normalized_basename': _normalize_tabular_related_document_basename(file_name),
        })

    return {
        'doc_scope': scope_query['doc_scope'],
        'group_id': scope_query['group_id'],
        'public_workspace_id': scope_query['public_workspace_id'],
        'documents': normalized_documents,
    }


def _extract_tabular_row_related_documents(row, document_catalog, max_matches_per_row=TABULAR_RELATED_DOCUMENT_MAX_MATCHES_PER_ROW):
    if not isinstance(row, dict):
        return []

    catalog_documents = list((document_catalog or {}).get('documents') or [])
    if not catalog_documents:
        return []

    candidate_cells = []
    seen_candidate_cells = set()
    for column_name, cell_value in row.items():
        normalized_column_name = str(column_name or '').strip()
        if normalized_column_name in {'referenced_documents', '_matched_columns', '_matched_values', '_related_document_reference_values'}:
            continue
        if isinstance(cell_value, (dict, list, tuple, set)):
            continue

        candidate_key = (normalized_column_name.casefold(), str(cell_value or '').strip())
        if candidate_key in seen_candidate_cells:
            continue
        seen_candidate_cells.add(candidate_key)
        candidate_cells.append((normalized_column_name, cell_value))

    for extra_column_values in (
        row.get('_matched_values'),
        row.get('_related_document_reference_values'),
    ):
        if not isinstance(extra_column_values, dict):
            continue

        for column_name, cell_value in extra_column_values.items():
            normalized_column_name = str(column_name or '').strip()
            candidate_key = (normalized_column_name.casefold(), str(cell_value or '').strip())
            if candidate_key in seen_candidate_cells:
                continue
            seen_candidate_cells.add(candidate_key)
            candidate_cells.append((normalized_column_name, cell_value))

    related_documents = []
    seen_document_ids = set()
    for column_name, cell_value in candidate_cells:
        normalized_cell_text = _normalize_tabular_related_document_text(cell_value)
        if not normalized_cell_text:
            continue

        for catalog_document in catalog_documents:
            document_id = catalog_document['document_id']
            if document_id in seen_document_ids:
                continue

            matched_reference = None
            if _tabular_text_mentions_related_document_reference(
                normalized_cell_text,
                catalog_document['normalized_file_name'],
            ):
                matched_reference = catalog_document['file_name']
            elif catalog_document['normalized_basename'] and _tabular_text_mentions_related_document_reference(
                normalized_cell_text,
                catalog_document['normalized_basename'],
            ):
                matched_reference = os.path.splitext(catalog_document['file_name'])[0]

            if not matched_reference:
                continue

            related_documents.append({
                'document_id': document_id,
                'file_name': catalog_document['file_name'],
                'title': catalog_document['title'],
                'matched_column': str(column_name or '').strip(),
                'matched_text': str(cell_value or '').strip(),
                'matched_reference': matched_reference,
            })
            seen_document_ids.add(document_id)
            if len(related_documents) >= max_matches_per_row:
                return related_documents

    return related_documents


def _build_tabular_related_document_search_query(user_question, matched_text, file_name):
    query_parts = []
    normalized_user_question = str(user_question or '').strip()
    normalized_matched_text = str(matched_text or '').strip()
    normalized_file_name = str(file_name or '').strip()

    if normalized_user_question:
        query_parts.append(normalized_user_question)
    if normalized_matched_text and normalized_matched_text not in query_parts:
        query_parts.append(normalized_matched_text)
    if normalized_file_name and normalized_file_name not in query_parts:
        query_parts.append(normalized_file_name)

    rendered_query = '\n'.join(query_parts).strip()
    return rendered_query[:800] if rendered_query else normalized_file_name[:800]


def _truncate_tabular_related_document_excerpt(value, max_length=TABULAR_RELATED_DOCUMENT_MAX_EXCERPT_CHARS):
    normalized_value = str(value or '').strip()
    if len(normalized_value) <= max_length:
        return normalized_value
    return f"{normalized_value[:max_length]}..."


def _resolve_tabular_related_document_evidence(document_match, user_question, user_id, document_catalog, conversation_id=None):
    # Import lazily to keep the chat route decoupled from search-service startup paths.
    from functions_search_service import get_document_chunks_payload, search_documents

    doc_scope = (document_catalog or {}).get('doc_scope')
    if not doc_scope:
        return None

    document_id = str((document_match or {}).get('document_id') or '').strip()
    if not document_id:
        return None

    group_id = (document_catalog or {}).get('group_id')
    public_workspace_id = (document_catalog or {}).get('public_workspace_id')
    active_group_ids = [group_id] if group_id else None
    search_query = _build_tabular_related_document_search_query(
        user_question,
        (document_match or {}).get('matched_text'),
        (document_match or {}).get('file_name'),
    )

    excerpt = ''
    page_number = None
    chunk_sequence = None
    try:
        search_payload = search_documents(
            query=search_query,
            user_id=user_id,
            top_n=10,
            doc_scope=doc_scope,
            document_ids=[document_id],
            active_group_ids=active_group_ids,
            active_public_workspace_id=public_workspace_id,
            enable_file_sharing=True,
        )
        for result in search_payload.get('results', []):
            candidate_excerpt = _truncate_tabular_related_document_excerpt(result.get('chunk_text'))
            if not candidate_excerpt:
                continue

            excerpt = candidate_excerpt
            page_number = result.get('page_number')
            chunk_sequence = result.get('chunk_sequence')
            break
    except Exception as exc:
        log_event(
            '[TABULAR_RELATED_DOCUMENTS] Search lookup failed for resolved document reference',
            extra={
                'document_id': document_id,
                'file_name': (document_match or {}).get('file_name'),
                'doc_scope': doc_scope,
                'error_message': str(exc),
            },
            level=logging.WARNING,
        )

    if not excerpt:
        try:
            chunk_payload = get_document_chunks_payload(
                document_id=document_id,
                user_id=user_id,
                doc_scope=doc_scope,
                active_group_ids=active_group_ids,
                active_public_workspace_id=public_workspace_id,
                conversation_id=conversation_id,
                window_unit='chunks',
                window_size=1,
                window_number=1,
            )
            first_chunk = ((chunk_payload or {}).get('chunks') or [{}])[0]
            excerpt = _truncate_tabular_related_document_excerpt(first_chunk.get('chunk_text'))
            page_number = page_number if page_number is not None else first_chunk.get('page_number')
            chunk_sequence = chunk_sequence if chunk_sequence is not None else first_chunk.get('chunk_sequence')
        except Exception as exc:
            log_event(
                '[TABULAR_RELATED_DOCUMENTS] Chunk fallback failed for resolved document reference',
                extra={
                    'document_id': document_id,
                    'file_name': (document_match or {}).get('file_name'),
                    'doc_scope': doc_scope,
                    'error_message': str(exc),
                },
                level=logging.WARNING,
            )

    if not excerpt:
        return None

    return {
        'excerpt': excerpt,
        'page_number': page_number,
        'chunk_sequence': chunk_sequence,
        'doc_scope': doc_scope,
    }


def augment_tabular_invocations_with_related_document_evidence(invocations, user_question, user_id, conversation_id=None):
    catalog_cache = {}
    evidence_cache = {}
    augmented_row_count = 0
    augmented_document_count = 0

    for invocation in invocations or []:
        if get_tabular_invocation_error_message(invocation):
            continue

        result_payload = get_tabular_invocation_result_payload(invocation)
        if not isinstance(result_payload, dict):
            continue

        row_payloads = result_payload.get('data')
        if not isinstance(row_payloads, list) or not row_payloads:
            continue

        invocation_parameters = getattr(invocation, 'parameters', {}) or {}
        source_hint = str(
            invocation_parameters.get('source')
            or result_payload.get('source')
            or 'workspace'
        ).strip().lower() or 'workspace'
        if source_hint == 'chat':
            continue

        resolved_scope_ids = _resolve_tabular_related_document_scope_ids(
            source_hint,
            user_id,
            group_id=invocation_parameters.get('group_id'),
            public_workspace_id=invocation_parameters.get('public_workspace_id'),
            conversation_id=conversation_id,
        )
        group_id = resolved_scope_ids.get('group_id')
        public_workspace_id = resolved_scope_ids.get('public_workspace_id')
        scope_key = (source_hint, group_id or '', public_workspace_id or '')
        if scope_key not in catalog_cache:
            catalog_cache[scope_key] = _build_tabular_related_document_catalog(
                user_id,
                source_hint,
                group_id=group_id,
                public_workspace_id=public_workspace_id,
            )

        document_catalog = catalog_cache[scope_key]
        if not document_catalog.get('documents'):
            continue

        updated_rows = []
        rows_changed = False
        augmented_rows_for_invocation = 0
        augmented_documents_for_invocation = 0
        matched_document_names = set()
        for row_payload in row_payloads:
            if not isinstance(row_payload, dict):
                updated_rows.append(row_payload)
                continue

            related_documents = _extract_tabular_row_related_documents(row_payload, document_catalog)
            if not related_documents:
                updated_rows.append(row_payload)
                continue

            enriched_documents = []
            for document_match in related_documents:
                evidence_cache_key = (
                    document_match['document_id'],
                    document_match.get('matched_text') or '',
                )
                if evidence_cache_key not in evidence_cache:
                    evidence_cache[evidence_cache_key] = _resolve_tabular_related_document_evidence(
                        document_match,
                        user_question,
                        user_id,
                        document_catalog,
                        conversation_id=conversation_id,
                    )

                document_evidence = evidence_cache[evidence_cache_key]
                if not document_evidence:
                    continue

                enriched_document = dict(document_match)
                enriched_document.update(document_evidence)
                enriched_documents.append(enriched_document)
                matched_document_names.add(str(document_match.get('file_name') or '').strip())

            if not enriched_documents:
                updated_rows.append(row_payload)
                continue

            updated_row_payload = dict(row_payload)
            updated_row_payload['referenced_documents'] = enriched_documents
            updated_rows.append(updated_row_payload)
            rows_changed = True
            augmented_rows_for_invocation += 1
            augmented_documents_for_invocation += len(enriched_documents)

        if not rows_changed:
            continue

        log_event(
            '[TABULAR_RELATED_DOCUMENTS] Resolved row-linked document evidence',
            {
                'conversation_id': conversation_id,
                'source_hint': source_hint,
                'source_file_name': result_payload.get('filename'),
                'selected_sheet': result_payload.get('selected_sheet'),
                'augmented_row_count': augmented_rows_for_invocation,
                'augmented_document_count': augmented_documents_for_invocation,
                'matched_document_names': sorted(
                    file_name for file_name in matched_document_names if file_name
                )[:5],
            },
            debug_only=True,
        )
        augmented_row_count += augmented_rows_for_invocation
        augmented_document_count += augmented_documents_for_invocation
        updated_result_payload = dict(result_payload)
        updated_result_payload['data'] = updated_rows
        updated_result_payload['referenced_document_row_count'] = augmented_rows_for_invocation
        updated_result_payload['referenced_document_match_count'] = augmented_documents_for_invocation
        existing_result = getattr(invocation, 'result', None)
        internal_metadata = getattr(existing_result, 'internal_metadata', {}) or {}
        if isinstance(existing_result, dict):
            invocation.result = updated_result_payload
        else:
            invocation.result = PluginInvocationResult(
                json.dumps(updated_result_payload, indent=2, default=str, ensure_ascii=False),
                internal_metadata=internal_metadata,
            )

    return {
        'augmented_row_count': augmented_row_count,
        'augmented_document_count': augmented_document_count,
    }


def _extract_tabular_related_row_identity(row_payload):
    if not isinstance(row_payload, dict):
        return {}

    preferred_identity = {}
    for column_name, column_value in row_payload.items():
        if column_name == 'referenced_documents' or isinstance(column_value, (dict, list, tuple)) or column_value in (None, ''):
            continue

        normalized_column_name = str(column_name or '').strip().lower()
        if normalized_column_name == 'id' or normalized_column_name.endswith('id'):
            preferred_identity[str(column_name)] = str(column_value)
            if len(preferred_identity) >= 3:
                return preferred_identity

    fallback_identity = {}
    for column_name, column_value in row_payload.items():
        if column_name == 'referenced_documents' or isinstance(column_value, (dict, list, tuple)) or column_value in (None, ''):
            continue
        fallback_identity[str(column_name)] = _truncate_log_text(column_value, max_length=80)
        if len(fallback_identity) >= 2:
            break

    return preferred_identity or fallback_identity


def build_tabular_related_document_evidence_summary(invocations):
    summary_rows = []
    for invocation in invocations or []:
        if get_tabular_invocation_error_message(invocation):
            continue

        result_payload = get_tabular_invocation_result_payload(invocation) or {}
        for row_payload in result_payload.get('data') or []:
            referenced_documents = row_payload.get('referenced_documents') if isinstance(row_payload, dict) else None
            if not isinstance(referenced_documents, list) or not referenced_documents:
                continue

            rendered_documents = []
            for referenced_document in referenced_documents[:TABULAR_RELATED_DOCUMENT_MAX_MATCHES_PER_ROW]:
                rendered_documents.append({
                    'document_id': referenced_document.get('document_id'),
                    'file_name': referenced_document.get('file_name'),
                    'matched_column': referenced_document.get('matched_column'),
                    'matched_reference': referenced_document.get('matched_reference'),
                    'page_number': referenced_document.get('page_number'),
                    'excerpt': referenced_document.get('excerpt'),
                })

            summary_rows.append({
                'row_identity': _extract_tabular_related_row_identity(row_payload),
                'referenced_documents': rendered_documents,
            })
            if len(summary_rows) >= TABULAR_RELATED_DOCUMENT_MAX_SUMMARY_ROWS:
                break

        if len(summary_rows) >= TABULAR_RELATED_DOCUMENT_MAX_SUMMARY_ROWS:
            break

    if not summary_rows:
        return ''

    return json.dumps(summary_rows, indent=2, default=str, ensure_ascii=False)
