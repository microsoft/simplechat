#!/usr/bin/env python3
# test_knowledge_graph_tabular_build.py
"""
Functional test for spreadsheets in the workspace knowledge graph.
Version: 1.0.450
Implemented in: 1.0.394

This test ensures that a stored spreadsheet goes through the same jobs, cache, versions and
publishing as other documents: the model classifies its columns, its names and links are read
within the limits, they join the same entities from documents, and the graph records the table,
column and value each came from. It also ensures that a location in a spreadsheet is shown only to
a reader who can open that file, and that a spreadsheet without a stored file stays out.

The jobs, store, build, reads and file reader are the real ones. Cosmos DB, AI Search, Blob
storage and the model are stand-ins.
"""

import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import openpyxl
import pytest
from openpyxl.worksheet.table import Table

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT / 'functional_tests', ROOT / 'application' / 'single_app'):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import functions_knowledge_graph_build as build
import functions_knowledge_graph_extraction as extraction
import functions_knowledge_graph_query as graph_query
import functions_knowledge_graph_queue as queue
import functions_knowledge_graph_reads as reads
import functions_knowledge_graph_store as store
import functions_knowledge_graph_stored_file as stored_file
import functions_knowledge_graph_tabular as tabular
import functions_knowledge_graph_tabular_jobs as tabular_jobs
from test_support.knowledge_graph_world import GROUP, SCOPE, USER, World

NO_STORED_FILE = 'The original of this spreadsheet is not stored, so the graph cannot read it.'
ONTOLOGY = {
    'entity_types': [{'name': 'Person', 'description': ''}, {'name': 'Company', 'description': ''}],
    'relationship_types': [{'name': 'works_for', 'description': ''}, {'name': 'owns', 'description': ''}],
}
VENDORS = (
    'vendor_id,vendor_name,other_names\n'
    'N7-VA,Cedar Ledger Supply LLC,Cedar Services|Cedar Supplies\n'
    'N7-VB,Juniper Systems LLC,Cedar Services\n'
)
INVOICES = 'invoice,vendor_ref,amount\n1,N7-VB,10\n2,N7-VB,20\n3,N7-VA,5\n4,Cedar Services,7\n'


def column(role, entity_type=None, about=None, delimiter=None, missing=()):
    return {'role': role, 'entity_type': entity_type, 'about_column': about,
            'value_delimiter': delimiter, 'missing_values': list(missing)}


VENDOR_ROLES = {
    'vendor_id': column('identifier', about=2), 'vendor_name': column('entity', 'Company'),
    'other_names': column('alias', about=2, delimiter='|'),
}
INVOICE_ROLES = {
    'invoice': column('identifier'), 'vendor_ref': column('identifier', 'Company'), 'amount': column('measure'),
}


def answer(roles, relationships=()):
    """A model that answers for the columns it is shown, by their names."""
    def classify(content):
        names = [json.loads(name) for name in re.findall(r'^\[Column \d+\] (.*)$', content, re.MULTILINE)]
        return {
            'row_represents': 'one row',
            'columns': [{'column': number, **roles[name]} for number, name in enumerate(names, start=1)],
            'relationships': [
                {'source_column': names.index(source) + 1, 'target_column': names.index(target) + 1, 'type': kind}
                for source, target, kind in relationships if source in names and target in names
            ],
        }
    return classify


def add_spreadsheets(world, monkeypatch):
    """Give the installation ``upload_table`` and a model that knows the columns of the tables above."""
    world.stored, world.downloads = {}, []

    def blob_client(document, settings):
        data = world.stored[document['blob_path']]
        return SimpleNamespace(
            get_blob_properties=lambda: SimpleNamespace(etag=str(hash(data)), size=len(data)),
            download_blob=lambda: SimpleNamespace(
                chunks=lambda: world.downloads.append(document['id']) or iter([data[:7], data[7:]])),
        )

    def upload_table(document_id, data, file_name=None, **fields):
        file_name = file_name or f'{document_id}.csv'
        world.stored[file_name] = data.encode('utf-8') if isinstance(data, str) else data
        world.upload(document_id, f'Summary of {file_name}', file_name=file_name, blob_path=file_name, **fields)

    monkeypatch.setattr(stored_file, '_blob_client', blob_client)
    world.upload_table = upload_table
    world.model.classify = answer({**VENDOR_ROLES, **INVOICE_ROLES})
    return world


