#!/usr/bin/env python3
# test_knowledge_graph_retrieval.py
"""
Functional test for knowledge graph evidence in search and for graph queries.
Version: 1.0.363
Implemented in: 1.0.363

This test ensures that a search of a workspace with a published graph returns one merged set of
chunk rows, that a workspace without one returns exactly what it did before, that a graph that
fails is a finding and not a failed search, and that every entity, relationship and path a graph
query returns cites a chunk the caller may read.

hybrid_search, the chunk reader and the retrieval and query modules are the real ones. The graph
store, AI Search and the embedding call are stand-ins; the AI Search stand-in applies the id and
document filters it is given and fails on a filter it does not know.
"""

import importlib
import re
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from test_v2_document_source_runtime import APP, fresh_application_imports


SETTINGS = {'enable_knowledge_graph': True}
GROUP = {'doc_scope': 'group', 'active_group_ids': ['g-1']}
GRAPH_KEY = 'group:g-1:v3'


def chunk(document_id, number, score=0.0, group_id='g-1'):
    return {
        'id': f'{document_id}_{number}', 'document_id': document_id, 'chunk_id': str(number),
        'chunk_text': f'text of {document_id} {number}', 'file_name': f'{document_id}.docx', 'group_id': group_id,
        'version': 1, 'chunk_sequence': number, 'upload_date': None, 'document_classification': 'None',
        'document_tags': [], 'page_number': number, 'author': None, 'chunk_keywords': [], 'title': None,
        'chunk_summary': None, '@search.score': score,
    }


def node(node_id, *references, **fields):
    return {
        'id': node_id, 'item_type': 'node', 'node_kind': 'entity', 'entity_type': 'Organization',
        'name': node_id.title(), 'aliases': [], 'degree': 1, **sources(references), **fields,
    }


def edge(source, target, *references, weight=1, **fields):
    return {
        'id': f'{source}-{target}', 'item_type': 'edge', 'source_node_id': source, 'target_node_id': target,
        'relationship_type': 'supplies', 'weight': weight, **sources(references), **fields,
    }


def sources(references):
    return {
        'source_document_ids': list(dict.fromkeys(document_id for document_id, _number in references)),
        'source_refs': [
            {'document_id': document_id, 'chunk_id': f'{document_id}_{number}', 'page_number': number}
            for document_id, number in references
        ],
    }


