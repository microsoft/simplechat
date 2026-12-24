#!/usr/bin/env python3
# test_orchestration_graph_query.py
"""
Functional test for the graph_query capability and the agents' knowledge graph functions.
Version: 1.0.476
Implemented in: 1.0.363

This test ensures that graph_query is offered only when a workspace of the caller has a published
graph, that a plan's arguments are checked before it runs, that the step keeps the graph beside
its excerpts and its citations reopen like those of a document search, that saved workflow
planning keeps the capability, and that agent calls are cited like document searches.

The planner contract, executor, result store and citation reader are the real ones. The graph
query itself is a stand-in here; test_knowledge_graph_retrieval.py runs the real one.
"""

import importlib
import json
import sys
from copy import deepcopy
from types import ModuleType

import pytest
from jsonschema import Draft202012Validator

from test_orchestration_dependency_runtime import binding, compose, execute, runtime, source_input  # noqa: F401
from test_support.documents_ready import documents_ready_settings


HITS = [
    {'document_id': 'document-1', 'id': 'document-1_2', 'chunk_id': '2', 'chunk_text': 'Acme supplies Birch.',
     'file_name': 'memo.docx', 'page_number': 2, 'chunk_sequence': 2, 'score': 0.0},
]
GRAPH = {
    'operation': 'path', 'scopes': [{'scope_type': 'personal', 'scope_id': 'owner', 'graph_version': 3}],
    'entities': [{'id': 'acme', 'name': 'Acme'}, {'id': 'birch', 'name': 'Birch'}],
    'relationships': [{'id': 'acme-birch', 'type': 'supplies', 'evidence_chunk_ids': ['document-1_2']}],
    'paths': [{'entity_ids': ['acme', 'birch'], 'relationship_ids': ['acme-birch']}],
    'page': 1, 'has_more': False, 'findings': [{'type': 'similar_entity_used', 'argument': 'to_entity'}],
}
STEP = {
    'step_id': 'graph', 'capability_id': 'graph_query',
    'arguments': {'operation': 'path', 'from_entity': 'Acme', 'to_entity': 'Birch'},
}
AVAILABLE = ('compose', 'document_search', 'graph_query')


def install(monkeypatch, name, **members):
    module = ModuleType(name)
    for key, value in members.items():
        setattr(module, key, value)
    monkeypatch.setitem(sys.modules, name, module)
    return module


def install_graph(monkeypatch, *, hits=HITS, error=None, graph=GRAPH):
    calls = []

    def run_graph_query(user_id, operation, arguments, search_scopes, **kwargs):
        calls.append((user_id, operation, arguments, search_scopes))
        if error is not None:
            raise error
        return {**deepcopy(graph), 'evidence': deepcopy(hits)}

    install(monkeypatch, 'functions_knowledge_graph_query', run_graph_query=run_graph_query)
    return calls


def offered(registry, monkeypatch, *, published=True, **settings):
    def check(user_id, current):
        if isinstance(published, Exception):
            raise published
        return published

    install(monkeypatch, 'functions_knowledge_graph_retrieval', user_has_published_graph=check)
    unavailable = {}
    capabilities = registry.resolve_available_capabilities(
        documents_ready_settings({'enable_user_workspace': True, **settings}),
        candidate_ids=('document_search', 'graph_query'), request_context={'user_id': 'owner'},
        unavailable=unavailable, include_runtime_bindings=False,
    )
    return capabilities, unavailable


def test_it_is_offered_only_with_a_published_graph(runtime, monkeypatch):  # noqa: F811
    registry = runtime.registry
    before, reasons_before = offered(registry, monkeypatch)
    assert [item['id'] for item in before] == ['document_search'], 'The feature is off by default.'
    for published in (False, ConnectionError('storage is down')):
        capabilities, reasons = offered(registry, monkeypatch, published=published, enable_knowledge_graph=True)
        assert capabilities == before and reasons == reasons_before, 'Planning must read as it did before.'
    capabilities, _reasons = offered(registry, monkeypatch, enable_knowledge_graph=True)
    assert [item['id'] for item in capabilities] == ['document_search', 'graph_query']