@pytest.fixture
def world(monkeypatch):
    return add_spreadsheets(World(monkeypatch), monkeypatch)


def locators(node, document_id=None):
    return [
        reference['locator'] for reference in node['source_refs']
        if 'locator' in reference and document_id in (None, reference['document_id'])
    ]


def read(tmp_path, data, roles, relationships=(), name='t.csv', **limits):
    """Run both passes over one file with the real classification step."""
    path = tmp_path / name
    path.write_bytes(data.encode('utf-8') if isinstance(data, str) else data)
    limits = tabular.KnowledgeGraphTabularLimits(**limits)
    reply = answer(roles, relationships)

    def create(*, model, messages, response_format):
        return SimpleNamespace(usage=None, choices=[SimpleNamespace(
            finish_reason='stop', message=SimpleNamespace(content=json.dumps(reply(messages[1]['content']))))])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    with pytest.MonkeyPatch.context() as patch, tabular.KnowledgeGraphTabularSource('d', name, str(path)) as source:
        patch.setattr(extraction, '_resolve_model', lambda *args: (client, 'm'))
        entries = tabular.profile_tabular_file(source, limits=limits)
        classification = extraction.classify_table_columns(
            [entry['profile'] for entry in entries if entry['profile']], ONTOLOGY, model_selection={})
        return tabular.build_tabular_extraction(
            source, entries, classification, chunk={'chunk_id': 'd_1', 'page_number': 1}, limits=limits)


# ---------------------------------------------------------------------------
# From a stored file to a published graph
# ---------------------------------------------------------------------------

def test_a_document_and_two_spreadsheets_meet_in_one_entity(world):
    world.upload('contract', 'Juniper Systems LLC | Company | Party to the agreement')
    world.upload_table('vendors', VENDORS)
    world.upload_table('invoices', INVOICES)
    world.run()
    nodes, edges = world.graph()

    juniper = nodes['Juniper Systems LLC']
    assert set(juniper['source_document_ids']) == {'contract', 'vendors', 'invoices'}
    assert juniper['description'] == 'Party to the agreement'
    assert 'N7-VB' in juniper['aliases'] and 'N7-VB' not in nodes
    assert locators(juniper, 'contract') == []
    table_id = build._element_id('table', 'invoices', 'csv')
    assert locators(juniper, 'invoices') == [{
        'kind': 'tabular', 'document_id': 'invoices', 'file_name': 'invoices.csv', 'table_node_id': table_id,
        'selector': {}, 'column': 'vendor_ref', 'value': 'N7-VB', 'row_count': 2,
    }]
    assert locators(juniper, 'vendors')[0]['key_column'] == 'vendor_id'
    assert locators(juniper, 'vendors')[0]['key_value'] == 'N7-VB'

    assert nodes['invoices.csv']['node_kind'] == 'table' and nodes['invoices.csv']['attributes']['row_count'] == 4
    assert nodes['amount']['attributes']['role'] == 'measure', 'Every column has a node, also one without names.'
    assert ('Title invoices', 'has_table', 'invoices.csv') in edges
    assert ('invoices.csv', 'has_column', 'vendor_ref') in edges
    assert edges['vendor_ref', 'has_value', 'Juniper Systems LLC']['attributes'] == {'row_count': 2}
    assert '10' not in nodes and '1' not in nodes, 'Amounts and record numbers are not entities.'
    for document_id in ('vendors', 'invoices', 'contract'):
        assert world.document(document_id)['graph_status'] == 'in_graph'


