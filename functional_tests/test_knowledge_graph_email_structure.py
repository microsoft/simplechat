#!/usr/bin/env python3
# test_knowledge_graph_email_structure.py
"""
Functional test for emails read from their stored file in the knowledge graph.
Version: 1.0.488
Implemented in: 1.0.450

This test ensures that the sender, recipients, thread and attachments of an Outlook message are
read from the file itself and become nodes and edges without a model call, that a correspondent
is one mailbox by address across emails and is linked to the person the model names, that the
model is not paid again when only the file's reader changed, that an email without a stored file
is read from its text as before, and that nothing read from an email is shown to someone who
cannot open it.

The jobs, store, build, reads and the reader of Outlook properties are the real ones. Cosmos DB,
AI Search, Blob storage and the model are stand-ins, and so is the container format of the file:
the test writes the property streams an Outlook message holds, and the reader works on those.
"""

import io
import json
import struct
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT / 'functional_tests', ROOT / 'application' / 'single_app'):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import functions_knowledge_graph_email as email_reader
import functions_knowledge_graph_email_jobs as email_jobs
import functions_knowledge_graph_extraction as extraction
import functions_knowledge_graph_jobs as jobs
import functions_knowledge_graph_queue as queue
import functions_knowledge_graph_reads as reads
import functions_knowledge_graph_store as store
import functions_knowledge_graph_stored_file as stored_file
from test_support.knowledge_graph_world import GROUP, SCOPE, USER, World

SENT = datetime(2026, 3, 4, 14, 2, 5, tzinfo=timezone.utc)
EPOCH = datetime(1601, 1, 1, tzinfo=timezone.utc)
ADA = ('Ada Vale', 'ada.vale@northwind.example')
GRACE = ('Grace Moor', 'grace.moor@northwind.example')
LINUS = ('Linus Reed', 'linus.reed@tailspin.example')
DIRECTORY_NAME = '/O=EXCHANGELABS/OU=EXCHANGE ADMINISTRATIVE GROUP/CN=RECIPIENTS/CN=77AA-GMOOR'


# ---------------------------------------------------------------------------
# An Outlook message as the streams it holds
# ---------------------------------------------------------------------------

def text(property_id, value):
    return f'__substg1.0_{property_id}001F', value.encode('utf-16-le')


def fixed(header_bytes, *entries):
    """The stream of fixed-size properties: ``(id, type, eight bytes)`` after the header."""
    return '__properties_version1.0', b'\x00' * header_bytes + b''.join(
        struct.pack('<HHI', property_type, property_id, 6) + value for property_id, property_type, value in entries
    )


def number(property_id, value):
    return property_id, 0x0003, struct.pack('<iI', value, 0)


def flag(property_id):
    return property_id, 0x000B, struct.pack('<HHI', 1, 0, 0)


def moment(property_id, value):
    return property_id, 0x0040, struct.pack('<Q', int((value - EPOCH).total_seconds()) * 10_000_000)


def recipient(kind, name, address='', directory_name='', address_as_smtp=False):
    streams = [fixed(8, number(0x0C15, {'to': 1, 'cc': 2, 'bcc': 3}[kind]))]
    if name:
        streams.append(text('3001', name))
    if directory_name:
        streams += [text('3002', 'EX'), text('3003', directory_name)]
        if address:
            streams.append(text('39FE', address))
    elif address:
        streams += [text('3002', 'SMTP'), text('3003', address)] if address_as_smtp else [text('39FE', address)]
    return dict(streams)


def attachment(file_name, mime_type='', size=None, hidden=False, embedded=False, data=None):
    entries = [number(0x3705, 5 if embedded else 1)]
    if size is not None:
        entries.append(number(0x0E20, size))
    if hidden:
        entries.append(flag(0x7FFE))
    streams = [fixed(8, *entries), text('3707', file_name)]
    if mime_type:
        streams.append(text('370E', mime_type))
    if data is not None:
        streams.append(('__substg1.0_37010102', data))
    return dict(streams)