class FakeGraph:
    """The store's read functions over plain lists, for one graph key."""

    def __init__(self, nodes=(), edges=(), matches=(), key=GRAPH_KEY):
        self.nodes = {item['id']: item for item in nodes}
        # As the version build does, an edge carries the name and entity type of its ends.
        self.edges = [{**item, **{
            f'{end}_{name}': self.nodes[item[f'{end}_node_id']][field] or ''
            for end in ('source', 'target') for name, field in (('node_name', 'name'), ('entity_type', 'entity_type'))
        }} for item in edges]
        self.matches, self.key, self.keys_read = list(matches), key, []

    def _read(self, graph_key):
        self.keys_read.append(graph_key)
        assert graph_key == self.key, 'Only the published version may be read.'

    def search_graph_entities(self, graph_key, *, search_text=None, vector=None, top=20, denied_document_ids=None):
        self._read(graph_key)
        return [{'node_id': item} for item in self.matches[:top]]

    def get_node(self, graph_key, node_id, *, denied_document_ids=()):
        self._read(graph_key)
        return next(iter(self._readable([self.nodes[node_id]], denied_document_ids)), None) if node_id in self.nodes else None

    @staticmethod
    def _readable(items, denied):
        return [item for item in items if set(item['source_document_ids']).difference(denied)]

    @staticmethod
    def _of_kind(items, edge_kind):
        assert edge_kind in (None, 'relationship')
        return [
            item for item in items
            if edge_kind is None or (item['source_entity_type'] and item['target_entity_type'])
        ]

    def get_neighborhood(
        self, graph_key, node_id, *, depth=1, limit=200, denied_document_ids=(), edge_kind=None, relationship_type=None,
    ):
        self._read(graph_key)
        edges = [
            item for item in self._of_kind(self._readable(self.edges, denied_document_ids), edge_kind)
            if relationship_type in (None, item['relationship_type'])
        ]
        reached = [node_id] if node_id in self.nodes else []
        for _step in range(depth):
            frontier = set(reached)
            for item in edges:
                ends = [item['source_node_id'], item['target_node_id']]
                if frontier.intersection(ends):
                    reached.extend(end for end in ends if end not in reached and len(reached) < limit)
        return {
            'nodes': [self.nodes[item] for item in reached],
            'edges': [e for e in edges if e['source_node_id'] in reached and e['target_node_id'] in reached],
            'truncated': False,
        }

    def query_nodes(
        self, graph_key, *, query=None, entity_type=None, node_kind=None, sort='name', page=1, page_size=50,
        denied_document_ids=(),
    ):
        self._read(graph_key)
        text = ' '.join((query or '').split()).lower()
        items = [
            item for item in self._readable(self.nodes.values(), denied_document_ids)
            if any(text in name.lower() for name in (item['name'], *item['aliases']))
            and entity_type in (None, item['entity_type']) and node_kind in (None, item['node_kind'])
        ]
        if sort == 'degree':
            items.sort(key=lambda item: -item['degree'])
        return self._page(items, page, page_size)

    def query_edges(
        self, graph_key, *, relationship_type=None, node_id=None, page=1, page_size=50, denied_document_ids=(),
        edge_kind=None,
    ):
        self._read(graph_key)
        items = [
            item for item in self._of_kind(self._readable(self.edges, denied_document_ids), edge_kind)
            if relationship_type in (None, item['relationship_type'])
            and node_id in (None, item['source_node_id'], item['target_node_id'])
        ]
        return self._page(sorted(items, key=lambda item: -item['weight']), page, page_size)

    @staticmethod
    def _page(items, page, page_size):
        start = (page - 1) * page_size
        return {'items': items[start:start + page_size], 'page': page, 'page_size': page_size, 'total': len(items)}


class ChunkIndex:
    """An AI Search client that holds chunks and applies the reader's own filters."""

    def __init__(self, rows):
        self.rows, self.filters = rows, []

    def search(self, *, search_text, top, select, filter, **kwargs):
        self.filters.append(filter)
        assert "group_id eq 'g-1'" in filter and 'shared_group_ids' in filter, 'The access filter is missing.'
        rows = self.rows
        for name, values, delimiter in re.findall(r"search\.in\((\w+), '([^']*)', '(.)'\)", filter):
            rows = [row for row in rows if row[name] in values.split(delimiter)]
        for value in re.findall(r"(?<!\w)document_id eq '([^']*)'", filter):
            rows = [row for row in rows if row['document_id'] == value]
        for tag in re.findall(r"document_tags/any\(t: t eq '([^']*)'\)", filter):
            rows = [row for row in rows if tag in row['document_tags']]
        if 'chunk_sequence le 1' in filter:
            rows = [row for row in rows if row['chunk_sequence'] <= 1]
        return rows[:top]


@pytest.fixture(scope='module')
def modules():
    """The real modules, imported once for the file."""
    with pytest.MonkeyPatch.context() as patch:
        patch.syspath_prepend(str(APP))
        with fresh_application_imports():
            names = ('functions_search', 'functions_knowledge_graph_retrieval', 'functions_knowledge_graph_query',
                     'functions_knowledge_graph_findings', 'functions_document_revisions', 'functions_group')
            importlib.import_module('functions_documents')
            yield SimpleNamespace(**{name: importlib.import_module(name) for name in names})


@pytest.fixture
def graph_search(modules, monkeypatch):
    return offline_search(modules, monkeypatch)


