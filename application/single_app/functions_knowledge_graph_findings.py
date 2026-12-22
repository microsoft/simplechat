# functions_knowledge_graph_findings.py
"""What the knowledge graph did for a search, as typed findings.

``hybrid_search`` returns only rows, so what each searched graph added, or why it could not be
read, travels beside them: a caller opens ``graph_search_report`` around its searches and passes
the findings on. Without an open report a finding is only logged. This module reads no storage,
so a caller that reports findings does not load the graph.
"""

import logging
import time
from contextlib import contextmanager
from contextvars import ContextVar

from functions_appinsights import log_event


FINDING_TYPE = 'knowledge_graph_search'
STATUS_MERGED = 'merged'
STATUS_NO_MATCH = 'no_match'
STATUS_CACHED = 'cached'
STATUS_UNAVAILABLE = 'unavailable'
STATUS_INDEX_MISSING = 'index_missing'

SEARCHED_MESSAGE = '[KNOWLEDGE_GRAPH] Graph searched with AI Search.'
# What the log says when the graph took no part in a search.
MESSAGES = {
    STATUS_UNAVAILABLE: '[KNOWLEDGE_GRAPH] The graph could not be searched; the search continued without it.',
    STATUS_INDEX_MISSING: '[KNOWLEDGE_GRAPH] The entity index does not exist; the search continued without the graph.',
}

_REPORT = ContextVar('knowledge_graph_search_report', default=None)


def graph_version(graph_key):
    return int(graph_key.rsplit(':v', 1)[1]) if graph_key else None


@contextmanager
def graph_search_report():
    """Collect what the graph did for the searches run inside this block."""
    findings = []
    token = _REPORT.set(findings)
    try:
        yield findings
    finally:
        _REPORT.reset(token)


def record_graph_search(scope_type, scope_id, graph_key, status, *, stage=None, error=None,
                        entity_count=0, added_chunk_count=0, confirmed_chunk_count=0, started_at=None):
    """Log one scope's graph search and hand it to the open report, if there is one."""
    finding = {
        'type': FINDING_TYPE, 'scope_type': scope_type, 'scope_id': scope_id,
        'graph_version': graph_version(graph_key), 'status': status,
        'entity_count': entity_count, 'added_chunk_count': added_chunk_count,
        'confirmed_chunk_count': confirmed_chunk_count,
    }
    if status == STATUS_UNAVAILABLE:
        finding.update({'stage': stage, 'error_type': type(error).__name__})
    report = _REPORT.get()
    if report is not None:
        report.append(finding)
    message = MESSAGES.get(status, SEARCHED_MESSAGE)
    log_event(
        message,
        extra={
            **{key: value for key, value in finding.items() if key != 'type'},
            **({'duration_ms': round((time.monotonic() - started_at) * 1000)} if started_at else {}),
        },
        level=logging.WARNING if status == STATUS_UNAVAILABLE else logging.INFO,
        exceptionTraceback=status == STATUS_UNAVAILABLE,
    )
    return finding
