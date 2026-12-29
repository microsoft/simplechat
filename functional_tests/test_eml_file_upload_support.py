#!/usr/bin/env python3
# test_eml_file_upload_support.py
"""
Functional test for .eml email upload support.
Version: 1.0.488
Implemented in: 1.0.488

This test ensures that an .eml file is accepted for workspace and chat uploads and becomes the
same kind of text as an Outlook .msg file: header lines, then the plain-text body or the HTML body
without markup, all of it decoded. It also ensures that a file is read by what it is and not by its
name, that a file that is no email fails with a clear reason, and that oversized headers and deep
nesting neither crash nor stall the reader.
"""

import re
import sys
import time
from email.message import EmailMessage
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / 'application' / 'single_app'
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

import config
import functions_content as content
import functions_documents as documents
import functions_email_eml as eml
from functions_mixed_source_orchestration import NARRATIVE_SOURCE_EXTENSIONS

OLE_MAGIC = b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1' + b'\x00' * 2048


def build(**headers):
    message = EmailMessage()
    fields = {'Subject': 'Budget review', 'From': 'Ada Vale <ada.vale@example.com>',
              'To': 'Grace Moor <grace.moor@example.com>', 'Message-ID': '<m1@example.com>'}
    fields.update({name.replace('_', '-'): value for name, value in headers.items()})
    for name, value in fields.items():
        if value:
            message[name] = value
    return message


@pytest.fixture
def text_of(tmp_path):
    def read(message, name='mail.eml'):
        path = tmp_path / name
        path.write_bytes(message if isinstance(message, bytes) else message.as_bytes())
        return content.extract_email_text(str(path))
    return read


def test_a_plain_message_has_the_layout_of_a_msg_file(text_of):
    message = build(Cc='linus.reed@example.com, "Reed, Linus" <linus@example.com>')
    message.set_content('Please review the plan.\n\nThanks')
    assert text_of(message) == (
        'Subject: Budget review\n'
        'From: Ada Vale <ada.vale@example.com>\n'
        'To: Grace Moor <grace.moor@example.com>\n'
        'Cc: linus.reed@example.com; Reed, Linus <linus@example.com>\n'
        'Message-Id: <m1@example.com>\n\n'
        'Body:\nPlease review the plan.\n\nThanks'
    )


def test_an_address_that_is_the_name_is_written_once(text_of):
    message = build(To='"grace.moor@example.com" <grace.moor@example.com>')
    message.set_content('x')
    assert '\nTo: grace.moor@example.com\n' in text_of(message)


def test_an_html_only_message_loses_its_markup(text_of):
    message = build()
    message.set_content('<style>p {color: red}</style><p>Hello <b>team</b></p><script>window.x = 1</script>'
                        '<img src=x onerror="window.x = 2">', subtype='html')
    text = text_of(message)
    assert text.endswith('Body:\nHello team')
    assert not any(left in text for left in ('<p', '<b', 'color', 'window.x', 'onerror'))


def test_the_plain_part_is_chosen_and_attachments_are_not_read(text_of):
    message = build()
    message.set_content('The plain words')
    message.add_alternative('<p>The marked-up words</p>', subtype='html')
    message.add_attachment('Secret figures', filename='figures.txt')
    inner = build(Subject='Earlier note')
    inner.set_content('The attached words')
    message.add_attachment(inner)
    text = text_of(message)
    assert 'The plain words' in text
    for left_out in ('marked-up', 'Secret figures', 'figures.txt', 'The attached words', 'Earlier note'):
        assert left_out not in text


def test_an_empty_plain_part_gives_way_to_the_html(text_of):
    message = build()
    message.set_content('\n \n')
    message.add_alternative('<p>Only here</p>', subtype='html')
    assert 'Only here' in text_of(message)


def test_a_body_split_around_a_file_is_read_whole(text_of):
    raw = (b'Subject: Split\r\nFrom: ada@example.com\r\nContent-Type: multipart/mixed; boundary=B\r\n\r\n'
           b'--B\r\nContent-Type: text/plain\r\n\r\nBefore\r\n'
           b'--B\r\nContent-Type: text/plain; name=notes.txt\r\nContent-Disposition: inline; filename=notes.txt\r\n\r\nIn the file\r\n'
           b'--B\r\nContent-Type: text/plain\r\n\r\nAfter\r\n--B--\r\n')
    assert text_of(raw).endswith('Body:\nBefore\n\nAfter')