def offline_search(modules, monkeypatch):
    """The real search and graph query over stand-ins; ``install`` puts a graph and chunks in."""
    search, retrieval = modules.functions_search, modules.functions_knowledge_graph_retrieval
    query, findings = modules.functions_knowledge_graph_query, modules.functions_knowledge_graph_findings
    runtime = SimpleNamespace(cached=Mock(return_value=None), queries=Mock(return_value=[]))
    monkeypatch.setattr(modules.functions_document_revisions, 'normalize_document_revision_families', lambda **kwargs: False)
    for name, replacement in {
        'read_embedding_settings': lambda: {},
        'active_embedding_profile': lambda settings: SimpleNamespace(profile_id='offline'),
        'embedding_query_slot': lambda profile: nullcontext(),
        'embedding_search_filter': lambda *args: None,
        'generate_embedding': lambda *args, **kwargs: [0.1, 0.2, 0.3],
        'get_public_source_workspace_ids': lambda user_id: [],
        'get_cached_search_results': runtime.cached,
        'cache_search_results': Mock(),
        'search_with_embedding_profile': runtime.queries,
        'assert_document_available': lambda document_id, **kwargs: {'id': document_id},
        'document_provenance': lambda document: {'document_id': document['id']},
        'assert_evidence_available': lambda *args, **kwargs: None,
        'generate_search_cache_key': lambda **kwargs: 'base-key',
        'get_cache_settings': lambda: (True, 60),
    }.items():
        monkeypatch.setattr(search, name, replacement)
    monkeypatch.setattr(query, 'read_embedding_settings', lambda: {})
    monkeypatch.setattr(query, 'active_embedding_profile', lambda settings: None)
    monkeypatch.setattr(query, 'generate_embedding', lambda *args, **kwargs: ([0.1], {}))
    case = SimpleNamespace(search=search, retrieval=retrieval, query=query, findings=findings, runtime=runtime, logs=[])
    monkeypatch.setattr(findings, 'log_event', lambda message, **kwargs: case.logs.append((message, kwargs)))

    def install(graph=None, *, chunks=(), hits=(), settings=SETTINGS, unreadable=(), denied=(), graph_key=GRAPH_KEY):
        case.graph = graph
        case.index = ChunkIndex(list(chunks))
        clients = {name: case.index for name in ('search_client_user', 'search_client_group', 'search_client_public')}
        monkeypatch.setattr(search, 'CLIENTS', clients)
        runtime.queries.return_value = list(hits)
        monkeypatch.setattr(search, 'filter_available_results', lambda rows, **kwargs: [
            row for row in rows if row['document_id'] not in unreadable
        ])
        for module in (search, query):
            monkeypatch.setattr(module, 'get_settings', lambda: settings)
        for module in (retrieval, query):
            for name in ('search_graph_entities', 'get_neighborhood', 'get_node', 'query_nodes', 'query_edges'):
                if hasattr(module, name) and graph is not None:
                    monkeypatch.setattr(module, name, getattr(graph, name))
        monkeypatch.setattr(query, 'read_readable_graph_documents', lambda scope_type, scope_id: {})
        monkeypatch.setattr(query, 'get_denied_document_ids', lambda key, documents: list(denied))
        lookup = lambda scope_type, scope_id, current: graph_key  # noqa: E731
        for module in (retrieval, query):
            monkeypatch.setattr(module, 'published_graph_key_for_scope', lookup)
        return case

    case.install = install
    return case


def acme_graph():
    return FakeGraph(
        nodes=[node('acme', ('contract', 4)), node('birch', ('memo', 2))],
        edges=[edge('acme', 'birch', ('memo', 2))],
        matches=['acme'],
    )


# --- Search -----------------------------------------------------------------------------

