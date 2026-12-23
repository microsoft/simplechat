# functions_knowledge_graph_theme_summaries.py
"""Written summaries of a knowledge graph's themes.

A summary is written when a question first needs its theme, never by a build, and is kept on the
theme of the published version. The next build carries it over when the text it was written from
is the same.

**What it is written from.** A summary is one text for everybody, so it is written only from what
documents say: the descriptions of the theme's most connected entities and heaviest
relationships, where every source of that text is a document. An element that also has another
source is left with its name and type, and the text the build keeps apart for some readers is
never read. The summary records every document it could reflect, and is shown only to a
reader who can read them all (``compose_theme_for_viewer``).
"""

import hashlib
import json
import logging
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import datetime, timezone

from functions_activity_logging import log_knowledge_graph_activity, log_token_usage
from functions_appinsights import log_event
from functions_knowledge_graph_extraction import (
    MODEL_WIDE_FAILURE_CODES,
    KnowledgeGraphExtractionError,
    empty_token_usage,
    summarize_theme,
)
from functions_knowledge_graph_settings import get_knowledge_graph_extraction_model_selection
from functions_knowledge_graph_store import (
    get_cluster,
    get_edges,
    get_nodes,
    is_document_source,
    save_cluster_summary,
)
from functions_knowledge_graph_viewer import separate_source_ids

SUMMARIES_SETTING = 'knowledge_graph_theme_summaries'
# Raised when the instructions change, so that summaries are written again.
SUMMARY_REVISION = 1
SUMMARY_ENTITIES = 40
SUMMARY_RELATIONSHIPS = 60
SUMMARY_TEXT_CHARS = 24_000
SUMMARY_ELEMENT_CHARS = 600
# A summary records its documents on one item, so elements past this many are left out of it.
SUMMARY_MAX_DOCUMENTS = 5_000
MAX_SUMMARIES_PER_QUESTION = 6
SUMMARIES_AT_ONCE = 3

STATUS_READY = 'ready'
STATUS_WRITTEN = 'written_now'
STATUS_NOT_WRITTEN = 'not_written'
STATUS_WITHHELD = 'withheld'
STATUS_UNAVAILABLE = 'unavailable'

_LOCKS = [threading.Lock() for _ in range(64)]


# --- What a summary is written from -----------------------------------------------------


def _document_ids(element):
    return {source_id for source_id in element.get('source_document_ids') or [] if is_document_source(source_id)}


def _document_text(element):
    """The element's description, or nothing when another source than a document may have a part in it."""
    written_by = set(element.get('source_document_ids') or []) - separate_source_ids(element)
    if not written_by or not all(map(is_document_source, written_by)):
        return ''
    return ' '.join(str(element.get('description') or '').split())[:SUMMARY_ELEMENT_CHARS]


def choose_summary_elements(cluster, nodes, edges):
    """Record on a theme the members and relationships its summary is written from.

    ``nodes`` are the theme's members and ``edges`` the version's edges between them.
    """
    ranked = sorted(nodes, key=lambda node: (-(node.get('degree') or 0), node['id']))[:SUMMARY_ENTITIES]
    stated = sorted(
        (edge for edge in edges if _document_ids(edge) and not edge.get('required_source_ids')),
        key=lambda edge: (-(edge.get('weight') or 0), edge['id']),
    )[:SUMMARY_RELATIONSHIPS]
    cluster['summary_node_ids'] = [node['id'] for node in ranked]
    cluster['summary_edge_ids'] = [edge['id'] for edge in stated]


def build_summary_input(cluster, nodes, edges, model_id):
    """Return ``{text, source_ids, hash}`` for a theme, or None when nothing can be said about it.

    ``nodes`` and ``edges`` map ids to elements. Those of the theme's chosen elements that are
    missing, because the reader is denied them, are left out.
    """
    lines, source_ids, length = [], set(), 0

    def add(line, element):
        nonlocal length
        documents = _document_ids(element)
        if not documents or length + len(line) > SUMMARY_TEXT_CHARS or (
            len(source_ids | documents) > SUMMARY_MAX_DOCUMENTS
        ):
            return
        source_ids.update(documents)
        lines.append(line)
        length += len(line) + 1

    for node_id in cluster.get('summary_node_ids') or []:
        node = nodes.get(node_id)
        if node is not None:
            text = _document_text(node)
            add(f"Entity: {node['name']} ({node.get('entity_type')})" + (f': {text}' if text else ''), node)
    for edge_id in cluster.get('summary_edge_ids') or []:
        edge = edges.get(edge_id)
        if edge is not None:
            text = _document_text(edge)
            add(
                f"Relationship: {edge['source_node_name']} {edge['relationship_type']} {edge['target_node_name']}"
                + (f': {text}' if text else ''), edge,
            )
    if not lines:
        return None
    text = '\n'.join(lines)
    digest = hashlib.sha256(json.dumps([SUMMARY_REVISION, model_id, text]).encode('utf-8')).hexdigest()
    return {'text': text, 'source_ids': sorted(source_ids), 'hash': digest}


