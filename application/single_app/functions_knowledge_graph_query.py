# functions_knowledge_graph_query.py
"""Questions asked of the knowledge graph itself.

The orchestration step ``graph_query`` and the agents' ``KnowledgeGraphPlugin`` both call
``run_graph_query``. It answers what a search cannot express: which entities a workspace
holds, what is related to one of them, how two of them are connected, and which
relationships exist across a workspace.

The store first leaves out what comes only from documents nobody in the workspace can read
now, so pages and totals are right. Every entity and relationship returned then also cites a chunk that was read for this caller through
the search layer's own filters (``functions_search.open_workspace_chunk_reader``). What
could not be answered is a typed finding, not an error and not an empty list on its own.

Conversations, memories, generated files, prompts and agents have no chunk. What comes from them
is answered only in a conversation nobody else reads (``private_conversation_id``) and only by a
question that is not limited to chosen documents or tags. Everywhere else it is left out, with
descriptions that may have been written from it. A group's conversations are also checked for the
caller, and each element is written from the sources this answer may use.

The operation ``themes`` answers broad questions from the workspace's themes. It writes the
summaries that are missing, a few per question. A summary is about whole documents of the whole
workspace, so a question limited to chosen documents or tags gets the themes without it.
"""

import logging
import time
from collections import deque

from azure.core.exceptions import ResourceNotFoundError

from functions_appinsights import log_event
from functions_content import generate_embedding
from functions_embedding_compatibility import active_embedding_profile, read_embedding_settings
from functions_knowledge_graph_content import is_private_conversation_of, read_readable_content_sources
from functions_knowledge_graph_findings import graph_version
from functions_knowledge_graph_reads import read_readable_graph_documents
from functions_knowledge_graph_retrieval import element_references, published_graph_key_for_scope
from functions_knowledge_graph_store import (
    EDGE_KIND_RELATIONSHIP,
    get_denied_document_ids,
    get_neighborhood,
    get_node,
    is_document_source,
    get_nodes,
    list_version_source_ids,
    query_edges,
    query_nodes,
    search_graph_entities,
)
from functions_knowledge_graph_theme_summaries import (
    MAX_SUMMARIES_PER_QUESTION,
    STATUS_READY,
    STATUS_WITHHELD,
    STATUS_WRITTEN,
    write_missing_summaries,
)
from functions_knowledge_graph_themes import LEVEL_SUB_THEME, LEVEL_THEME, ReaderThemes
from functions_knowledge_graph_viewer import compose_for_viewer, compose_theme_for_viewer, separate_source_ids
from functions_search import open_workspace_chunk_reader
from functions_settings import get_settings


OPERATION_FIND_ENTITIES = 'find_entities'
OPERATION_NEIGHBORHOOD = 'neighborhood'
OPERATION_PATH = 'path'
OPERATION_LIST_ENTITIES = 'list_entities'
OPERATION_LIST_RELATIONSHIPS = 'list_relationships'
OPERATION_THEMES = 'themes'
REQUIRED_ARGUMENTS = {
    OPERATION_FIND_ENTITIES: ('query',),
    OPERATION_NEIGHBORHOOD: ('entity',),
    OPERATION_PATH: ('from_entity', 'to_entity'),
    OPERATION_LIST_ENTITIES: (),
    OPERATION_LIST_RELATIONSHIPS: (),
    OPERATION_THEMES: (),
}

DEFAULT_LIMIT = 25
DEFAULT_THEMES = 6
MAX_THEMES = 20
# Members read for each theme, and for one that was asked for by its id.
THEME_ENTITIES = 5
ONE_THEME_ENTITIES = 25
# Entities a question is matched to when it asks for the themes of a subject.
THEME_MATCHED_ENTITIES = 25
MAX_LIMIT = 50
MAX_DEPTH = 3
# The most nodes walked around one entity, the store's own maximum. An answer that reaches it
# says that it may be incomplete.
WALK_NODES = 1000
MAX_PATHS = 3
# Places in spreadsheets named for one entity.
MAX_TABLE_LOCATIONS = 10
# A path whose steps cannot be shown to the caller is looked for again without them.
MAX_PATH_ATTEMPTS = 10
MAX_CANDIDATES = 5
NAME_MATCH_PAGE = 50