def test_graph_chunks_join_the_search_rows_with_their_own_references(graph_search):
    hits = [chunk('contract', 4, 3.0), chunk('other', 1, 2.0)]
    case = graph_search.install(acme_graph(), chunks=[chunk('contract', 4), chunk('memo', 2)], hits=hits)
    with case.findings.graph_search_report() as findings:
        rows = case.search.hybrid_search('acme', 'reader', top_n=12, **GROUP)

    assert [row['id'] for row in rows] == ['contract_4', 'other_1', 'memo_2']
    assert [row['retrieval_sources'] for row in rows] == [['search', 'graph'], ['search'], ['graph']]
    added = rows[2]
    assert (added['document_id'], added['file_name'], added['page_number']) == ('memo', 'memo.docx', 2)
    assert added['chunk_text'] == 'text of memo 2', 'The excerpt is the document text, not graph text.'
    assert added['graph_context']['relationships'] == [{'source': 'Acme', 'type': 'supplies', 'target': 'Birch'}]
    assert added['graph_context']['graph_version'] == 3
    assert [row['score'] for row in rows] == [3.0, 2.0, 2.0]
    assert findings == [{
        'type': 'knowledge_graph_search', 'scope_type': 'group', 'scope_id': 'g-1', 'graph_version': 3,
        'status': 'merged', 'entity_count': 1, 'added_chunk_count': 1, 'confirmed_chunk_count': 1,
    }]


@pytest.mark.parametrize('settings, graph_key', [({}, GRAPH_KEY), (SETTINGS, None)], ids=['feature-off', 'no-graph'])
def test_without_a_graph_the_search_is_unchanged(graph_search, settings, graph_key):
    hits = [chunk('contract', 4, 3.0), chunk('other', 1, 2.0)]
    case = graph_search.install(None, hits=hits, settings=settings, graph_key=graph_key)
    with case.findings.graph_search_report() as findings:
        rows = case.search.hybrid_search('acme', 'reader', **GROUP)
    assert rows == case.search.extract_search_results(hits, 12)
    assert findings == [] and case.logs == [] and case.index.filters == []
    assert case.runtime.cached.call_args.args[0] == 'base-key', 'The cache key must not change either.'


@pytest.mark.parametrize('broken, stage', [
    ('search_graph_entities', 'graph_search'), ('chunks', 'evidence_read'), ('lookup', 'graph_lookup'),
])
def test_a_failing_graph_is_a_finding_and_not_a_failed_search(graph_search, monkeypatch, broken, stage):
    hits = [chunk('contract', 4, 3.0)]
    case = graph_search.install(acme_graph(), hits=hits)

    def fail(*args, **kwargs):
        raise ConnectionError('graph storage is down')

    if broken == 'chunks':
        monkeypatch.setattr(case.index, 'search', fail)
    elif broken == 'lookup':
        monkeypatch.setattr(case.retrieval, 'published_graph_key_for_scope', fail)
    else:
        monkeypatch.setattr(case.retrieval, broken, fail)
    with case.findings.graph_search_report() as findings:
        rows = case.search.hybrid_search('acme', 'reader', **GROUP)

    assert rows == case.search.extract_search_results(hits, 12)
    assert [(item['status'], item['stage'], item['error_type']) for item in findings] == [
        ('unavailable', stage, 'ConnectionError'),
    ]
    assert len(case.logs) == 1, 'The failure is logged.'
    case.search.cache_search_results.assert_not_called()


def test_a_published_version_has_its_own_cached_results(graph_search):
    keys = []
    for version in (3, 4):
        key = f'group:g-1:v{version}'
        case = graph_search.install(FakeGraph(key=key), graph_key=key)
        case.search.hybrid_search('acme', 'reader', **GROUP)
        keys.append(case.runtime.cached.call_args.args[0])
    assert len({'base-key', *keys}) == 3


def test_cached_results_report_the_graph_that_made_them(graph_search):
    case = graph_search.install(acme_graph())
    case.runtime.cached.return_value = [case.search.extract_search_results([chunk('memo', 2)], 1)[0]]
    with case.findings.graph_search_report() as findings:
        assert len(case.search.hybrid_search('acme', 'reader', **GROUP)) == 1
    assert [item['status'] for item in findings] == ['cached'] and case.graph.keys_read == []


