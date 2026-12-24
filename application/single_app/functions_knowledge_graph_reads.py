# functions_knowledge_graph_reads.py
"""What a signed-in caller may see of a workspace's published knowledge graph.

Every read answers for one workspace named by the caller, never the stored active one:

1. ``require_knowledge_graph_scope_access`` applies the rule for reading that workspace's
   documents: a personal workspace is its user's alone, a group needs membership, and a
   public workspace is open to every signed-in user. The workspace must allow viewing.
2. ``open_published_graph`` refuses a workspace whose graph is turned off, finds the
   published version and works out which of its documents the caller cannot read now.
3. The store leaves out nodes and edges that come only from those documents, from pages and
   totals alike. What is returned names only documents the caller can read.

Conversations, memories, generated files, prompts and agents follow the one rule in
``functions_knowledge_graph_content.py``, asked again at every read. A group's conversations are
checked for the caller, so two members can get different answers: every list, total and count here
is the caller's own, and what would tell of the rest, such as the stored size, is not given.

A document is readable when it is in the workspace, or shared with it and accepted, and is
not held for approval or content screening. An older revision counts as readable: the graph
keeps describing it until the next version is published.
"""

from collections import Counter
from dataclasses import dataclass

from werkzeug.exceptions import HTTPException

from config import (
    cosmos_group_documents_container,
    cosmos_public_documents_container,
    cosmos_user_documents_container,
)
from content_screening.access import _approved_share, _require_available_metadata
from content_screening.contracts import SCREENING_FIELD, ScreeningError
from functions_group_document_access import _group_document_share_status, require_group_document_read_context
from functions_group_document_policy import group_document_approval_pending
from functions_knowledge_graph_content import read_readable_content_sources
from functions_knowledge_graph_settings import (
    KNOWLEDGE_GRAPH_SOURCES_BY_SCOPE,
    get_knowledge_graph_sources_for_scope,
    is_knowledge_graph_enabled_for_scope,
)
from functions_knowledge_graph_email import EMAIL_ENTITY_TYPES, EMAIL_RELATIONSHIP_TYPES
from functions_knowledge_graph_sources import SCHEMA_ENTITY_TYPES, SCHEMA_RELATIONSHIP_TYPES
from functions_knowledge_graph_store import (
    MAX_PAGE_SIZE,
    build_knowledge_graph_scope_key,
    count_cluster_members,
    count_elements,
    get_cluster,
    get_denied_document_ids,
    get_neighborhood,
    get_node,
    get_nodes,
    get_ontology,
    get_published_graph_key,
    get_workspace_graph_state,
    get_workspace_graph_summary,
    is_document_source,
    list_clusters,
    list_version_source_ids,
    list_versions,
    query_clusters,
    query_edges,
    query_nodes,
)
from functions_knowledge_graph_viewer import compose_for_viewer, compose_theme_for_viewer
from functions_public_document_access import require_public_document_read_context
from functions_public_document_policy import public_document_approval_pending
from functions_settings import get_settings


WORKSPACE_SETTINGS = {
    'personal': 'enable_user_workspace',
    'group': 'enable_group_workspaces',
    'public': 'enable_public_workspaces',
}
VERSION_READER_ROLES = ('Owner', 'Admin')
DOCUMENT_FIELDS = (
    'id', 'file_name', 'title', 'version', 'status', 'generated_artifact_promotion_status',
    'user_id', 'group_id', 'public_workspace_id', 'shared_user_ids', 'shared_group_ids', SCREENING_FIELD,
)
NODE_FIELDS = (
    'id', 'node_kind', 'entity_type', 'name', 'description', 'aliases', 'degree', 'cluster_ids', 'attributes',
)
EDGE_FIELDS = ('id', 'source_node_id', 'target_node_id', 'relationship_type', 'description', 'weight', 'attributes')
EDGE_END_FIELDS = ('source_node_name', 'source_entity_type', 'target_node_name', 'target_entity_type')
VERSION_FIELDS = (
    'id', 'version', 'status', 'node_count', 'edge_count', 'size_bytes', 'excluded_document_ids',
    'started_at', 'published_at',
)
BUILD_FIELDS = ('total_documents', 'completed_documents', 'failed_documents')
BUILD_PHASE_FIELDS = ('phase', 'phase_number', 'phase_count', 'phase_completed', 'phase_total')
THEME_TOP_ENTITIES = 5
THEME_MEMBERS_PAGE = 50


class KnowledgeGraphReadError(HTTPException):
    """A stable, non-sensitive failure of a knowledge graph read."""

    def __init__(self, message, status_code):
        super().__init__(description=message)
        self.code = status_code