def message(subject='Budget review', sender=ADA, recipients=(), attachments=(), message_id='<m1@northwind.example>',
            topic=None, sent=SENT, in_reply_to='', references='', headers='', conversation=b'', extra=()):
    """Return the streams of one message: ``{path: bytes}``."""
    root = [fixed(32, *([moment(0x0039, sent)] if sent else [])), text('0037', subject)]
    if topic is not None:
        root.append(text('0070', topic))
    if sender:
        root += [text('0C1A', sender[0]), text('0C1E', 'EX'), text('0C1F', DIRECTORY_NAME), text('5D01', sender[1])]
    for property_id, value in (('1035', message_id), ('1042', in_reply_to), ('1039', references), ('007D', headers)):
        if value:
            root.append(text(property_id, value))
    if conversation:
        root.append(('__substg1.0_00710102', conversation))
    root += list(extra)
    streams = {(name,): data for name, data in root}
    for marker, parts in (('__recip_version1.0_#', recipients), ('__attach_version1.0_#', attachments)):
        for index, part in enumerate(parts):
            streams.update({(f'{marker}{index:08X}', name): data for name, data in part.items()})
    return streams


class Ole:
    """The calls the reader makes on an open Outlook file."""

    def __init__(self, streams):
        self.streams = {tuple(path): data for path, data in streams.items()}

    def listdir(self, streams=True, storages=False):
        assert streams and not storages
        return [list(path) for path in self.streams]

    def openstream(self, path):
        return io.BytesIO(self.streams[tuple(path)])

    def get_size(self, path):
        return len(self.streams[tuple(path)])


def read(**fields):
    return email_reader.read_message_from_ole(Ole(message(**fields)))


def stored(streams):
    """One file's bytes for the stand-in storage."""
    return json.dumps([[list(path), data.hex()] for path, data in streams.items()]).encode('utf-8')


def read_stored(path):
    """Stands in for opening the file's container. The properties in it are read by the real reader."""
    try:
        streams = {tuple(path): bytes.fromhex(data) for path, data in json.loads(Path(path).read_bytes())}
    except ValueError as error:
        raise email_reader.KnowledgeGraphEmailError('The file is not an Outlook message.') from error
    return email_reader.read_message_from_ole(Ole(streams))


# ---------------------------------------------------------------------------
# The reader
# ---------------------------------------------------------------------------

def test_a_message_is_read_from_its_properties():
    found = read(
        subject='RE: Budget review', topic='Budget review', in_reply_to='<m0@northwind.example>',
        references='<m0@northwind.example> <m0b@northwind.example>',
        conversation=b'\x01' + b'\x00' * 5 + bytes(range(16)) + b'\x09' * 5,
        recipients=[
            recipient('to', *GRACE, directory_name=DIRECTORY_NAME),
            recipient('cc', LINUS[0], LINUS[1].upper(), address_as_smtp=True),
            recipient('bcc', 'Records'),
            recipient('to', 'Directory Only', directory_name='/O=X/CN=DIRONLY'),
        ],
        attachments=[
            attachment('Budget 2026.xlsx', 'application/vnd.ms-excel', size=2048),
            attachment('logo.png', 'image/png', hidden=True),
            attachment('Earlier note.msg', embedded=True, data=b'12345'),
        ],
    )
    assert found['message_id'] == 'm1@northwind.example' and found['subject'] == 'RE: Budget review'
    assert found['topic'] == 'Budget review' and found['sent_at'] == '2026-03-04T14:02:05Z'
    assert found['in_reply_to'] == 'm0@northwind.example'
    assert found['references'] == ['m0@northwind.example', 'm0b@northwind.example']
    assert found['conversation_root'] == bytes(range(16)).hex()
    assert found['sender'] == {'name': ADA[0], 'address': ADA[1], 'directory_name': DIRECTORY_NAME.lower()}
    assert [(entry['kind'], entry['name'], entry['address'], entry['directory_name']) for entry in found['recipients']] == [
        ('to', GRACE[0], GRACE[1], DIRECTORY_NAME.lower()), ('cc', LINUS[0], LINUS[1], ''),
        ('bcc', 'Records', '', ''), ('to', 'Directory Only', '', '/o=x/cn=dironly'),
    ]
    assert found['attachments'] == [
        {'file_name': 'Budget 2026.xlsx', 'mime_type': 'application/vnd.ms-excel', 'size': 2048,
         'embedded_message': False},
        {'file_name': 'Earlier note.msg', 'mime_type': '', 'size': 5, 'embedded_message': True},
    ]


