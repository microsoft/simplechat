#!/usr/bin/env python3
# test_knowledge_graph_structured_files.py
"""
Functional test for JSON, XML and YAML files read as records in the knowledge graph.
Version: 1.0.451
Implemented in: 1.0.451

This test ensures that the arrays, repeated elements and nested objects of a stored JSON, XML or
YAML file become tables and columns, that the model is asked what the columns hold and reads only
the passages with prose, that every value cites the indexed chunk that holds it, that the limits of
spreadsheets hold here too, that files that are too large, damaged or hostile are left out with a
reason, that a file without a stored original is read from its text as before, and that nothing
read from a file is shown to someone who cannot open it.

The jobs, store, build, reads and readers are the real ones, and the chunks are cut by the splitters
the upload uses. Cosmos DB, AI Search, Blob storage and the model are stand-ins.
"""

import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from langchain_text_splitters import RecursiveCharacterTextSplitter, RecursiveJsonSplitter

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT / 'functional_tests', ROOT / 'application' / 'single_app'):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import functions_knowledge_graph_jobs as jobs
import functions_knowledge_graph_query as graph_query
import functions_knowledge_graph_reads as reads
import functions_knowledge_graph_records as records
import functions_knowledge_graph_records_jobs as records_jobs
import functions_knowledge_graph_store as store
import functions_knowledge_graph_stored_file as stored_file
from test_support.knowledge_graph_world import SCOPE, World

ORDERS = {
    'exported': '2026-03-04', 'source': {'system': 'Ledger'},
    'orders': [
        {'id': 'O-1', 'customer': {'name': 'Cedar Supply', 'ref': 'C-1'}, 'paid': True, 'total': 10.50,
         'tags': ['rush', 'export'], 'note': 'Ada | Person | Called about the order',
         'lines': [{'sku': 'S1', 'qty': 2}, {'sku': 'S2', 'qty': 1}]},
        {'id': 'O-2', 'customer': {'name': 'Juniper Systems', 'ref': 'C-2'}, 'paid': False, 'total': 7,
         'tags': ['rush'], 'note': None, 'lines': [{'sku': 'S1', 'qty': 5}]},
        {'id': 'O-3', 'customer': {'name': 'Cedar Supply', 'ref': 'C-1'}, 'paid': True, 'total': 3, 'lines': []},
    ],
}
SPLIT_SEPARATORS = {'xml': ['\n\n', '\n', '>', ' ', ''], 'yaml': ['\n\n', '\n', '- ', ' ', '']}


def cut(text, extension, size=4000):
    """The chunks the upload makes of a file."""
    if extension == 'json':
        splitter = RecursiveJsonSplitter(max_chunk_size=size)
        chunks = splitter.split_json(json_data=json.loads(text), convert_lists=True)
        return [json.dumps(chunk, ensure_ascii=False) for chunk in chunks]
    return RecursiveCharacterTextSplitter(
        chunk_size=size, chunk_overlap=0, length_function=len, separators=SPLIT_SEPARATORS[extension],
        is_separator_regex=False,
    ).split_text(text)


def units(chunks):
    return [{'chunk_id': f'c{number}', 'page_number': number, 'text': text} for number, text in enumerate(chunks, start=1)]


def open_file(tmp_path, text, extension, size=4000, newline='\n'):
    path = tmp_path / f'file.{extension}'
    path.write_text(text, encoding='utf-8', newline=newline)
    return records.KnowledgeGraphRecordSource('d', f'.{extension}', str(path), units(cut(text, extension, size)))


def tables(source):
    """``{path: (columns, rows as text)}``."""
    return {
        table['path']: (table['columns'], [[str(cell) for cell in row] for batch in source.batches(table['table_key'])
                                           for row in batch]) for table in source.list_tables()
    }


# ---------------------------------------------------------------------------
# From a file to tables
# ---------------------------------------------------------------------------