def test_an_alias_of_two_entities_joins_neither(world):
    world.upload_table('vendors', VENDORS)
    world.upload_table('invoices', INVOICES)
    world.run()
    nodes, _edges = world.graph()
    unclear, cedar, juniper = (
        nodes[name] for name in ('Cedar Services', 'Cedar Ledger Supply LLC', 'Juniper Systems LLC')
    )
    assert set(unclear['attributes']['possible_same_as']) == {cedar['id'], juniper['id']}
    assert cedar['attributes']['possible_same_as'] == juniper['attributes']['possible_same_as'] == [unclear['id']]


def test_a_merge_an_alias_made_ends_when_the_alias_goes(world):
    world.upload_table('vendors', VENDORS)
    world.upload_table('invoices', INVOICES)
    world.run()
    assert 'N7-VB' not in world.graph()[0]
    world.upload_table('vendors', VENDORS.replace('N7-VB', 'N7-VZ'))
    world.run()
    nodes, _edges = world.graph()
    assert nodes['N7-VB']['source_document_ids'] == ['invoices']
    assert nodes['Juniper Systems LLC']['source_document_ids'] == ['vendors']


def test_names_found_only_in_spreadsheets_are_not_put_to_the_model(world):
    world.upload_table('vendors', VENDORS)
    world.upload_table('invoices', INVOICES)
    world.run()
    assert world.model.count('knowledge_graph_merges') == 0
    assert world.model.count('knowledge_graph_extraction') == 0, 'The table summary is not read as text.'

    world.model.same.add(frozenset(('Juniper', 'Juniper Systems LLC')))
    world.upload('letter', 'Juniper | Company | The supplier')
    world.run()
    nodes, _edges = world.graph()
    assert world.model.count('knowledge_graph_merges') == 1
    assert 'letter' in nodes['Juniper Systems LLC']['source_document_ids']


def test_an_unchanged_spreadsheet_costs_no_model_call(world):
    world.upload_table('vendors', VENDORS)
    world.run()
    calls = len(world.model.calls)
    world.upload_table('vendors', VENDORS)
    world.run()
    assert len(world.model.calls) == calls and world.downloads == ['vendors']

    world.settings['knowledge_graph_tabular_max_values_per_column'] = 1
    world.upload_table('vendors', VENDORS)
    world.run()
    nodes, _edges = world.graph()
    assert 'Juniper Systems LLC' not in nodes, 'Another limit reads the file again.'
    assert nodes['vendor_name']['attributes']['values_enumerated'] is False
    assert nodes['vendor_name']['attributes']['distinct_count'] == 2


def test_a_spreadsheet_without_a_stored_file_is_not_included(world):
    world.upload('rows', 'Ada | Person | A row chunk', file_name='rows.csv')
    world.run()
    assert world.document('rows')['graph_status'] == 'not_included'
    assert world.document('rows')['graph_reason'] == NO_STORED_FILE
    assert world.model.calls == []


def test_the_reason_for_a_missing_file_survives_a_backfill_and_its_build(world):
    world.upload('contract', 'Ada | Person | Signed it')
    world.upload('rows', 'Ada | Person | A row chunk', file_name='rows.csv')
    world.run()
    queue.notify_scope_enabled('group', GROUP, USER)
    world.run()
    assert world.document('contract')['graph_status'] == 'in_graph'
    assert world.document('rows')['graph_status'] == 'not_included'
    assert world.document('rows')['graph_reason'] == NO_STORED_FILE


def test_a_damaged_workbook_fails_once_and_the_rest_is_published(world):
    world.upload_table('bad', b'PK not a workbook', file_name='bad.xlsx')
    world.upload_table('vendors', VENDORS)
    world.run()
    assert world.document('bad')['graph_status'] == 'failed'
    assert world.document('bad')['graph_error'] == extraction.FAILURE_MESSAGES[extraction.CODE_TABULAR_UNREADABLE]
    assert world.downloads.count('bad') == 1
    assert world.document('vendors')['graph_status'] == 'in_graph'


