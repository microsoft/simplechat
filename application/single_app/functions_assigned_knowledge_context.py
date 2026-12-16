# functions_assigned_knowledge_context.py
"""Search an agent's assigned knowledge and build the reference context and citations for a reply."""

import re
import uuid

from functions_citation_tracking import resolve_citation_location
from functions_search import hybrid_search
from functions_tabular_invocations import is_tabular_filename


ASSIGNED_KNOWLEDGE_CONTEXT_TOP_N = 50
ASSIGNED_KNOWLEDGE_CONTEXT_EXCERPT_MAX_CHARS = 1800


def _safe_metadata_int(value):
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _build_assigned_knowledge_search_args(assigned_knowledge_filters, *, query, user_id, top_n):
    return {
        'query': query,
        'user_id': user_id,
        'top_n': top_n,
        'doc_scope': assigned_knowledge_filters.get('doc_scope') or 'all',
        'document_ids': list(assigned_knowledge_filters.get('document_ids') or []),
        'tags_filter': list(assigned_knowledge_filters.get('tags_filter') or []),
        'active_group_ids': list(assigned_knowledge_filters.get('active_group_ids') or []),
        'active_public_workspace_id': list(assigned_knowledge_filters.get('active_public_workspace_ids') or []),
        'document_filter_mode': assigned_knowledge_filters.get('document_filter_mode') or 'union',
        'enforce_public_workspace_visibility': False,
    }


def _truncate_assigned_knowledge_context_text(value, max_chars=ASSIGNED_KNOWLEDGE_CONTEXT_EXCERPT_MAX_CHARS):
    normalized_text = str(value or '').strip()
    if not normalized_text:
        return ''
    normalized_text = re.sub(r'\n{3,}', '\n\n', normalized_text)
    if len(normalized_text) <= max_chars:
        return normalized_text
    return f'{normalized_text[:max_chars].rstrip()}...'


def _build_workspace_search_citation_from_result(result, *, metadata_type=None, context_label=None):
    result = result if isinstance(result, dict) else {}
    chunk_text = result.get('chunk_text', '')
    file_name = result.get('file_name') or result.get('title') or 'Unknown'
    version = result.get('version', 'N/A')
    chunk_sequence = result.get('chunk_sequence', 0)
    page_number = result.get('page_number') or chunk_sequence or 1
    citation_id = result.get('id', str(uuid.uuid4()))
    document_id = str(result.get('document_id') or '').strip()
    if not document_id:
        document_id = (
            '_'.join(str(citation_id).split('_')[:-1])
            if '_' in str(citation_id)
            else str(citation_id)
        )
    chunk_id = result.get('chunk_id', str(uuid.uuid4()))
    sheet_name = result.get('sheet_name')
    location_label, location_value = get_citation_location(
        file_name,
        page_number=page_number,
        chunk_text=chunk_text,
        sheet_name=sheet_name,
    )

    citation = {
        'file_name': file_name,
        'document_id': document_id,
        'citation_id': citation_id,
        'page_number': page_number,
        'sheet_name': sheet_name,
        'location_label': location_label,
        'location_value': location_value,
        'chunk_id': chunk_id,
        'chunk_sequence': chunk_sequence,
        'score': result.get('score', 0.0),
        'group_id': result.get('group_id'),
        'public_workspace_id': result.get('public_workspace_id'),
        'version': version,
        'classification': result.get('document_classification'),
    }
    if metadata_type:
        citation['metadata_type'] = metadata_type
    if context_label:
        citation['context_label'] = context_label
    return citation


def _build_assigned_knowledge_reference_context(
    assigned_knowledge_filters,
    *,
    query,
    user_id,
    top_n=ASSIGNED_KNOWLEDGE_CONTEXT_TOP_N,
):
    top_n = max(1, min(ASSIGNED_KNOWLEDGE_CONTEXT_TOP_N, _safe_metadata_int(top_n) or ASSIGNED_KNOWLEDGE_CONTEXT_TOP_N))
    enabled = bool(
        isinstance(assigned_knowledge_filters, dict)
        and assigned_knowledge_filters.get('has_workspace_knowledge')
    )
    context_payload = {
        'enabled': enabled,
        'searched': False,
        'top_n': top_n,
        'result_count': 0,
        'results': [],
        'citations': [],
        'context_block': '',
        'metadata': {
            'enabled': enabled,
            'searched': False,
            'top_n': top_n,
            'result_count': 0,
            'document_ids': [],
        },
    }
    if not enabled:
        return context_payload

    assigned_search_args = _build_assigned_knowledge_search_args(
        assigned_knowledge_filters,
        query=query,
        user_id=user_id,
        top_n=top_n,
    )
    search_results = list(hybrid_search(**assigned_search_args) or [])[:top_n]
    citations = []
    context_entries = []
    document_ids = []
    seen_document_ids = set()

    for index, result in enumerate(search_results, start=1):
        if not isinstance(result, dict):
            continue
        citation = _build_workspace_search_citation_from_result(
            result,
            metadata_type='assigned_knowledge_context',
            context_label='Assigned Knowledge',
        )
        citation['assigned_knowledge_context'] = True
        citations.append(citation)

        document_id = str(citation.get('document_id') or '').strip()
        if document_id and document_id not in seen_document_ids:
            seen_document_ids.add(document_id)
            document_ids.append(document_id)

        excerpt = _truncate_assigned_knowledge_context_text(result.get('chunk_text'))
        if not excerpt:
            continue
        context_entries.append(
            '\n'.join([
                f'[{index}] Source: {citation.get("file_name")}, {citation.get("location_label")}: {citation.get("location_value")} [#{citation.get("citation_id")}]',
                excerpt,
            ])
        )

    context_block = ''
    if context_entries:
        context_block = '\n\n'.join([
            'Assigned Knowledge Reference Context',
            'These are the top assigned-knowledge excerpts for the selected agent. Use them as reference context for the agent purpose and the user request.',
            *context_entries,
        ])

    context_payload.update({
        'searched': True,
        'result_count': len(search_results),
        'results': search_results,
        'citations': citations,
        'context_block': context_block,
        'metadata': {
            'enabled': True,
            'searched': True,
            'top_n': top_n,
            'result_count': len(search_results),
            'citation_count': len(citations),
            'document_ids': document_ids,
        },
    })
    return context_payload


def get_citation_location(file_name, page_number=None, chunk_text=None, sheet_name=None):
    """Return a display label/value pair for a citation location."""
    return resolve_citation_location(
        page_number=page_number,
        chunk_text=chunk_text,
        sheet_name=sheet_name,
        is_tabular=is_tabular_filename(file_name),
    )
