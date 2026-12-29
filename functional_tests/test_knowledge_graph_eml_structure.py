#!/usr/bin/env python3
# test_knowledge_graph_eml_structure.py
"""
Functional test for .eml emails in the knowledge graph.
Version: 1.0.488
Implemented in: 1.0.488

This test ensures that the sender, recipients, thread and attachments of an .eml file are read into
the same record as those of an Outlook .msg file, that the two formats share threads and mailboxes
whichever was added first, that attached emails are listed and pictures in the body are not, that a
damaged file fails once, and that adding the format has no stored .msg email read again.

The jobs, store, build and both readers are the real ones, as in
test_knowledge_graph_email_structure.py, whose stand-ins for storage and Outlook files are used.
"""

import base64
import hashlib
import json
import sys
from email.message import EmailMessage
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT / 'functional_tests', ROOT / 'application' / 'single_app'):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import functions_knowledge_graph_email as email_reader
import functions_knowledge_graph_email_jobs as email_jobs
import functions_knowledge_graph_extraction as extraction
import functions_knowledge_graph_jobs as jobs
import functions_knowledge_graph_records_jobs as records_jobs
import functions_knowledge_graph_tabular_jobs as tabular_jobs
import test_knowledge_graph_email_structure as msg
from test_knowledge_graph_email_structure import ADA, FIRST, FIRST_TEXT, GRACE, LINUS, REPLY, REPLY_TEXT, typed, world

__all__ = ['world']
INDEX = b'\x01' + b'\x00' * 5 + bytes(range(16)) + b'\x09' * 5
PICTURE = b'\x89PNG\r\n\x1a\n'


def person(correspondent):
    return f'{correspondent[0]} <{correspondent[1]}>'


def build(body='Hello', **headers):
    message = EmailMessage()
    fields = {'Subject': 'Budget review', 'From': person(ADA), 'To': person(GRACE),
              'Date': 'Wed, 4 Mar 2026 09:02:05 -0500', 'Message-ID': '<m1@northwind.example>'}
    fields.update({name.replace('_', '-'): value for name, value in headers.items()})
    for name, value in fields.items():
        if value:
            message[name] = value
    message.set_content(body)
    return message


def first_message():
    message = build()
    message.add_attachment(b'x' * 2048, maintype='application', subtype='vnd.ms-excel', filename='Budget 2026.xlsx')
    return message


def reply_message():
    return build(Subject='RE: Budget review', From=person(GRACE), To=person(ADA), Cc=person(LINUS),
                 Message_ID='<m2@northwind.example>', In_Reply_To='<m1@northwind.example>',
                 References='<m1@northwind.example>')


@pytest.fixture
def read(tmp_path):
    def read(message, name='mail.eml'):
        path = tmp_path / name
        path.write_bytes(message if isinstance(message, bytes) else message.as_bytes())
        return email_reader.read_email_message(str(path))
    return read


# ---------------------------------------------------------------------------
# The reader
# ---------------------------------------------------------------------------

def test_a_message_gives_the_record_of_an_outlook_message(read):
    found = read(build(
        Subject='RE: Budget review', To=f'{person(GRACE)}, records@northwind.example',
        Cc=f'{LINUS[0]} <{LINUS[1].upper()}>', Bcc='audit@northwind.example',
        In_Reply_To='<m0b@northwind.example>', References='<m0@northwind.example> <m0b@northwind.example>',
        Thread_Topic='Budget review', Thread_Index=base64.b64encode(INDEX).decode(),
    ))
    assert set(found) == set(msg.read())
    assert found['message_id'] == 'm1@northwind.example' and found['in_reply_to'] == 'm0b@northwind.example'
    assert found['references'] == ['m0@northwind.example', 'm0b@northwind.example']
    assert found['subject'] == 'RE: Budget review' and found['topic'] == 'Budget review'
    assert found['sent_at'] == '2026-03-04T14:02:05Z'
    assert found['conversation_root'] == msg.read(conversation=INDEX)['conversation_root'] == bytes(range(16)).hex()
    assert found['sender'] == {'name': ADA[0], 'address': ADA[1], 'directory_name': ''}
    assert [(entry['kind'], entry['name'], entry['address']) for entry in found['recipients']] == [
        ('to', GRACE[0], GRACE[1]), ('to', '', 'records@northwind.example'), ('cc', LINUS[0], LINUS[1]),
        ('bcc', '', 'audit@northwind.example'),
    ]