def test_internet_headers_fill_in_what_the_properties_lack():
    headers = (
        'Microsoft Mail Internet Headers Version 2.0\r\n'
        'From: "Ada Vale" <Ada.Vale@Northwind.example>\r\n'
        'Message-ID: <h1@northwind.example>\r\nIn-Reply-To: <h0@northwind.example>\r\n'
        'References: <root@northwind.example>\r\n <h0@northwind.example>\r\n'
        'Date: Wed, 4 Mar 2026 09:02:05 -0500\r\n'
    )
    found = read(message_id='', sent=None, headers=headers, sender=None,
                 extra=[text('0C1A', 'Ada Vale'), text('0C1E', 'EX'), text('0C1F', DIRECTORY_NAME)])
    assert found['message_id'] == 'h1@northwind.example' and found['in_reply_to'] == 'h0@northwind.example'
    assert found['references'] == ['root@northwind.example', 'h0@northwind.example']
    assert found['sent_at'] == '2026-03-04T14:02:05Z'
    assert found['sender']['address'] == ADA[1]


def test_a_message_with_nothing_but_a_subject_is_still_a_message():
    found = read(sender=None, message_id='', sent=None)
    assert found['sender'] is None and found['recipients'] == [] and found['attachments'] == []
    assert found['message_id'] == '' and found['sent_at'] is None and found['topic'] == 'Budget review'


def test_a_file_that_is_no_outlook_message_is_refused(tmp_path):
    path = tmp_path / 'note.msg'
    path.write_text('Subject: not an Outlook file')
    with pytest.raises(email_reader.KnowledgeGraphEmailError):
        email_reader.read_msg_message(str(path))
    with pytest.raises(email_reader.KnowledgeGraphEmailError):
        email_reader.read_message_from_ole(Ole({('unrelated',): b'x'}))


def test_a_thread_is_named_by_its_first_message():
    first = read(message_id='<root@x.example>')
    reply = read(message_id='<r1@x.example>', in_reply_to='<root@x.example>', references='<root@x.example>')
    later = read(message_id='<r2@x.example>', in_reply_to='<r1@x.example>',
                 references='<root@x.example> <r1@x.example>')
    assert {email_reader.thread_identity(found, 'document:d') for found in (first, reply, later)} == {'root@x.example'}
    unsent = read(message_id='', conversation=b'\x01' + b'\x00' * 5 + b'\x07' * 16)
    assert email_reader.thread_identity(unsent, 'document:d') == 'conversation:' + (b'\x07' * 16).hex()
    assert email_reader.thread_identity(read(message_id=''), 'document:d') == 'document:d'


def test_structure_becomes_entities_that_need_no_model():
    found = read(recipients=[recipient('to', *GRACE), recipient('cc', *GRACE), recipient('bcc', 'Records')],
                 attachments=[attachment('Plan.docx', size=10)])
    units = [{'chunk_id': 'e1_1', 'page_number': 1, 'text': 'x'}, {'chunk_id': 'e1_2', 'page_number': 2, 'text': 'y'}]
    named = [{'local_id': 'g1', 'name': 'ada  VALE', 'type': 'Person'}, {'local_id': 'g2', 'name': 'Ada', 'type': 'Person'}]
    result = email_reader.build_email_extraction(found, 'e1', units, named)

    by_name = {(entity['type'], entity['name']): entity for entity in result['entities']}
    assert set(by_name) == {
        ('Email message', 'Budget review'), ('Email thread', 'Budget review'), ('Mailbox', ADA[1]),
        ('Mailbox', GRACE[1]), ('Mailbox', 'Records'), ('Email attachment', 'Plan.docx'),
    }
    assert all(entity['structural'] and entity['source_refs'] == [{'chunk_id': 'e1_1', 'page_number': 1}]
               for entity in result['entities'])
    assert by_name[('Mailbox', ADA[1])]['identity'] == ADA[1] and by_name[('Mailbox', ADA[1])]['aliases'] == [ADA[0]]
    assert by_name[('Mailbox', 'Records')]['identity'] is None and by_name[('Mailbox', 'Records')]['aliases'] == []
    assert by_name[('Email message', 'Budget review')]['description'] == 'Email sent 2026-03-04T14:02:05Z'
    assert by_name[('Email attachment', 'Plan.docx')]['description'] == 'Attached file, 10 bytes'

    names = {entity['local_id']: entity['name'] for entity in result['entities']} | {'g1': 'ada  VALE', 'g2': 'Ada'}
    assert {(names[r['source_local_id']], r['type'], names[r['target_local_id']]) for r in result['relationships']} == {
        ('Budget review', 'in_thread', 'Budget review'), ('Budget review', 'sent_by', ADA[1]),
        ('Budget review', 'sent_to', GRACE[1]), ('Budget review', 'copied_to', GRACE[1]),
        ('Budget review', 'blind_copied_to', 'Records'), ('Budget review', 'has_attachment', 'Plan.docx'),
        ('ada  VALE', 'has_mailbox', ADA[1]),
    }, 'Only a name that is exactly the name shown for a mailbox is linked to it.'