def test_a_deleted_job_stops_the_reading(world):
    lease = SimpleNamespace(keep=lambda *_: (_ for _ in ()).throw(store.KnowledgeGraphJobLostError('gone')))
    world.upload_table('vendors', VENDORS, ready=False)
    with pytest.raises(store.KnowledgeGraphJobLostError):
        tabular_jobs.read_tabular_document(
            world.document('vendors'), [{'chunk_id': 'c', 'page_number': 1, 'text': 's'}], ONTOLOGY, lease, {},
            model_selection={'model_id': 'm'}, settings=world.settings, identity_context={},
        )
    assert not tabular_jobs._file_lock.locked()


# ---------------------------------------------------------------------------
# Who sees what came from a file
# ---------------------------------------------------------------------------

def test_a_location_is_shown_only_with_its_file(world):
    world.upload('contract', 'Juniper Systems LLC | Company | Party')
    world.upload_table('vendors', VENDORS)
    world.upload_table('invoices', INVOICES)
    world.run()
    graph_key = store.get_published_graph_key(SCOPE)
    documents = {'contract': {}, 'vendors': {}}
    denied = store.get_denied_document_ids(graph_key, documents)
    assert denied == ['invoices']

    nodes, edges = world.graph()
    juniper = store.get_node(graph_key, nodes['Juniper Systems LLC']['id'], denied_document_ids=denied)
    shown = json.dumps(reads._element_payload(juniper, reads.NODE_FIELDS, documents))
    assert 'vendors.csv' in shown and 'invoices' not in shown and 'vendor_ref' not in shown
    for name in ('invoices.csv', 'vendor_ref', 'amount'):
        assert store.get_node(graph_key, nodes[name]['id'], denied_document_ids=denied) is None
    visible = store.query_edges(graph_key, denied_document_ids=denied, page_size=200)['items']
    assert visible and 'invoices' not in json.dumps([
        reads._element_payload(edge, reads.EDGE_FIELDS + reads.EDGE_END_FIELDS, documents) for edge in visible
    ])
    found = graph_query._table_locations(juniper, [{'document_id': 'contract'}, {'document_id': 'vendors'}])
    assert {locator['document_id'] for locator in found} == {'vendors'}


# ---------------------------------------------------------------------------
# Reading values
# ---------------------------------------------------------------------------

STAFF = 'name,employer,note\nAda,Contoso,a\nAda,Contoso,b\nGrace,Fabrikam,c\nLinus,N/A,d\n'
STAFF_ROLES = {
    'name': column('entity', 'Person'), 'employer': column('entity', 'Company', missing=['N/A']), 'note': column('text'),
}
EMPLOYED = [('name', 'employer', 'works_for')]


def test_pairs_become_relationships_with_their_rows(tmp_path):
    result = read(tmp_path, STAFF, STAFF_ROLES, EMPLOYED)
    names = {entity['local_id']: entity['name'] for entity in result['entities']}
    assert sorted(names.values()) == ['Ada', 'Contoso', 'Fabrikam', 'Grace', 'Linus'], 'N/A means no value.'
    found = {
        (names[item['source_local_id']], names[item['target_local_id']]): item for item in result['relationships']
    }
    assert set(found) == {('Ada', 'Contoso'), ('Grace', 'Fabrikam')}
    assert found['Ada', 'Contoso']['source_refs'][0]['locator'] == {
        'kind': 'tabular', 'table_key': 'csv', 'column': 'name', 'value': 'Ada', 'target_column': 'employer',
        'target_value': 'Contoso', 'row_count': 2,
    }
    assert found['Ada', 'Contoso']['weight'] == 1


def test_a_column_or_relationship_enters_whole_or_not_at_all(tmp_path):
    result = read(tmp_path, STAFF, STAFF_ROLES, EMPLOYED, max_pairs_per_relationship=1)
    assert result['relationships'] == []
    assert result['tables'][0]['relationships'] == [{
        'source_column': 'name', 'target_column': 'employer', 'relationship_type': 'works_for', 'pair_count': 2,
        'pair_count_estimated': True, 'pairs_enumerated': False,
    }]
    # employer and name both have three different values; only one fits, and the first is taken.
    result = read(tmp_path, STAFF, STAFF_ROLES, EMPLOYED, max_entities_per_file=5)
    states = {item['name']: item['values_enumerated'] for item in result['tables'][0]['columns']}
    assert states == {'name': False, 'employer': True, 'note': False}
    assert {entity['type'] for entity in result['entities']} == {'Company'} and result['relationships'] == []


