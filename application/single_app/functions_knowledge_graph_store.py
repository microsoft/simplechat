# functions_knowledge_graph_store.py
"""Storage of the workspace knowledge graph.

This is the only module that touches the ``graph_extractions``, ``graph_elements`` and
``graph_versions`` Cosmos containers and the ``simplechat-graph-index`` AI Search index.
The shapes and names are the shared contract in
``docs/explanation/features/KNOWLEDGE_GRAPH.md``.

It stores and reads; it does not decide whether the feature is enabled or whether a caller
may read a workspace. A reader says which documents its caller may read
(``get_denied_document_ids``) and passes the result to every element read, which then leaves
out the nodes and edges that come only from other documents.
"""

import hashlib
import json
import logging
import uuid
from datetime import datetime, timedelta, timezone

from azure.core import MatchConditions
from azure.core.exceptions import AzureError, ResourceNotFoundError
from azure.cosmos import exceptions
from azure.search.documents.models import VectorizedQuery

from config import (
    CLIENTS,
    cosmos_graph_elements_container,
    cosmos_graph_extractions_container,
    cosmos_graph_versions_container,
)
from cosmos_document_utils import normalize_cosmos_document
from functions_appinsights import log_event
from functions_document_revisions import _execute_document_search_write
from functions_embedding_compatibility import (
    REMOTE_OPTIONS,
    active_embedding_profile,
    assert_embedding_vector_current,
    embedding_search_filter,
    read_embedding_settings,
    search_with_embedding_profile,
)
from functions_settings import get_settings


SCOPE_TYPES = frozenset({'personal', 'group', 'public'})
SOURCE_DOCUMENT = 'document'
SOURCE_CONVERSATION = 'conversation'
SOURCE_MEMORY = 'memory'
SOURCE_GENERATED_FILE = 'generated_file'
SOURCE_PROMPT = 'prompt'
SOURCE_AGENT = 'agent'
# What a graph holds beside documents. A document is named by its id, any other source by
# "<source type>:<id>", in jobs, extractions and source_document_ids alike.
CONTENT_SOURCE_TYPES = (SOURCE_CONVERSATION, SOURCE_MEMORY, SOURCE_GENERATED_FILE, SOURCE_PROMPT, SOURCE_AGENT)
SOURCE_TYPES = frozenset({SOURCE_DOCUMENT, *CONTENT_SOURCE_TYPES})
ELEMENT_TYPES = frozenset({'node', 'edge', 'cluster'})
INVALID_ID_CHARACTERS = frozenset('/\\?#')
NODE_KINDS = frozenset({
    'entity', 'document', 'tag', 'classification', 'table', 'column', 'workspace', *CONTENT_SOURCE_TYPES,
})
# The property that types an element, and the order of each node sort.
ELEMENT_TYPE_FIELDS = {'node': 'entity_type', 'edge': 'relationship_type'}
NODE_SORTS = {'name': 'name_normalized ASC', 'degree': 'degree DESC'}
# An edge between two entities is a relationship. Every other edge is a link, to a document,
# tag, classification, table, column or conversation node, which has no entity type.
EDGE_KIND_RELATIONSHIP = 'relationship'
EDGE_KIND_LINK = 'link'
EDGE_KIND_CONDITIONS = {
    EDGE_KIND_RELATIONSHIP: "(c.source_entity_type != '' AND c.target_entity_type != '')",
    EDGE_KIND_LINK: "(c.source_entity_type = '' OR c.target_entity_type = '')",
}

VERSION_BUILDING = 'building'
VERSION_PUBLISHED = 'published'
VERSION_SUPERSEDED = 'superseded'
# What a workspace's graph is doing, for people who run the installation.
WORKSPACE_BUILDING = 'building'
WORKSPACE_QUEUED = 'queued'
WORKSPACE_FAILED = 'failed'
WORKSPACE_READY = 'ready'
WORKSPACE_NOT_BUILT = 'not_built'
ONTOLOGY_ORIGINS = frozenset({'proposed', 'edited'})

RETAINED_VERSIONS_SETTING = 'knowledge_graph_retained_versions'
DEFAULT_RETAINED_VERSIONS = 2

# Cosmos refuses items and transactional batches over 2 MB. The margin leaves room for the
# fields Cosmos adds and for the batch envelope.
MAX_ITEM_BYTES = 1_800_000
MAX_BATCH_OPERATIONS = 100
MAX_PAGE_SIZE = 200
MAX_NEIGHBORHOOD_DEPTH = 3
MAX_NEIGHBORHOOD_NODES = 1000
NEIGHBORHOOD_EDGES_PER_NODE = 5
QUERY_ID_BATCH = 200
SEARCH_BATCH_DOCUMENTS = 200
DENIED_SEARCH_FACTOR = 5
MAX_WRITE_ATTEMPTS = 8

GRAPH_SEARCH_CLIENT = 'search_client_graph'
GRAPH_SEARCH_SELECT = ['node_id', 'name', 'entity_type', 'description']
# ``tables`` is only filled for a tabular file.
EXTRACTION_LISTS = ('entities', 'relationships', 'tables')
TOKEN_FIELDS = ('prompt_tokens', 'completion_tokens')


class KnowledgeGraphStoreError(RuntimeError):
    """A graph storage operation could not be completed as asked."""


class KnowledgeGraphItemTooLargeError(KnowledgeGraphStoreError):
    """One indivisible item is over the Cosmos item limit."""


class KnowledgeGraphVersionError(KnowledgeGraphStoreError):
    """The version does not exist or is not in a state that allows the operation."""


class KnowledgeGraphVersionSupersededError(KnowledgeGraphVersionError):
    """A newer version than the one being published is already published."""


# --- Keys -------------------------------------------------------------------------------


def build_knowledge_graph_scope_key(scope_type, scope_id):
    """Return ``<scope_type>:<scope_id>``, or None when either part is missing or unknown."""
    normalized_type = str(scope_type or '').strip().lower()
    normalized_id = str(scope_id or '').strip()
    if normalized_type not in SCOPE_TYPES or not normalized_id:
        return None
    return f'{normalized_type}:{normalized_id}'


def build_content_source_id(source_type, item_id):
    """Return the id a conversation, memory, generated file, prompt or agent has in a graph."""
    if source_type not in CONTENT_SOURCE_TYPES or not item_id:
        raise ValueError('A content source needs a known type and an id.')
    return f'{source_type}:{item_id}'


def split_source_id(source_id):
    """Return ``(source_type, item_id)``. An id without a known type is a document's."""
    source_type, separator, item_id = str(source_id).partition(':')
    if separator and source_type in CONTENT_SOURCE_TYPES:
        return source_type, item_id
    return SOURCE_DOCUMENT, source_id


def is_document_source(source_id):
    return split_source_id(source_id)[0] == SOURCE_DOCUMENT


def _build_graph_key(scope_key, version):
    return f'{scope_key}:v{version}'


def _parse_graph_key(graph_key):
    scope_key, separator, version = str(graph_key or '').rpartition(':v')
    if not separator or not scope_key or not version.isdecimal():
        raise ValueError('A graph key has the form "<scope_key>:v<version>".')
    return scope_key, int(version)


def _require_scope_key(scope_key):
    if not isinstance(scope_key, str) or not scope_key.strip():
        raise ValueError('A scope key is required.')
    return scope_key


# --- Cosmos helpers ---------------------------------------------------------------------


def _now_iso():
    return datetime.now(timezone.utc).isoformat()


def _wire_bytes(value):
    """Size as the SDK sends it, where non-ASCII characters are escaped."""
    return len(json.dumps(value, separators=(',', ':')))


def _stored_bytes(item):
    """UTF-8 size of a stored item without the fields Cosmos adds."""
    return len(json.dumps(_clean(item), separators=(',', ':'), ensure_ascii=False).encode('utf-8'))


def _clean(item):
    """Return the item as this module wrote it, without Cosmos system fields."""
    return {key: value for key, value in normalize_cosmos_document(item).items() if not key.startswith('_')}


def _read_item(container, item_id, partition_key):
    try:
        return normalize_cosmos_document(container.read_item(item=item_id, partition_key=partition_key))
    except exceptions.CosmosResourceNotFoundError:
        return None


def _query(container, partition_key, query, parameters=()):
    """Run a query that stays inside one partition."""
    return container.query_items(
        query=query,
        parameters=[{'name': name, 'value': value} for name, value in parameters],
        partition_key=partition_key,
    )


def _run_batches(container, partition_key, operations):
    """Run ``(operation, size)`` pairs in transactional batches within the Cosmos limits."""
    batch, batch_bytes = [], 0
    for operation, size in operations:
        if batch and (len(batch) >= MAX_BATCH_OPERATIONS or batch_bytes + size > MAX_ITEM_BYTES):
            container.execute_item_batch(batch_operations=batch, partition_key=partition_key)
            batch, batch_bytes = [], 0
        batch.append(operation)
        batch_bytes += size
    if batch:
        container.execute_item_batch(batch_operations=batch, partition_key=partition_key)


def _delete_ids(container, partition_key, item_ids):
    # Read every id first: deleting while paging would move the query's continuation.
    _run_batches(container, partition_key, [(('delete', (item_id,)), 0) for item_id in list(item_ids)])


