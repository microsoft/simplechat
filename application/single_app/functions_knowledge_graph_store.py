# functions_knowledge_graph_store.py
"""Storage of the workspace knowledge graph.

This is the only module that touches the ``graph_extractions``, ``graph_elements`` and
``graph_versions`` Cosmos containers and the ``simplechat-graph-index`` AI Search index.
The shapes and names are the shared contract in
``docs/explanation/features/KNOWLEDGE_GRAPH.md``.

It stores and reads; it does not decide whether the feature is enabled or whether a caller
may read a workspace. Readers filter nodes and edges on ``source_document_ids`` themselves.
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
SOURCE_TYPES = frozenset({'document', 'conversation'})
ELEMENT_TYPES = frozenset({'node', 'edge', 'cluster'})

VERSION_BUILDING = 'building'
VERSION_PUBLISHED = 'published'
VERSION_SUPERSEDED = 'superseded'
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
MAX_WRITE_ATTEMPTS = 8

GRAPH_SEARCH_CLIENT = 'search_client_graph'
GRAPH_SEARCH_SELECT = ['node_id', 'name', 'entity_type', 'description']
EXTRACTION_LISTS = ('entities', 'relationships')
TOKEN_FIELDS = ('prompt_tokens', 'completion_tokens')


class KnowledgeGraphStoreError(RuntimeError):
    """A graph storage operation could not be completed as asked."""


class KnowledgeGraphItemTooLargeError(KnowledgeGraphStoreError):
    """One indivisible item is over the Cosmos item limit."""


class KnowledgeGraphVersionError(KnowledgeGraphStoreError):
    """The version does not exist or is not in a state that allows the operation."""


# --- Keys -------------------------------------------------------------------------------


def build_knowledge_graph_scope_key(scope_type, scope_id):
    """Return ``<scope_type>:<scope_id>``, or None when either part is missing or unknown."""
    normalized_type = str(scope_type or '').strip().lower()
    normalized_id = str(scope_id or '').strip()
    if normalized_type not in SCOPE_TYPES or not normalized_id:
        return None
    return f'{normalized_type}:{normalized_id}'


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
    """Split one part's entities and relationships so that each stored item fits in Cosmos."""
    empty = {**base, 'entities': [], 'relationships': []}
    # Digits of part and part_count are the only fields that change size later.
    empty_bytes = _wire_bytes(empty) + 32
    split, used = [{**empty, 'entities': [], 'relationships': []}], empty_bytes
    for field in EXTRACTION_LISTS:
        for entry in part.get(field) or []:
            size = _wire_bytes(entry) + 1
            if empty_bytes + size > MAX_ITEM_BYTES:
                raise KnowledgeGraphItemTooLargeError('One extracted entry is too large to store.')
            if used + size > MAX_ITEM_BYTES:
                split.append({**empty, 'entities': [], 'relationships': []})
                used = empty_bytes
            split[-1][field].append(entry)
            used += size
    return split


def save_extraction_parts(source_type, source_id, source_revision, scope_key, parts):
    """Store the model output of one source revision, replacing an earlier save of it.

    ``parts`` holds one or more ``{extraction_model, ontology_revision, entities,
    relationships, token_usage}``. A part over the Cosmos item limit is split further.
    Returns the number of items stored.
    """
    if source_type not in SOURCE_TYPES:
        raise ValueError('The source type must be "document" or "conversation".')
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


def get_extraction(source_id, source_revision):
    """Return one source revision's extraction as a single object, or None.

    None also covers a save that did not finish: its parts are incomplete or come from
    two different saves.
    """
    source_id, source_revision = str(source_id or '').strip(), str(source_revision or '').strip()
    if not source_id or not source_revision:
        return None
    parts = [_clean(item) for item in _query(
        cosmos_graph_extractions_container, source_id,
        'SELECT * FROM c WHERE c.source_revision = @revision ORDER BY c.part',
        (('@revision', source_revision),),
    )]
    if not parts:
        return None
    first = parts[0]
    if (
        [part['part'] for part in parts] != list(range(first['part_count']))
        or any(part['save_id'] != first['save_id'] for part in parts)
    ):
        return None

    extraction = {key: value for key, value in first.items() if key not in ('id', 'part', 'save_id')}
    for field in EXTRACTION_LISTS:
        extraction[field] = [entry for part in parts for entry in part[field]]
    extraction['token_usage'] = {
        field: sum(part['token_usage'][field] for part in parts) for field in TOKEN_FIELDS
    }
    return extraction


# --- Graph elements ---------------------------------------------------------------------


def _normalize_name(value):
    return ' '.join(str(value or '').split()).casefold()