@pytest.mark.parametrize('header, expected', [
    (b'=?utf-8?B?w5xiZXJzaWNodA==?=', 'Übersicht'),
    (b'=?iso-8859-1?Q?Caf=E9_plan?=', 'Café plan'),
    # One character split over two words, on two lines.
    (b'=?utf-8?B?w5w=?=\r\n =?utf-8?Q?bersicht_=C3?=\r\n =?utf-8?Q?=A9?=', 'Übersicht é'),
    (b'Re: =?utf-8?Q?=C3=A9t=C3=A9?= 2026', 'Re: été 2026'),
    ('Übersicht'.encode('utf-8'), 'Übersicht'),
    ('Café'.encode('cp1252'), 'Café'),
    (b'=?no-such-set?Q?Plan?=', 'Plan'),
    (b'=?utf-8?B?!?= C:\\users', '=?utf-8?B?!?= C:\\users'),
])
def test_encoded_headers_are_decoded(text_of, header, expected):
    text = text_of(b'Subject: ' + header + b'\r\nFrom: ada@example.com\r\n\r\nx')
    assert text.splitlines()[0] == f'Subject: {expected}'


def test_an_encoded_name_with_a_comma_stays_one_person(text_of):
    raw = b'Subject: x\r\nFrom: =?utf-8?Q?M=C3=BCller=2C_Ada?= <ada@example.com>\r\n\r\nx'
    assert 'From: Müller, Ada <ada@example.com>\n' in text_of(raw) + '\n'


@pytest.mark.parametrize('kind, body, expected', [
    (b'text/plain; charset=utf-8\r\nContent-Transfer-Encoding: base64', b'R3LDvMOfZQ==', 'Grüße'),
    (b'text/plain; charset=utf-8\r\nContent-Transfer-Encoding: quoted-printable', b'Gr=C3=BC=C3=9Fe', 'Grüße'),
    (b'text/plain; charset=iso-8859-1\r\nContent-Transfer-Encoding: 8bit', 'Grüße'.encode('latin-1'), 'Grüße'),
    (b'text/plain; charset=no-such-set', 'Grüße'.encode('utf-8'), 'Grüße'),
    (b'text/plain; charset=us-ascii', 'Grüße'.encode('utf-8'), 'Grüße'),
    (b'text/plain', 'Grüße'.encode('cp1252'), 'Grüße'),
])
def test_encoded_bodies_are_decoded(text_of, kind, body, expected):
    raw = b'Subject: x\r\nFrom: ada@example.com\r\nMIME-Version: 1.0\r\nContent-Type: ' + kind + b'\r\n\r\n' + body
    assert text_of(raw).endswith(f'Body:\n{expected}')


def test_one_malformed_address_does_not_lose_the_others(text_of):
    raw = b'Subject: x\r\nFrom: ada@example.com\r\nTo: Moor, Grace <grace@example.com>, linus@example.com\r\n\r\nx'
    text = text_of(raw)
    assert 'grace@example.com' in text and 'linus@example.com' in text


@pytest.mark.parametrize('data', [
    b'', b'\x00\x01\x02' * 500, b'Just a note\n\nwith no headers', b'%PDF-1.7\n1 0 obj',
    b'Title: a\nOwner: b\n\ntext', b'Subject: a\x00\nFrom: b@example.com\n\ntext',
])
@pytest.mark.parametrize('name', ['mail.eml', 'mail.msg'])
def test_a_file_that_is_no_email_says_so(text_of, data, name):
    with pytest.raises(eml.EmailFileError, match='not a readable email message'):
        text_of(data, name)