# --- At a build -------------------------------------------------------------------------


def prepare_theme_summaries(clusters, nodes, edges, previous_clusters, settings):
    """Choose what each new theme's summary is written from, and carry over the ones that still hold.

    Returns how many were carried over. No model is called.
    """
    members, inside = {cluster['id']: [] for cluster in clusters}, {cluster['id']: [] for cluster in clusters}
    nodes_by_id = {node['id']: node for node in nodes}
    for node in nodes:
        for cluster_id in node.get('cluster_ids') or []:
            members[cluster_id].append(node)
    for edge in edges:
        ends = [nodes_by_id.get(edge[end]) for end in ('source_node_id', 'target_node_id')]
        if all(ends):
            for cluster_id in set(ends[0].get('cluster_ids') or []).intersection(ends[1].get('cluster_ids') or []):
                inside[cluster_id].append(edge)
    written = {
        cluster['summary_input_hash']: cluster for cluster in previous_clusters
        if cluster.get('summary') and cluster.get('summary_input_hash')
    }
    model_id = get_knowledge_graph_extraction_model_selection(settings)['model_id']
    carried = 0
    for cluster in clusters:
        choose_summary_elements(cluster, members[cluster['id']], inside[cluster['id']])
        if not written:
            continue
        found = build_summary_input(
            cluster, nodes_by_id, {edge['id']: edge for edge in inside[cluster['id']]}, model_id,
        )
        earlier = written.get(found['hash']) if found else None
        if earlier is not None:
            cluster.update({field: earlier[field] for field in (
                'title', 'summary', 'summary_generated_at', 'summary_input_hash',
            )}, summary_source_ids=found['source_ids'])
            carried += 1
    return carried


# --- At a question ----------------------------------------------------------------------


def summary_status(cluster, denied_source_ids, may_use):
    """Whether this reader may have the theme's stored summary, or why not."""
    if not cluster.get('summary'):
        return STATUS_NOT_WRITTEN
    source_ids = cluster.get('summary_source_ids') or []
    if not source_ids or set(source_ids).intersection(denied_source_ids or ()) or not may_use(source_ids):
        return STATUS_WITHHELD
    return STATUS_READY


def _write_one(graph_key, cluster, denied_source_ids, may_use, user_id, settings):
    """Write one theme's summary. Returns ``(cluster, status, token_usage, error code)``."""
    selection = get_knowledge_graph_extraction_model_selection(settings)
    lock = _LOCKS[int(hashlib.sha256(f"{graph_key}|{cluster['id']}".encode('utf-8')).hexdigest(), 16) % len(_LOCKS)]
    with lock:
        # Another question of this process may have written it while this one waited.
        cluster = get_cluster(graph_key, cluster['id']) or cluster
        if cluster.get('summary'):
            return cluster, summary_status(cluster, denied_source_ids, may_use), empty_token_usage(), None
        nodes = get_nodes(graph_key, cluster.get('summary_node_ids') or [], denied_document_ids=denied_source_ids)
        edges = get_edges(graph_key, cluster.get('summary_edge_ids') or [], denied_document_ids=denied_source_ids)
        denied = set(denied_source_ids or ())
        # A description can reflect any of its documents, so one that cannot be read any more
        # keeps the whole element out.
        nodes, edges = (
            {key: element for key, element in elements.items() if not _document_ids(element) & denied}
            for elements in (nodes, edges)
        )
        found = build_summary_input(cluster, nodes, edges, selection['model_id'])
        if found is None:
            return cluster, STATUS_UNAVAILABLE, empty_token_usage(), 'no_text'
        if not may_use(found['source_ids']):
            return cluster, STATUS_WITHHELD, empty_token_usage(), None
        try:
            reply = summarize_theme(
                found['text'], model_selection=selection, settings=settings, identity_context={'user_id': user_id},
            )
        except KnowledgeGraphExtractionError as error:
            return cluster, STATUS_UNAVAILABLE, error.token_usage or empty_token_usage(), error.code
        saved = save_cluster_summary(
            graph_key, cluster['id'], title=reply['title'], summary=reply['summary'],
            summary_generated_at=datetime.now(timezone.utc).isoformat(),
            summary_input_hash=found['hash'], summary_source_ids=found['source_ids'],
        )
        # None when the version was replaced meanwhile: the text still answers this question.
        shown = saved or {
            **cluster, 'title': reply['title'], 'summary': reply['summary'], 'summary_source_ids': found['source_ids'],
        }
        return shown, STATUS_WRITTEN, reply['token_usage'], None