def test_unreadable_and_out_of_selection_chunks_are_never_added(graph_search):
    chunks = [chunk('contract', 4), chunk('memo', 2)]
    case = graph_search.install(acme_graph(), chunks=chunks, unreadable={'memo'})
    assert [row['id'] for row in case.search.hybrid_search('acme', 'reader', **GROUP)] == ['contract_4']

    case = graph_search.install(acme_graph(), chunks=chunks)
    rows = case.search.hybrid_search('acme', 'reader', document_ids=['contract'], **GROUP)
    assert [row['id'] for row in rows] == ['contract_4'], 'A chosen document limits the graph as well.'


def test_picked_tags_limit_graph_evidence_and_graph_questions(graph_search):
    chunks = [{**chunk('contract', 4), 'document_tags': ['legal']}, {**chunk('memo', 2), 'document_tags': ['other']}]
    case = graph_search.install(acme_graph(), chunks=chunks)
    tagged = {**GROUP, 'tags_filter': ['legal'], 'document_filter_mode': 'intersection'}
    assert [row['id'] for row in case.search.hybrid_search('acme', 'reader', **tagged)] == ['contract_4']
    answer = ask(case, 'neighborhood', [tagged], entity='acme')
    assert names(answer['entities']) == ['Acme'] and answer['relationships'] == []
    assert 'memo' not in str(answer)


def test_a_reused_chunk_id_of_another_document_is_not_the_cited_chunk(graph_search):
    moved = {**chunk('memo', 2), 'document_id': 'replacement'}
    case = graph_search.install(acme_graph(), chunks=[moved])
    assert case.search.hybrid_search('acme', 'reader', **GROUP) == []


@pytest.mark.parametrize('top_n, found, expected_search, expected_graph', [
    (12, 12, 9, 3), (12, 10, 9, 3), (12, 2, 2, 10), (1, 1, 1, 0), (3, 3, 3, 0), (4, 0, 0, 4),
])
def test_the_graph_takes_free_places_and_at_most_a_quarter_of_a_full_page(
    graph_search, top_n, found, expected_search, expected_graph,
):
    merge = graph_search.retrieval.merge_graph_rows
    rows = merge(
        [{'id': f's{index}', 'score': 100 - index} for index in range(found)],
        [{'id': f'g{index}', 'score': 0} for index in range(20)], top_n,
    )
    assert [sum(row['id'].startswith(kind) for row in rows) for kind in 'sg'] == [expected_search, expected_graph]
    assert rows == sorted(rows, key=lambda row: -row['score']) and len(rows) <= top_n


# --- Graph queries ----------------------------------------------------------------------

def supply_chain():
    """acme - birch - cedar, a hidden shortcut acme - dune - cedar, and elm on its own."""
    return FakeGraph(
        nodes=[
            node('acme', ('contract', 4), aliases=['Acme Corp']), node('birch', ('memo', 2)),
            node('cedar', ('memo', 3)), node('dune', ('secret', 1)), node('elm', ('memo', 5)),
            node('fir', ('memo', 6), entity_type='System'),
        ],
        edges=[
            edge('acme', 'birch', ('memo', 2)), edge('birch', 'cedar', ('memo', 3)), edge('birch', 'fir', ('memo', 6)),
            edge('acme', 'cedar', ('secret', 1), relationship_type='owns'), edge('acme', 'dune', ('secret', 1)),
        ],
    )


CHAIN_CHUNKS = [
    chunk('contract', 4), chunk('secret', 1), *(chunk('memo', number) for number in (2, 3, 5, 6)),
]


def ask(case, operation, scopes=(GROUP,), **arguments):
    return case.query.run_graph_query('reader', operation, arguments, list(scopes))