REFERENCES_PER_PASS = 3
MAX_REFERENCES_READ = 600
MAX_EVIDENCE_CHUNKS = 20

FINDING_NO_GRAPH = 'no_published_graph'
FINDING_UNAVAILABLE = 'graph_unavailable'
FINDING_ENTITY_NOT_FOUND = 'entity_not_found'
FINDING_AMBIGUOUS_ENTITY = 'ambiguous_entity'
FINDING_SIMILAR_ENTITY = 'similar_entity_used'
FINDING_NO_PATH = 'no_path_found'
FINDING_DOCUMENT_LINKS_ONLY = 'connected_only_through_documents'
FINDING_INDEX_MISSING = 'similar_names_unavailable'
FINDING_CHECK_INCOMPLETE = 'access_check_incomplete'
FINDING_EVIDENCE_LIMITED = 'evidence_limited'
FINDING_NO_THEMES = 'no_themes'
FINDING_NO_MATCHING_THEME = 'no_matching_theme'
FINDING_THEME_NOT_FOUND = 'theme_not_found'
FINDING_SUMMARIES_LIMITED = 'theme_summaries_limited'
FINDING_SUMMARY_UNAVAILABLE = 'theme_summary_unavailable'
FINDING_SUMMARY_NEEDS_WORKSPACE = 'theme_summary_needs_whole_workspace'


class GraphQueryArgumentError(ValueError):
    """The question names an unknown operation or leaves out what the operation needs."""


def _bounded(value, default, maximum):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return default
    return min(value, maximum)


def _normalized(name):
    return ' '.join(str(name or '').split()).casefold()