def write_missing_summaries(
    graph_key, clusters, *, scope_type, scope_id, version, user_id, settings, denied_source_ids, may_use, limit,
):
    """Give each theme its summary, writing up to ``limit`` that are missing.

    ``may_use(source_ids)`` says whether this answer may use a text written from those documents.
    Returns ``(results, left_out, failed)``: ``{cluster id: (cluster, status)}``, how many
    were left for a later question, and the codes of those that could not be written.
    """
    results = {
        cluster['id']: (cluster, summary_status(cluster, denied_source_ids, may_use)) for cluster in clusters
    }
    if not settings.get(SUMMARIES_SETTING, True):
        return results, 0, []
    missing = [cluster for cluster in clusters if results[cluster['id']][1] == STATUS_NOT_WRITTEN]
    chosen, usage, failed, written = missing[:max(0, limit)], Counter(empty_token_usage()), [], 0
    if not chosen:
        return results, len(missing), failed
    arguments = (denied_source_ids, may_use, user_id, settings)
    with ThreadPoolExecutor(max_workers=min(SUMMARIES_AT_ONCE, len(chosen))) as pool:
        futures = [
            (cluster, pool.submit(copy_context().run, _write_one, graph_key, cluster, *arguments)) for cluster in chosen
        ]
        for cluster, future in futures:
            try:
                shown, status, spent, code = future.result()
            except Exception as error:  # noqa: BLE001 - a theme without its summary still answers
                log_event(
                    '[KNOWLEDGE_GRAPH] A theme summary could not be stored or read.',
                    extra={'graph_version': version, 'error_type': type(error).__name__},
                    level=logging.WARNING, exceptionTraceback=True,
                )
                shown, status, spent, code = cluster, STATUS_UNAVAILABLE, empty_token_usage(), 'storage'
            results[cluster['id']] = (shown, status)
            usage.update(spent)
            written += status == STATUS_WRITTEN
            if code:
                failed.append(code)
    _log(scope_type, scope_id, version, user_id, settings, written, failed, dict(usage))
    return results, len(missing) - len(chosen), failed


def _log(scope_type, scope_id, version, user_id, settings, written, failed, usage):
    """Record what was written and spent. No title, name or question is recorded."""
    if not (written or failed):
        return
    if usage['prompt_tokens'] or usage['completion_tokens']:
        log_token_usage(
            user_id=user_id, token_type='chat',
            model=get_knowledge_graph_extraction_model_selection(settings)['model_id'],
            total_tokens=usage['prompt_tokens'] + usage['completion_tokens'],
            prompt_tokens=usage['prompt_tokens'], completion_tokens=usage['completion_tokens'],
            workspace_type=scope_type,
            additional_context={'source': 'knowledge_graph', 'step': 'summarize_theme'},
            group_id=scope_id if scope_type == 'group' else None,
            public_workspace_id=scope_id if scope_type == 'public' else None,
        )
    log_knowledge_graph_activity(
        'knowledge_graph_theme_summary', user_id, scope_type, scope_id, 'succeeded' if written else 'failed',
        {
            'version': version, 'summary_count': written, 'failed_count': len(failed),
            'failure_codes': sorted(set(failed)), 'token_usage': usage,
        },
    )


__all__ = [
    'MAX_SUMMARIES_PER_QUESTION', 'STATUS_NOT_WRITTEN', 'STATUS_READY', 'STATUS_UNAVAILABLE', 'STATUS_WITHHELD',
    'STATUS_WRITTEN', 'prepare_theme_summaries', 'summary_status', 'write_missing_summaries',
]
