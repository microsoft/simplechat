# functions_knowledge_graph_retrieval.py
"""Evidence from a workspace's published knowledge graph.

Two callers use this module. The shared search layer (``functions_search.hybrid_search``)
adds the chunks a graph points at to what AI Search found, and the graph query
(``functions_knowledge_graph_query``) checks the elements it returns.

One rule decides what a caller may see: an entity or a relationship is shown only when a
chunk it cites was read for that caller, through the same access, document, tag and
selection filters as a search. The chunk reader is passed in, because the search layer that
owns those filters imports this module.

Only the last published version is read. Shapes are the contract in
``docs/explanation/features/KNOWLEDGE_GRAPH.md``.
"""

import time

from azure.core.exceptions import ResourceNotFoundError

from functions_knowledge_graph_findings import (
    STATUS_INDEX_MISSING,
    STATUS_MERGED,
    STATUS_NO_MATCH,
    STATUS_UNAVAILABLE,
    graph_version,
    record_graph_search,
)
from functions_knowledge_graph_settings import (
    is_knowledge_graph_allowed_for_scope,
    is_knowledge_graph_enabled_for_scope,
)
from functions_knowledge_graph_store import (
    EDGE_KIND_RELATIONSHIP,
    build_knowledge_graph_scope_key,
    get_cluster,
    get_node,
    get_nodes,
    get_published_graph_key,
    is_document_source,
    list_version_source_ids,
    query_edges,
    search_graph_entities,
)


# How much of a search the graph may read and add. Set before any measurement; the
# comparison with and without a graph is what should change them.
SEARCH_MATCHED_ENTITIES = 5
SEARCH_RELATIONSHIPS_PER_ENTITY = 20
SEARCH_MAX_REFERENCES = 40
SEARCH_REFERENCES_PER_ENTITY = 3
SEARCH_REFERENCES_PER_RELATIONSHIP = 1
# A full page of search results gives up at most one place in this many.
SEARCH_SHARE_DIVISOR = 4
CONTEXT_ITEMS_PER_CHUNK = 5
# Passages of the matched entities' themes: how many themes, and central entities of each.
SEARCH_THEMES = 2
SEARCH_ENTITIES_PER_THEME = 3

SOURCE_SEARCH = 'search'
SOURCE_GRAPH = 'graph'

AVAILABILITY_SECONDS = 60
AVAILABILITY_MAX_USERS = 5000

_AVAILABILITY = {}


# --- Which graph ------------------------------------------------------------------------

def published_graph_key_for_scope(scope_type, scope_id, settings):
    """The graph key to read for a workspace, or None when it has no graph to read.

    Nothing is read from storage unless administrators allow the workspace.
    """
    if not is_knowledge_graph_enabled_for_scope(scope_type, scope_id, settings):
        return None
    return get_published_graph_key(build_knowledge_graph_scope_key(scope_type, scope_id))


def user_has_published_graph(user_id, settings):
    """Whether any workspace this user can search has a published graph.

    It decides only whether a plan is offered the graph query, so the answer is kept for a
    minute per user. Every query checks its own workspaces again.
    """
    if not user_id or not isinstance(settings, dict) or not settings.get('enable_knowledge_graph'):
        return False
    now = time.monotonic()
    cached = _AVAILABILITY.get(user_id)
    if cached is not None and cached[0] > now:
        return cached[1]
    available = any(
        published_graph_key_for_scope(scope_type, scope_id, settings) is not None
        for scope_type, scope_id in _allowed_user_scopes(user_id, settings)
    )
    if len(_AVAILABILITY) >= AVAILABILITY_MAX_USERS:
        _AVAILABILITY.clear()
    _AVAILABILITY[user_id] = (now + AVAILABILITY_SECONDS, available)
    return available


def _allowed_user_scopes(user_id, settings):
    if is_knowledge_graph_allowed_for_scope('personal', user_id, settings):
        yield 'personal', user_id
    # The workspace modules are needed only here, when a plan is being made.
    if settings.get('enable_group_workspaces'):
        from functions_group import get_user_groups

        for group in get_user_groups(user_id):
            if is_knowledge_graph_allowed_for_scope('group', group.get('id'), settings):
                yield 'group', group['id']
    if settings.get('enable_public_workspaces'):
        from public_source_access import get_public_source_workspace_ids

        for workspace_id in get_public_source_workspace_ids(user_id) or []:
            if is_knowledge_graph_allowed_for_scope('public', workspace_id, settings):
                yield 'public', workspace_id