@dataclass(frozen=True)
class PublishedGraph:
    """A workspace's published version as one caller may read it."""

    scope_key: str
    graph_key: str | None
    # Readable documents by id, each ``{id, file_name, title}``.
    documents: dict
    # Conversations, memories and the like the caller can see, by source id.
    sources: dict
    # Every document and other source of the version the caller cannot read.
    denied_document_ids: list

    @property
    def readable_ids(self):
        return self.documents.keys() | self.sources.keys()


# --- Access -----------------------------------------------------------------------------


def require_knowledge_graph_scope_access(user_id, scope_type, scope_id):
    """Return the caller's role in the workspace, or raise when they may not read it."""
    if not user_id:
        raise KnowledgeGraphReadError('User not authenticated.', 401)
    if scope_type not in WORKSPACE_SETTINGS:
        raise KnowledgeGraphReadError('The workspace type must be personal, group or public.', 404)
    if not get_settings().get(WORKSPACE_SETTINGS[scope_type], False):
        raise KnowledgeGraphReadError('This kind of workspace is turned off.', 403)
    if scope_type == 'group':
        return require_group_document_read_context(user_id, scope_id)[1]
    if scope_type == 'public':
        return require_public_document_read_context(user_id, scope_id)[1]
    if scope_id != user_id:
        raise KnowledgeGraphReadError('You do not have access to this workspace.', 403)
    return 'Owner'


def _query_scope_documents(scope_type, scope_id):
    """Read the few fields that decide access from the workspace's document records."""
    fields = ', '.join(f'c.{field}' for field in DOCUMENT_FIELDS)
    parameters = [{'name': '@scope_id', 'value': scope_id}]
    if scope_type == 'public':
        container, where = cosmos_public_documents_container, 'c.public_workspace_id = @scope_id'
    else:
        container, owner, shared = (
            (cosmos_group_documents_container, 'group_id', 'shared_group_ids') if scope_type == 'group'
            else (cosmos_user_documents_container, 'user_id', 'shared_user_ids')
        )
        where = (
            f'c.{owner} = @scope_id OR ARRAY_CONTAINS(c.{shared}, @scope_id) '
            f'OR ARRAY_CONTAINS(c.{shared}, @approved_scope)'
        )
        parameters.append({'name': '@approved_scope', 'value': f'{scope_id},approved'})
    return container.query_items(
        query=f'SELECT {fields} FROM c WHERE {where}', parameters=parameters, enable_cross_partition_query=True,
    )


def _is_readable(document, scope_type, scope_id):
    if scope_type == 'group':
        readable = (
            _group_document_share_status(document, scope_id) in ('owner', 'approved')
            and not group_document_approval_pending(document)
        )
    elif scope_type == 'public':
        readable = (
            document.get('public_workspace_id') == scope_id and not public_document_approval_pending(document)
        )
    else:
        readable = document.get('user_id') == scope_id or _approved_share(document.get('shared_user_ids'), scope_id)
    if not readable:
        return False
    try:
        _require_available_metadata(document)
    except ScreeningError:
        return False
    return True


def read_readable_graph_documents(scope_type, scope_id):
    """Return the workspace's readable documents by id, each ``{id, file_name, title}``.

    The caller's access to the workspace must already be checked.
    """
    return {
        document['id']: {
            'id': document['id'],
            'file_name': document.get('file_name') or '',
            'title': document.get('title') or '',
        }
        for document in _query_scope_documents(scope_type, scope_id)
        if _is_readable(document, scope_type, scope_id)
    }


def open_published_graph(user_id, scope_type, scope_id):
    """Return the ``PublishedGraph`` the caller may read, or raise.

    A workspace with nothing published yet gives a ``graph_key`` of None, which every store
    read answers with nothing.
    """
    require_knowledge_graph_scope_access(user_id, scope_type, scope_id)
    if not is_knowledge_graph_enabled_for_scope(scope_type, scope_id):
        raise KnowledgeGraphReadError('The knowledge graph is not turned on for this workspace.', 403)
    return _open_graph(user_id, scope_type, scope_id)


def _open_graph(user_id, scope_type, scope_id):
    scope_key = build_knowledge_graph_scope_key(scope_type, scope_id)
    graph_key = get_published_graph_key(scope_key)
    documents = read_readable_graph_documents(scope_type, scope_id) if graph_key else {}
    sources = read_readable_content_sources(user_id, scope_type, scope_id, list_version_source_ids(graph_key))
    return PublishedGraph(
        scope_key, graph_key, documents, sources, get_denied_document_ids(graph_key, [*documents, *sources]),
    )