def test_saved_workflow_planning_keeps_the_capability(runtime, monkeypatch):  # noqa: F811
    registry = runtime.registry
    capabilities, _reasons = offered(registry, monkeypatch, enable_knowledge_graph=True)
    projection = registry.build_planner_capability_projection(capabilities)
    for planning in (None, {'catalog': {'workflows': [{'handle': 'w', 'waitable': True}]}}):
        narrowed = registry.planner_capabilities_for_workflows(projection, planning)
        shown = next(item for item in narrowed if item['id'] == 'graph_query')
        assert shown['result_outputs'] == {
            'evidence': 'evidence-set-v1', 'sources': 'source-set-v1', 'prepared': 'structured-v1',
        }


@pytest.mark.parametrize('arguments, valid', [
    ({'operation': 'path', 'from_entity': 'Acme', 'to_entity': 'Birch'}, True),
    ({'operation': 'path', 'from_entity': 'Acme'}, False),
    ({'operation': 'neighborhood', 'entity': 'Acme', 'depth': 3}, True),
    ({'operation': 'neighborhood', 'entity': 'Acme', 'depth': 4}, False),
    ({'operation': 'find_entities'}, False),
    ({'operation': 'list_entities', 'entity_type': 'System', 'page': 2}, True),
    ({'operation': 'list_relationships'}, True),
    ({'operation': 'themes'}, True),
    ({'operation': 'themes', 'query': 'supply', 'limit': 3}, True),
    ({'operation': 'themes', 'theme': ''}, False),
    ({'operation': 'summaries'}, False),
    ({}, False),
])
def test_arguments_are_checked_when_the_plan_is_made(runtime, arguments, valid):  # noqa: F811
    schema = runtime.registry.get_capability('graph_query')['inputs']
    assert Draft202012Validator(schema).is_valid(arguments) is valid
    step = {**STEP, 'arguments': arguments}
    if valid:
        planned = runtime.make([step], available=AVAILABLE).plan['steps'][0]['arguments']
        assert planned == {**arguments, 'doc_scope': 'all'}, 'No argument of another operation is filled in.'
    else:
        with pytest.raises(runtime.schema.PlanValidationError):
            runtime.make([step], available=AVAILABLE)


def test_the_step_keeps_the_graph_with_its_excerpts_and_citations(runtime, monkeypatch):  # noqa: F811
    calls = install_graph(monkeypatch)
    monkeypatch.setattr(runtime.executor, 'resolve_available_capability_ids', lambda *args, **kwargs: list(AVAILABLE))
    case = runtime.make(
        [STEP, compose('answer', inputs={'graph': source_input('graph')})], ['Acme supplies Birch.'],
        final_response=binding('answer'), available=AVAILABLE,
    )
    result = execute(runtime, case)
    assert result['status'] == result['outcome'] == 'completed', result
    user_id, operation, arguments, scopes = calls[0]
    assert (user_id, operation, arguments) == ('owner', 'path', {'from_entity': 'Acme', 'to_entity': 'Birch'})
    assert scopes[0]['doc_scope'] == 'all' and len(scopes) == 1

    shown = json.loads(case.model.calls[0][0][-1]['content'])['inputs']['graph']['value']
    assert shown['graph'] == GRAPH and shown['capability_id'] == 'graph_query'
    assert [row['chunk_text'] for row in shown['search_results']] == ['Acme supplies Birch.']

    task = runtime.contracts.TaskResult.from_dict(result['task_results']['graph'])
    for output in ('prepared', 'evidence'):
        citations = runtime.result_runtime.read_result_document_citations(case.context, task.output(output))
        assert [(item['document_id'], item['page_number']) for item in citations] == [('document-1', 2)]
    coverage = runtime.result_runtime.read_result_source_coverage(case.context, task.output('evidence'))
    assert coverage['returned_excerpt_count'] == 1


def test_a_graph_that_holds_nothing_completes_with_its_findings(runtime, monkeypatch):  # noqa: F811
    install_graph(monkeypatch, hits=[])
    monkeypatch.setattr(runtime.executor, 'resolve_available_capability_ids', lambda *args, **kwargs: list(AVAILABLE))
    case = runtime.make([STEP], available=AVAILABLE)
    result = execute(runtime, case)
    task = runtime.contracts.TaskResult.from_dict(result['task_results']['graph'])
    prepared = case.fixture.restart().open_result(task.output('prepared')).read_value()
    assert prepared['search_results'] == [] and prepared['graph']['findings'] == GRAPH['findings']