def test_json_arrays_become_tables_that_know_their_parent(tmp_path):
    source = open_file(tmp_path, json.dumps(ORDERS), 'json')
    found = tables(source)
    assert found['$'] == (['exported', 'source.system'], [['2026-03-04', 'Ledger']])
    assert found['$.orders[*]'] == (
        ['id', 'customer.name', 'customer.ref', 'paid', 'total', 'tags', 'note'], [
            ['O-1', 'Cedar Supply', 'C-1', 'true', '10.5', 'rush | export', 'Ada | Person | Called about the order'],
            ['O-2', 'Juniper Systems', 'C-2', 'false', '7', 'rush', ''],
            ['O-3', 'Cedar Supply', 'C-1', 'true', '3', '', ''],
        ],
    )
    assert found['$.orders[*].lines[*]'] == (['sku', 'qty'], [['S1', '2'], ['S2', '1'], ['S1', '5']])
    assert {table['path']: (table['table_name'], table['parent_table_key'], table['format'])
            for table in source.list_tables()} == {
        '$': (None, None, 'json'), '$.orders[*]': ('orders', '$', 'json'),
        '$.orders[*].lines[*]': ('orders.lines', '$.orders[*]', 'json'),
    }


@pytest.mark.parametrize('content, expected', [
    ([{'a': 1}, {'b': 2}], {'$[*]': (['a', 'b'], [['1', ''], ['', '2']])}),
    (['x', 'y'], {'$[*]': (['(value)'], [['x'], ['y']])}),
    ([[{'a': 1}], [{'a': 2}]], {'$[*][*]': (['a'], [['2'], ['1']])}),
    ({'only': [{'a': 1}]}, {'$.only[*]': (['a'], [['1']])}),
    ({'odd key.': [{'a': 1}]}, {'$["odd key."][*]': (['a'], [['1']])}),
    ({'grid': [[1, 2], [3]]}, {'$': (['grid'], [['1 | 2 | 3']])}),
    ({}, {}),
])
def test_shapes_of_json(tmp_path, content, expected):
    found = tables(open_file(tmp_path, json.dumps(content), 'json'))
    assert {path: (columns, sorted(rows)) for path, (columns, rows) in found.items()} == {
        path: (columns, sorted(rows)) for path, (columns, rows) in expected.items()
    }


def test_an_object_of_alike_objects_is_a_table_with_its_keys(tmp_path):
    compose = '''
services:
  web: &web
    image: site:2
    ports: [80, 443]
  worker:
    <<: *web
    image: jobs:1
limits:
  cpu: {soft: 1}
  memory: {hard: 2}
'''
    found = tables(open_file(tmp_path, compose, 'yaml'))
    assert found['$.services.*'] == (
        ['(key)', 'image', 'ports'], [['web', 'site:2', '80 | 443'], ['worker', 'jobs:1', '80 | 443']],
    )
    assert found['$'] == (['limits.cpu.soft', 'limits.memory.hard'], [['1', '2']]), 'These have no key in common.'


def test_a_yaml_stream_is_a_table_of_its_documents(tmp_path):
    found = tables(open_file(tmp_path, 'kind: Service\nname: web\n---\nkind: Job\nempty: ~\n', 'yaml'))
    assert found == {'$[*]': (['kind', 'name', 'empty'], [['Service', 'web', ''], ['Job', '', '']])}


def test_xml_elements_that_repeat_are_records(tmp_path):
    text = '''<?xml version="1.0"?>
<o:orders xmlns:o="urn:orders" region="north">
  <o:order id="1"><customer>Cedar &amp; Sons</customer><note>Call <b>Ada</b> first</note>
    <line sku="S1">two</line><line sku="S2">one</line></o:order>
  <o:order id="2"><customer>Juniper</customer><line sku="S3">six</line></o:order>
</o:orders>'''
    source = open_file(tmp_path, text, 'xml')
    assert tables(source) == {
        '/orders': (['@region'], [['north']]),
        '/orders/order': (['@id', 'customer', 'note'], [['1', 'Cedar & Sons', 'Call Ada first'], ['2', 'Juniper', '']]),
        '/orders/order/line': (['@sku', '#text'], [['S1', 'two'], ['S2', 'one'], ['S3', 'six']]),
    }, 'A line is a record in every order, also in one with a single line.'
    described = {table['path']: table for table in source.list_tables()}
    assert described['/orders/order']['namespace'] == 'urn:orders'
    assert described['/orders/order/line']['parent_table_key'] == '/orders/order'


BOMB = ('<!DOCTYPE x [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;">]><x>&b;</x>')
ALIASES = 'a: &a [1, 2, 3, 4, 5, 6, 7, 8, 9]\n' + '\n'.join(
    f'{name}: &{name} [{", ".join(["*" + previous] * 9)}]' for previous, name in zip('abcdefgh', 'bcdefghi')
)