# ---------------------------------------------------------------------------
# Through the worker, the build and the read API
# ---------------------------------------------------------------------------

@pytest.fixture
def world(monkeypatch):
    world = World(monkeypatch)
    world.stored, world.downloads = {}, []

    def blob_client(document, settings):
        data = world.stored[document['blob_path']]
        return SimpleNamespace(
            get_blob_properties=lambda: SimpleNamespace(etag=str(hash(data)), size=len(data)),
            download_blob=lambda: SimpleNamespace(
                chunks=lambda: world.downloads.append(document['id']) or iter([data[:9], data[9:]])),
        )

    def upload_email(document_id, *chunks, streams=None, **fields):
        file_name = f'{document_id}.msg'
        world.stored[file_name] = stored(streams) if isinstance(streams, dict) else streams
        world.upload(document_id, *chunks, file_name=file_name, blob_path=file_name, **fields)

    monkeypatch.setattr(stored_file, '_blob_client', blob_client)
    monkeypatch.setattr(email_jobs, 'read_email_message', read_stored)
    world.upload_email = upload_email
    return world


def typed(world):
    """The published graph by type and name: ``(nodes, edges)``."""
    graph_key = store.get_published_graph_key(SCOPE)
    items = [item for (key, _), item in world.elements.items.items() if key == graph_key]
    nodes = {(item.get('entity_type') or item['node_kind'], item['name']): item
             for item in items if item['item_type'] == 'node'}
    edges = {
        (item['source_node_name'], item['relationship_type'], item['target_node_name']): item
        for item in items if item['item_type'] == 'edge'
    }
    return nodes, edges


FIRST = message(recipients=[recipient('to', *GRACE)], attachments=[attachment('Budget 2026.xlsx', size=2048)])
REPLY = message(
    subject='RE: Budget review', topic='Budget review', sender=GRACE, message_id='<m2@northwind.example>',
    in_reply_to='<m1@northwind.example>', references='<m1@northwind.example>',
    recipients=[recipient('to', *ADA), recipient('cc', *LINUS)],
)
FIRST_TEXT = 'Subject: Budget review From: Ada Vale\nAda Vale | Person | Asked for the budget'
REPLY_TEXT = 'Subject: RE: Budget review From: Grace Moor\nGrace Moor | Person | Sent the budget'


def test_two_emails_of_a_thread_share_their_mailboxes_and_thread(world):
    world.upload('memo', 'Ada Vale | Person | Leads finance')
    world.upload_email('e1', FIRST_TEXT, streams=FIRST)
    world.upload_email('e2', REPLY_TEXT, streams=REPLY)
    world.run()
    nodes, edges = typed(world)

    assert world.document('e1')['graph_status'] == world.document('e2')['graph_status'] == 'in_graph'
    assert sorted(nodes['Mailbox', ADA[1]]['source_document_ids']) == ['e1', 'e2']
    assert sorted(nodes['Email thread', 'Budget review']['source_document_ids']) == ['e1', 'e2']
    assert nodes['Email message', 'Budget review']['source_document_ids'] == ['e1']
    assert nodes['Email message', 'RE: Budget review']['source_document_ids'] == ['e2']
    assert nodes['Mailbox', LINUS[1]]['source_document_ids'] == ['e2']
    assert nodes['Email attachment', 'Budget 2026.xlsx']['source_document_ids'] == ['e1']
    assert nodes['Mailbox', ADA[1]]['attributes'] == {'structural': True}
    assert nodes['Mailbox', ADA[1]]['aliases'] == [ADA[0]]

    for edge in (
        ('Budget review', 'sent_by', ADA[1]), ('Budget review', 'sent_to', GRACE[1]),
        ('RE: Budget review', 'sent_by', GRACE[1]), ('RE: Budget review', 'sent_to', ADA[1]),
        ('RE: Budget review', 'copied_to', LINUS[1]), ('Budget review', 'in_thread', 'Budget review'),
        ('RE: Budget review', 'in_thread', 'Budget review'), ('Budget review', 'has_attachment', 'Budget 2026.xlsx'),
        (ADA[0], 'has_mailbox', ADA[1]), (GRACE[0], 'has_mailbox', GRACE[1]),
    ):
        assert edge in edges, edge
    assert edges[ADA[0], 'has_mailbox', ADA[1]]['source_document_ids'] == ['e1']

    person = nodes['Person', ADA[0]]
    assert sorted(person['source_document_ids']) == ['e1', 'memo'], 'The correspondent is the person the memo names.'
    assert ADA[1] not in json.dumps({key: person[key] for key in ('name', 'aliases', 'description', 'attributes')})
    asked = ''.join(content for name, content in world.model.calls if name == 'knowledge_graph_merges')
    assert ADA[0] in asked and not any(kind in asked for kind in ('Mailbox', 'Email message', 'Email thread')), (
        'Nothing read from structure is put to the model.')