# --- Payloads ---------------------------------------------------------------------------


def _element_payload(item, fields, readable_ids):
    """Return the contract's fields, written from and naming only what the caller can read."""
    item = compose_for_viewer(item, readable_ids.__contains__)
    return {
        **{field: item.get(field) for field in fields},
        'source_document_ids': [
            document_id for document_id in item['source_document_ids'] if document_id in readable_ids
        ],
        'source_refs': [
            reference for reference in item.get('source_refs') or [] if reference.get('document_id') in readable_ids
        ],
    }


def _page_payload(page, fields, readable_ids):
    return {**page, 'items': [_element_payload(item, fields, readable_ids) for item in page['items']]}


def _build_payload(state):
    build = state.get('build')
    if not state.get('building_version') or not isinstance(build, dict):
        return None
    return {
        **{field: int(build.get(field) or 0) for field in BUILD_FIELDS},
        **{field: build.get(field) for field in BUILD_PHASE_FIELDS},
    }


# --- Reads ------------------------------------------------------------------------------


def read_graph_status(user_id, scope_type, scope_id):
    """Answer every caller who may read the workspace, also when its graph is turned off."""
    role = require_knowledge_graph_scope_access(user_id, scope_type, scope_id)
    status = {
        'enabled': False, 'published_version': None, 'building_version': None,
        'node_count': 0, 'edge_count': 0, 'size_bytes': 0, 'updated_at': None, 'build': None,
        'sources': [],
        'status': None, 'published_at': None, 'reading': None, 'failure': None, 'can_rebuild': False,
    }
    if not is_knowledge_graph_enabled_for_scope(scope_type, scope_id):
        return status
    graph = _open_graph(user_id, scope_type, scope_id)
    state = get_workspace_graph_state(graph.scope_key)
    # The summary also knows about work that has not reached a build yet, and about a failed one.
    state.update(get_workspace_graph_summary(graph.scope_key))
    status.update({field: state.get(field) for field in status if field not in ('enabled', 'build', 'sources')})
    included = get_knowledge_graph_sources_for_scope(scope_type, scope_id)
    held = Counter(source.source_type for source in graph.sources.values())
    status.update(enabled=True, build=_build_payload(state), sources=[
        {'source_type': source_type, 'included': source_type in included, 'count': held[source_type]}
        for source_type in KNOWLEDGE_GRAPH_SOURCES_BY_SCOPE[scope_type]
    ])
    status['can_rebuild'] = status['can_rebuild'] and role in VERSION_READER_ROLES
    if scope_type == 'group':
        status['size_bytes'] = None  # Of the whole version, which can hold what this caller cannot see.
    if graph.denied_document_ids:
        # The stored counts cover the whole version; count again without the denied documents.
        status.update({
            f'{item_type}_count': count_elements(
                graph.graph_key, item_type, denied_document_ids=graph.denied_document_ids,
            )
            for item_type in ('node', 'edge')
        })
    return status


def read_graph_schema(user_id, scope_type, scope_id):
    """Return the workspace's types with the number of readable nodes or edges of each."""
    graph = open_published_graph(user_id, scope_type, scope_id)
    ontology = get_ontology(graph.scope_key) or {}

    def types(field, item_type):
        return [{
            'name': entry['name'],
            'description': entry.get('description') or '',
            'count': count_elements(
                graph.graph_key, item_type, type_name=entry['name'],
                denied_document_ids=graph.denied_document_ids,
            ),
        } for entry in ontology.get(field) or []]

    def schema_types(field, item_type, fixed):
        """What XML schemas and emails brought in. It is not part of the ontology, so only what is
        there is listed."""
        own = {entry['name'] for entry in ontology.get(field) or []}
        return [entry for entry in ({
            **item, 'count': count_elements(
                graph.graph_key, item_type, type_name=item['name'],
                denied_document_ids=graph.denied_document_ids,
            ),
        } for item in fixed if item['name'] not in own) if entry['count']]

    entity_types = schema_types('entity_types', 'node', (*SCHEMA_ENTITY_TYPES, *EMAIL_ENTITY_TYPES))
    relationship_types = schema_types(
        'relationship_types', 'edge', (*SCHEMA_RELATIONSHIP_TYPES, *EMAIL_RELATIONSHIP_TYPES),
    ) if entity_types else []
    return {
        'revision': ontology.get('revision') or 0,
        'entity_types': types('entity_types', 'node') + entity_types,
        'relationship_types': types('relationship_types', 'edge') + relationship_types,
        'origin': ontology.get('origin'),
    }