def test_an_error_fails_the_step(runtime, monkeypatch):  # noqa: F811
    install_graph(monkeypatch, error=RuntimeError('broken'))
    adapters = importlib.import_module('functions_orchestration_adapters')
    case = runtime.make([STEP], available=AVAILABLE)
    result = adapters.run_graph_query_step(
        case.plan['steps'][0], case.context, settings=case.settings, user_id='owner', emit=None, cancel_requested=None,
    )
    assert result['status'] == 'failed' and result['failure_cause']['error_type'] == 'RuntimeError'
    (record,) = result['request_coverage']['requests']
    assert (record['label'], record['outcome'], record['capability_id']) == ('Knowledge graph', 'failed', 'graph_query')


EMPTY_GRAPH = {**GRAPH, 'entities': [], 'relationships': [], 'paths': [], 'findings': []}


@pytest.mark.parametrize('graph,hits,outcome,count', [
    (GRAPH, HITS, 'returned', 4),
    # Entities with no excerpt were still found; only an empty graph answer is "nothing found".
    (GRAPH, [], 'returned', 4),
    (EMPTY_GRAPH, [], 'not_found', 0),
])
def test_the_step_states_what_it_asked_the_graph_and_what_came_back(
    runtime, monkeypatch, graph, hits, outcome, count,  # noqa: F811
):
    install_graph(monkeypatch, hits=hits, graph=graph)
    monkeypatch.setattr(runtime.executor, 'resolve_available_capability_ids', lambda *args, **kwargs: list(AVAILABLE))
    case = runtime.make([STEP], available=AVAILABLE)
    result = execute(runtime, case)
    assert result['status'] == 'completed', result
    coverage = case.context.request_coverage['graph']
    assert coverage['outcome'] == outcome
    (record,) = coverage['requests']
    assert (record['label'], record['outcome'], record['returned_count']) == ('Knowledge graph', outcome, count)
    assert record['request']['operation'] == 'path' and 'doc_scope' not in record['request']


def test_a_document_search_step_passes_the_graph_findings_on(runtime, monkeypatch):  # noqa: F811
    findings = importlib.import_module('functions_knowledge_graph_findings')

    def hybrid_search(*args, **kwargs):
        findings.record_graph_search('personal', 'owner', 'personal:owner:v3', 'merged', added_chunk_count=1)
        return deepcopy(HITS)

    install(monkeypatch, 'functions_search', hybrid_search=hybrid_search)
    case = runtime.make([{'step_id': 'find', 'capability_id': 'document_search', 'arguments': {'query': 'Acme'}}])
    result = execute(runtime, case)
    task = runtime.contracts.TaskResult.from_dict(result['task_results']['find'])
    prepared = case.fixture.restart().open_result(task.output('prepared')).read_value()
    reported = prepared['search_scope']['knowledge_graph']
    assert [(item['status'], item['graph_version'], item['added_chunk_count']) for item in reported] == [('merged', 3, 1)]


@pytest.mark.parametrize('function_name', [
    'find_graph_entities', 'get_related_entities', 'find_entity_connection', 'list_graph_entities',
    'list_graph_relationships',
])
def test_agent_calls_are_cited_like_document_searches(runtime, function_name):  # noqa: F811
    citations = importlib.import_module('functions_agent_document_citations')
    payload = citations.annotate_document_search_payload({**GRAPH, 'results': deepcopy(HITS)}, function_name)
    assert 'document-1_2' in payload['results'][0]['citation']
    built = citations.build_document_citations_from_agent_citations([
        {'plugin_name': 'KnowledgeGraphPlugin', 'function_name': function_name, 'function_result': payload, 'success': True},
    ])
    assert [item['document_id'] for item in built] == ['document-1']
    assert not citations.is_document_search_invocation('OtherPlugin', function_name)


if __name__ == '__main__':
    raise SystemExit(pytest.main([__file__, '-q']))