class _ScopeQuery:
    """One workspace's graph, read for one caller."""

    def __init__(self, scope_type, scope_id, graph_key, read_chunks, findings, denied_document_ids, sources):
        self.scope = {'scope_type': scope_type, 'scope_id': scope_id}
        self.graph_key = graph_key
        self.version = graph_version(graph_key)
        self.findings = findings
        self.denied = denied_document_ids
        # The conversations, memories and the like this answer may use, by source id.
        self.sources = sources
        # What ``themes`` found: ``(cluster, entity count, sub-theme count, member ids)``.
        self.themes_found = []
        self._read_chunks = read_chunks
        self._rows = {}
        self._reported_incomplete = False

    def finding(self, finding_type, **details):
        self.findings.append({'type': finding_type, **self.scope, **details})

    # --- What the caller may see ---

    def visible(self, elements):
        """The elements this caller may see, each with the chunks it cites.

        An element shows when it cites a chunk the caller may read, or comes from a source
        this answer may use, which has no chunk.

        References are read a few per element at a time, and only for elements that have
        none yet, so an element is left out because none of its chunks can be read, not
        because the first ones could not.
        """
        elements = list({element['id']: element for element in elements}.values())
        pending = {element['id']: element_references(element) for element in elements}
        evidence = {element['id']: [] for element in elements}
        while pending:
            batch = {key: references[:REFERENCES_PER_PASS] for key, references in pending.items()}
            wanted = list(dict.fromkeys(
                reference for references in batch.values() for reference in references
                if reference not in self._rows
            ))
            if len(self._rows) + len(wanted) > MAX_REFERENCES_READ:
                if not self._reported_incomplete:
                    self._reported_incomplete = True
                    self.finding(FINDING_CHECK_INCOMPLETE, unchecked_element_count=len(pending))
                break
            if wanted:
                found = self._read_chunks(self.scope['scope_type'], self.scope['scope_id'], wanted)
                self._rows.update({reference: found.get(reference) for reference in wanted})
            for key, references in batch.items():
                evidence[key].extend(self._rows[item] for item in references if self._rows[item] is not None)
            pending = {
                key: references[REFERENCES_PER_PASS:] for key, references in pending.items()
                if not evidence[key] and references[REFERENCES_PER_PASS:]
            }
        return [
            (element, evidence[element['id']]) for element in elements
            if evidence[element['id']] or self.named_sources(element)
        ]

    def named_sources(self, element):
        return [
            {'id': key, 'type': self.sources[key].source_type, 'name': self.sources[key].name}
            for key in element.get('source_document_ids') or [] if key in self.sources
        ]

    def written(self, element):
        """The element as this answer may give it: its text comes only from sources the answer may use."""
        shown = compose_for_viewer(element, self.sources.__contains__)
        # A personal graph's text is one, so a source the answer may not use can have a part in it.
        if any(
            not is_document_source(key) and key not in self.sources
            for key in set(element.get('source_document_ids') or []) - separate_source_ids(element)
        ):
            shown.update(description='', aliases=[])
        return shown

    # --- Naming an entity ---

    def candidates(self, text, limit):
        """Visible entities for a name or id, and how they were matched: exact or similar."""
        if not any(character in text for character in '/\\?#'):
            node = get_node(self.graph_key, text, denied_document_ids=self.denied)
            if node is not None and self.visible([node]):
                return [node], 'exact'
        name = _normalized(text)
        named = [
            node for node in query_nodes(
                self.graph_key, query=text, sort='degree', page_size=NAME_MATCH_PAGE,
                denied_document_ids=self.denied,
            )['items']
            if name == _normalized(node.get('name')) or name in map(_normalized, node.get('aliases') or [])
        ]
        named = [node for node, _rows in self.visible(named)]
        if named:
            # An entity before a document or tag of the same name, then the most connected.
            named.sort(key=lambda node: (bool(node.get('entity_type')), node.get('degree') or 0), reverse=True)
            return named[:limit], 'exact'
        return [node for node, _rows in self.visible(self._indexed(text, limit))], 'similar'

    def _indexed(self, text, limit):
        profile = active_embedding_profile(read_embedding_settings())
        embedded = generate_embedding(text, purpose='query', profile=profile)
        vector = embedded[0] if isinstance(embedded, tuple) else embedded
        try:
            matches = search_graph_entities(
                self.graph_key, search_text=text, vector=vector, top=limit, denied_document_ids=self.denied,
            )
        except ResourceNotFoundError:
            # The version was published before an administrator created the entity index.
            self.finding(FINDING_INDEX_MISSING, value=text)
            return []
        nodes = (get_node(self.graph_key, match['node_id'], denied_document_ids=self.denied) for match in matches)
        return [node for node in nodes if node is not None]

    def resolve(self, text, argument):
        """The one entity an argument names, or None with a finding that says why."""
        nodes, matched_by = self.candidates(text, MAX_CANDIDATES)
        named = [{'id': node['id'], 'name': node.get('name'), 'type': node.get('entity_type')} for node in nodes]
        if not nodes:
            self.finding(FINDING_ENTITY_NOT_FOUND, argument=argument, value=text)
            return None
        if matched_by == 'similar':
            self.finding(FINDING_SIMILAR_ENTITY, argument=argument, value=text, used=named[0], candidates=named)
        elif len(nodes) > 1:
            self.finding(FINDING_AMBIGUOUS_ENTITY, argument=argument, value=text, used=named[0], candidates=named)
        return nodes[0]

    # --- Operations. Each returns nodes, edges, paths (as node and edge ids) and has_more. ---

    def find_entities(self, arguments, limit, page):
        nodes, _matched_by = self.candidates(arguments['query'], limit)
        if not nodes:
            self.finding(FINDING_ENTITY_NOT_FOUND, argument='query', value=arguments['query'])
        return nodes, [], [], False

    def neighborhood(self, arguments, limit, page):
        center = self.resolve(arguments['entity'], 'entity')
        if center is None:
            return [], [], [], False
        depth = _bounded(arguments.get('depth'), 1, MAX_DEPTH)
        relationship_type = arguments.get('relationship_type')
        # Links to documents answer a question that names their type or starts at a document or tag.
        related = center.get('entity_type') and not relationship_type
        found = self._around(center, depth, EDGE_KIND_RELATIONSHIP if related else None, relationship_type)
        edges = sorted(found['edges'], key=lambda edge: edge.get('weight') or 0, reverse=True)
        reached = _reached(edges, center['id'], depth)
        kept = set(reached[:limit + 1])
        edges = [edge for edge, _rows in self.visible(
            edge for edge in edges if edge['source_node_id'] in kept and edge['target_node_id'] in kept
        )]
        # Walked again over the relationships that are left, so an entity whose own link is
        # hidden is not listed through a longer way round.
        nodes = {node['id']: node for node in found['nodes']}
        linked = [nodes[key] for key in _reached(edges, center['id'], depth)]
        return linked, edges, [], len(reached) > limit + 1 or found['truncated']

    def _around(self, node, depth, edge_kind=None, relationship_type=None):
        return get_neighborhood(
            self.graph_key, node['id'], depth=depth, limit=WALK_NODES, denied_document_ids=self.denied,
            edge_kind=edge_kind, relationship_type=relationship_type,
        )

    def path(self, arguments, limit, page):
        start = self.resolve(arguments['from_entity'], 'from_entity')
        end = self.resolve(arguments['to_entity'], 'to_entity')
        if start is None or end is None:
            return [], [], [], False
        if start['id'] == end['id']:
            return [start], [], [{'node_ids': [start['id']], 'edge_ids': []}], False
        # Two entities of one document are always two steps apart through it. That is an
        # answer only when no relationship connects them, so links are walked only then.
        between_entities = bool(start.get('entity_type') and end.get('entity_type'))
        nodes, edges, paths, search_complete = {}, {}, [], True
        for edge_kind in (EDGE_KIND_RELATIONSHIP, None) if between_entities else (None,):
            related_complete = search_complete
            around = [self._around(node, MAX_DEPTH, edge_kind) for node in (start, end)]
            nodes.update((node['id'], node) for found in around for node in found['nodes'])
            edges.update((edge['id'], edge) for found in around for edge in found['edges'])
            search_complete = search_complete and not any(found['truncated'] for found in around)
            paths = self._paths(nodes, edges, start['id'], end['id'])
            if paths:
                break
        between = {'from_entity': start.get('name'), 'to_entity': end.get('name')}
        if not paths:
            self.finding(
                FINDING_NO_PATH, **between, searched_steps=2 * MAX_DEPTH, search_complete=search_complete,
            )
            return [start, end], [], [], False
        if between_entities and edge_kind is None:
            self.finding(FINDING_DOCUMENT_LINKS_ONLY, **between, search_complete=related_complete)
        return (
            [nodes[key] for key in dict.fromkeys(key for path in paths for key in path['node_ids'])],
            [edges[key] for path in paths for key in path['edge_ids']], paths, False,
        )

    def _paths(self, nodes, edges, start, end):
        """Up to ``MAX_PATHS`` shortest paths the caller may see, sharing no relationship."""
        paths = []
        for _attempt in range(MAX_PATH_ATTEMPTS):
            route = _shortest_path(edges.values(), start, end)
            if route is None or len(paths) == MAX_PATHS:
                break
            node_ids, edge_ids = route
            steps = [*(nodes[key] for key in node_ids), *(edges[key] for key in edge_ids)]
            seen = {element['id'] for element, _rows in self.visible(steps)}
            hidden = [element['id'] for element in steps if element['id'] not in seen]
            if not hidden:
                paths.append({'node_ids': node_ids, 'edge_ids': edge_ids})
                # The next path must use other relationships, or it is the same connection.
                hidden = edge_ids
            edges = {
                key: edge for key, edge in edges.items()
                if key not in hidden and edge['source_node_id'] not in hidden and edge['target_node_id'] not in hidden
            }
        return paths

    def list_entities(self, arguments, limit, page):
        found = query_nodes(
            self.graph_key, query=arguments.get('query'), entity_type=arguments.get('entity_type'),
            node_kind='entity', sort='degree', page=page, page_size=limit, denied_document_ids=self.denied,
        )
        return found['items'], [], [], page * limit < found['total']

    def list_relationships(self, arguments, limit, page):
        # Without a type, links to documents and tags are left out.
        relationship_type = arguments.get('relationship_type')
        found = query_edges(
            self.graph_key, relationship_type=relationship_type, page=page, page_size=limit,
            denied_document_ids=self.denied, edge_kind=None if relationship_type else EDGE_KIND_RELATIONSHIP,
        )
        edges = [edge for edge, _rows in self.visible(found['items'])]
        ends = dict.fromkeys(edge[end] for edge in edges for end in ('source_node_id', 'target_node_id'))
        nodes = [
            node for node in (get_node(self.graph_key, key, denied_document_ids=self.denied) for key in ends)
            if node is not None
        ]
        return nodes, edges, [], page * limit < found['total']


    def themes(self, arguments, limit, page):
        limit = _bounded(arguments.get('limit'), DEFAULT_THEMES, MAX_THEMES)
        themes, members_each, more = ReaderThemes(self.graph_key, self.denied), THEME_ENTITIES, False
        if arguments.get('theme'):
            theme = themes.get(arguments['theme'])
            if theme is None:
                self.finding(FINDING_THEME_NOT_FOUND, value=arguments['theme'])
                return [], [], [], False
            parts = themes.page(
                level=LEVEL_SUB_THEME, parent=theme[0]['id'], page=page, page_size=limit,
            ) if theme[2] else {'items': [], 'total': 0}
            found, more = [theme, *parts['items']], page * limit < parts['total']
        elif arguments.get('query'):
            found, more = self._matching_themes(themes, arguments, limit)
        else:
            listed = themes.page(level=LEVEL_THEME, page=page, page_size=limit)
            found, more = listed['items'], page * limit < listed['total']
            if not listed['total']:
                self.finding(FINDING_NO_THEMES)
        nodes = {}
        for position, (cluster, entity_count, sub_theme_count) in enumerate(found):
            asked = bool(arguments.get('theme')) and position == 0
            members = self._theme_members(cluster, ONE_THEME_ENTITIES if asked else members_each, entity_count)
            nodes.update((node['id'], node) for node in members)
            self.themes_found.append((cluster, entity_count, sub_theme_count, [node['id'] for node in members]))
        return list(nodes.values()), [], [], more

    def _matching_themes(self, themes, arguments, limit):
        """The themes that hold the entities a subject matches, those with the most matches first."""
        matches = {}
        candidates, _matched_by = self.candidates(arguments['query'], THEME_MATCHED_ENTITIES)
        for node in candidates:
            for cluster_id in (node.get('cluster_ids') or [])[:1]:
                matches[cluster_id] = matches.get(cluster_id, 0) + 1
        ranked = sorted(matches, key=lambda cluster_id: (-matches[cluster_id], cluster_id))
        found = [theme for theme in map(themes.get, ranked[:limit]) if theme is not None]
        if not found:
            self.finding(FINDING_NO_MATCHING_THEME, value=arguments['query'])
        return found, len(ranked) > limit

    def _theme_members(self, cluster, count, entity_count):
        """The most connected members this caller may have."""
        top = get_nodes(
            self.graph_key, (cluster.get('top_node_ids') or [])[:count], denied_document_ids=self.denied,
        )
        if len(top) >= min(count, entity_count):
            return [top[node_id] for node_id in cluster['top_node_ids'] if node_id in top]
        return query_nodes(
            self.graph_key, cluster_id=cluster['id'], sort='degree', page_size=count, denied_document_ids=self.denied,
        )['items']