def test_text_too_long_to_be_a_name_keeps_the_column_out(tmp_path):
    data = f'name,employer,note\nAda,Contoso,a\n{"x" * 301},Fabrikam,b\n'
    result = read(tmp_path, data, STAFF_ROLES, EMPLOYED)
    assert {entity['name'] for entity in result['entities']} == {'Contoso', 'Fabrikam'}


def test_a_workbook_gives_selectors_a_calculation_accepts(tmp_path):
    from functions_tabular_merge import TabularMergeSource, read_tabular_source_records

    book = openpyxl.Workbook()
    people, companies = book.active, book.create_sheet('Companies')
    people.title = 'People'
    for row in (['name', 'employer'], ['Ada', 'Contoso'], ['Grace', 'Contoso'], ['Linus', 'Fabrikam']):
        people.append(row)
    for row in (['employer', 'note'], ['Contoso', 'x'], ['Fabrikam', 'y'], ['Woodgrove', 'z']):
        companies.append(row)
    companies.add_table(Table(displayName='CompanyList', ref='A1:B4'))
    path = tmp_path / 'book.xlsx'
    book.save(path)
    result = read(tmp_path, path.read_bytes(), STAFF_ROLES, name='book.xlsx')
    selectors = [table['selector'] for table in result['tables']]
    assert selectors[0]['sheet'] == 'People' and selectors[0]['header_row'] == 1 and selectors[0]['cell_range']
    assert selectors[1] == {'sheet': 'Companies', 'header_row': 1, 'table_id': 'CompanyList'}
    for selector, first in zip(selectors, ({'name': 'Ada', 'employer': 'Contoso'}, {'employer': 'Contoso', 'note': 'x'})):
        source = TabularMergeSource('d', 'book.xlsx', path.read_bytes)
        with read_tabular_source_records(source, **selector) as (_columns, records, _sheet):
            rows = [row for _number, row in records]
        assert len(rows) == 3 and rows[0] == first, 'The calculation reads the rows the location names.'

    draft = build.GraphDraft()
    draft.add_document({'id': 'd', 'file_name': 'book.xlsx'}, result)
    draft.merge_aliases()
    nodes, edges, _keys = draft.build()
    joins = [edge for edge in edges if edge['relationship_type'] == 'joins_with']
    by_id = {node['id']: node for node in nodes}
    assert len(joins) == 1
    assert by_id[joins[0]['source_node_id']]['attributes']['table_node_id'] != (
        by_id[joins[0]['target_node_id']]['attributes']['table_node_id'])
    assert joins[0]['attributes'] == {
        'source_distinct': 2, 'target_distinct': 3, 'overlap_count': 2, 'source_unique': False, 'target_unique': True,
    }
    assert by_id[joins[0]['target_node_id']]['source_refs'][0]['locator']['selector'] == selectors[1]


def test_tables_past_the_limit_are_listed_by_name(tmp_path):
    book = openpyxl.Workbook()
    for title in ('One', 'Two'):
        sheet = book.create_sheet(title)
        for row in (['name', 'employer'], ['Ada', 'Contoso'], ['Grace', 'Contoso']):
            sheet.append(row)
    path = tmp_path / 'book.xlsx'
    book.save(path)
    tables = read(tmp_path, path.read_bytes(), STAFF_ROLES, name='book.xlsx', max_tables_per_file=1)['tables']
    assert [(table['sheet'], table['classified'], table['not_classified_reason']) for table in tables] == [
        ('One', True, None), ('Two', False, 'table_limit'),
    ]
    assert tables[1]['columns'] == [] and tables[1]['column_names'] == ['name', 'employer']


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------