def _prepare_element(graph_key, scope_key, version, source):
    item = {key: value for key, value in source.items() if not key.startswith('_')}
    item_type, item_id = item.get('item_type'), item.get('id')
    if item_type not in ELEMENT_TYPES:
        raise ValueError('A graph element must be a node, an edge or a cluster.')
    if not isinstance(item_id, str) or not item_id or any(character in item_id for character in '/\\?#'):
        raise ValueError('A graph element needs an id without "/", "\\", "?" or "#".')
    if item_type in ('node', 'edge') and not isinstance(item.get('source_document_ids'), list):
        # Readers decide access from this list, so an element without it must not be stored.
        raise ValueError('Every node and edge needs source_document_ids.')
    item.update({'graph_key': graph_key, 'scope_key': scope_key, 'version': version})
    if item_type == 'node':
        item['name_normalized'] = _normalize_name(item.get('name'))
        item.setdefault('degree', 0)
        item.setdefault('aliases', [])
    elif item_type == 'edge':
        item.setdefault('weight', 0)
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
    operations = [_prepare_element(graph_key, scope_key, version, item) for item in items]
    _run_batches(cosmos_graph_elements_container, graph_key, operations)
    return len(operations)


def _page_bounds(page, page_size):
    page, page_size = max(1, int(page)), min(MAX_PAGE_SIZE, max(1, int(page_size)))
    return page, page_size


def _query_page(graph_key, conditions, parameters, order_field, page, page_size):
    page, page_size = _page_bounds(page, page_size)
    if not graph_key:
        return {'items': [], 'page': page, 'page_size': page_size, 'total': 0}
    where = ' AND '.join(conditions)
    total = next(iter(_query(
        cosmos_graph_elements_container, graph_key, f'SELECT VALUE COUNT(1) FROM c WHERE {where}', parameters,
    )), 0)
    items = _query(
        cosmos_graph_elements_container, graph_key,
        f'SELECT * FROM c WHERE {where} ORDER BY c.{order_field} DESC OFFSET @offset LIMIT @limit',
        (*parameters, ('@offset', (page - 1) * page_size), ('@limit', page_size)),
    ) if total else ()
    return {'items': [_clean(item) for item in items], 'page': page, 'page_size': page_size, 'total': total}


def query_nodes(graph_key, *, query=None, entity_type=None, node_kind=None, page=1, page_size=50):
    """Return a page of nodes, most connected first. ``query`` matches names and aliases."""
    conditions, parameters = ["c.item_type = 'node'"], []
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
    return _query_page(graph_key, conditions, parameters, 'degree', page, page_size)


def query_edges(graph_key, *, relationship_type=None, page=1, page_size=50):
    """Return a page of edges, heaviest first."""
    conditions, parameters = ["c.item_type = 'edge'"], []
    if relationship_type:
        conditions.append('c.relationship_type = @relationship_type')
        parameters.append(('@relationship_type', relationship_type))
    return _query_page(graph_key, conditions, parameters, 'weight', page, page_size)


def get_node(graph_key, node_id):
    """Return one node, or None."""
    if not graph_key or not node_id:
        return None
    item = _read_item(cosmos_graph_elements_container, node_id, graph_key)
    return _clean(item) if item is not None and item.get('item_type') == 'node' else None


def _batches(values, size):
    values = list(values)
    return (values[start:start + size] for start in range(0, len(values), size))


def _edges_touching(graph_key, node_ids, limit):
    """Return the heaviest edges with an end in ``node_ids``."""
    edges = {}
    for ids in _batches(node_ids, QUERY_ID_BATCH):
        for edge in _query(
            cosmos_graph_elements_container, graph_key,
            "SELECT * FROM c WHERE c.item_type = 'edge' AND "
            '(ARRAY_CONTAINS(@ids, c.source_node_id) OR ARRAY_CONTAINS(@ids, c.target_node_id)) '
            'ORDER BY c.weight DESC OFFSET 0 LIMIT @limit',
            (('@ids', ids), ('@limit', limit)),
        ):
            edges[edge['id']] = _clean(edge)
    return sorted(edges.values(), key=lambda edge: edge['weight'], reverse=True)[:limit]


def _nodes_by_id(graph_key, node_ids):
    nodes = {}
    for ids in _batches(node_ids, QUERY_ID_BATCH):
        for node in _query(
            cosmos_graph_elements_container, graph_key,
            "SELECT * FROM c WHERE c.item_type = 'node' AND ARRAY_CONTAINS(@ids, c.id)", (('@ids', ids),),
        ):
            nodes[node['id']] = _clean(node)
    return nodes