def names(items):
    return sorted(item['name'] for item in items)


def test_path_avoids_what_the_caller_may_not_read(graph_search):
    case = graph_search.install(supply_chain(), chunks=CHAIN_CHUNKS)
    direct = ask(case, 'path', from_entity='Acme', to_entity='cedar')
    assert direct['paths'][0]['steps'] == [{'source': 'Acme', 'type': 'owns', 'target': 'Cedar'}]
    assert len(direct['paths']) == 2, 'A second path uses other relationships.'

    case = graph_search.install(supply_chain(), chunks=CHAIN_CHUNKS, unreadable={'secret'})
    answer = ask(case, 'path', from_entity='Acme Corp', to_entity='cedar')
    assert [path['entity_ids'] for path in answer['paths']] == [['acme', 'birch', 'cedar']]
    assert 'secret' not in str(answer) and 'Dune' not in str(answer)
    cited = {row['id'] for row in answer['evidence']}
    assert all(
        set(item['evidence_chunk_ids']) & cited and item['documents']
        for item in answer['entities'] + answer['relationships']
    )


def test_no_path_is_a_finding(graph_search):
    case = graph_search.install(supply_chain(), chunks=CHAIN_CHUNKS)
    answer = ask(case, 'path', from_entity='acme', to_entity='elm')
    assert answer['paths'] == [] and names(answer['entities']) == ['Acme', 'Elm']
    assert [(item['type'], item['search_complete']) for item in answer['findings']] == [('no_path_found', True)]


def test_neighborhood_and_relationship_type(graph_search):
    case = graph_search.install(supply_chain(), chunks=CHAIN_CHUNKS, unreadable={'secret'})
    assert names(ask(case, 'neighborhood', entity='acme')['entities']) == ['Acme', 'Birch']
    assert names(ask(case, 'neighborhood', entity='acme', depth=2)['entities']) == ['Acme', 'Birch', 'Cedar', 'Fir']
    case = graph_search.install(supply_chain(), chunks=CHAIN_CHUNKS)
    assert names(ask(case, 'neighborhood', entity='acme', relationship_type='owns')['entities']) == ['Acme', 'Cedar']


def test_listings_page_and_leave_out_unreadable_elements(graph_search):
    case = graph_search.install(supply_chain(), chunks=CHAIN_CHUNKS, unreadable={'secret'})
    listed = ask(case, 'list_entities')
    assert names(listed['entities']) == ['Acme', 'Birch', 'Cedar', 'Elm', 'Fir'] and not listed['has_more']
    assert names(ask(case, 'list_entities', entity_type='System')['entities']) == ['Fir']
    assert ask(case, 'list_entities', limit=2)['has_more']
    related = ask(case, 'list_relationships')
    assert sorted(item['id'] for item in related['relationships']) == ['acme-birch', 'birch-cedar', 'birch-fir']


def test_unknown_similar_and_ambiguous_names_are_findings(graph_search):
    graph = supply_chain()
    case = graph_search.install(graph, chunks=CHAIN_CHUNKS)
    answer = ask(case, 'neighborhood', entity='zeppelin')
    assert answer['entities'] == [] and [item['type'] for item in answer['findings']] == ['entity_not_found']

    graph.matches = ['birch', 'elm']
    answer = ask(case, 'neighborhood', entity='birch company')
    assert [(item['type'], item['used']['id']) for item in answer['findings']] == [('similar_entity_used', 'birch')]

    graph.nodes['acme-2'] = node('acme-2', ('memo', 5), name='Acme', degree=9)
    answer = ask(case, 'neighborhood', entity='ACME corp')
    assert answer['findings'] == [], 'An alias that only one entity has is not ambiguous.'
    answer = ask(case, 'neighborhood', entity='Acme ')
    assert [(item['type'], item['used']['id']) for item in answer['findings']] == [('ambiguous_entity', 'acme-2')]