def profile(names, key='csv'):
    return {'table_key': key, 'table_name': None, 'sheet': None, 'row_count': 2, 'columns': [{
        'name': name, 'position': number, 'filled_count': 2, 'distinct_count': 2, 'distinct_count_estimated': False,
        'value_kinds': {'text': 2}, 'mean_characters': 3, 'top_values': [['Ada', 1]], 'samples': ['Ada'],
    } for number, name in enumerate(names, start=1)]}


def classify(monkeypatch, replies, profiles):
    sent, waiting = [], list(replies)

    def create(*, model, messages, response_format):
        sent.append(messages[1]['content'])
        reply = waiting.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return SimpleNamespace(
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=1),
            choices=[SimpleNamespace(finish_reason='stop', message=SimpleNamespace(content=json.dumps(reply)))],
        )

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(extraction, '_resolve_model', lambda *args: (client, 'm'))
    return extraction.classify_table_columns(profiles, ONTOLOGY, model_selection={}), sent


def test_an_unusable_reply_is_corrected_once(monkeypatch):
    good = answer(STAFF_ROLES)(extraction._table_content(profile(['name', 'employer'])))
    bad = {**good, 'columns': [{**good['columns'][0], 'entity_type': None}]}
    result, sent = classify(monkeypatch, [bad, good], [profile(['name', 'employer'])])
    assert result['tables'][0]['classified'] and result['token_usage'] == {'prompt_tokens': 20, 'completion_tokens': 2}
    assert 'entity_type_required' in sent[1] and 'column_not_answered' in sent[1]

    result, sent = classify(monkeypatch, [bad, bad], [profile(['name', 'employer'])])
    assert len(sent) == 2
    assert result['tables'][0]['not_classified_reason'] == 'classification_invalid'
    assert [item['role'] for item in result['tables'][0]['columns']] == ['none', 'none']


@pytest.mark.parametrize('change,code', [
    (lambda reply: reply['columns'][1].update(role='alias', entity_type=None), 'about_column_required'),
    (lambda reply: reply['columns'][1].update(role='alias', entity_type=None, about_column=2), 'about_column_holds_no_entities'),
    (lambda reply: reply['columns'][1].update(column=1), 'column_answered_twice'),
    (lambda reply: reply['columns'][1].update(column=9), 'unknown_column'),
    (lambda reply: reply['relationships'].append({'source_column': 1, 'target_column': 1, 'type': 'owns'}),
     'relationship_needs_two_entity_columns'),
])
def test_what_makes_a_reply_unusable(change, code):
    reply = answer(STAFF_ROLES)(extraction._table_content(profile(['name', 'employer'])))
    assert extraction._classification_problems(reply, 2) == []
    change(reply)
    assert code in {problem['code'] for problem in extraction._classification_problems(reply, 2)}


def test_tables_with_the_same_columns_are_asked_about_once(monkeypatch):
    good = answer(STAFF_ROLES)(extraction._table_content(profile(['name'])))
    result, sent = classify(monkeypatch, [good], [profile(['name'], 'jan'), profile(['name'], 'feb')])
    assert len(sent) == 1 and [table['table_key'] for table in result['tables']] == ['jan', 'feb']


def test_a_failed_call_is_an_error_with_its_tokens(monkeypatch):
    good = answer(STAFF_ROLES)(extraction._table_content(profile(['name'])))
    with pytest.raises(extraction.KnowledgeGraphExtractionError) as failure:
        classify(monkeypatch, [good, ConnectionError('x')], [profile(['name']), profile(['employer'])])
    assert failure.value.code == extraction.CODE_CALL_FAILED
    assert failure.value.token_usage == {'prompt_tokens': 10, 'completion_tokens': 1}


def test_a_wide_table_shows_every_column():
    wide = profile([f'column {number}' for number in range(256)])
    for item in wide['columns']:
        item['samples'], item['top_values'] = ['x' * 120] * 5, [['y' * 120, 1]] * 5
    content = extraction._table_content(wide)
    assert content.count('[Column ') == 256 and len(content) <= extraction.MAX_CLASSIFICATION_CHARS * 1.2


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