@pytest.mark.parametrize('extension, text, code', [
    ('xml', BOMB, 'not_parsed'), ('xml', '<a><b></a>', 'not_parsed'), ('xml', 'no markup', 'not_parsed'),
    ('xml', '<a>' * 200 + '</a>' * 200, 'not_parsed'), ('yaml', 'a: [1, 2', 'not_parsed'),
    ('yaml', 'name: {{ chart.name }}: x', 'not_parsed'), ('yaml', ALIASES, 'too_large'),
    ('yaml', 'a: &a [*a]', 'not_parsed'),
])
def test_damaged_and_hostile_files_are_refused(tmp_path, monkeypatch, extension, text, code):
    monkeypatch.setattr(records, 'MAX_VALUES', 20000)
    path = tmp_path / f'file.{extension}'
    path.write_text(text, encoding='utf-8')
    with pytest.raises(records.KnowledgeGraphRecordsError) as refused:
        records.KnowledgeGraphRecordSource('d', f'.{extension}', str(path), units([text]))
    assert refused.value.code == code


def test_an_object_counts_once_toward_the_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(records, 'MAX_VALUES', 8)
    for extension, text in (('json', '{"rows": [{"a": 1}, {"a": 2}, {"a": 3}]}'), ('yaml', 'rows: [{a: 1}, {a: 2}, {a: 3}]')):
        assert tables(open_file(tmp_path, text, extension))['$.rows[*]'][1] == [['1'], ['2'], ['3']]


def many(extension):
    """A file cut into several chunks, whose names are all different."""
    names = [f'Company é {number:03d}' for number in range(120)]
    if extension == 'json':
        return names, json.dumps({'companies': [{'id': f'K{n}', 'name': name} for n, name in enumerate(names)]})
    if extension == 'yaml':
        return names, 'companies:\n' + ''.join(f'  - id: K{n}\n    name: {name}\n' for n, name in enumerate(names))
    rows = ''.join(f'  <company id="K{n}">\n    <name>{name}</name>\n  </company>\n' for n, name in enumerate(names))
    return names, f'<companies>\n{rows}</companies>'


@pytest.mark.parametrize('extension, newline', [('json', '\n'), ('yaml', '\n'), ('yaml', '\r\n'), ('xml', '\n'), ('xml', '\r\n')])
def test_every_value_cites_the_chunk_that_holds_it(tmp_path, extension, newline):
    names, text = many(extension)
    source = open_file(tmp_path, text, extension, size=600, newline=newline)
    shown = {unit['chunk_id']: unit['text'] for unit in units(cut(text, extension, 600))}
    assert len(shown) > 5
    table, = (table['table_key'] for table in source.list_tables())
    cited = [source.value_chunk(table, 'name', name)['chunk_id'] for name in names]
    assert all(name in shown[chunk_id] for name, chunk_id in zip(names, cited))
    assert len(set(cited)) == len(shown)
    assert source.text_unit_numbers(table, ['name']) == set(range(len(shown)))


# ---------------------------------------------------------------------------
# Through the worker, the build and the read API
# ---------------------------------------------------------------------------

ROLES = {
    'customer.name': ('entity', 'Company', None), 'customer.ref': ('identifier', None, 'customer.name'),
    'name': ('entity', 'Company', None), 'note': ('text', None, None), 'id': ('identifier', None, None),
    'contact': ('entity', 'Person', None), 'tags': ('attribute', None, None),
}


def classify(content):
    names = [json.loads(name) for name in re.findall(r'^\[Column \d+\] (.*)$', content, re.MULTILINE)]
    columns = []
    for number, name in enumerate(names, start=1):
        role, entity_type, about = ROLES.get(name, ('none', None, None))
        columns.append({
            'column': number, 'role': role, 'entity_type': entity_type, 'value_delimiter': None, 'missing_values': [],
            'about_column': names.index(about) + 1 if about else None,
        })
    pairs = [('contact', 'name', 'works_for')]
    return {'row_represents': 'one record', 'columns': columns, 'relationships': [
        {'source_column': names.index(source) + 1, 'target_column': names.index(target) + 1, 'type': kind}
        for source, target, kind in pairs if source in names and target in names
    ]}