def _reached(edges, start, depth):
    """The ids within ``depth`` steps of ``start``, nearest first, then in the order of ``edges``."""
    reached = {start: None}
    for _step in range(depth):
        near = set(reached)
        for edge in edges:
            if edge['source_node_id'] in near or edge['target_node_id'] in near:
                reached.setdefault(edge['source_node_id'])
                reached.setdefault(edge['target_node_id'])
    return list(reached)


def _shortest_path(edges, start, end):
    """The node ids and edge ids of a shortest path, following relationships either way."""
    links = {}
    for edge in edges:
        links.setdefault(edge['source_node_id'], []).append((edge['target_node_id'], edge['id']))
        links.setdefault(edge['target_node_id'], []).append((edge['source_node_id'], edge['id']))
    came_from, queue = {start: None}, deque([start])
    while queue and end not in came_from:
        current = queue.popleft()
        for other, edge_id in links.get(current, ()):
            if other not in came_from:
                came_from[other] = (current, edge_id)
                queue.append(other)
    if end not in came_from:
        return None
    node_ids, edge_ids = [end], []
    while came_from[node_ids[-1]] is not None:
        previous, edge_id = came_from[node_ids[-1]]
        node_ids.append(previous)
        edge_ids.append(edge_id)
    return node_ids[::-1], edge_ids[::-1]