def read_graph_nodes(user_id, scope_type, scope_id, **filters):
    """Return a page of nodes. ``filters`` are those of the store's ``query_nodes``."""
    graph = open_published_graph(user_id, scope_type, scope_id)
    page = query_nodes(graph.graph_key, denied_document_ids=graph.denied_document_ids, **filters)
    return _page_payload(page, NODE_FIELDS, graph.readable_ids)


def read_graph_node(user_id, scope_type, scope_id, node_id):
    """Return one node with its source documents."""
    graph = open_published_graph(user_id, scope_type, scope_id)
    node = get_node(graph.graph_key, node_id, denied_document_ids=graph.denied_document_ids)
    if node is None:
        raise KnowledgeGraphReadError('This entity is not in the knowledge graph.', 404)
    payload = _element_payload(node, NODE_FIELDS, graph.readable_ids)
    source_ids = payload['source_document_ids']
    return {
        'node': payload,
        'source_documents': [graph.documents[key] for key in source_ids if key in graph.documents],
        'sources': [
            {'id': key, 'source_type': graph.sources[key].source_type, 'name': graph.sources[key].name}
            for key in source_ids if key in graph.sources
        ],
    }


def read_graph_neighborhood(user_id, scope_type, scope_id, node_id, *, depth, limit):
    """Return the nodes and edges around one node."""
    graph = open_published_graph(user_id, scope_type, scope_id)
    found = get_neighborhood(
        graph.graph_key, node_id, depth=depth, limit=limit, denied_document_ids=graph.denied_document_ids,
    )
    if found['center_node_id'] is None:
        raise KnowledgeGraphReadError('This entity is not in the knowledge graph.', 404)
    return {
        **found,
        'nodes': [_element_payload(node, NODE_FIELDS, graph.readable_ids) for node in found['nodes']],
        'edges': [_element_payload(edge, EDGE_FIELDS, graph.readable_ids) for edge in found['edges']],
    }


def read_graph_edges(user_id, scope_type, scope_id, **filters):
    """Return a page of edges with their end names. ``filters`` are those of ``query_edges``."""
    graph = open_published_graph(user_id, scope_type, scope_id)
    page = query_edges(graph.graph_key, denied_document_ids=graph.denied_document_ids, **filters)
    return _page_payload(page, EDGE_FIELDS + EDGE_END_FIELDS, graph.readable_ids)


# --- Themes -----------------------------------------------------------------------------


def _viewer_member_counts(graph):
    """Return ``{cluster id: members}`` for this caller, or None when every stored count holds.

    A theme's members all come from documents, so only a document the caller cannot read
    changes a count. A conversation they cannot open never does.
    """
    if not any(is_document_source(source_id) for source_id in graph.denied_document_ids):
        return None
    return count_cluster_members(graph.graph_key, graph.denied_document_ids)


def _theme_payloads(graph, clusters, counts, sub_theme_counts=None):
    """Write themes for the caller: their own members, counts and title."""
    top = get_nodes(
        graph.graph_key, [node_id for cluster in clusters for node_id in cluster.get('top_node_ids') or []],
        denied_document_ids=graph.denied_document_ids,
    )
    payloads = []
    for cluster in clusters:
        members = [top[node_id] for node_id in cluster.get('top_node_ids') or [] if node_id in top]
        entity_count = cluster['node_count'] if counts is None else counts.get(cluster['id'], 0)
        if counts is not None and len(members) < min(THEME_TOP_ENTITIES, entity_count):
            # Some of the most connected members are hidden from this caller; read their own.
            members = query_nodes(
                graph.graph_key, cluster_id=cluster['id'], sort='degree', page_size=THEME_TOP_ENTITIES,
                denied_document_ids=graph.denied_document_ids,
            )['items']
        payloads.append(compose_theme_for_viewer(
            cluster, entity_count=entity_count,
            sub_theme_count=(
                cluster.get('sub_theme_count') or 0 if sub_theme_counts is None
                else sub_theme_counts.get(cluster['id'], 0)
            ),
            top_members=[
                compose_for_viewer(member, graph.readable_ids.__contains__)
                for member in members[:THEME_TOP_ENTITIES]
            ],
            denied_source_ids=graph.denied_document_ids,
        ))
    return payloads