@pytest.mark.parametrize('subject, topic', [
    ('RE: Fwd: Budget', 'Budget'), ('AW: WG:  Budget', 'Budget'), ('re[2]: Budget', 'Budget'), ('RE:Budget', 'Budget'),
    ('Budget', 'Budget'), ('Regarding: Budget', 'Regarding: Budget'), ('Reserve: 5', 'Reserve: 5'), ('RE:', 'RE:'),
])
def test_the_topic_is_the_subject_without_reply_prefixes(read, subject, topic):
    assert read(build(Subject=subject))['topic'] == topic


def test_attachments_are_listed_without_the_pictures_of_the_body(read):
    message = build()
    message.add_alternative('<p>Hello</p><img src="cid:logo">', subtype='html')
    message.get_payload()[1].add_related(PICTURE, 'image', 'png', cid='<logo>', filename='logo.png', disposition='inline')
    message.add_attachment(b'12345', maintype='application', subtype='pdf', filename='Übersicht.pdf')
    message.add_attachment(PICTURE, maintype='image', subtype='png', filename='photo.png')
    message.add_attachment(build(Subject='Earlier note'))
    found = read(message)['attachments']
    assert [(entry['file_name'], entry['mime_type'], entry['embedded_message']) for entry in found] == [
        ('Übersicht.pdf', 'application/pdf', False), ('photo.png', 'image/png', False),
        ('Earlier note.eml', 'message/rfc822', True),
    ]
    assert [entry['size'] for entry in found[:2]] == [5, len(PICTURE)] and found[2]['size'] > 50


def test_what_an_attached_email_holds_is_not_the_message(read):
    inner = build(Subject='Earlier note', From=person(LINUS), To='hidden@example.com', Message_ID='<inner@example.com>')
    inner.add_attachment(b'1', maintype='application', subtype='pdf', filename='inner.pdf')
    outer = build()
    outer.add_attachment(inner)
    found = json.dumps(read(outer))
    assert not any(value in found for value in ('hidden@example.com', 'inner@example.com', 'inner.pdf', LINUS[1]))


def test_missing_and_odd_headers_are_left_empty(read):
    found = read(b'Subject: Note\r\nFrom: undisclosed\r\nTo: undisclosed-recipients:;\r\n'
                 b'Date: not a date\r\nThread-Index: ***\r\n\r\nx')
    assert found['message_id'] == '' and found['sent_at'] is None and found['conversation_root'] == ''
    assert found['references'] == [] and found['recipients'] == [] and found['attachments'] == []
    assert found['sender'] == {'name': 'undisclosed', 'address': '', 'directory_name': ''}
    assert read(b'Subject: Note\r\nFrom: a@example.com\r\nDate: Fri, 31 Dec 9999 23:59:59 -0500\r\n\r\nx')['sent_at'] is None


def test_the_limits_of_the_outlook_reader_hold(read, monkeypatch):
    monkeypatch.setattr(email_reader, 'MAX_RECIPIENTS', 2)
    monkeypatch.setattr(email_reader, 'MAX_ATTACHMENTS', 1)
    message = build(To='a@example.com, b@example.com, c@example.com')
    for name in ('one.pdf', 'two.pdf'):
        message.add_attachment(b'1', maintype='application', subtype='pdf', filename=name)
    found = read(message)
    assert len(found['recipients']) == 2 and [entry['file_name'] for entry in found['attachments']] == ['one.pdf']