def _read_any(readers, accepts_row=None):
    def read(scope_type, scope_id, references):
        found = {}
        for reader in readers:
            missing = [reference for reference in references if reference not in found]
            if missing:
                found.update({
                    reference: row for reference, row in reader(scope_type, scope_id, missing).items()
                    if accepts_row is None or accepts_row(row)
                })
        return found
    return read


def _documents(rows):
    return list({row['document_id']: {
        'document_id': row['document_id'], 'file_name': row.get('file_name'), 'page_number': row.get('page_number'),
    } for row in reversed(rows)}.values())


def _table_locations(node, rows):
    """Where the element's rows are in spreadsheets, of those files that were read for the caller."""
    read = {row['document_id'] for row in rows}
    return [
        reference['locator'] for reference in node.get('source_refs') or []
        # Records of a JSON, XML or YAML file have a place too, but no calculation can open them.
        if (reference.get('locator') or {}).get('kind') == 'tabular' and reference.get('document_id') in read
    ][:MAX_TABLE_LOCATIONS]


def _entity(query, node, rows):
    shown = query.written(node)
    return {
        'id': node['id'], **query.scope, 'name': node.get('name'), 'kind': node.get('node_kind'),
        'type': node.get('entity_type'), 'description': shown.get('description'),
        'aliases': list(shown.get('aliases') or []), 'connection_count': shown.get('degree'),
        'documents': _documents(rows), 'sources': query.named_sources(node),
        'table_locations': _table_locations(node, rows),
    }