def test_the_read_api_lists_the_email_types(world, monkeypatch):
    world.upload_email('e1', FIRST_TEXT, streams=FIRST)
    world.run()
    graph_key = store.get_published_graph_key(SCOPE)
    monkeypatch.setattr(reads, 'open_published_graph', lambda *_: SimpleNamespace(
        scope_key=SCOPE, graph_key=graph_key, denied_document_ids=[], readable_ids={'e1'},
    ))
    schema = reads.read_graph_schema(USER, 'group', GROUP)
    listed = {entry['name']: entry['count'] for entry in schema['entity_types']}
    assert listed['Mailbox'] == 2 and listed['Email message'] == 1 and listed['Email thread'] == 1
    assert 'XML schema' not in listed
    assert {'sent_by', 'sent_to', 'in_thread', 'has_attachment', 'has_mailbox'} <= {
        entry['name'] for entry in schema['relationship_types']
    }


def test_a_changed_reader_reads_the_file_again_without_the_model(world, monkeypatch):
    world.upload_email('e1', FIRST_TEXT, streams=FIRST)
    world.run()
    read_once = world.model.count('knowledge_graph_extraction')
    item = next(iter(world.extractions.items.values()))
    assert item['text_revision'] and item['text_revision'] != item['source_revision']

    world.upload_email('e1', FIRST_TEXT, streams=FIRST)
    world.run()
    assert world.downloads == ['e1'], 'An unchanged email is not opened again.'

    monkeypatch.setattr(email_jobs, 'READER_REVISION', email_jobs.READER_REVISION + 1)
    world.upload_email('e1', FIRST_TEXT, streams=FIRST)
    world.run()
    assert world.downloads == ['e1', 'e1']
    assert world.model.count('knowledge_graph_extraction') == read_once
    nodes, edges = typed(world)
    assert ('Mailbox', ADA[1]) in nodes and (ADA[0], 'has_mailbox', ADA[1]) in edges
    assert len({item['source_revision'] for item in world.extractions.items.values()}) == 1


def test_an_email_read_as_text_before_gains_its_structure_without_the_model(world):
    world.upload('e1', FIRST_TEXT, file_name='e1.msg')
    world.run()
    nodes, _edges = typed(world)
    assert ('Person', ADA[0]) in nodes and not any(kind == 'Mailbox' for kind, _name in nodes)
    assert world.document('e1')['graph_status'] == 'in_graph', 'Without a stored file the text is read, as before.'
    read_once = world.model.count('knowledge_graph_extraction')

    world.upload_email('e1', FIRST_TEXT, streams=FIRST)
    world.run()
    nodes, edges = typed(world)
    assert ('Mailbox', ADA[1]) in nodes and (ADA[0], 'has_mailbox', ADA[1]) in edges
    assert world.model.count('knowledge_graph_extraction') == read_once


def test_changed_text_is_read_by_the_model_again(world):
    world.upload_email('e1', FIRST_TEXT, streams=FIRST)
    world.run()
    read_once = world.model.count('knowledge_graph_extraction')
    world.upload_email('e1', FIRST_TEXT + '\nGrace Moor | Person | Was asked', streams=FIRST)
    world.run()
    assert world.model.count('knowledge_graph_extraction') == read_once + 1
    assert ('Person', GRACE[0]) in typed(world)[0]