@pytest.fixture
def world(monkeypatch):
    world = World(monkeypatch)
    world.stored, world.sizes = {}, {}

    def blob_client(document, settings):
        data = world.stored[document['blob_path']]
        return SimpleNamespace(
            get_blob_properties=lambda: SimpleNamespace(
                etag=str(hash(data)), size=world.sizes.get(document['id'], len(data))),
            download_blob=lambda: SimpleNamespace(chunks=lambda: iter([data])),
        )

    def upload_file(document_id, content, extension='json', size=4000, chunks=None, **fields):
        text = content if isinstance(content, str) else json.dumps(content)
        file_name = f'{document_id}.{extension}'
        world.stored[file_name] = text.encode('utf-8')
        world.upload(document_id, *(chunks or cut(text, extension, size)), file_name=file_name, blob_path=file_name, **fields)

    monkeypatch.setattr(stored_file, '_blob_client', blob_client)
    world.upload_file = upload_file
    world.model.classify = classify
    return world


def test_records_join_the_entities_of_other_documents(world):
    world.upload('contract', 'Cedar Supply | Company | Party to the contract')
    world.upload_file('orders', ORDERS)
    world.upload_file('vendors', '<vendors><vendor><name>Cedar Supply</name><contact>Ada</contact></vendor>'
                                 '<vendor><name>Elm</name><contact>Bo</contact></vendor></vendors>', 'xml')
    world.run()
    nodes, edges = world.graph()

    assert {world.document(name)['graph_status'] for name in ('contract', 'orders', 'vendors')} == {'in_graph'}
    cedar = nodes['Cedar Supply']
    assert sorted(cedar['source_document_ids']) == ['contract', 'orders', 'vendors']
    assert 'C-1' in cedar['aliases']
    assert ('Ada', 'works_for', 'Cedar Supply') in edges and ('Bo', 'works_for', 'Elm') in edges
    assert ('customer.name', 'has_value', 'Cedar Supply') in edges

    table = nodes['orders']
    assert table['node_kind'] == 'table' and table['attributes']['path'] == '$.orders[*]'
    assert table['attributes']['format'] == 'json' and table['attributes']['row_count'] == 3
    assert table['attributes']['selector'] is None
    assert ('orders.lines', 'nested_in', 'orders') in edges
    assert nodes['orders.lines']['attributes']['parent_table_node_id'] == table['id']
    assert ('orders.json', 'has_table', 'orders') in edges or ('Title orders', 'has_table', 'orders') in edges

    located = [ref['locator'] for ref in cedar['source_refs'] if ref['document_id'] == 'orders']
    assert located == [{
        'kind': 'structured', 'document_id': 'orders', 'file_name': 'orders.json', 'table_node_id': table['id'],
        'path': '$.orders[*]', 'column': 'customer.name', 'value': 'Cedar Supply', 'row_count': 2,
        'key_column': 'customer.ref', 'key_value': 'C-1',
    }]
    assert graph_query._table_locations(cedar, [{'document_id': 'orders'}]) == [], 'No calculation opens a JSON file.'


def test_records_join_a_theme_and_make_none(world):
    vendors = [{'name': name, 'contact': contact} for name, contact in (('Cedar Supply', 'Ada'), ('Elm', 'Bo'), ('Oak', 'Cy'))]
    world.upload_file('vendors', vendors)
    world.run()
    nodes, edges = world.graph()
    assert ('Ada', 'works_for', 'Cedar Supply') in edges
    assert not any(node['cluster_ids'] for node in nodes.values()), 'Values of records are no theme by themselves.'

    world.upload('contract', 'Cedar Supply | Company | Party\nJuniper | Company | Party\nMaple | Company | Bank\n'
                             'Cedar Supply > owns > Juniper\nJuniper > owns > Maple\nCedar Supply > owns > Maple')
    world.run()
    nodes, _edges = world.graph()
    theme = nodes['Cedar Supply']['cluster_ids']
    assert theme and theme == nodes['Juniper']['cluster_ids'] == nodes['Maple']['cluster_ids'] == nodes['Ada']['cluster_ids']
    assert not nodes['Elm']['cluster_ids'] and not nodes['vendors.json' if 'vendors.json' in nodes else 'Title vendors']['cluster_ids']