def _relationship(query, edge, names, rows):
    shown = query.written(edge)
    return {
        'id': edge['id'], **query.scope, 'type': edge.get('relationship_type'),
        'source_id': edge['source_node_id'], 'source': names.get(edge['source_node_id']),
        'target_id': edge['target_node_id'], 'target': names.get(edge['target_node_id']),
        'description': shown.get('description'), 'weight': shown.get('weight'),
        'documents': _documents(rows), 'sources': query.named_sources(edge),
    }


def _themes(query, rows_by_node, *, may_use, user_id, settings, budget):
    """The themes a query found, with their summaries. Returns ``(themes, summaries tried)``.

    A theme shows only with a member whose passage was read for this caller. ``may_use`` is None
    when the question is limited to a part of the workspace.
    """
    found = [
        (*theme, [rows_by_node[node_id] for node_id in member_ids if node_id in rows_by_node])
        for *theme, member_ids in query.themes_found
    ]
    found = [theme for theme in found if theme[-1]]
    clusters = [cluster for cluster, *_rest in found]
    if may_use is None:
        results, left_out, failed = {cluster['id']: (cluster, STATUS_WITHHELD) for cluster in clusters}, 0, []
        if found:
            query.finding(FINDING_SUMMARY_NEEDS_WORKSPACE)
    else:
        results, left_out, failed = write_missing_summaries(
            query.graph_key, clusters, scope_type=query.scope['scope_type'], scope_id=query.scope['scope_id'],
            version=query.version, user_id=user_id, settings=settings, denied_source_ids=query.denied,
            may_use=may_use, limit=budget,
        )
    if left_out:
        query.finding(FINDING_SUMMARIES_LIMITED, themes_without_summary=left_out)
    if failed:
        query.finding(FINDING_SUMMARY_UNAVAILABLE, themes_without_summary=len(failed), codes=sorted(set(failed)))
    themes = []
    for cluster, entity_count, sub_theme_count, members in found:
        cluster, status = results[cluster['id']]
        if status not in (STATUS_READY, STATUS_WRITTEN):
            cluster = {**cluster, 'summary': None}
        shown = compose_theme_for_viewer(
            cluster, entity_count=entity_count, sub_theme_count=sub_theme_count,
            top_members=[query.written(node) for node, _rows in members], denied_source_ids=query.denied,
        )
        shown.pop('document_count')  # ``documents`` names the ones this answer read.
        if may_use is None:
            # Counted over the whole workspace, which this question does not cover.
            shown.update(entity_count=None, sub_theme_count=None)
        themes.append({
            **shown, **query.scope, 'summary_status': status,
            'documents': _documents([row for _node, rows in members for row in rows]),
        })
    return themes, len(failed) + sum(status == STATUS_WRITTEN for _cluster, status in results.values())