def _update_item(container, item_id, partition_key, change, *, default=None):
    """Read, change and conditionally write one item, retrying when another writer got in first.

    ``change`` edits the item in place and may raise to abandon the write. Without a
    ``default`` a missing item is left missing and None is returned.
    """
    for _ in range(MAX_WRITE_ATTEMPTS):
        current = _read_item(container, item_id, partition_key)
        if current is None and default is None:
            return None
        item = _clean(current) if current is not None else dict(default)
        change(item)
        try:
            if current is None:
                saved = container.create_item(body=item)
            else:
                saved = container.replace_item(
                    item=item_id, body=item,
                    etag=current['_etag'], match_condition=MatchConditions.IfNotModified,
                )
            return _clean(saved)
        except (exceptions.CosmosResourceExistsError, exceptions.CosmosAccessConditionFailedError):
            continue  # Another writer changed the item; apply the change to its version.
    raise KnowledgeGraphStoreError('The knowledge graph record kept changing. Try again.')


# --- Workspace state --------------------------------------------------------------------


def _empty_workspace_state(scope_key):
    return {
        'id': scope_key,
        'scope_key': scope_key,
        'item_type': 'workspace_state',
        'published_version': None,
        'building_version': None,
        'build': None,
        'ontology_revision': None,
        'node_count': 0,
        'edge_count': 0,
        'size_bytes': 0,
        'updated_at': None,
    }


def _update_workspace_state(scope_key, change):
    def apply(state):
        change(state)
        state['updated_at'] = _now_iso()

    return _update_item(
        cosmos_graph_versions_container, scope_key, scope_key, apply,
        default=_empty_workspace_state(scope_key),
    )


def get_workspace_graph_state(scope_key):
    """Return the workspace's graph state; a workspace without one gets the empty state."""
    _require_scope_key(scope_key)
    state = _read_item(cosmos_graph_versions_container, scope_key, scope_key)
    return _clean(state) if state is not None else _empty_workspace_state(scope_key)


def get_published_graph_key(scope_key):
    """Return the graph key readers use, or None when nothing is published."""
    version = get_workspace_graph_state(scope_key).get('published_version')
    return _build_graph_key(scope_key, version) if version else None


# --- Extractions ------------------------------------------------------------------------


def _split_extraction_part(base, part):
    """Split one part's lists so that each stored item fits in Cosmos."""
    def new_piece():
        return {**base, **{field: [] for field in EXTRACTION_LISTS}}

    # Digits of part and part_count are the only fields that change size later.
    empty_bytes = _wire_bytes(new_piece()) + 32
    split, used = [new_piece()], empty_bytes
    for field in EXTRACTION_LISTS:
        for entry in part.get(field) or []:
            size = _wire_bytes(entry) + 1
            if empty_bytes + size > MAX_ITEM_BYTES:
                raise KnowledgeGraphItemTooLargeError('One extracted entry is too large to store.')
            if used + size > MAX_ITEM_BYTES:
                split.append(new_piece())
                used = empty_bytes
            split[-1][field].append(entry)
            used += size
    return split


def save_extraction_parts(source_type, source_id, source_revision, scope_key, parts):
    """Store the model output of one source revision, replacing an earlier save of it.

    ``parts`` holds one or more ``{extraction_model, ontology_revision, text_revision, entities,
    relationships, tables, token_usage}``. A part over the Cosmos item limit is split further.
    Returns the number of items stored.
    """
    if source_type not in SOURCE_TYPES:
        raise ValueError(f"The source type must be one of: {', '.join(sorted(SOURCE_TYPES))}.")
    _require_scope_key(scope_key)
    source_id, source_revision = str(source_id or '').strip(), str(source_revision or '').strip()
    if not source_id or not source_revision:
        raise ValueError('A source id and revision are required.')
    if not parts:
        raise ValueError('At least one extraction part is required.')

    save_id, created_at, items = uuid.uuid4().hex, _now_iso(), []
    for part in parts:
        usage = part.get('token_usage') or {}
        base = {
            'id': f'{source_id}:{source_revision}:0',
            'source_type': source_type,
            'source_id': source_id,
            'source_revision': source_revision,
            'scope_key': scope_key,
            'part': 0,
            'part_count': 0,
            'save_id': save_id,
            'extraction_model': part.get('extraction_model'),
            'ontology_revision': part.get('ontology_revision'),
            'text_revision': part.get('text_revision'),
            'token_usage': {field: int(usage.get(field) or 0) for field in TOKEN_FIELDS},
            'created_at': created_at,
        }
        split = _split_extraction_part(base, part)
        for continuation in split[1:]:
            # The tokens were spent once, so only the first piece carries them.
            continuation['token_usage'] = dict.fromkeys(TOKEN_FIELDS, 0)
        items.extend(split)

    for index, item in enumerate(items):
        item.update({
            'id': f'{source_id}:{source_revision}:{index}', 'part': index, 'part_count': len(items),
        })
        # Lets storage be summed by a query. Set last, so it is the size of everything else.
        item['size_bytes'] = _stored_bytes(item)
    _run_batches(
        cosmos_graph_extractions_container, source_id,
        ((('upsert', (item,)), _wire_bytes(item)) for item in items),
    )
    _delete_ids(cosmos_graph_extractions_container, source_id, _query(
        cosmos_graph_extractions_container, source_id,
        'SELECT VALUE c.id FROM c WHERE c.source_revision = @revision AND c.part >= @part_count',
        (('@revision', source_revision), ('@part_count', len(items))),
    ))
    return len(items)


def _join_extraction_parts(parts):
    """One extraction from its stored parts, or None when a save did not finish."""
    if not parts:
        return None
    first = parts[0]
    if (
        [part['part'] for part in parts] != list(range(first['part_count']))
        or any(part['save_id'] != first['save_id'] for part in parts)
    ):
        return None

    extraction = {key: value for key, value in first.items() if key not in ('id', 'part', 'save_id', 'size_bytes')}
    for field in EXTRACTION_LISTS:
        # An extraction saved before a list was added to the contract does not have it.
        extraction[field] = [entry for part in parts for entry in part.get(field) or []]
    extraction['token_usage'] = {
        field: sum(part['token_usage'][field] for part in parts) for field in TOKEN_FIELDS
    }
    return extraction


def get_extraction(source_id, source_revision):
    """Return one source revision's extraction as a single object, or None.

    None also covers a save that did not finish: its parts are incomplete or come from
    two different saves.
    """
    source_id, source_revision = str(source_id or '').strip(), str(source_revision or '').strip()
    if not source_id or not source_revision:
        return None
    return _join_extraction_parts([_clean(item) for item in _query(
        cosmos_graph_extractions_container, source_id,
        'SELECT * FROM c WHERE c.source_revision = @revision ORDER BY c.part',
        (('@revision', source_revision),),
    )])


def get_extraction_of_text(source_id, text_revision):
    """Return the stored extraction for which the model read exactly this text, or None.

    A source that is read from its file as well is stored under a revision that also names the
    file and the reader. ``text_revision`` names the text alone, so what the model found in it
    can be used again when only the reader changed. An extraction saved before the field existed
    has the text's revision as its own.
    """
    source_id, text_revision = str(source_id or '').strip(), str(text_revision or '').strip()
    if not source_id or not text_revision:
        return None
    by_revision = {}
    for item in _query(
        cosmos_graph_extractions_container, source_id,
        'SELECT * FROM c WHERE c.text_revision = @text_revision ORDER BY c.part',
        (('@text_revision', text_revision),),
    ):
        by_revision.setdefault(item['source_revision'], []).append(_clean(item))
    for parts in by_revision.values():
        extraction = _join_extraction_parts(parts)
        if extraction is not None:
            return extraction
    return get_extraction(source_id, text_revision)


# --- Graph elements ---------------------------------------------------------------------


def _normalize_name(value):
    return ' '.join(str(value or '').split()).casefold()


def _require_text(item, fields):
    for field in fields:
        if not isinstance(item.get(field), str) or not item[field].strip():
            raise ValueError(f"A graph {item['item_type']} needs {field}.")


def _prepare_element(graph_key, scope_key, version, source):
    item = {key: value for key, value in source.items() if not key.startswith('_')}
    item_type, item_id = item.get('item_type'), item.get('id')
    if item_type not in ELEMENT_TYPES:
        raise ValueError('A graph element must be a node, an edge or a cluster.')
    if not isinstance(item_id, str) or not item_id or INVALID_ID_CHARACTERS.intersection(item_id):
        raise ValueError('A graph element needs an id without "/", "\\", "?" or "#".')
    if item_type in ('node', 'edge'):
        # Readers decide access from this list, so an element without a source is not stored.
        sources = item.get('source_document_ids')
        if not isinstance(sources, list) or not sources or not all(isinstance(s, str) and s for s in sources):
            raise ValueError('Every node and edge needs source_document_ids.')
        if not set(item.get('required_source_ids') or []).issubset(sources):
            raise ValueError('required_source_ids must also be in source_document_ids.')
    item.update({'graph_key': graph_key, 'scope_key': scope_key, 'version': version})
    if item_type == 'node':
        _require_text(item, ('name',))
        if item.get('node_kind') not in NODE_KINDS:
            raise ValueError('A graph node needs a known node_kind.')
        item['name_normalized'] = _normalize_name(item['name'])
        item.setdefault('degree', 0)
        item.setdefault('aliases', [])
    elif item_type == 'edge':
        # The end names are stored with the edge so that edges are listed and searched in one
        # query. A version is never rebuilt in place, so they cannot fall behind the nodes.
        _require_text(item, (
            'source_node_id', 'target_node_id', 'relationship_type', 'source_node_name', 'target_node_name',
        ))
        for end in ('source', 'target'):
            item[f'{end}_node_name_normalized'] = _normalize_name(item[f'{end}_node_name'])
            item[f'{end}_entity_type'] = item.get(f'{end}_entity_type') or ''
        item.setdefault('weight', 0)
    else:
        for field in ('level', 'node_count'):
            if not isinstance(item.get(field), int) or isinstance(item[field], bool) or item[field] < 0:
                raise ValueError(f'A graph cluster needs {field}.')
        item.setdefault('parent_cluster_id', None)
        item.setdefault('sub_theme_count', 0)
        item.setdefault('document_count', None)
        item.setdefault('top_node_ids', [])
        for field in ('title', 'summary', 'summary_generated_at'):
            item.setdefault(field, None)
    size = _wire_bytes(item)
    if size > MAX_ITEM_BYTES:
        raise KnowledgeGraphItemTooLargeError(
            f'The graph {item_type} is {size} bytes, over the limit of {MAX_ITEM_BYTES}.'
        )
    return ('upsert', (item,)), size