def test_a_stored_file_that_cannot_be_read_fails_once(world):
    world.upload_email('bad', FIRST_TEXT, streams=b'not an Outlook message')
    world.upload_email('e1', FIRST_TEXT, streams=FIRST)
    world.run()
    assert world.document('bad')['graph_status'] == 'failed'
    assert world.document('bad')['graph_error'] == extraction.FAILURE_MESSAGES[extraction.CODE_EMAIL_UNREADABLE]
    assert world.downloads.count('bad') == 1
    assert world.document('e1')['graph_status'] == 'in_graph'


def test_a_new_reader_has_every_workspace_read_again(world, monkeypatch):
    before = jobs._settings_fingerprint(world.settings)
    monkeypatch.setitem(jobs.READER_REVISIONS, 'email', jobs.READER_REVISIONS['email'] + 1)
    assert jobs._settings_fingerprint(world.settings) != before


def test_themes_hold_what_an_email_says_and_name_it_by_people(world, monkeypatch):
    first = FIRST_TEXT + '\nNorthwind | Company | Asks\nOslo | Company | Sells\n' \
        'Ada Vale > works_for > Northwind\nNorthwind > owns > Oslo'
    second = REPLY_TEXT + '\nNorthwind | Company | Asks\nTailspin | Company | Buys\n' \
        'Grace Moor > works_for > Northwind\nNorthwind > owns > Tailspin'
    world.upload_email('e1', first, streams=FIRST)
    world.upload_email('e2', second, streams=REPLY)
    world.run()
    graph_key = store.get_published_graph_key(SCOPE)
    texts = {ADA[0], GRACE[0], 'Northwind', 'Oslo', 'Tailspin'}

    def seen_by(readable):
        denied = store.get_denied_document_ids(graph_key, {key: {} for key in readable})
        monkeypatch.setattr(reads, 'open_published_graph', lambda *_: SimpleNamespace(
            scope_key=SCOPE, graph_key=graph_key, denied_document_ids=denied, readable_ids=set(readable),
        ))
        listed = reads.read_graph_themes(USER, 'group', GROUP)['items']
        return [reads.read_graph_theme(USER, 'group', GROUP, theme['id']) for theme in listed]

    everything = seen_by(['e1', 'e2'])
    members = {node['name'] for found in everything for node in found['nodes']['items']}
    assert texts <= members
    for found in everything:
        assert set(found['theme']['title'].split(', ')) <= texts, 'Addresses and subjects do not name a theme.'

    shown = json.dumps(seen_by(['e2']))
    assert 'Tailspin' in shown and GRACE[0] in shown
    assert not any(hidden in shown for hidden in ('Oslo', 'Budget 2026.xlsx', '"e1"'))
    assert seen_by([]) == []


def test_nothing_of_an_email_is_shown_to_someone_who_cannot_open_it(world):
    world.upload('memo', 'Ada Vale | Person | Leads finance')
    world.upload_email('e1', FIRST_TEXT, streams=FIRST)
    world.upload_email('e2', REPLY_TEXT, streams=REPLY)
    world.run()
    graph_key = store.get_published_graph_key(SCOPE)
    nodes, _edges = typed(world)

    readable = {'memo': {}, 'e2': {}}
    denied = store.get_denied_document_ids(graph_key, readable)
    assert denied == ['e1']
    for key in (('Email message', 'Budget review'), ('Email attachment', 'Budget 2026.xlsx')):
        assert store.get_node(graph_key, nodes[key]['id'], denied_document_ids=denied) is None
    visible = store.query_edges(graph_key, denied_document_ids=denied, page_size=200)['items']
    shown = json.dumps([
        reads._element_payload(edge, reads.EDGE_FIELDS + reads.EDGE_END_FIELDS, readable) for edge in visible
    ])
    assert 'Budget 2026.xlsx' not in shown and '"e1"' not in shown
    assert not any(edge['relationship_type'] == 'has_mailbox' and edge['source_node_name'] == ADA[0] for edge in visible)

    readable = {'memo': {}}
    denied = store.get_denied_document_ids(graph_key, readable)
    assert sorted(denied) == ['e1', 'e2']
    for (kind, _name), node in nodes.items():
        if kind in ('Mailbox', 'Email message', 'Email thread', 'Email attachment'):
            assert store.get_node(graph_key, node['id'], denied_document_ids=denied) is None
    person = store.get_node(graph_key, nodes['Person', ADA[0]]['id'], denied_document_ids=denied)
    assert 'northwind.example' not in json.dumps(reads._element_payload(person, reads.NODE_FIELDS, readable))


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