def _document_check(scope_type, scope_id, accepts_row):
    """Whether an answer may use a text written from these documents, by the caller's own row test."""
    def may_use(source_ids):
        return accepts_row is None or all(
            accepts_row({'document_id': source_id, 'scope': scope_type, 'scope_id': scope_id})
            for source_id in source_ids
        )
    return may_use


def _choose_evidence(described):
    """The fewest chunks that cover the elements in order, and each element's chunk ids."""
    chosen = {}
    for _item, rows in described:
        if rows and not any(row['id'] in chosen for row in rows) and len(chosen) < MAX_EVIDENCE_CHUNKS:
            chosen[rows[0]['id']] = rows[0]
    for item, rows in described:
        item['evidence_chunk_ids'] = [row['id'] for row in rows if row['id'] in chosen]
    return list(chosen.values()), sum(1 for item, _rows in described if not item['evidence_chunk_ids'])


def _is_unrestricted(scope_arguments):
    """Whether a search covers whole workspaces, not chosen documents or tags."""
    return not any(
        scope_arguments.get(name)
        for name in ('document_id', 'document_ids', 'tags_filter', 'document_source_selection')
    )


def _usable_sources(user_id, scope_type, scope_id, graph_key, whole_workspace, private_conversation_id):
    """The version's conversations, memories and the like that this answer may use, by source id."""
    source_ids = [key for key in list_version_source_ids(graph_key) if not is_document_source(key)]
    if not source_ids or not whole_workspace or not is_private_conversation_of(user_id, private_conversation_id):
        return {}
    return read_readable_content_sources(user_id, scope_type, scope_id, source_ids)