def get_neighborhood(graph_key, node_id, *, depth=1, limit=200):
    """Return ``{nodes, edges}`` around one node, the node itself first.

    ``limit`` caps the nodes, heaviest edges first; ``depth`` is at most 3. Every returned
    edge has both of its ends in ``nodes``.
    """
    center = get_node(graph_key, node_id)
    if center is None:
        return {'nodes': [], 'edges': []}
    depth = min(MAX_NEIGHBORHOOD_DEPTH, max(1, int(depth)))
    limit = min(MAX_NEIGHBORHOOD_NODES, max(1, int(limit)))

    nodes, edges, frontier = {center['id']: center}, {}, [center['id']]
    for _ in range(depth):
        found = _edges_touching(graph_key, frontier, limit * NEIGHBORHOOD_EDGES_PER_NODE)
        ends = dict.fromkeys(
            end for edge in found for end in (edge['source_node_id'], edge['target_node_id'])
            if end not in nodes
        )
        added = _nodes_by_id(graph_key, list(ends)[:limit - len(nodes)])
        frontier = [end for end in ends if end in added]
        nodes.update((end, added[end]) for end in frontier)
        edges.update((edge['id'], edge) for edge in found)
        if not frontier:
            break
    return {
        'nodes': list(nodes.values()),
        'edges': [
            edge for edge in edges.values()
            if edge['source_node_id'] in nodes and edge['target_node_id'] in nodes
        ],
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
    """Count and measure the stored elements of one version."""
    measured = {'node_count': 0, 'edge_count': 0, 'size_bytes': 0}
    for item in _query(cosmos_graph_elements_container, graph_key, 'SELECT * FROM c'):
        measured['size_bytes'] += _stored_bytes(item)
        if item['item_type'] in ('node', 'edge'):
            measured[f"{item['item_type']}_count"] += 1
    return measured


def measure_graph_size_bytes(scope_key):
    """Measure the stored elements of the workspace's published version, in bytes."""
    graph_key = get_published_graph_key(scope_key)
    return _measure_graph(graph_key)['size_bytes'] if graph_key else 0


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
    measured = _measure_graph(graph_key)

    def switch(state):
        if (state.get('published_version') or 0) > version:
            raise KnowledgeGraphVersionError('A newer graph version is already published.')
        state.update(measured, published_version=version)
        if (state.get('building_version') or 0) <= version:
            state['building_version'] = None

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
                current['building_version'] = None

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


def search_graph_entities(graph_key, *, search_text=None, vector=None, top=20):
    """Return the entities of one version that match the text, the vector, or both."""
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


def delete_graph_index_entries(graph_key):
    """Remove one version's entries from the index; an index that was never created has none."""
    _parse_graph_key(graph_key)
    client = CLIENTS.get(GRAPH_SEARCH_CLIENT)
    if client is None:
        return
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
JOB_TYPES = frozenset({JOB_EXTRACT_SOURCE, JOB_BUILD_VERSION, JOB_BACKFILL_SCOPE})
# Jobs that feed a build. A build waits until its workspace has none of them left.
SOURCE_JOB_TYPES = (JOB_EXTRACT_SOURCE, JOB_BACKFILL_SCOPE)

JOB_QUEUED = 'queued'
JOB_RUNNING = 'running'
JOB_SUCCEEDED = 'succeeded'
JOB_FAILED = 'failed'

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


def queue_graph_job(scope_key, job_type, *, source_id=None, source_type=None, requested_by=None, delay_seconds=0):
    """Ask for one piece of work and return its job.

    A job that is already queued stays queued and is not pushed back. One that is running is
    run once more when it finishes, because what it read may have changed since.
    """
    _require_scope_key(scope_key)
    job_id, due_at = _job_id(scope_key, job_type, source_id), _later_iso(delay_seconds)

    def change(job):
        if requested_by:
            job['requested_by'] = requested_by
        job['updated_at'] = _now_iso()
        if job['status'] == JOB_RUNNING:
            job['rerun'] = True
            return
        if job['status'] == JOB_QUEUED and job.get('not_before'):
            job['not_before'] = min(job['not_before'], due_at)
        else:
            job['not_before'] = due_at
        job.update(status=JOB_QUEUED, attempts=0, error=None, rerun=False)

    now = _now_iso()
    return _update_item(cosmos_graph_versions_container, job_id, scope_key, change, default={
        'id': job_id, 'scope_key': scope_key, 'item_type': 'job', 'job_type': job_type,
        'status': None, 'source_type': source_type, 'source_id': source_id, 'source_revision': None,
        'version': None, 'outcome': None, 'attempts': 0, 'lease_owner': None, 'lease_expires_at': None,
        'not_before': None, 'rerun': False, 'requested_by': None, 'error': None,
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


def finish_graph_job(job, *, status, error=None, retry_in_seconds=None, **results):
    """Record how a running job ended.

    With ``retry_in_seconds`` it is queued again and keeps its attempts. A job that was asked
    for again while it ran is queued as new work, whatever its result.
    """
    if status not in (JOB_SUCCEEDED, JOB_FAILED):
        raise ValueError('A job finishes as "succeeded" or "failed".')

    def change(current):
        current.update(results, status=status, error=error, lease_owner=None, lease_expires_at=None)
        if current.get('rerun'):
            current.update(status=JOB_QUEUED, attempts=0, error=None, rerun=False, not_before=_now_iso())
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


def set_build_progress(scope_key, progress):
    """Record ``{total_documents, completed_documents, failed_documents}``, or None when no build runs."""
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