def write_graph_elements(graph_key, items):
    """Create or replace nodes, edges and clusters of a building or published version.

    Returns the number of elements written. Every item is checked before the first write.
    """
    scope_key, version = _parse_graph_key(graph_key)
    record = _read_item(cosmos_graph_versions_container, graph_key, scope_key)
    if record is None or record.get('status') not in (VERSION_BUILDING, VERSION_PUBLISHED):
        raise KnowledgeGraphVersionError('This graph version does not accept writes.')
    items = list(items)
    operations = [_prepare_element(graph_key, scope_key, version, item) for item in items]
    if record['status'] == VERSION_PUBLISHED:
        # A reader is denied only documents the version lists, so a new one is listed first.
        _record_version_documents(graph_key, scope_key, {
            document_id for item in items for document_id in item.get('source_document_ids') or []
        })
    _run_batches(cosmos_graph_elements_container, graph_key, operations)
    return len(operations)


def _record_version_documents(graph_key, scope_key, document_ids):
    """Add documents to the list of those a version's elements come from."""
    def add(item):
        item['document_ids'] = sorted(document_ids.union(item.get('document_ids') or []))

    if _update_item(cosmos_graph_versions_container, graph_key, scope_key, add) is None:
        raise KnowledgeGraphVersionError('The graph version was deleted while it was being written.')


# --- Access to elements -----------------------------------------------------------------

# True for an element with at least one source document that is not denied.
READABLE_ELEMENT = 'EXISTS(SELECT VALUE d FROM d IN c.source_document_ids WHERE NOT ARRAY_CONTAINS(@denied, d))'
# True unless the element needs all of certain sources and one of them is denied. A link between
# two sources, such as a conversation and a document it cites, names both, so it needs both.
REQUIRED_READABLE = 'NOT EXISTS(SELECT VALUE r FROM r IN c.required_source_ids WHERE ARRAY_CONTAINS(@denied, r))'


def get_denied_document_ids(graph_key, readable_document_ids):
    """Return the version's documents that a caller who can read only the given ones may not see.

    The element reads take the result as ``denied_document_ids``. It is normally short or
    empty, where the list of readable documents grows with the workspace. A document deleted
    since the build is denied, because nobody can read it any more, and so is one that was
    excluded from the build.
    """
    if not graph_key:
        return []
    scope_key, _ = _parse_graph_key(graph_key)
    record = _read_item(cosmos_graph_versions_container, graph_key, scope_key)
    if record is None or not isinstance(record.get('document_ids'), list):
        # Without the list nothing can be denied, so the read stops instead.
        raise KnowledgeGraphVersionError('The graph version does not list its documents.')
    return sorted(
        set(record['document_ids']).difference(readable_document_ids).union(record.get('excluded_document_ids') or [])
    )


def _readable_conditions(denied_document_ids):
    """Return the condition and parameters that apply a denied list; None applies no filter."""
    if denied_document_ids is None:
        return [], []
    return [READABLE_ELEMENT, REQUIRED_READABLE], [('@denied', list(denied_document_ids))]


def list_version_source_ids(graph_key):
    """Return the ids of every document and other source a version's elements come from."""
    if not graph_key:
        return []
    record = _read_item(cosmos_graph_versions_container, graph_key, _parse_graph_key(graph_key)[0])
    return list((record or {}).get('document_ids') or [])


def _edge_conditions(edge_kind, denied_document_ids):
    """Return the condition and parameters of an edge read; an ``edge_kind`` of None keeps every edge."""
    conditions, parameters = _readable_conditions(denied_document_ids)
    if edge_kind is not None:
        if edge_kind not in EDGE_KIND_CONDITIONS:
            raise ValueError('The edge kind must be "relationship" or "link".')
        conditions.insert(0, EDGE_KIND_CONDITIONS[edge_kind])
    return ["c.item_type = 'edge'", *conditions], parameters


def _page_bounds(page, page_size):
    page, page_size = max(1, int(page)), min(MAX_PAGE_SIZE, max(1, int(page_size)))
    return page, page_size


def _query_page(graph_key, conditions, parameters, order, page, page_size):
    page, page_size = _page_bounds(page, page_size)
    if not graph_key:
        return {'items': [], 'page': page, 'page_size': page_size, 'total': 0}
    where = ' AND '.join(conditions)
    total = next(iter(_query(
        cosmos_graph_elements_container, graph_key, f'SELECT VALUE COUNT(1) FROM c WHERE {where}', parameters,
    )), 0)
    items = _query(
        cosmos_graph_elements_container, graph_key,
        f'SELECT * FROM c WHERE {where} ORDER BY c.{order} OFFSET @offset LIMIT @limit',
        (*parameters, ('@offset', (page - 1) * page_size), ('@limit', page_size)),
    ) if total else ()
    return {'items': [_clean(item) for item in items], 'page': page, 'page_size': page_size, 'total': total}


def query_nodes(
    graph_key, *, query=None, entity_type=None, node_kind=None, sort='name', page=1, page_size=50,
    denied_document_ids=None, cluster_id=None,
):
    """Return a page of nodes. ``query`` matches names and aliases.

    ``sort`` is ``name``, or ``degree`` for the most connected first. ``cluster_id`` keeps the
    members of one theme or sub-theme.
    """
    if sort not in NODE_SORTS:
        raise ValueError('The sort must be "name" or "degree".')
    conditions, parameters = _readable_conditions(denied_document_ids)
    conditions.insert(0, "c.item_type = 'node'")
    normalized_query = _normalize_name(query)
    if normalized_query:
        conditions.append(
            '(CONTAINS(c.name_normalized, @query) OR '
            'EXISTS(SELECT VALUE a FROM a IN c.aliases WHERE CONTAINS(a, @query, true)))'
        )
        parameters.append(('@query', normalized_query))
    if entity_type:
        conditions.append('c.entity_type = @entity_type')
        parameters.append(('@entity_type', entity_type))
    if node_kind:
        conditions.append('c.node_kind = @node_kind')
        parameters.append(('@node_kind', node_kind))
    if cluster_id:
        conditions.append('ARRAY_CONTAINS(c.cluster_ids, @cluster_id)')
        parameters.append(('@cluster_id', cluster_id))
    return _query_page(graph_key, conditions, parameters, NODE_SORTS[sort], page, page_size)


def query_edges(
    graph_key, *, query=None, relationship_type=None, node_id=None, page=1, page_size=50,
    denied_document_ids=None, edge_kind=None,
):
    """Return a page of edges, heaviest first.

    ``query`` matches the name of either end; ``node_id`` keeps the edges that touch that node;
    ``edge_kind`` keeps only relationships between entities, or only links to other nodes.
    """
    conditions, parameters = _edge_conditions(edge_kind, denied_document_ids)
    normalized_query = _normalize_name(query)
    if normalized_query:
        conditions.append(
            '(CONTAINS(c.source_node_name_normalized, @query) OR CONTAINS(c.target_node_name_normalized, @query))'
        )
        parameters.append(('@query', normalized_query))
    if relationship_type:
        conditions.append('c.relationship_type = @relationship_type')
        parameters.append(('@relationship_type', relationship_type))
    if node_id:
        conditions.append('(c.source_node_id = @node_id OR c.target_node_id = @node_id)')
        parameters.append(('@node_id', node_id))
    return _query_page(graph_key, conditions, parameters, 'weight DESC', page, page_size)


def count_elements(graph_key, item_type, *, type_name=None, denied_document_ids=None):
    """Count a version's nodes or edges, of one entity or relationship type when given."""
    type_field = ELEMENT_TYPE_FIELDS[item_type]
    if not graph_key:
        return 0
    conditions, parameters = _readable_conditions(denied_document_ids)
    conditions.insert(0, f"c.item_type = '{item_type}'")
    if type_name is not None:
        conditions.append(f'c.{type_field} = @type_name')
        parameters.append(('@type_name', type_name))
    return next(iter(_query(
        cosmos_graph_elements_container, graph_key,
        f"SELECT VALUE COUNT(1) FROM c WHERE {' AND '.join(conditions)}", parameters,
    )), 0)