# --- Elements and the chunks they cite ---------------------------------------------------

def element_references(element, limit=None):
    """The chunks an element cites, one per document before a second from any of them.

    An element built from a document rather than from its text (a document or tag node) has
    no chunk, so the document itself is the reference. Conversations, memories and the like
    are not in the document indexes, so they are never a reference here.
    """
    by_document = {}
    for reference in element.get('source_refs') or []:
        document_id, chunk_id = reference.get('document_id'), reference.get('chunk_id')
        if document_id and chunk_id and is_document_source(document_id):
            by_document.setdefault(document_id, {})[(document_id, chunk_id)] = None
    for document_id in element.get('source_document_ids') or []:
        if is_document_source(document_id):
            by_document.setdefault(document_id, {(document_id, None): None})
    queues = [list(references) for references in by_document.values()]
    ordered = [
        queue[position] for position in range(max(map(len, queues), default=0))
        for queue in queues if position < len(queue)
    ]
    return ordered if limit is None else ordered[:limit]


def _describe(node):
    return {'id': node['id'], 'name': node.get('name'), 'type': node.get('entity_type') or node.get('node_kind')}


def collect_graph_references(query, query_vector, graph_key):
    """The entities a query matches, and the chunks they and their relationships cite.

    Returns ``(references, contexts, entity_count)``: chunk references best first, and for
    each one the entities and relationships that cite it.
    """
    # Only a document's passage can join a search, so what comes from conversations and the like
    # alone is left out for everyone. That keeps one result for all, which the search cache needs,
    # and nothing found or counted here depends on a conversation some of them cannot open.
    content = [key for key in list_version_source_ids(graph_key) if not is_document_source(key)]
    denied = {'denied_document_ids': content} if content else {}
    matches = search_graph_entities(
        graph_key, search_text=query, vector=query_vector, top=SEARCH_MATCHED_ENTITIES, **denied,
    )
    references, contexts, relationship_references, theme_references = {}, {}, {}, {}
    theme_ids = {}

    def cite(element, limit, field, description, into):
        for reference in element_references(element, limit):
            into.setdefault(reference, None)
            context = contexts.setdefault(reference, {'entities': [], 'relationships': []})
            if description not in context[field] and len(context[field]) < CONTEXT_ITEMS_PER_CHUNK:
                context[field].append(description)

    entity_count = 0
    for match in matches:
        entity = get_node(graph_key, match['node_id'], **denied)
        if entity is None:
            continue
        entity_count += 1
        theme_ids.update(dict.fromkeys((entity.get('cluster_ids') or [])[:1]))
        cite(entity, SEARCH_REFERENCES_PER_ENTITY, 'entities', _describe(entity), references)
        # Heaviest first. A link to a document or tag says only where the entity was read, which
        # its references already do.
        for edge in query_edges(
            graph_key, node_id=entity['id'], edge_kind=EDGE_KIND_RELATIONSHIP,
            page_size=SEARCH_RELATIONSHIPS_PER_ENTITY, **denied,
        )['items']:
            cite(edge, SEARCH_REFERENCES_PER_RELATIONSHIP, 'relationships', {
                'source': edge['source_node_name'],
                'type': edge.get('relationship_type'),
                'target': edge['target_node_name'],
            }, relationship_references)
    # Last, what is central to the subjects those entities belong to. Themes come from documents
    # only, so this too is one result for everyone.
    for theme_id in list(theme_ids)[:SEARCH_THEMES]:
        theme = get_cluster(graph_key, theme_id)
        central = (theme or {}).get('top_node_ids', [])[:SEARCH_ENTITIES_PER_THEME]
        members = get_nodes(graph_key, central, **denied)
        for node_id in central:
            if node_id in members:
                cite(
                    members[node_id], SEARCH_REFERENCES_PER_RELATIONSHIP, 'entities', _describe(members[node_id]),
                    theme_references,
                )
    ordered = list({**references, **relationship_references, **theme_references})[:SEARCH_MAX_REFERENCES]
    return ordered, contexts, entity_count