def _visible_clusters(graph, counts):
    """Every cluster the caller has a member of, the largest first, with their sub-theme counts."""
    visible = sorted(
        (cluster for cluster in list_clusters(graph.graph_key) if counts.get(cluster['id'])),
        key=lambda cluster: (-counts[cluster['id']], cluster['id']),
    )
    return visible, Counter(cluster['parent_cluster_id'] for cluster in visible if cluster.get('parent_cluster_id'))


def read_graph_themes(user_id, scope_type, scope_id, *, level=0, parent=None, page=1, page_size=50):
    """Return a page of themes (``level`` 0) or sub-themes (1, of ``parent`` when given), the largest first."""
    graph = open_published_graph(user_id, scope_type, scope_id)
    counts = _viewer_member_counts(graph)
    if counts is None:
        found = query_clusters(graph.graph_key, level=level, parent_cluster_id=parent, page=page, page_size=page_size)
        return {**found, 'items': _theme_payloads(graph, found['items'], None)}
    visible, sub_theme_counts = _visible_clusters(graph, counts)
    wanted = [
        cluster for cluster in visible
        if cluster.get('level') == level and (not parent or cluster.get('parent_cluster_id') == parent)
    ]
    start = (page - 1) * page_size
    return {
        'items': _theme_payloads(graph, wanted[start:start + page_size], counts, sub_theme_counts),
        'page': page, 'page_size': page_size, 'total': len(wanted),
    }


def read_graph_theme(user_id, scope_type, scope_id, theme_id):
    """Return one theme with its sub-themes and its most connected members."""
    graph = open_published_graph(user_id, scope_type, scope_id)
    cluster = get_cluster(graph.graph_key, theme_id)
    counts = _viewer_member_counts(graph)
    if cluster is None or (counts is not None and not counts.get(cluster['id'])):
        raise KnowledgeGraphReadError('This theme is not in the knowledge graph.', 404)
    if counts is None:
        sub_theme_counts = None
        sub_themes = query_clusters(
            graph.graph_key, level=(cluster.get('level') or 0) + 1, parent_cluster_id=cluster['id'],
            page_size=MAX_PAGE_SIZE,
        )['items'] if cluster.get('sub_theme_count') else []
    else:
        visible, sub_theme_counts = _visible_clusters(graph, counts)
        sub_themes = [item for item in visible if item.get('parent_cluster_id') == cluster['id']]
    members = query_nodes(
        graph.graph_key, cluster_id=cluster['id'], sort='degree', page_size=THEME_MEMBERS_PAGE,
        denied_document_ids=graph.denied_document_ids,
    )
    return {
        'theme': _theme_payloads(graph, [cluster], counts, sub_theme_counts)[0],
        'sub_themes': _theme_payloads(graph, sub_themes, counts, sub_theme_counts),
        'nodes': _page_payload(members, NODE_FIELDS, graph.readable_ids),
    }


def read_graph_versions(user_id, scope_type, scope_id):
    """Return every retained version, for the workspace's owner and admins."""
    role = require_knowledge_graph_scope_access(user_id, scope_type, scope_id)
    if role not in VERSION_READER_ROLES:
        raise KnowledgeGraphReadError('Only the owner and admins can see the versions of this graph.', 403)
    if not is_knowledge_graph_enabled_for_scope(scope_type, scope_id):
        raise KnowledgeGraphReadError('The knowledge graph is not turned on for this workspace.', 403)
    scope_key = build_knowledge_graph_scope_key(scope_type, scope_id)
    versions = list_versions(scope_key)
    if scope_type != 'group':
        return {'items': [{field: version.get(field) for field in VERSION_FIELDS} for version in versions]}
    # The owner and admins are not in every conversation either, so each version is counted for them.
    sources = read_readable_content_sources(user_id, scope_type, scope_id, {
        source_id for version in versions
        for field in ('document_ids', 'excluded_document_ids') for source_id in version.get(field) or []
    })
    return {'items': [_version_for_viewer(version, sources) for version in versions]}


def _version_for_viewer(version, sources):
    """One version of a group's graph with the caller's own counts, and without its size."""
    denied = [
        source_id for source_id in version.get('document_ids') or []
        if not is_document_source(source_id) and source_id not in sources
    ]
    counts = {
        f'{item_type}_count': count_elements(version['id'], item_type, denied_document_ids=denied)
        for item_type in ('node', 'edge')
    } if denied else {}
    return {
        **{field: version.get(field) for field in VERSION_FIELDS}, **counts, 'size_bytes': None,
        'excluded_document_ids': [
            source_id for source_id in version.get('excluded_document_ids') or []
            if is_document_source(source_id) or source_id in sources
        ],
    }