def get_node(graph_key, node_id, *, denied_document_ids=None):
    """Return one node, or None."""
    if not graph_key or not node_id or INVALID_ID_CHARACTERS.intersection(node_id):
        return None
    item = _read_item(cosmos_graph_elements_container, node_id, graph_key)
    if item is None or item.get('item_type') != 'node':
        return None
    if denied_document_ids is not None:
        denied = set(denied_document_ids)
        if not set(item['source_document_ids']).difference(denied) or denied.intersection(
            item.get('required_source_ids') or []
        ):
            return None
    return _clean(item)


def get_nodes(graph_key, node_ids, *, denied_document_ids=None):
    """Return ``{node id: node}`` for the given ids, leaving out what is not there or is denied."""
    node_ids = [node_id for node_id in dict.fromkeys(node_ids) if node_id]
    if not graph_key or not node_ids:
        return {}
    return _nodes_by_id(graph_key, node_ids, denied_document_ids)


def get_edges(graph_key, edge_ids, *, denied_document_ids=None):
    """Return ``{edge id: edge}`` for the given ids, leaving out what is not there or is denied."""
    edge_ids = [edge_id for edge_id in dict.fromkeys(edge_ids) if edge_id]
    if not graph_key or not edge_ids:
        return {}
    return _nodes_by_id(graph_key, edge_ids, denied_document_ids, item_type='edge')


# --- Themes -----------------------------------------------------------------------------
#
# A theme is a ``cluster`` element. Its members are the nodes that list it in ``cluster_ids``,
# so who sees which member is decided by the node reads above, never by the cluster.


def query_clusters(graph_key, *, level=0, parent_cluster_id=None, page=1, page_size=50):
    """Return a page of a version's themes of one level, the largest first.

    Nothing is filtered for a reader here. ``count_cluster_members`` says what one reader has of each.
    """
    conditions, parameters = ["c.item_type = 'cluster'", 'c.level = @level'], [('@level', int(level))]
    if parent_cluster_id:
        conditions.append('c.parent_cluster_id = @parent_cluster_id')
        parameters.append(('@parent_cluster_id', parent_cluster_id))
    return _query_page(graph_key, conditions, parameters, 'node_count DESC', page, page_size)


def list_clusters(graph_key):
    """Return every theme and sub-theme of a version."""
    if not graph_key:
        return []
    return [_clean(item) for item in _query(
        cosmos_graph_elements_container, graph_key, "SELECT * FROM c WHERE c.item_type = 'cluster'",
    )]


def get_cluster(graph_key, cluster_id):
    """Return one theme or sub-theme, or None."""
    if not graph_key or not cluster_id or INVALID_ID_CHARACTERS.intersection(cluster_id):
        return None
    item = _read_item(cosmos_graph_elements_container, cluster_id, graph_key)
    return _clean(item) if item is not None and item.get('item_type') == 'cluster' else None


def count_cluster_members(graph_key, denied_document_ids):
    """Return ``{cluster id: members}`` counting only the nodes one reader may see.

    It reads the theme list of every node the reader has, so callers use it only when the
    reader is denied something that can change a count; otherwise a cluster's ``node_count`` holds.
    """
    if not graph_key:
        return {}
    conditions, parameters = _readable_conditions(denied_document_ids)
    where = ' AND '.join(["c.item_type = 'node'", 'ARRAY_LENGTH(c.cluster_ids) > 0', *conditions])
    counts = {}
    for cluster_ids in _query(
        cosmos_graph_elements_container, graph_key, f'SELECT VALUE c.cluster_ids FROM c WHERE {where}', parameters,
    ):
        for cluster_id in cluster_ids:
            counts[cluster_id] = counts.get(cluster_id, 0) + 1
    return counts


def save_cluster_summary(graph_key, cluster_id, **fields):
    """Put a written summary on a theme, unless it got one meanwhile. Returns the theme as stored.

    Returns None when the version, or the theme in it, is gone. The bytes this adds are kept
    on the version, whose size was measured when it was published.
    """
    added = 0

    def write(cluster):
        nonlocal added
        added = 0
        if not cluster.get('summary'):
            before = _stored_bytes(cluster)
            cluster.update(fields)
            added = _stored_bytes(cluster) - before

    saved = _update_item(cosmos_graph_elements_container, cluster_id, graph_key, write)
    if saved is not None and added:
        _update_item(
            cosmos_graph_versions_container, graph_key, _parse_graph_key(graph_key)[0],
            lambda version: version.update(summary_bytes=(version.get('summary_bytes') or 0) + added),
        )
    return saved


def list_node_clusters(graph_key):
    """Return ``{node id: cluster_ids}`` of a version's entities that are in a theme, for the next build."""
    if not graph_key:
        return {}
    return {item['id']: item['cluster_ids'] for item in _query(
        cosmos_graph_elements_container, graph_key,
        "SELECT c.id, c.cluster_ids FROM c WHERE c.item_type = 'node' AND ARRAY_LENGTH(c.cluster_ids) > 0",
    )}


def _batches(values, size):
    values = list(values)
    return (values[start:start + size] for start in range(0, len(values), size))


def _edges_touching(graph_key, node_ids, limit, denied_document_ids, edge_kind, relationship_type):
    """Return the heaviest edges with an end in ``node_ids``, and whether any were left out."""
    conditions, parameters = _edge_conditions(edge_kind, denied_document_ids)
    if relationship_type:
        conditions.append('c.relationship_type = @relationship_type')
        parameters.append(('@relationship_type', relationship_type))
    where = ' AND '.join([
        *conditions, '(ARRAY_CONTAINS(@ids, c.source_node_id) OR ARRAY_CONTAINS(@ids, c.target_node_id))',
    ])
    edges = {}
    for ids in _batches(node_ids, QUERY_ID_BATCH):
        for edge in _query(
            cosmos_graph_elements_container, graph_key,
            f'SELECT * FROM c WHERE {where} ORDER BY c.weight DESC OFFSET 0 LIMIT @limit',
            (('@ids', ids), ('@limit', limit + 1), *parameters),
        ):
            edges[edge['id']] = _clean(edge)
    heaviest = sorted(edges.values(), key=lambda edge: edge['weight'], reverse=True)
    return heaviest[:limit], len(heaviest) > limit


def _nodes_by_id(graph_key, node_ids, denied_document_ids, select='*', item_type='node'):
    conditions, parameters = _readable_conditions(denied_document_ids)
    where = ' AND '.join([f"c.item_type = '{item_type}'", 'ARRAY_CONTAINS(@ids, c.id)', *conditions])
    nodes = {}
    for ids in _batches(node_ids, QUERY_ID_BATCH):
        for node in _query(
            cosmos_graph_elements_container, graph_key,
            f'SELECT {select} FROM c WHERE {where}', (('@ids', ids), *parameters),
        ):
            nodes[node['id']] = _clean(node)
    return nodes


def get_neighborhood(
    graph_key, node_id, *, depth=1, limit=200, denied_document_ids=None, edge_kind=None, relationship_type=None,
):
    """Return ``{center_node_id, nodes, edges, truncated}`` around one node, the node itself first.

    ``limit`` caps the nodes and keeps the most connected ones; ``depth`` is at most 3. Every
    returned edge has both of its ends in ``nodes``. ``truncated`` says that connected nodes
    may have been left out. An unknown node has a ``center_node_id`` of None. ``edge_kind`` and
    ``relationship_type`` are those of ``query_edges``: only such edges are walked, returned and
    counted.
    """
    center = get_node(graph_key, node_id, denied_document_ids=denied_document_ids)
    if center is None:
        return {'center_node_id': None, 'nodes': [], 'edges': [], 'truncated': False}
    depth = min(MAX_NEIGHBORHOOD_DEPTH, max(1, int(depth)))
    limit = min(MAX_NEIGHBORHOOD_NODES, max(1, int(limit)))

    nodes, edges, frontier, truncated = {center['id']: center}, {}, [center['id']], False
    for _ in range(depth):
        found, more_edges = _edges_touching(
            graph_key, frontier, limit * NEIGHBORHOOD_EDGES_PER_NODE, denied_document_ids, edge_kind,
            relationship_type,
        )
        truncated = truncated or more_edges
        ends = list(dict.fromkeys(
            end for edge in found for end in (edge['source_node_id'], edge['target_node_id'])
            if end not in nodes
        ))
        room = limit - len(nodes)
        if len(ends) > room:
            degrees = _nodes_by_id(graph_key, ends, denied_document_ids, select='c.id, c.degree')
            truncated = truncated or len(degrees) > room
            ends = sorted(
                (end for end in ends if end in degrees), key=lambda end: degrees[end]['degree'], reverse=True,
            )[:room]
        added = _nodes_by_id(graph_key, ends, denied_document_ids)
        frontier = [end for end in ends if end in added]
        nodes.update((end, added[end]) for end in frontier)
        edges.update((edge['id'], edge) for edge in found)
        if not frontier:
            break
    return {
        'center_node_id': center['id'],
        'nodes': list(nodes.values()),
        'edges': [
            edge for edge in edges.values()
            if edge['source_node_id'] in nodes and edge['target_node_id'] in nodes
        ],
        'truncated': truncated,
    }


# --- Ontology ---------------------------------------------------------------------------