def run_graph_query(
    user_id, operation, arguments, search_scopes, *, accepts_row=None, private_conversation_id=None,
):
    """Answer one question of the published graphs a caller's search would cover.

    ``search_scopes`` are ``hybrid_search`` scope arguments, one dict per search the caller
    would run, and ``accepts_row`` an extra test the caller puts on every row.
    ``private_conversation_id`` is the conversation the answer goes into; without one, or when
    other people read it, only documents are used. Returns the
    entities, relationships and paths with ``evidence``, the search rows they cite, and
    ``findings``. A workspace whose graph fails is a finding; the others still answer.
    """
    arguments = {key: value for key, value in (arguments or {}).items() if value not in (None, '')}
    if operation not in REQUIRED_ARGUMENTS:
        raise GraphQueryArgumentError(f"Unknown graph operation. Use one of: {', '.join(REQUIRED_ARGUMENTS)}.")
    for name in REQUIRED_ARGUMENTS[operation]:
        if not isinstance(arguments.get(name), str) or not arguments[name].strip():
            raise GraphQueryArgumentError(f'The operation {operation} needs {name}.')
        arguments[name] = arguments[name].strip()
    started_at = time.monotonic()
    limit = _bounded(arguments.get('limit'), DEFAULT_LIMIT, MAX_LIMIT)
    page = _bounded(arguments.get('page'), 1, 10_000)
    settings = get_settings()
    findings, scopes, described, paths, has_more = [], [], [], [], False
    themes, summaries_left = [], MAX_SUMMARIES_PER_QUESTION
    # Two searches can cover one workspace with different restrictions, such as one chosen
    # document and a whole workspace. Its graph is asked once, with what either may read.
    readers, whole_workspaces, whole_documents = {}, set(), set()
    for scope_arguments in search_scopes:
        workspaces, read_chunks = open_workspace_chunk_reader(user_id, **scope_arguments)
        for workspace in workspaces:
            readers.setdefault(workspace, []).append(read_chunks)
            if _is_unrestricted(scope_arguments):
                whole_documents.add(workspace)
                if accepts_row is None:
                    whole_workspaces.add(workspace)
    for (scope_type, scope_id), scope_readers in readers.items():
        scope = {'scope_type': scope_type, 'scope_id': scope_id}
        graph_key = None
        try:
            graph_key = published_graph_key_for_scope(scope_type, scope_id, settings)
            if graph_key is None:
                findings.append({'type': FINDING_NO_GRAPH, **scope})
                continue
            # The search scope has checked the caller's access to the workspace.
            sources = _usable_sources(
                user_id, scope_type, scope_id, graph_key, (scope_type, scope_id) in whole_workspaces,
                private_conversation_id,
            )
            denied = get_denied_document_ids(
                graph_key, [*read_readable_graph_documents(scope_type, scope_id), *sources],
            )
            query = _ScopeQuery(
                scope_type, scope_id, graph_key, _read_any(scope_readers, accepts_row), findings, denied, sources,
            )
            nodes, edges, routes, more = getattr(query, operation)(arguments, limit, page)
            nodes, edges = query.visible(nodes), query.visible(edges)
            if operation == OPERATION_THEMES:
                found, tried = _themes(
                    query, {node['id']: (node, rows) for node, rows in nodes}, user_id=user_id, settings=settings,
                    budget=summaries_left,
                    may_use=_document_check(scope_type, scope_id, accepts_row)
                    if (scope_type, scope_id) in whole_documents else None,
                )
                themes.extend(found)
                summaries_left -= tried
        except Exception as error:
            findings.append({'type': FINDING_UNAVAILABLE, **scope, 'error_type': type(error).__name__})
            log_event(
                '[KNOWLEDGE_GRAPH] A graph query failed for one workspace.',
                extra={
                    **scope, 'operation': operation, 'graph_version': graph_version(graph_key),
                    'error_type': type(error).__name__,
                },
                level=logging.WARNING, exceptionTraceback=True,
            )
            continue
        scopes.append({**scope, 'graph_version': query.version})
        names = {node['id']: node.get('name') for node, _rows in nodes}
        # A relationship is shown only with both of its ends.
        edges = [
            (edge, rows) for edge, rows in edges
            if edge['source_node_id'] in names and edge['target_node_id'] in names
        ]
        # Relationships first: their chunk usually covers both ends as well.
        described.extend(('relationship', _relationship(query, edge, names, rows), rows) for edge, rows in edges)
        described.extend(('entity', _entity(query, node, rows), rows) for node, rows in nodes)
        by_id = {edge['id']: edge for edge, _rows in edges}
        paths.extend({
            **scope, 'entity_ids': route['node_ids'], 'relationship_ids': route['edge_ids'],
            'steps': [{
                'source': names[by_id[key]['source_node_id']], 'type': by_id[key].get('relationship_type'),
                'target': names[by_id[key]['target_node_id']],
            } for key in route['edge_ids']],
        } for route in routes)
        has_more = has_more or more
    evidence, uncovered = _choose_evidence([(item, rows) for _kind, item, rows in described])
    if uncovered:
        findings.append({'type': FINDING_EVIDENCE_LIMITED, 'elements_without_excerpt': uncovered})
    result = {
        'operation': operation, 'scopes': scopes,
        'entities': [item for kind, item, _rows in described if kind == 'entity'],
        'relationships': [item for kind, item, _rows in described if kind == 'relationship'],
        'paths': paths, 'page': page, 'has_more': has_more, 'findings': findings, 'evidence': evidence,
    }
    if operation == OPERATION_THEMES:
        result['themes'] = themes
    log_event(
        '[KNOWLEDGE_GRAPH] Graph query answered.',
        extra={
            'operation': operation, 'scope_count': len(scopes), 'entity_count': len(result['entities']),
            'relationship_count': len(result['relationships']), 'path_count': len(paths),
            'theme_count': len(themes),
            'evidence_count': len(evidence), 'finding_types': sorted({item['type'] for item in findings}),
            'duration_ms': round((time.monotonic() - started_at) * 1000),
        },
        level=logging.INFO,
    )
    return result