def test_an_element_is_shown_when_only_a_later_reference_is_readable(graph_search):
    references = [(f'hidden-{index}', 1) for index in range(7)] + [('memo', 2)]
    case = graph_search.install(
        FakeGraph(nodes=[node('acme', *references)]), chunks=[chunk(name, number) for name, number in references],
        unreadable={f'hidden-{index}' for index in range(7)},
    )
    answer = ask(case, 'list_entities')
    assert [item['documents'][0]['document_id'] for item in answer['entities']] == ['memo']


def test_an_element_built_from_a_document_cites_its_first_chunk(graph_search):
    document_node = {**node('memo-node'), 'node_kind': 'document', 'entity_type': None, 'source_document_ids': ['memo']}
    case = graph_search.install(FakeGraph(nodes=[document_node]), chunks=[chunk('memo', 2), chunk('memo', 1)])
    assert [row['id'] for row in ask(case, 'find_entities', query='memo-node')['evidence']] == ['memo_1']


def test_documents_nobody_can_read_leave_pages_and_totals(graph_search):
    case = graph_search.install(supply_chain(), chunks=CHAIN_CHUNKS, denied={'memo', 'secret'})
    listed = ask(case, 'list_entities', limit=1)
    assert names(listed['entities']) == ['Acme'] and not listed['has_more']


def test_two_searches_of_one_workspace_are_asked_once_with_both_restrictions(graph_search):
    case = graph_search.install(supply_chain(), chunks=CHAIN_CHUNKS)
    scopes = [{**GROUP, 'document_ids': ['contract']}, {**GROUP, 'document_ids': ['secret']}]
    answer = ask(case, 'list_entities', scopes)
    assert names(answer['entities']) == ['Acme', 'Dune'] and len(answer['scopes']) == 1


def test_missing_and_failing_graphs_are_findings(graph_search, monkeypatch):
    case = graph_search.install(supply_chain(), graph_key=None)
    assert [item['type'] for item in ask(case, 'list_entities')['findings']] == ['no_published_graph']
    case = graph_search.install(supply_chain())
    monkeypatch.setattr(case.query, 'query_nodes', lambda *args, **kwargs: 1 / 0)
    answer = ask(case, 'list_entities')
    assert [(item['type'], item['error_type']) for item in answer['findings']] == [
        ('graph_unavailable', 'ZeroDivisionError'),
    ]
    assert answer['entities'] == [] and answer['scopes'] == []


def test_a_question_without_what_it_needs_is_refused(graph_search):
    case = graph_search.install(supply_chain())
    for operation, arguments in (('path', {'from_entity': 'acme'}), ('neighborhood', {}), ('summarize', {})):
        with pytest.raises(case.query.GraphQueryArgumentError):
            ask(case, operation, **arguments)


def test_availability_reads_only_allowed_workspaces_and_is_kept(graph_search, modules, monkeypatch):
    retrieval, looked_up = graph_search.retrieval, []
    retrieval._AVAILABILITY.clear()
    monkeypatch.setattr(retrieval, 'is_knowledge_graph_allowed_for_scope', lambda kind, scope_id, settings: scope_id == 'g-2')
    monkeypatch.setattr(
        retrieval, 'published_graph_key_for_scope',
        lambda kind, scope_id, settings: looked_up.append((kind, scope_id)) or 'group:g-2:v1',
    )
    monkeypatch.setattr(modules.functions_group, 'get_user_groups', lambda user_id: [{'id': 'g-1'}, {'id': 'g-2'}])
    settings = {**SETTINGS, 'enable_group_workspaces': True}
    assert retrieval.user_has_published_graph('reader', settings) is True
    assert retrieval.user_has_published_graph('reader', settings) is True
    assert looked_up == [('group', 'g-2')]
    assert retrieval.user_has_published_graph('reader', {}) is False


if __name__ == '__main__':
    raise SystemExit(pytest.main([__file__, '-q']))