# --- Merging with AI Search --------------------------------------------------------------

def merge_graph_rows(search_rows, graph_rows, top_n):
    """Add graph rows after the search rows they do not repeat, within ``top_n``.

    Search rows keep their order and score. When they already fill the page, the lowest of
    them make room for at most a quarter of it. A graph row takes the score of the last
    search row, so a caller that sorts by score keeps this order; the two scores are not
    comparable and none is invented.
    """
    present = {row['id'] for row in search_rows}
    added = [row for row in graph_rows if row['id'] not in present]
    added = added[:max(top_n // SEARCH_SHARE_DIVISOR, top_n - len(search_rows))]
    kept = search_rows[:max(0, top_n - len(added))]
    score = kept[-1]['score'] if kept else 0.0
    return kept + [{**row, 'score': score} for row in added]


def add_graph_evidence(search_rows, *, query, query_vector, graph_keys, read_chunks, top_n):
    """Merge every searched graph's evidence into one page of search rows.

    ``graph_keys`` maps ``(scope_type, scope_id)`` to a published graph key and
    ``read_chunks(scope_type, scope_id, references)`` returns ``{reference: row}`` for the
    references the caller may read. A graph that fails is reported and leaves the rows as
    they are. Returns ``(rows, complete)``; ``complete`` is False when any graph failed.
    """
    rows, graph_rows, counts, complete = list(search_rows), [], [], True
    for (scope_type, scope_id), graph_key in graph_keys.items():
        started_at, stage = time.monotonic(), 'graph_search'
        try:
            references, contexts, entity_count = collect_graph_references(query, query_vector, graph_key)
            stage = 'evidence_read'
            readable = read_chunks(scope_type, scope_id, references) if references else {}
        except ResourceNotFoundError:
            # An administrator creates the entity index. Until then a version is published
            # without it, which is a state of the installation and not a failure.
            record_graph_search(scope_type, scope_id, graph_key, STATUS_INDEX_MISSING, started_at=started_at)
            continue
        except Exception as error:
            complete = False
            record_graph_search(
                scope_type, scope_id, graph_key, STATUS_UNAVAILABLE, stage=stage, error=error,
                started_at=started_at,
            )
            continue
        found = {}
        for reference in references:
            row = readable.get(reference)
            if row is None:
                continue
            context = found.setdefault(row['id'], (row, {
                'graph_version': graph_version(graph_key), 'entities': [], 'relationships': [],
            }))[1]
            for field in ('entities', 'relationships'):
                context[field].extend(item for item in contexts[reference][field] if item not in context[field])
        counts.append((scope_type, scope_id, graph_key, entity_count, set(found), started_at))
        graph_rows.append([
            {**row, 'retrieval_sources': [SOURCE_GRAPH], 'graph_context': context}
            for row, context in found.values()
        ])

    # One row from each graph in turn, so the first workspace does not take every place.
    interleaved = [
        scope_rows[position] for position in range(max(map(len, graph_rows), default=0))
        for scope_rows in graph_rows if position < len(scope_rows)
    ]
    contexts_by_id = {row['id']: row['graph_context'] for row in interleaved}
    if interleaved:
        searched = {row['id'] for row in rows}
        rows = [
            {**row, 'retrieval_sources': [SOURCE_SEARCH, SOURCE_GRAPH], 'graph_context': contexts_by_id[row['id']]}
            if row['id'] in contexts_by_id else {**row, 'retrieval_sources': [SOURCE_SEARCH]}
            for row in rows
        ]
        rows = merge_graph_rows(rows, interleaved, top_n)
    else:
        searched = set()
    returned = {row['id'] for row in rows}
    for scope_type, scope_id, graph_key, entity_count, chunk_ids, started_at in counts:
        record_graph_search(
            scope_type, scope_id, graph_key, STATUS_MERGED if chunk_ids else STATUS_NO_MATCH,
            entity_count=entity_count, added_chunk_count=len((chunk_ids & returned) - searched),
            confirmed_chunk_count=len(chunk_ids & searched & returned), started_at=started_at,
        )
    return rows, complete