def _ontology_types(ontology, field):
    entries = ontology.get(field)
    if not isinstance(entries, list) or any(
        not isinstance(entry, dict) or not str(entry.get('name') or '').strip() for entry in entries
    ):
        raise ValueError(f'The ontology needs {field} as a list of named entries.')
    return [
        {'name': str(entry['name']).strip(), 'description': str(entry.get('description') or '').strip()}
        for entry in entries
    ]


def get_ontology(scope_key):
    """Return the workspace's ontology, or None before one is saved."""
    _require_scope_key(scope_key)
    item = _read_item(cosmos_graph_versions_container, f'{scope_key}:ontology', scope_key)
    return _clean(item) if item is not None else None


def save_ontology(scope_key, ontology):
    """Save the ontology and return it with its revision.

    The revision goes up only when the types change, because extractions are cached
    against it.
    """
    _require_scope_key(scope_key)
    origin = ontology.get('origin') or 'proposed'
    if origin not in ONTOLOGY_ORIGINS:
        raise ValueError('The ontology origin must be "proposed" or "edited".')
    types = {field: _ontology_types(ontology, field) for field in ('entity_types', 'relationship_types')}

    def change(item):
        if any(item.get(field) != value for field, value in types.items()):
            item['revision'] += 1
        item.update(types, origin=origin, updated_at=_now_iso())

    saved = _update_item(
        cosmos_graph_versions_container, f'{scope_key}:ontology', scope_key, change,
        default={'id': f'{scope_key}:ontology', 'scope_key': scope_key, 'item_type': 'ontology', 'revision': 0},
    )

    def record_revision(state):
        state['ontology_revision'] = max(saved['revision'], state.get('ontology_revision') or 0)

    _update_workspace_state(scope_key, record_revision)
    return saved


# --- Versions ---------------------------------------------------------------------------


def list_versions(scope_key):
    """Return the workspace's version records, newest first."""
    _require_scope_key(scope_key)
    return [_clean(item) for item in _query(
        cosmos_graph_versions_container, scope_key,
        "SELECT * FROM c WHERE c.item_type = 'version' ORDER BY c.version DESC",
    )]


def create_version(scope_key):
    """Start the next version and return its record; readers keep the published one."""
    _require_scope_key(scope_key)
    for _ in range(MAX_WRITE_ATTEMPTS):
        state = get_workspace_graph_state(scope_key)
        version = 1 + max(
            state.get('published_version') or 0,
            state.get('building_version') or 0,
            *(record['version'] for record in list_versions(scope_key)),
            0,
        )
        try:
            record = cosmos_graph_versions_container.create_item(body={
                'id': _build_graph_key(scope_key, version),
                'scope_key': scope_key,
                'item_type': 'version',
                'version': version,
                'status': VERSION_BUILDING,
                'node_count': 0,
                'edge_count': 0,
                'size_bytes': 0,
                'document_ids': [],
                'excluded_document_ids': [],
                'started_at': _now_iso(),
                'published_at': None,
            })
        except exceptions.CosmosResourceExistsError:
            continue  # Another worker took this number; use the next one.

        def record_building(current):
            current['building_version'] = max(version, current.get('building_version') or 0)

        _update_workspace_state(scope_key, record_building)
        return _clean(record)
    raise KnowledgeGraphStoreError('A knowledge graph version could not be created. Try again.')


def _measure_graph(graph_key):
    """Count and measure the stored elements of one version; also return their documents."""
    measured, document_ids = {'node_count': 0, 'edge_count': 0, 'size_bytes': 0}, set()
    for item in _query(cosmos_graph_elements_container, graph_key, 'SELECT * FROM c'):
        measured['size_bytes'] += _stored_bytes(item)
        if item['item_type'] in ('node', 'edge'):
            measured[f"{item['item_type']}_count"] += 1
            document_ids.update(item['source_document_ids'])
    return measured, document_ids


def measure_graph_size_bytes(scope_key):
    """Measure the stored elements of the workspace's published version, in bytes."""
    graph_key = get_published_graph_key(scope_key)
    return _measure_graph(graph_key)[0]['size_bytes'] if graph_key else 0


def _count_reading(scope_key, version, count_jobs):
    """Return how far reading a workspace's files has come, or None when none is waiting to be read.

    Counted from the jobs that read them. A file read since the build of the published version
    began belongs to this round. ``other`` counts conversations and the like, for a personal
    workspace only: a group's members cannot all open the same ones.
    """
    since = (version or {}).get('started_at') or ''

    def progress(source_types):
        waiting = count_jobs(source_types, (JOB_QUEUED, JOB_RUNNING), '')
        completed = count_jobs(source_types, (JOB_SUCCEEDED,), since)
        failed = count_jobs(source_types, (JOB_FAILED,), since)
        return {'total': waiting + completed + failed, 'completed': completed, 'failed': failed}, waiting

    documents, waiting = progress((SOURCE_DOCUMENT,))
    other, other_waiting = progress(CONTENT_SOURCE_TYPES) if scope_key.startswith('personal:') else (None, 0)
    if not waiting and not other_waiting:
        return None
    return {'documents': documents, 'other': other if other and other['total'] else None}


def _describe_failure(jobs):
    """Return why the workspace's last work failed, or None. ``retry_at`` is None when it gave up."""
    for job_type in (JOB_BUILD_VERSION, JOB_BACKFILL_SCOPE):
        job = jobs.get(job_type) or {}
        if job.get('status') == JOB_FAILED or (job.get('status') == JOB_QUEUED and job.get('failure_code')):
            return {
                'code': job.get('failure_code') or 'unexpected', 'message': job.get('error') or '',
                'failed_at': job.get('failed_at') or job.get('updated_at'),
                'retry_at': job.get('not_before') if job['status'] == JOB_QUEUED else None,
            }
    return None


def _summarize_workspace(scope_key, records, sources_waiting, count_jobs):
    """Return the published version, the running build and one status from a workspace's records.

    ``sources_waiting`` says whether documents are still to be read; ``records`` may leave out
    the jobs that read them. ``count_jobs(source_types, statuses, since)`` counts those.
    """
    state = next((item for item in records if item['item_type'] == 'workspace_state'), {})
    published = state.get('published_version')
    versions = {item['version']: item for item in records if item['item_type'] == 'version'}
    # A workspace has one job of each of these types, so its status is that of the last run.
    jobs = {item['job_type']: item for item in records if item['item_type'] == 'job'}
    build_unfinished = (jobs.get(JOB_BUILD_VERSION) or {}).get('status') in (JOB_QUEUED, JOB_RUNNING)
    failure = _describe_failure(jobs)
    # A worker that stopped for good leaves building_version behind, so its job decides.
    building = bool(state.get('building_version')) and build_unfinished
    if building:
        status = WORKSPACE_BUILDING
    elif build_unfinished or sources_waiting:
        status = WORKSPACE_QUEUED
    elif failure:
        status = WORKSPACE_FAILED
    else:
        status = WORKSPACE_READY if published else WORKSPACE_NOT_BUILT
    working = build_unfinished or sources_waiting
    return {
        'status': status,
        'published_version': published,
        'published_at': versions.get(published, {}).get('published_at'),
        'summary_bytes': versions.get(published, {}).get('summary_bytes') or 0,
        'building_version': state.get('building_version') if building else None,
        'build': state.get('build') if building else None,
        'reading': _count_reading(scope_key, versions.get(published), count_jobs) if sources_waiting else None,
        'failure': failure,
        # Files that failed can be read again too, also after a build that published without them.
        'can_rebuild': bool(failure) or (not working and count_jobs((SOURCE_DOCUMENT,), (JOB_FAILED,), '') > 0),
    }


def get_workspace_graph_summary(scope_key):
    """Return ``{status, published_version, published_at, building_version, build, reading, failure,
    can_rebuild}`` of a workspace."""
    _require_scope_key(scope_key)

    def count_jobs(source_types, statuses, since):
        return next(iter(_query(
            cosmos_graph_versions_container, scope_key,
            "SELECT VALUE COUNT(1) FROM c WHERE c.item_type = 'job' AND c.job_type = @job_type AND "
            'ARRAY_CONTAINS(@source_types, c.source_type) AND ARRAY_CONTAINS(@statuses, c.status) AND '
            'c.updated_at >= @since',
            (('@job_type', JOB_EXTRACT_SOURCE), ('@source_types', list(source_types)),
             ('@statuses', list(statuses)), ('@since', since)),
        )), 0)

    return _summarize_workspace(scope_key, list(_query(
        cosmos_graph_versions_container, scope_key,
        'SELECT c.item_type, c.version, c.started_at, c.published_at, c.published_version, c.building_version, '
        'c.summary_bytes, c.build, c.job_type, c.status, c.error, c.failure_code, c.failed_at, c.not_before, c.updated_at '
        "FROM c WHERE (c.item_type != 'job' OR ARRAY_CONTAINS(@summary_jobs, c.job_type))",
        (('@summary_jobs', [JOB_BUILD_VERSION, JOB_BACKFILL_SCOPE]),),
    )), has_unfinished_source_jobs(scope_key), count_jobs)