def test_a_cut_off_message_keeps_what_it_has(text_of):
    message = build()
    message.set_content('The plain words')
    message.add_attachment(b'\x01\x02' * 4000, maintype='application', subtype='octet-stream', filename='a.bin')
    data = message.as_bytes()
    assert 'The plain words' in text_of(data[:len(data) // 2])
    raw = b'Subject: x\r\nFrom: a@example.com\r\nContent-Type: multipart/mixed; boundary=B\r\n\r\nNo boundary here'
    assert 'No boundary here' in text_of(raw)


@pytest.mark.parametrize('name', ['really-outlook.eml', 'outlook.msg'])
def test_an_outlook_file_is_read_as_one_whatever_its_name(text_of, monkeypatch, name):
    monkeypatch.setattr(content, 'extract_outlook_msg_text', lambda path: 'read as Outlook')
    assert text_of(OLE_MAGIC, name) == 'read as Outlook'


def test_an_internet_message_named_msg_is_read(text_of):
    message = build()
    message.set_content('Named wrongly')
    assert 'Named wrongly' in text_of(message, 'mail.msg')


@pytest.mark.parametrize('raw', [
    b'Subject: re' + b' ' * 900_000 + b'x\r\nFrom: a@example.com\r\n\r\nx',
    b'Subject: ' + b'=?' * 400_000 + b'\r\nFrom: a@example.com\r\n\r\nx',
    b'Subject: x\r\nFrom: ' + b'(' * 50_000 + b'\r\n\r\nx',
    b'Subject: x\r\nFrom: a@example.com\r\nTo: '
    + b', '.join(b'p%d@example.com' % index for index in range(20_000)) + b'\r\n\r\nx',
    b'Subject: x\r\nFrom: a@example.com\r\n' + b''.join(
        b'Content-Type: multipart/mixed; boundary=B%d\r\n\r\n--B%d\r\n' % (index, index) for index in range(300)
    ) + b'\r\nx',
], ids=['spaces', 'encoded-words', 'comments', 'recipients', 'nesting'])
def test_hostile_files_end_quickly(text_of, raw):
    started = time.monotonic()
    try:
        text_of(raw)
    except eml.EmailFileError:
        pass
    assert time.monotonic() - started < 20


# ---------------------------------------------------------------------------
# Upload wiring
# ---------------------------------------------------------------------------

def test_eml_is_accepted_wherever_msg_is():
    assert config.EMAIL_EXTENSIONS == {'msg', 'eml'}
    assert documents.allowed_file('Budget review.EML') and documents.allowed_file('a.msg')
    category = next(entry for entry in config.get_allowed_extension_categories() if entry['name'] == 'Email and diagrams')
    assert {'eml', 'msg'} <= set(category['extensions'])
    assert config.mimetypes.guess_type('a.eml')[0] == 'message/rfc822'
    assert {'.eml', '.msg'} <= NARRATIVE_SOURCE_EXTENSIONS

    accepted = re.search(r'CHAT_UPLOAD_ACCEPT = \[(.*?)\]', (
        ROOT / 'application' / 'v2_ui' / 'src' / 'lib' / 'chatUploads.ts').read_text(encoding='utf-8'), re.DOTALL)
    assert "'eml'" in accepted.group(1) and "'msg'" in accepted.group(1)
    route = (APP / 'route_frontend_chats.py').read_text(encoding='utf-8')
    assert 'elif file_ext_nodot in EMAIL_EXTENSIONS:' in route and 'except EmailFileError as e:' in route


@pytest.fixture
def process(monkeypatch, tmp_path):
    """Process one upload with the storage of chunks replaced."""
    saved = []
    monkeypatch.setattr(documents, 'get_settings', lambda: {})
    monkeypatch.setattr(documents, 'get_chunk_size_config', lambda settings: {'msg': {'value': 5, 'unit': 'words'}})
    monkeypatch.setattr(documents, 'save_chunks', lambda **chunk: saved.append(chunk))

    def run(data, name, **scope):
        path = tmp_path / name
        path.write_bytes(data)
        documents.process_msg('d1', 'u1', str(path), name, False, lambda **_: None, **scope)
        return saved
    return run


@pytest.mark.parametrize('scope', [{}, {'group_id': 'g1'}, {'public_workspace_id': 'p1'}])
def test_an_upload_becomes_chunks_of_the_email_size(process, scope):
    message = build()
    message.set_content(' '.join(f'word{index}' for index in range(12)))
    saved = process(message.as_bytes(), 'mail.eml', **scope)
    assert all(len(chunk['page_text_content'].split()) <= 5 and scope.items() <= chunk.items() for chunk in saved)
    joined = ' '.join(chunk['page_text_content'] for chunk in saved)
    assert joined.startswith('Subject: Budget review From: Ada Vale') and joined.endswith('word11')


def test_a_damaged_upload_fails_with_the_reason(process):
    with pytest.raises(Exception, match='not a readable email message'):
        process(b'\x00\x01', 'mail.eml')


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
