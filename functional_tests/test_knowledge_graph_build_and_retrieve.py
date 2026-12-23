#!/usr/bin/env python3
# test_knowledge_graph_build_and_retrieve.py
"""
Functional test for retrieval over a knowledge graph the job system built.
Version: 1.0.363
Implemented in: 1.0.363

This test ensures that a graph extracted, merged, indexed and published by the real job system is
what the search merge and the graph query expect: chunk references, the names and types on
relationships, links to documents and tags, and the published version. It also covers documents that
become unreadable after the build, and a version published without the entity index.

The jobs, store, read module, search merge and graph query are the real ones. Cosmos DB, AI Search,
Blob storage and the model are stand-ins.
"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from azure.core.exceptions import ResourceNotFoundError

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT / 'functional_tests', ROOT / 'application' / 'single_app'):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import functions_document_revisions
import functions_group
import functions_knowledge_graph_findings
import functions_knowledge_graph_query
import functions_knowledge_graph_reads as reads
import functions_knowledge_graph_retrieval
import functions_knowledge_graph_store as store
import functions_search
from test_knowledge_graph_read_api import DocumentContainer
from test_knowledge_graph_retrieval import GROUP, ask, chunk, names, offline_search
from test_support.knowledge_graph_world import World

PUBLISHED_KEY = functions_knowledge_graph_retrieval.published_graph_key_for_scope
MODULES = SimpleNamespace(
    functions_search=functions_search, functions_knowledge_graph_retrieval=functions_knowledge_graph_retrieval,
    functions_knowledge_graph_query=functions_knowledge_graph_query,
    functions_knowledge_graph_findings=functions_knowledge_graph_findings,
    functions_document_revisions=functions_document_revisions, functions_group=functions_group,
)


@pytest.fixture
def built(monkeypatch):
    """Upload with ``upload``, then ``publish`` to build and open the search over the result."""
    world = World(monkeypatch)
    case = offline_search(MODULES, monkeypatch)
    denied, documents = store.get_denied_document_ids, DocumentContainer('group_id', 'shared_group_ids')

    def search_entities(client, profile=None, **arguments):
        if world.index.error:
            raise world.index.error
        text = arguments['search_text'].casefold()
        return [
            entry for entry in world.index.documents.values()
            if entry['name'].casefold() in text
            and arguments['filter'] == f"scope_key eq '{entry['scope_key']}' and graph_version eq {entry['graph_version']}"
        ][:arguments['top']]

    monkeypatch.setattr(store, 'read_embedding_settings', lambda: {})
    monkeypatch.setattr(store, 'active_embedding_profile', lambda settings: None)
    monkeypatch.setattr(store, 'assert_embedding_vector_current', lambda *args: None)
    monkeypatch.setattr(store, 'embedding_search_filter', lambda *args: None)
    monkeypatch.setattr(store, 'search_with_embedding_profile', search_entities)
    monkeypatch.setattr(reads, 'cosmos_group_documents_container', documents)
    monkeypatch.setattr(case.retrieval, 'is_knowledge_graph_enabled_for_scope', lambda *args: world.enabled)

    def publish(hits=()):
        world.run()
        documents.documents = list(world.documents['group'].items.values())
        chunks = [
            chunk(document_id, number) for document_id, texts in world.chunks.items()
            for number in range(1, len(texts) + 1)
        ]
        case.install(chunks=chunks, hits=hits, settings=world.settings)
        monkeypatch.setattr(case.query, 'read_readable_graph_documents', reads.read_readable_graph_documents)
        monkeypatch.setattr(case.query, 'get_denied_document_ids', denied)
        for module in (case.retrieval, case.query):
            monkeypatch.setattr(module, 'published_graph_key_for_scope', PUBLISHED_KEY)
        return case

    return SimpleNamespace(world=world, upload=world.upload, publish=publish, documents=documents)


def upload_supply_chain(built):
    """Ada works for Contoso (d1), which owns Fabrikam (d2). Grace is only named beside Ada."""
    built.upload('d1', 'Ada | Person | Engineer\nContoso | Company | Maker\nAda > works_for > Contoso',
                 'Grace | Person | Guest', tags=['Finance'], authors=['Linus'])
    built.upload('d2', 'contoso | Company | Maker\nFabrikam | Company | Bank\ncontoso > owns > Fabrikam', tags=['Finance'])


def finding_types(answer):
    return [item['type'] for item in answer['findings']]


def test_a_search_gets_the_passages_of_the_built_graph(built):
    upload_supply_chain(built)
    case = built.publish(hits=[chunk('d1', 1, 3.0)])
    with case.findings.graph_search_report() as findings:
        rows = case.search.hybrid_search('Who owns what at Contoso?', 'reader', **GROUP)

    assert [(row['id'], row['retrieval_sources']) for row in rows] == [
        ('d1_1', ['search', 'graph']), ('d2_1', ['graph']),
    ]
    context = rows[1]['graph_context']
    assert context['graph_version'] == 1
    assert [(entity['name'], entity['type']) for entity in context['entities']] == [('Contoso', 'Company')]
    assert context['relationships'] == [{'source': 'Contoso', 'type': 'owns', 'target': 'Fabrikam'}]
    assert [(item['status'], item['entity_count'], item['added_chunk_count']) for item in findings] == [('merged', 1, 1)]


def test_every_question_is_answered_from_the_built_graph(built):
    upload_supply_chain(built)
    case = built.publish()

    listed = ask(case, 'list_entities')
    assert names(listed['entities']) == ['Ada', 'Contoso', 'Fabrikam', 'Grace'], 'Documents and tags are not entities.'
    assert listed['entities'][0]['name'] == 'Contoso', 'The most connected comes first.'
    related = ask(case, 'list_relationships')
    assert {(item['source'], item['type'], item['target']) for item in related['relationships']} == {
        ('Ada', 'works_for', 'Contoso'), ('Contoso', 'owns', 'Fabrikam'),
    }
    assert not related['has_more']
    assert names(ask(case, 'find_entities', query='CONTOSO')['entities']) == ['Contoso']
    assert names(ask(case, 'neighborhood', entity='Contoso')['entities']) == ['Ada', 'Contoso', 'Fabrikam']

    path = ask(case, 'path', from_entity='Ada', to_entity='Fabrikam')
    assert [route['steps'] for route in path['paths']] == [[
        {'source': 'Ada', 'type': 'works_for', 'target': 'Contoso'},
        {'source': 'Contoso', 'type': 'owns', 'target': 'Fabrikam'},
    ]]
    assert {row['id'] for row in path['evidence']} == {'d1_1', 'd2_1'} and path['findings'] == []


def test_links_to_documents_answer_only_what_relationships_do_not(built):
    upload_supply_chain(built)
    case = built.publish()
    path = ask(case, 'path', from_entity='Grace', to_entity='Ada')
    assert finding_types(path) == ['connected_only_through_documents']
    assert [step['type'] for step in path['paths'][0]['steps']] == ['mentioned_in', 'mentioned_in']
    assert names(ask(case, 'neighborhood', entity='Finance')['entities']) == ['Finance', 'Title d1', 'Title d2']
    named = ask(case, 'neighborhood', entity='Ada', relationship_type='mentioned_in')
    assert names(named['entities']) == ['Ada', 'Title d1']


def test_an_entity_of_many_documents_keeps_its_relationships(built):
    """Documents are the best connected nodes, so they would fill every limit."""
    crowd = '\n'.join(f'Person{number} | Person | Guest' for number in range(8))
    for number in range(30):
        built.upload(f'm{number}', f'Contoso | Company | Maker\n{crowd}')
    upload_supply_chain(built)
    case = built.publish()
    near = ask(case, 'neighborhood', entity='Contoso', limit=3)
    assert names(near['entities']) == ['Ada', 'Contoso', 'Fabrikam'] and not near['has_more']
    first = ask(case, 'list_relationships', limit=1)
    second = ask(case, 'list_relationships', limit=1, page=2)
    assert (first['has_more'], second['has_more']) == (True, False)
    assert {item['type'] for item in first['relationships'] + second['relationships']} == {'works_for', 'owns'}
    rows = case.search.hybrid_search('Contoso', 'reader', **GROUP)
    shown = {item['type'] for row in rows for item in row['graph_context']['relationships']}
    assert shown == {'works_for', 'owns'}


def test_a_document_removed_after_the_build_takes_its_elements_along(built):
    upload_supply_chain(built)
    case = built.publish()
    built.documents.documents = [item for item in built.documents.documents if item['id'] == 'd1']
    listed = ask(case, 'list_entities', limit=3)
    assert names(listed['entities']) == ['Ada', 'Contoso', 'Grace'] and not listed['has_more']
    assert 'Fabrikam' not in str(ask(case, 'neighborhood', entity='Contoso', depth=3))
    assert finding_types(ask(case, 'path', from_entity='Ada', to_entity='Contoso')) == []


def test_only_the_published_version_is_read(built):
    built.upload('d1', 'Ada | Person | Engineer')
    built.publish()
    built.upload('d1', 'Grace | Person | Engineer')
    case = built.publish()
    answer = ask(case, 'list_entities')
    assert names(answer['entities']) == ['Grace'] and answer['scopes'][0]['graph_version'] == 2


def test_without_the_entity_index_search_goes_on_and_exact_names_answer(built):
    built.world.index.error = ResourceNotFoundError('Private test index')
    upload_supply_chain(built)
    case = built.publish(hits=[chunk('d1', 1, 3.0)])
    with case.findings.graph_search_report() as findings:
        rows = case.search.hybrid_search('Contoso', 'reader', **GROUP)
    assert [row['id'] for row in rows] == ['d1_1']
    assert [item['status'] for item in findings] == ['index_missing']
    case.search.cache_search_results.assert_called_once()
    assert names(ask(case, 'neighborhood', entity='Contoso')['entities']) == ['Ada', 'Contoso', 'Fabrikam']
    answer = ask(case, 'neighborhood', entity='the maker')
    assert finding_types(answer) == ['similar_names_unavailable', 'entity_not_found']


if __name__ == '__main__':
    raise SystemExit(pytest.main([__file__, '-q']))