def measure_workspace_graph_storage(scope_key):
    """Measure everything Cosmos DB holds for a workspace's graph, with its summary.

    Returns ``cosmos_bytes``, ``indexed_entity_count`` (over the versions in the search index)
    and ``summary``. A published version cannot change its elements, so the size recorded when
    it was published is used; a version that is being built is read. A workspace that never had
    a graph costs one query.
    """
    records = [_clean(item) for item in _query(
        cosmos_graph_versions_container, _require_scope_key(scope_key), 'SELECT * FROM c',
    )]
    jobs = [record for record in records if record['item_type'] == 'job']

    def count_jobs(source_types, statuses, since):
        return sum(
            job['job_type'] == JOB_EXTRACT_SOURCE and job.get('source_type') in source_types
            and job['status'] in statuses and (job.get('updated_at') or '') >= since for job in jobs
        )

    measured = {
        'cosmos_bytes': sum(_stored_bytes(record) for record in records),
        'indexed_entity_count': 0,
        'summary': _summarize_workspace(scope_key, records, any(
            job['job_type'] in SOURCE_JOB_TYPES and job['status'] in (JOB_QUEUED, JOB_RUNNING) for job in jobs
        ), count_jobs),
    }
    if not records:
        return measured
    for record in records:
        if record['item_type'] != 'version':
            continue
        if record['status'] in (VERSION_PUBLISHED, VERSION_SUPERSEDED):
            measured['cosmos_bytes'] += record['size_bytes'] + (record.get('summary_bytes') or 0)
        else:
            measured['cosmos_bytes'] += _measure_graph(record['id'])[0]['size_bytes']
        if record.get('entity_index_ready') is True:
            measured['indexed_entity_count'] += next(iter(_query(
                cosmos_graph_elements_container, record['id'],
                "SELECT VALUE COUNT(1) FROM c WHERE c.item_type = 'node' AND c.node_kind = 'entity'",
            )), 0)
    # Extractions are partitioned by source, so a workspace's are found across partitions.
    measured['cosmos_bytes'] += next(iter(cosmos_graph_extractions_container.query_items(
        query='SELECT VALUE SUM(c.size_bytes) FROM c WHERE c.scope_key = @scope_key AND IS_NUMBER(c.size_bytes)',
        parameters=[{'name': '@scope_key', 'value': scope_key}],
        enable_cross_partition_query=True,
    )), 0) or 0
    return measured


def _retained_versions():
    try:
        return max(1, int(get_settings().get(RETAINED_VERSIONS_SETTING, DEFAULT_RETAINED_VERSIONS)))
    except (TypeError, ValueError):
        return DEFAULT_RETAINED_VERSIONS


def _remove_old_versions(scope_key, published_version):
    """Delete versions past the retention count and builds that can no longer publish."""
    older = [record for record in list_versions(scope_key) if record['version'] < published_version]
    kept = [
        record['id'] for record in older if record['status'] in (VERSION_PUBLISHED, VERSION_SUPERSEDED)
    ][:_retained_versions() - 1]
    for record in older:
        if record['id'] in kept:
            continue
        try:
            delete_version(record['id'])
        except (AzureError, RuntimeError) as error:
            # The new version is already live; the next publish tries this removal again.
            log_event(
                '[KNOWLEDGE_GRAPH] An old graph version could not be removed.',
                extra={'graph_version': record['version'], 'error_type': type(error).__name__},
                level=logging.WARNING,
            )


def publish_version(scope_key, version, *, excluded_document_ids=None):
    """Make a built version the one readers get, and return its record.

    Running it again after an interruption finishes the same publish.
    """
    graph_key = _build_graph_key(_require_scope_key(scope_key), int(version))
    version = int(version)
    record = _read_item(cosmos_graph_versions_container, graph_key, scope_key)
    if record is None or record.get('status') not in (VERSION_BUILDING, VERSION_PUBLISHED):
        raise KnowledgeGraphVersionError('Only a version that is being built can be published.')
    measured, document_ids = _measure_graph(graph_key)
    # Readers need the list as soon as the version is published.
    _record_version_documents(graph_key, scope_key, document_ids)

    def switch(state):
        if (state.get('published_version') or 0) > version:
            raise KnowledgeGraphVersionSupersededError('A newer graph version is already published.')
        state.update(measured, published_version=version)
        if (state.get('building_version') or 0) <= version:
            state.update(building_version=None, build=None)

    # Readers follow the workspace state, so this single write is the publish.
    _update_workspace_state(scope_key, switch)

    def mark_published(item):
        item.update(measured, status=VERSION_PUBLISHED, published_at=item.get('published_at') or _now_iso())
        if excluded_document_ids is not None:
            item['excluded_document_ids'] = list(excluded_document_ids)

    def mark_superseded(item):
        item['status'] = VERSION_SUPERSEDED

    published = _update_item(cosmos_graph_versions_container, graph_key, scope_key, mark_published)
    if published is None:
        raise KnowledgeGraphVersionError('The graph version was deleted while it was being published.')
    for other in list_versions(scope_key):
        if other['version'] < version and other['status'] == VERSION_PUBLISHED:
            _update_item(cosmos_graph_versions_container, other['id'], scope_key, mark_superseded)
    _remove_old_versions(scope_key, version)
    return published


def delete_version(graph_key):
    """Delete one version with its elements and index entries.

    Deleting the published version unpublishes the workspace first, so no reader is sent
    to a graph that is being removed.
    """
    scope_key, version = _parse_graph_key(graph_key)
    state = get_workspace_graph_state(scope_key)
    if version in (state['published_version'], state['building_version']):
        def release(current):
            if current.get('published_version') == version:
                current.update(published_version=None, node_count=0, edge_count=0, size_bytes=0)
            if current.get('building_version') == version:
                current.update(building_version=None, build=None)

        _update_workspace_state(scope_key, release)

    # The index ids come from the stored nodes, so the elements go after the index entries.
    delete_graph_index_entries(graph_key)
    _delete_ids(cosmos_graph_elements_container, graph_key, _query(
        cosmos_graph_elements_container, graph_key, 'SELECT VALUE c.id FROM c',
    ))
    if _read_item(cosmos_graph_versions_container, graph_key, scope_key) is not None:
        _delete_ids(cosmos_graph_versions_container, scope_key, [graph_key])


# --- AI Search index --------------------------------------------------------------------


def _index_document_id(graph_key, node_id):
    # AI Search keys allow only letters, digits, "_", "-" and "=".
    return hashlib.sha256(f'{graph_key}|{node_id}'.encode('utf-8')).hexdigest()


def index_graph_entities(graph_key, documents):
    """Index ``{node_id, name, entity_type, description, embedding}`` entries of one version.

    ``embedding`` is the vector ``generate_embedding`` returned, which carries the profile
    it was made with. Returns the number of entries indexed.
    """
    scope_key, version = _parse_graph_key(graph_key)
    entries = [{
        'id': _index_document_id(graph_key, document['node_id']),
        'node_id': document['node_id'],
        'scope_key': scope_key,
        'graph_version': version,
        'name': document.get('name'),
        'entity_type': document.get('entity_type'),
        'description': document.get('description'),
        'embedding': document.get('embedding'),
    } for document in documents]
    if not entries:
        return 0
    client = CLIENTS.get(GRAPH_SEARCH_CLIENT)
    if client is None:
        raise KnowledgeGraphStoreError('Azure AI Search is not configured.')
    for batch in _batches(entries, SEARCH_BATCH_DOCUMENTS):
        _execute_document_search_write(client, 'upload_documents', documents=batch)
    return len(entries)


def search_graph_entities(graph_key, *, search_text=None, vector=None, top=20, denied_document_ids=None):
    """Return the entities of one version that match the text, the vector, or both.

    The index does not know an entity's sources, so with ``denied_document_ids`` the matches are
    checked against the stored nodes, and more are asked for than ``top`` to have enough left.
    """
    if denied_document_ids and graph_key:
        wanted = min(MAX_PAGE_SIZE, max(1, int(top)))
        found = search_graph_entities(
            graph_key, search_text=search_text, vector=vector, top=wanted * DENIED_SEARCH_FACTOR,
        )
        readable = _nodes_by_id(
            graph_key, [row['node_id'] for row in found], denied_document_ids, select='c.id, c.degree',
        )
        return [row for row in found if row['node_id'] in readable][:wanted]
    if not graph_key or (not search_text and vector is None):
        return []
    scope_key, version = _parse_graph_key(graph_key)
    client = CLIENTS.get(GRAPH_SEARCH_CLIENT)
    if client is None:
        raise KnowledgeGraphStoreError('Azure AI Search is not configured.')
    top = min(MAX_PAGE_SIZE, max(1, int(top)))
    escaped_scope = scope_key.replace("'", "''")
    arguments = {
        'search_text': search_text or None,
        'search_fields': ['name', 'description'],
        'select': GRAPH_SEARCH_SELECT,
        'filter': f"scope_key eq '{escaped_scope}' and graph_version eq {version}",
        'top': top,
    }
    if vector is None:
        rows = client.search(**arguments, **REMOTE_OPTIONS)
    else:
        settings = read_embedding_settings()
        profile = active_embedding_profile(settings)
        assert_embedding_vector_current(vector, settings)
        profile_filter = embedding_search_filter(client, profile, settings)
        if profile_filter:
            arguments['filter'] += f' and {profile_filter}'
        arguments['vector_queries'] = [
            VectorizedQuery(vector=vector, k_nearest_neighbors=top, fields='embedding')
        ]
        rows = search_with_embedding_profile(client, profile, **arguments)
    return [
        {**{field: row.get(field) for field in GRAPH_SEARCH_SELECT}, 'score': row.get('@search.score')}
        for row in rows
    ]