@pytest.mark.parametrize('name', ['mail.eml', 'mail.msg'])
def test_a_file_is_read_by_what_it_is(read, monkeypatch, name):
    assert read(build(), name)['message_id'] == 'm1@northwind.example'
    with pytest.raises(email_reader.KnowledgeGraphEmailError):
        read(b'\x00\x01 neither format', name)
    monkeypatch.setattr(email_reader, 'read_msg_message', lambda path: 'read as Outlook')
    assert read(b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1' + b'\x00' * 2048, name) == 'read as Outlook'


def test_both_formats_give_the_same_graph(read):
    def graph(message):
        result = email_reader.build_email_extraction(message, 'd1', [{'chunk_id': 'd1_1', 'page_number': 1}])
        named = {entity['local_id']: (entity['type'], entity['identity'], entity['name']) for entity in result['entities']}
        return set(named.values()), {
            (named[link['source_local_id']], link['type'], named[link['target_local_id']])
            for link in result['relationships']
        }
    assert graph(read(first_message())) == graph(email_reader.read_message_from_ole(msg.Ole(FIRST)))
    assert graph(read(reply_message())) == graph(email_reader.read_message_from_ole(msg.Ole(REPLY)))


# ---------------------------------------------------------------------------
# Through the worker and the build
# ---------------------------------------------------------------------------

def read_either(path):
    """The stand-in for Outlook files, and the real reader for internet messages."""
    return msg.read_stored(path) if Path(path).suffix == '.msg' else email_reader.read_email_message(path)


@pytest.fixture
def mail(world, monkeypatch):
    monkeypatch.setattr(email_jobs, 'read_email_message', read_either)

    def upload_eml(document_id, text, message):
        name = f'{document_id}.eml'
        world.stored[name] = message if isinstance(message, bytes) else message.as_bytes()
        world.upload(document_id, text, file_name=name, blob_path=name)

    world.upload_eml = upload_eml
    return world


@pytest.mark.parametrize('first_is_eml, reply_is_eml', [(True, True), (False, True), (True, False)])
@pytest.mark.parametrize('reply_added_first', [False, True])
def test_a_reply_joins_its_thread_in_either_format(mail, first_is_eml, reply_is_eml, reply_added_first):
    def add_first():
        if first_is_eml:
            mail.upload_eml('e1', FIRST_TEXT, first_message())
        else:
            mail.upload_email('e1', FIRST_TEXT, streams=FIRST)

    def add_reply():
        if reply_is_eml:
            mail.upload_eml('e2', REPLY_TEXT, reply_message())
        else:
            mail.upload_email('e2', REPLY_TEXT, streams=REPLY)

    for add in ((add_reply, add_first) if reply_added_first else (add_first, add_reply)):
        add()
        mail.run()
    nodes, edges = typed(mail)
    assert mail.document('e1')['graph_status'] == mail.document('e2')['graph_status'] == 'in_graph'
    assert [name for kind, name in nodes if kind == 'Email thread'] == ['Budget review']
    assert sorted(nodes['Email thread', 'Budget review']['source_document_ids']) == ['e1', 'e2']
    assert {name for kind, name in nodes if kind == 'Mailbox'} == {ADA[1], GRACE[1], LINUS[1]}
    assert sorted(nodes['Mailbox', ADA[1]]['source_document_ids']) == ['e1', 'e2']
    for edge in (
        ('Budget review', 'sent_by', ADA[1]), ('RE: Budget review', 'sent_by', GRACE[1]),
        ('RE: Budget review', 'copied_to', LINUS[1]), ('RE: Budget review', 'in_thread', 'Budget review'),
        ('Budget review', 'has_attachment', 'Budget 2026.xlsx'), (ADA[0], 'has_mailbox', ADA[1]),
    ):
        assert edge in edges, edge


def test_one_email_saved_in_both_formats_is_one_message(mail):
    mail.upload_email('e1', FIRST_TEXT, streams=FIRST)
    mail.upload_eml('e2', FIRST_TEXT, first_message())
    mail.run()
    nodes, _edges = typed(mail)
    assert sorted(nodes['Email message', 'Budget review']['source_document_ids']) == ['e1', 'e2']


def test_a_damaged_file_fails_once(mail):
    mail.upload_eml('bad', FIRST_TEXT, b'\x00\x01 not an email')
    mail.upload_eml('e1', FIRST_TEXT, first_message())
    mail.run()
    assert mail.document('bad')['graph_status'] == 'failed'
    assert mail.document('bad')['graph_error'] == extraction.FAILURE_MESSAGES[extraction.CODE_EMAIL_UNREADABLE]
    assert mail.downloads.count('bad') == 1 and mail.document('e1')['graph_status'] == 'in_graph'


def test_stored_outlook_emails_are_not_read_again(monkeypatch):
    """What names a reading of a stored .msg file is what it was before .eml was added (1.0.476)."""
    monkeypatch.setattr(email_jobs, 'stored_file_identity', lambda document, settings: ['etag-1', 2048])
    before = hashlib.sha256(json.dumps(['email', 1, 'etag-1', 2048, 'text-1']).encode('utf-8')).hexdigest()
    assert email_jobs.get_email_source_revision({'file_name': 'a.msg'}, 'text-1', {}) == before
    # Part of the settings fingerprint: another key or number has every workspace read again.
    assert jobs.READER_REVISIONS == {
        'email': 1, 'records': records_jobs.READER_REVISION, 'tabular': tabular_jobs.READER_REVISION,
    }


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