def test_the_model_reads_only_the_passages_with_prose(world):
    orders = {'orders': [
        {'id': f'O-{number}', 'customer': {'name': f'Company {number}'}, 'filler': 'x' * 200,
         **({'note': 'Grace | Person | Signed for it'} if number == 30 else {})} for number in range(60)
    ]}
    world.upload_file('orders', orders, size=1000)
    world.run()
    read = [content for name, content in world.model.calls if name == 'knowledge_graph_extraction']
    assert len(read) == 1 and read[0].count('[Unit ') == 1 and 'Grace | Person' in read[0]
    chunks = world.chunks['orders']
    assert len(chunks) > 10
    item = next(item for item in world.extractions.items.values() if item['source_id'] == 'orders')
    assert item['text_revision'] is None

    world.upload_file('plain', {'rows': [{'name': 'Elm'}, {'name': 'Oak'}]})
    world.run()
    assert world.model.count('knowledge_graph_extraction') == 1, 'A file without prose has none read.'
    assert 'Elm' in world.graph()[0]


def test_a_value_in_the_graph_cites_its_own_chunk(world):
    names, text = many('yaml')
    world.upload_file('many', text, 'yaml', size=600)
    world.run()
    nodes, _edges = world.graph()
    for name in (names[0], names[60], names[-1]):
        cited, = nodes[name]['source_refs']
        assert name in world.chunks['many'][cited['page_number'] - 1]


def test_the_limits_of_a_spreadsheet_hold_here_too(world):
    world.settings['knowledge_graph_tabular_max_values_per_column'] = 1
    world.upload_file('vendors', {'vendors': [{'name': 'Elm', 'contact': 'Ada'}, {'name': 'Oak', 'contact': 'Ada'}]})
    world.run()
    nodes, _edges = world.graph()
    assert 'Ada' in nodes and 'Elm' not in nodes and 'Oak' not in nodes
    assert nodes['name']['attributes']['values_enumerated'] is False and nodes['name']['attributes']['distinct_count'] == 2


def test_an_unchanged_file_costs_nothing_and_a_new_reader_reads_it_again(world, monkeypatch):
    world.upload_file('orders', ORDERS)
    world.run()
    calls = len(world.model.calls)
    world.upload_file('orders', ORDERS)
    world.run()
    assert len(world.model.calls) == calls
    monkeypatch.setattr(records_jobs, 'READER_REVISION', records_jobs.READER_REVISION + 1)
    world.upload_file('orders', ORDERS)
    world.run()
    assert len(world.model.calls) > calls
    before = jobs._settings_fingerprint(world.settings)
    monkeypatch.setitem(jobs.READER_REVISIONS, 'records', 99)
    assert jobs._settings_fingerprint(world.settings) != before


def test_files_that_are_too_large_or_damaged_are_left_out_with_a_reason(world):
    world.sizes['big'] = records.MAX_FILE_BYTES + 1
    world.upload_file('big', ORDERS)
    world.upload_file('bad', '<a><b></a>', 'xml', chunks=['<a><b></a>'])
    world.upload_file('good', ORDERS)
    world.run()
    for document_id, code in (('big', 'too_large'), ('bad', 'not_parsed')):
        document = world.document(document_id)
        assert (document['graph_status'], document['graph_reason']) == ('not_included', records_jobs.REASONS[code])
    assert world.document('good')['graph_status'] == 'in_graph'


def test_a_file_without_a_stored_original_is_read_from_its_text(world):
    world.upload('old', 'Ada | Person | Named in the file', file_name='old.json')
    world.run()
    nodes, _edges = world.graph()
    assert world.document('old')['graph_status'] == 'in_graph' and 'Ada' in nodes
    assert not any(node['node_kind'] == 'table' for node in nodes.values())
    assert world.model.count('knowledge_graph_table_columns') == 0


def test_nothing_of_a_file_is_shown_to_someone_who_cannot_open_it(world):
    world.upload('contract', 'Cedar Supply | Company | Party')
    world.upload_file('orders', ORDERS)
    world.run()
    graph_key, readable = store.get_published_graph_key(SCOPE), {'contract': {}}
    denied = store.get_denied_document_ids(graph_key, readable)
    assert denied == ['orders']
    nodes, _edges = world.graph()
    for name in ('orders', 'orders.lines', 'customer.name', 'Juniper Systems'):
        assert store.get_node(graph_key, nodes[name]['id'], denied_document_ids=denied) is None
    cedar = store.get_node(graph_key, nodes['Cedar Supply']['id'], denied_document_ids=denied)
    shown = json.dumps(reads._element_payload(cedar, reads.NODE_FIELDS, readable))
    assert 'contract' in shown and 'orders' not in shown and 'customer.name' not in shown


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