def delete_graph_index_entries(graph_key, node_ids=None):
    """Remove one version's entries from the index; an index that was never created has none.

    ``node_ids`` names the entries of a version whose nodes are already deleted.
    """
    _parse_graph_key(graph_key)
    client = CLIENTS.get(GRAPH_SEARCH_CLIENT)
    if client is None:
        return
    if node_ids is None:
        node_ids = list(_query(
            cosmos_graph_elements_container, graph_key, "SELECT VALUE c.id FROM c WHERE c.item_type = 'node'",
        ))
    for batch in _batches(node_ids, SEARCH_BATCH_DOCUMENTS):
        try:
            _execute_document_search_write(
                client, 'delete_documents',
                documents=[{'id': _index_document_id(graph_key, node_id)} for node_id in batch],
            )
        except ResourceNotFoundError:
            return


# --- Jobs -------------------------------------------------------------------------------
# A job's id follows from what it works on, so asking twice for the same work is one job. A
# worker owns a job only while its lease lasts; a job whose worker died becomes due again.


JOB_EXTRACT_SOURCE = 'extract_source'
JOB_BUILD_VERSION = 'build_version'
JOB_BACKFILL_SCOPE = 'backfill_scope'
JOB_INDEX_VERSION = 'index_version'
JOB_SCAN_SOURCES = 'scan_sources'
JOB_RELEASE_SCOPE = 'release_scope'
JOB_TYPES = frozenset({
    JOB_EXTRACT_SOURCE, JOB_BUILD_VERSION, JOB_BACKFILL_SCOPE, JOB_INDEX_VERSION, JOB_SCAN_SOURCES,
    JOB_RELEASE_SCOPE,
})
# Jobs that feed a build. A build waits until its workspace has none of them left.
SOURCE_JOB_TYPES = (JOB_EXTRACT_SOURCE, JOB_BACKFILL_SCOPE, JOB_SCAN_SOURCES)

JOB_QUEUED = 'queued'
JOB_RUNNING = 'running'
JOB_SUCCEEDED = 'succeeded'
JOB_FAILED = 'failed'
# What a job says of its failures until it is asked for again or succeeds.
NO_FAILURE = {'failure_code': None, 'failures': 0, 'failed_at': None}

SYSTEM_PARTITION = 'system'
RECONCILE_STATE_ID = 'system:reconcile'


class KnowledgeGraphJobLostError(KnowledgeGraphStoreError):
    """The job was deleted, or another worker holds it now."""


def _later_iso(seconds):
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def _job_id(scope_key, job_type, source_id=None):
    if job_type not in JOB_TYPES:
        raise ValueError('Unknown knowledge graph job type.')
    if job_type == JOB_EXTRACT_SOURCE:
        if not source_id:
            raise ValueError('An extraction job needs a source id.')
        return f'{scope_key}:job:{job_type}:{source_id}'
    return f'{scope_key}:job:{job_type}'


def queue_graph_job(
    scope_key, job_type, *, source_id=None, source_type=None, requested_by=None, delay_seconds=0, source_marker=None,
):
    """Ask for one piece of work and return its job.

    ``source_marker`` is what the source looked like when the job was asked for, so that the
    next scan can tell whether it has changed since.

    A job that is already queued stays queued and is not pushed back. One that is running is
    run once more when it finishes, because what it read may have changed since.
    """
    _require_scope_key(scope_key)
    job_id, due_at = _job_id(scope_key, job_type, source_id), _later_iso(delay_seconds)

    def change(job):
        if requested_by:
            job['requested_by'] = requested_by
        if source_marker is not None:
            job['source_marker'] = source_marker
        job['updated_at'] = _now_iso()
        if job['status'] == JOB_RUNNING:
            job['rerun'] = True
            return
        if job['status'] == JOB_QUEUED and job.get('not_before'):
            job['not_before'] = min(job['not_before'], due_at)
        else:
            job['not_before'] = due_at
        job.update(status=JOB_QUEUED, attempts=0, error=None, rerun=False, **NO_FAILURE)

    now = _now_iso()
    return _update_item(cosmos_graph_versions_container, job_id, scope_key, change, default={
        'id': job_id, 'scope_key': scope_key, 'item_type': 'job', 'job_type': job_type,
        'status': None, 'source_type': source_type, 'source_id': source_id, 'source_revision': None,
        'version': None, 'outcome': None, 'attempts': 0, 'lease_owner': None, 'lease_expires_at': None,
        'not_before': None, 'rerun': False, 'requested_by': None, 'error': None, **NO_FAILURE,
        'created_at': now, 'updated_at': now,
    })


def _is_due(job, now):
    if job.get('status') == JOB_QUEUED:
        return (job.get('not_before') or '') <= now
    return job.get('status') == JOB_RUNNING and (job.get('lease_expires_at') or '') <= now


def list_due_graph_jobs(job_type, limit):
    """Return jobs of one type, of every workspace, that a worker may take now, oldest first."""
    return [_clean(item) for item in cosmos_graph_versions_container.query_items(
        query=(
            "SELECT * FROM c WHERE c.item_type = 'job' AND c.job_type = @job_type AND "
            "((c.status = 'queued' AND c.not_before <= @now) OR "
            "(c.status = 'running' AND c.lease_expires_at <= @now)) "
            'ORDER BY c.created_at OFFSET 0 LIMIT @limit'
        ),
        parameters=[
            {'name': '@job_type', 'value': job_type},
            {'name': '@now', 'value': _now_iso()},
            {'name': '@limit', 'value': int(limit)},
        ],
        enable_cross_partition_query=True,
    )]


def has_unfinished_source_jobs(scope_key):
    """Whether the workspace still has extraction or backfill work a build should wait for."""
    return bool(next(iter(_query(
        cosmos_graph_versions_container, _require_scope_key(scope_key),
        "SELECT VALUE COUNT(1) FROM c WHERE c.item_type = 'job' AND "
        'ARRAY_CONTAINS(@job_types, c.job_type) AND ARRAY_CONTAINS(@statuses, c.status)',
        (('@job_types', list(SOURCE_JOB_TYPES)), ('@statuses', [JOB_QUEUED, JOB_RUNNING])),
    )), 0))


def has_running_graph_jobs(scope_key):
    """Whether a worker is at work on the workspace, apart from clearing its files' status.

    A job whose lease has passed does not count: its worker is gone, and while the graph is off
    for the whole application nobody takes it over.
    """
    return bool(next(iter(_query(
        cosmos_graph_versions_container, _require_scope_key(scope_key),
        "SELECT VALUE COUNT(1) FROM c WHERE c.item_type = 'job' AND ARRAY_CONTAINS(@job_types, c.job_type) "
        "AND c.status = 'running' AND c.lease_expires_at >= @now",
        (('@job_types', sorted(JOB_TYPES - {JOB_RELEASE_SCOPE})), ('@now', _now_iso())),
    )), 0))


def list_failed_graph_jobs(scope_key):
    """Return the workspace's jobs that failed and are not tried again by themselves."""
    return [_clean(item) for item in _query(
        cosmos_graph_versions_container, _require_scope_key(scope_key),
        "SELECT * FROM c WHERE c.item_type = 'job' AND c.status = 'failed'",
    )]


def list_source_jobs(scope_key):
    """Return the workspace's extraction jobs, which record the outcome of every source."""
    return [_clean(item) for item in _query(
        cosmos_graph_versions_container, _require_scope_key(scope_key),
        "SELECT * FROM c WHERE c.item_type = 'job' AND c.job_type = @job_type",
        (('@job_type', JOB_EXTRACT_SOURCE),),
    )]


def claim_graph_job(job, lease_seconds):
    """Take a due job, or return None when another worker took it first."""
    owner = uuid.uuid4().hex

    def change(current):
        if not _is_due(current, _now_iso()):
            raise KnowledgeGraphJobLostError('Another worker took this job.')
        current.update(
            status=JOB_RUNNING, lease_owner=owner, lease_expires_at=_later_iso(lease_seconds),
            attempts=int(current.get('attempts') or 0) + 1, updated_at=_now_iso(),
        )

    try:
        return _update_item(cosmos_graph_versions_container, job['id'], job['scope_key'], change)
    except KnowledgeGraphJobLostError:
        return None


def _update_owned_job(job, change):
    def apply(current):
        if current.get('status') != JOB_RUNNING or current.get('lease_owner') != job['lease_owner']:
            raise KnowledgeGraphJobLostError('Another worker holds this job now.')
        change(current)
        current['updated_at'] = _now_iso()

    saved = _update_item(cosmos_graph_versions_container, job['id'], job['scope_key'], apply)
    if saved is None:
        raise KnowledgeGraphJobLostError('This job was deleted.')
    return saved


def renew_graph_job(job, lease_seconds):
    """Extend the lease of a running job; raises when it no longer belongs to this worker."""
    return _update_owned_job(job, lambda current: current.update(lease_expires_at=_later_iso(lease_seconds)))


def finish_graph_job(job, *, status, error=None, failure_code=None, retry_in_seconds=None, **results):
    """Record how a running job ended.

    With ``retry_in_seconds`` it is queued again and keeps its attempts and the reason it failed.
    A job that was asked for again while it ran is queued as new work, whatever its result.
    """
    if status not in (JOB_SUCCEEDED, JOB_FAILED):
        raise ValueError('A job finishes as "succeeded" or "failed".')

    def change(current):
        failures = int(current.get('failures') or 0) + 1
        current.update(results, status=status, error=error, lease_owner=None, lease_expires_at=None, **(
            NO_FAILURE if status == JOB_SUCCEEDED
            else {'failure_code': failure_code, 'failures': failures, 'failed_at': _now_iso()}
        ))
        if current.get('rerun'):
            current.update(
                status=JOB_QUEUED, attempts=0, error=None, rerun=False, not_before=_now_iso(), **NO_FAILURE,
            )
        elif retry_in_seconds is not None:
            current.update(status=JOB_QUEUED, not_before=_later_iso(retry_in_seconds))

    return _update_owned_job(job, change)


def delete_graph_job(scope_key, job_type, source_id=None):
    """Remove a job, running or not; its worker stops at the next lease renewal."""
    job_id = _job_id(_require_scope_key(scope_key), job_type, source_id)
    if _read_item(cosmos_graph_versions_container, job_id, scope_key) is not None:
        _delete_ids(cosmos_graph_versions_container, scope_key, [job_id])


def get_reconciled_settings_fingerprint():
    """Return the fingerprint of the settings that workspaces were last reconciled with."""
    state = _read_item(cosmos_graph_versions_container, RECONCILE_STATE_ID, SYSTEM_PARTITION)
    return state.get('settings_fingerprint') if state is not None else None


def save_reconciled_settings_fingerprint(fingerprint):
    def change(state):
        state.update(settings_fingerprint=fingerprint, updated_at=_now_iso())

    _update_item(cosmos_graph_versions_container, RECONCILE_STATE_ID, SYSTEM_PARTITION, change, default={
        'id': RECONCILE_STATE_ID, 'scope_key': SYSTEM_PARTITION, 'item_type': 'reconcile_state',
    })


# --- Writes that only the job system needs ----------------------------------------------


def _exclusions_id(scope_key):
    return f'{_require_scope_key(scope_key)}:exclusions'


def get_excluded_source_ids(scope_key):
    """Return the ids of the single items people removed from a workspace's graph."""
    record = _read_item(cosmos_graph_versions_container, _exclusions_id(scope_key), scope_key)
    return set((record or {}).get('source_ids') or [])


def set_source_excluded(scope_key, source_id, excluded):
    """Remove one item from a workspace's graph, or let it back in. Returns whether that changed anything."""
    changed = False

    def change(record):
        nonlocal changed
        source_ids = set(record['source_ids'])
        changed = (source_id in source_ids) != excluded
        (source_ids.add if excluded else source_ids.discard)(source_id)
        record.update(source_ids=sorted(source_ids), updated_at=_now_iso())

    item_id = _exclusions_id(scope_key)
    _update_item(cosmos_graph_versions_container, item_id, scope_key, change, default={
        'id': item_id, 'scope_key': scope_key, 'item_type': 'source_exclusions', 'source_ids': [],
    })
    return changed


def get_last_source_scan():
    """Return when every workspace was last asked to look for changed sources, or None."""
    state = _read_item(cosmos_graph_versions_container, RECONCILE_STATE_ID, SYSTEM_PARTITION)
    return state.get('sources_scanned_at') if state is not None else None


def save_last_source_scan(scanned_at):
    def change(state):
        state.update(sources_scanned_at=scanned_at, updated_at=_now_iso())

    _update_item(cosmos_graph_versions_container, RECONCILE_STATE_ID, SYSTEM_PARTITION, change, default={
        'id': RECONCILE_STATE_ID, 'scope_key': SYSTEM_PARTITION, 'item_type': 'reconcile_state',
    })


def delete_content_extractions(source_id, *, child_prefix=None):
    """Delete what was read from a deleted item, and from the items under it. Returns how many entries.

    ``child_prefix`` is what the source ids of those items start with, such as the generated
    files of a conversation.
    """
    query = 'SELECT c.id, c.source_id FROM c WHERE c.source_id = @source_id'
    parameters = [{'name': '@source_id', 'value': source_id}]
    if child_prefix:
        query += ' OR STARTSWITH(c.source_id, @child_prefix)'
        parameters.append({'name': '@child_prefix', 'value': child_prefix})
    found = {}
    for item in cosmos_graph_extractions_container.query_items(
        query=query, parameters=parameters, enable_cross_partition_query=True,
    ):
        found.setdefault(item['source_id'], []).append(item['id'])
    for partition_key, item_ids in found.items():
        _delete_ids(cosmos_graph_extractions_container, partition_key, item_ids)
    return sum(map(len, found.values()))


def delete_source_extractions(source_id, *, keep_revision=None):
    """Delete a source's cached extractions, except those of ``keep_revision`` when given."""
    source_id = str(source_id or '').strip()
    if not source_id:
        raise ValueError('A source id is required.')
    if keep_revision is None:
        item_ids = _query(cosmos_graph_extractions_container, source_id, 'SELECT VALUE c.id FROM c')
    else:
        item_ids = _query(
            cosmos_graph_extractions_container, source_id,
            'SELECT VALUE c.id FROM c WHERE c.source_revision != @revision', (('@revision', str(keep_revision)),),
        )
    _delete_ids(cosmos_graph_extractions_container, source_id, item_ids)


def create_proposed_ontology(scope_key, ontology):
    """Save a workspace's first ontology and return the stored one.

    When another worker saved one first, that one is returned and this proposal is dropped, so
    every source of a workspace is extracted with the same types.
    """
    _require_scope_key(scope_key)
    body = {
        'id': f'{scope_key}:ontology', 'scope_key': scope_key, 'item_type': 'ontology', 'revision': 1,
        **{field: _ontology_types(ontology, field) for field in ('entity_types', 'relationship_types')},
        'origin': 'proposed', 'updated_at': _now_iso(),
    }
    try:
        saved = _clean(cosmos_graph_versions_container.create_item(body=body))
    except exceptions.CosmosResourceExistsError:
        saved = get_ontology(scope_key)

    def record_revision(state):
        state['ontology_revision'] = max(saved['revision'], state.get('ontology_revision') or 0)

    _update_workspace_state(scope_key, record_revision)
    return saved


def list_entity_nodes(graph_key):
    """Return id, name, type, aliases and attributes of a version's entity nodes, for the next build."""
    if not graph_key:
        return []
    return [_clean(item) for item in _query(
        cosmos_graph_elements_container, graph_key,
        "SELECT c.id, c.name, c.entity_type, c.aliases, c.attributes FROM c "
        "WHERE c.item_type = 'node' AND c.node_kind = 'entity'",
    )]


def list_entity_index_nodes(graph_key):
    """Return id, name, type and description of a version's entity nodes, for the entity index."""
    if not graph_key:
        return []
    return [_clean(item) for item in _query(
        cosmos_graph_elements_container, graph_key,
        "SELECT c.id, c.name, c.entity_type, c.description FROM c "
        "WHERE c.item_type = 'node' AND c.node_kind = 'entity'",
    )]


def list_published_versions():
    """Return ``{scope_key, graph_key, entity_index_ready}`` of the version readers use, for every workspace.

    Two queries whatever the number of workspaces. The workspace's state decides, because a
    version that was just replaced can still say it is published.
    """
    current = {item['scope_key']: item['published_version'] for item in cosmos_graph_versions_container.query_items(
        query=(
            "SELECT c.scope_key, c.published_version FROM c "
            "WHERE c.item_type = 'workspace_state' AND c.published_version > 0"
        ),
        enable_cross_partition_query=True,
    )}
    return [
        {
            'scope_key': item['scope_key'], 'graph_key': item['id'],
            'entity_index_ready': item.get('entity_index_ready') is True,
        }
        for item in cosmos_graph_versions_container.query_items(
            query=(
                "SELECT c.id, c.scope_key, c.version, c.entity_index_ready FROM c "
                "WHERE c.item_type = 'version' AND c.status = 'published'"
            ),
            enable_cross_partition_query=True,
        )
        if current.get(item['scope_key']) == item['version']
    ]


def count_unfinished_graph_jobs(job_type):
    """Count the queued and running jobs of one type, of every workspace."""
    return next(iter(cosmos_graph_versions_container.query_items(
        query=(
            "SELECT VALUE COUNT(1) FROM c WHERE c.item_type = 'job' AND c.job_type = @job_type AND "
            "(c.status = 'queued' OR c.status = 'running')"
        ),
        parameters=[{'name': '@job_type', 'value': job_type}],
        enable_cross_partition_query=True,
    )), 0)


def set_build_progress(scope_key, progress):
    """Record how far the build is, in the contract's ``build`` fields, or None when no build runs."""
    def change(state):
        state['build'] = progress

    _update_workspace_state(_require_scope_key(scope_key), change)


def record_version_details(graph_key, **details):
    """Add fields to a version record, such as where its snapshot is."""
    scope_key, _ = _parse_graph_key(graph_key)
    if _update_item(
        cosmos_graph_versions_container, graph_key, scope_key, lambda item: item.update(details),
    ) is None:
        raise KnowledgeGraphVersionError('This graph version does not exist.')
