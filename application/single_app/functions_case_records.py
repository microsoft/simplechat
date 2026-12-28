# functions_case_records.py
"""The case record: a legal workspace's own copy of the conversations that use it.

A conversation that uses a legal workspace belongs to the case as well as to the person who had it.
The copy stays when that person removes the conversation from their own list. Having a copy shows
nobody anything: ``functions_case_reading`` decides what of it a reader gets.

``sync_case_record`` is the only writer of a copy. It does not hook the places that save or change messages,
because there are dozens and the next one would be missed. It reads back what was stored since the
last time, by Cosmos's own ``_ts`` and ``_etag``, so a mask, a retry or a withdrawn answer is picked
up whatever code wrote it. It can run twice, late, or at the same time as another one.

It runs when a turn ends, which only keeps the copy fresh, and again before anything relies on the
copy: a delete, and an archive package. A copy that fails never fails a turn, but a caller that relies
on it gets the exception and has to refuse.

Items, in the container ``case_conversation_records``:

- ``group:<id>|<conversation id>``: one partition for each case and conversation. ``record`` is the
  header, and every other item is one stored conversation, message or processing note, unchanged.
- ``conversation:<id>``: ``cases`` names the records a conversation is in, so a turn can find them
  with one read. Beside it is one item for each answer its member gave about combining a case with
  something else. An answer is only ever added, never changed.

The first partition also holds ``index``: which entries of the record the search index was given. It is
apart from the header because both are saved at the same time by different work.

``config`` is loaded inside functions, as in ``functions_workspace_conversation_usage``.
"""

import hashlib
import json
import logging
import time
from datetime import datetime, timedelta, timezone

from azure.core import MatchConditions
from azure.core.paging import ItemPaged
from azure.cosmos.exceptions import (
    CosmosAccessConditionFailedError, CosmosHttpResponseError, CosmosResourceExistsError, CosmosResourceNotFoundError,
)

from functions_appinsights import log_event
from functions_case_reading_policy import (
    SHARED_STORE, CaseConversation, SourcesAnswer, private_uses, start_is_known, used_scopes, writers_of,
)
from functions_case_record_policy import (
    belongs_to_record, case_records_enabled, holds_its_content, keeps_case_record, parse_time, turn_start,
)
from functions_group import find_group_by_id
from functions_legal_workspace_policy import is_legal_workspace, legal_since
from functions_settings import get_settings
from functions_workspace_archive_state import archive_unfinished
from functions_workspace_conversation_usage import (
    USAGE_KIND_COLLABORATION, USAGE_KIND_PERSONAL, usage_item_id, usage_scope_key,
)

CASE_RECORD_SCHEMA_VERSION = 1
HEADER_ID = 'record'
POINTER_ID = 'cases'
HEADER_TYPE = 'case_record'
POINTER_TYPE = 'case_record_pointer'
ANSWER_TYPE = 'case_sources_answer'
INDEX_STATE_ID = 'index'
INDEX_STATE_TYPE = 'case_record_index'
KIND_CONVERSATION = 'conversation'
KIND_MESSAGE = 'message'
KIND_THOUGHT = 'thought'
ITEM_TYPE = 'case_record_item'
# What a package says about each copy, beside the original.
_COPY_FIELDS = ('store', 'first_copied_at', 'first_sha256', 'copied_at', 'sha256', 'copies', 'other_scopes')

# Why a conversation's original has to stay.
STILL_HELD = 'held'
HAS_FILES = 'files'

# (name, conversation container, message container). The archived copies are not a source: they are
# made when a conversation is deleted, and by then the record already holds it.
STORES = (
    ('conversations', 'cosmos_conversations_container', 'cosmos_messages_container'),
    ('collaboration', 'cosmos_collaboration_conversations_container', 'cosmos_collaboration_messages_container'),
    ('group', 'cosmos_group_conversations_container', 'cosmos_group_messages_container'),
)
SOURCE_CONVERSATION_FIELDS = ('source_conversation_id', 'legacy_source_conversation_id')
_KEPT_KINDS = (USAGE_KIND_PERSONAL, USAGE_KIND_COLLABORATION)

# ``_ts`` counts whole seconds. Looking back a little and comparing ETags costs only a small read.
CHANGE_OVERLAP_SECONDS = 60
READ_BATCH = 50
WRITE_ATTEMPTS = 6
REQUEST_TOO_LARGE = 413
# A header that says nothing new is not saved again while it is this recent.
HEADER_REFRESH = timedelta(minutes=5)

PASS_STATE_ID = 'case_record_pass'
FULL_PASS_INTERVAL = timedelta(hours=24)
# Longer than this without a pass, and turns may have ended while nothing was recording them.
PASS_GAP_LIMIT = timedelta(hours=1)
PASS_OVERLAP = timedelta(minutes=10)


def _text(value):
    return str(value or '').strip()


def _now():
    return datetime.now(timezone.utc)


def _container(name='cosmos_case_conversation_records_container'):
    import config
    return getattr(config, name)


def record_key(group_id, conversation_id):
    return f"{usage_scope_key('group', group_id)}|{conversation_id}"


def pointer_key(conversation_id):
    return f'conversation:{conversation_id}'


class _Charge:
    """Adds up the request units of the calls it is given to."""

    def __init__(self):
        self.units = 0.0

    def __call__(self, headers, result=None):
        # The SDK also calls the hook when a query is set up, with the headers of an earlier call.
        if not isinstance(result, ItemPaged):
            self.units += float((headers or {}).get('x-ms-request-charge') or 0)


def _read(container, item_id, partition_key, charge):
    try:
        return dict(container.read_item(item=item_id, partition_key=partition_key, response_hook=charge))
    except CosmosResourceNotFoundError:
        return None


def _query(container, query, parameters, charge, partition_key=None):
    where = {'enable_cross_partition_query': True} if partition_key is None else {'partition_key': partition_key}
    return list(container.query_items(
        query=query, parameters=[{'name': name, 'value': value} for name, value in parameters.items()],
        response_hook=charge, **where,
    ))


def _in_batches(values):
    values = list(values)
    return (values[start:start + READ_BATCH] for start in range(0, len(values), READ_BATCH))


# ---------------------------------------------------------------------------
# Finding what to copy
# ---------------------------------------------------------------------------

def _conversation_ids(conversation_id, charge):
    """The id a conversation is listed under in the usage index, and its own.

    A shared conversation runs its AI turns in a hidden conversation, and a turn knows only that one.
    """
    conversation = _read(_container('cosmos_conversations_container'), conversation_id, conversation_id, charge)
    shared_id = _text((conversation or {}).get('collaboration_conversation_id'))
    return list(dict.fromkeys(entry for entry in (shared_id, conversation_id) if entry))


def _usage_rows(conversation_ids, charge):
    """Every workspace these conversations used, one row each."""
    return _query(
        _container('cosmos_workspace_conversation_usage_container'),
        'SELECT c.scope_type, c.scope_id, c.conversation_id, c.conversation_kind, c.first_used_at, '
        'c.backfilled, c.documents FROM c WHERE ARRAY_CONTAINS(@conversation_ids, c.conversation_id)',
        {'@conversation_ids': list(conversation_ids)}, charge,
    )


def _live_conversations(conversation_id, charge):
    """``{store key: stored conversation}`` for every place this conversation is stored now."""
    found = {}
    for name, conversations, _messages in STORES:
        conversation = _read(_container(conversations), conversation_id, conversation_id, charge)
        if conversation is not None:
            found[f'{name}:{conversation_id}'] = conversation
    sources = {
        _text(conversation.get(field)) for conversation in found.values() for field in SOURCE_CONVERSATION_FIELDS
    } - {'', conversation_id}
    for source_id in sorted(sources):
        source = _read(_container('cosmos_conversations_container'), source_id, source_id, charge)
        if source is not None:
            found[f'conversations:{source_id}'] = source
    return found


def _messages_of(store_key):
    name, conversation_id = store_key.split(':', 1)
    return next(_container(messages) for store, _conversations, messages in STORES if store == name), conversation_id


def _message_times(store_key, charge):
    container, conversation_id = _messages_of(store_key)
    return _query(
        container,
        'SELECT c.id, c.role, c.timestamp, {"is_generated_chat_artifact": c.metadata.is_generated_chat_artifact, '
        '"is_user_upload": c.metadata.is_user_upload, "source_message_id": c.metadata.source_message_id} AS metadata '
        'FROM c WHERE c.conversation_id = @conversation_id',
        {'@conversation_id': conversation_id}, charge, conversation_id,
    )


def _first_cited_at(store_keys, group_id, usage, charge):
    """When an answer first cited the group's documents, from the answers themselves."""
    documents = [_text(entry.get('document_id')) for entry in usage.get('documents') or []]
    times = []
    for store_key in store_keys:
        container, conversation_id = _messages_of(store_key)
        times.extend(parse_time(row.get('timestamp')) for row in _query(
            container,
            'SELECT c.timestamp FROM c WHERE c.conversation_id = @conversation_id AND EXISTS('
            'SELECT VALUE citation FROM citation IN c.hybrid_citations WHERE citation.group_id = @group_id '
            'OR ARRAY_CONTAINS(@documents, citation.document_id))',
            {'@conversation_id': conversation_id, '@group_id': group_id, '@documents': documents},
            charge, conversation_id,
        ))
    return min((entry for entry in times if entry), default=None)


def _first_turn_at(store_keys, used_at, charge):
    """When the turn that was running at ``used_at`` began."""
    messages = {store_key: _message_times(store_key, charge) for store_key in store_keys}
    # In a shared conversation other people can write while an answer is being made, so the question
    # is looked for in the hidden conversation, which holds only the turns the AI answered.
    hidden = [key for key in store_keys if key.startswith('conversations:')]
    started = [entry for key in hidden or store_keys if (entry := turn_start(messages[key], used_at))]
    if not started:
        return None
    start = max(started)
    turn_ids = {
        row['id'] for key in hidden for row in messages[key]
        if (sent := parse_time(row.get('timestamp'))) and start <= sent <= used_at
    }
    # The copy of the question that people see was written a moment before the hidden one.
    seen = [
        sent for key in store_keys if key not in hidden for row in messages[key]
        if (row.get('metadata') or {}).get('source_message_id') in turn_ids
        and (sent := parse_time(row.get('timestamp')))
    ]
    return min([start, *seen])


def _record_start(group, usage, store_keys, charge):
    """Return ``(since, complete)`` for a new record, or ``None`` when its start can't be told.

    ``complete`` is whether the record will hold everything since the conversation first used the
    case. A row added from saved history has only a rough date. It would take in what was said before
    the case was used, so the start comes from the first answer that cites the case.
    """
    became_legal = parse_time(legal_since(group))
    from_history = usage.get('backfilled') is True
    used_at = (
        _first_cited_at(store_keys, group['id'], usage, charge) if from_history
        else parse_time(usage.get('first_used_at'))
    )
    if used_at is None:
        return None
    started = _first_turn_at(store_keys, used_at, charge)
    if started is None:
        return None
    return max(became_legal, started), not from_history and started >= became_legal


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------

class _Record:
    """One case's copy of one conversation, while it is being brought up to date."""

    def __init__(self, header, charge):
        self.header, self.charge = header, charge
        self.key = header['record_key']
        self.copied = 0
        self.too_large = set(header['too_large'])

    def save(self, item_id, fields, source, *, is_new=False):
        """Copy one item. One that is too large for Cosmos is noted: trying again can't help, and it
        must not stop what comes after it from being copied."""
        try:
            self.copied += self._write(item_id, fields, source, is_new)
            self.too_large.discard(item_id)
        except CosmosHttpResponseError as error:
            if error.status_code != REQUEST_TOO_LARGE:
                raise
            self.too_large.add(item_id)
            _log_failure(
                'too_large', error, group_id=self.header['group_id'], conversation_id=self.header['conversation_id'],
            )

    def _write(self, item_id, fields, source, is_new):
        """Store the item as it is now. An older read never replaces a newer one.

        The time and hash of the first copy stay, so a later change to the original can be seen.
        """
        container, digest, now = _container(), _content_hash(source), _now().isoformat()
        existing = None if is_new else _read(container, item_id, self.key, self.charge)
        for _attempt in range(WRITE_ATTEMPTS):
            if existing is not None and (
                existing.get('source_etag') == source.get('_etag')
                or int(existing.get('source_ts') or 0) > int(source.get('_ts') or 0)
            ):
                return False
            first = existing or {'first_copied_at': now, 'first_sha256': digest, 'copies': 0}
            body = {
                **fields,
                # What the conversation had used by the first copy. Later use says nothing about it.
                **({'other_scopes': first['other_scopes']} if 'other_scopes' in first else {}),
                'id': item_id, 'record_key': self.key, 'type': ITEM_TYPE,
                'schema_version': CASE_RECORD_SCHEMA_VERSION, 'scope_key': self.header['scope_key'],
                'conversation_id': self.header['conversation_id'],
                'first_copied_at': first['first_copied_at'], 'first_sha256': first['first_sha256'],
                'copies': first['copies'] + 1, 'copied_at': now, 'sha256': digest,
                'source_etag': source.get('_etag'), 'source_ts': source.get('_ts'),
                fields['kind']: _stored_fields(source),
            }
            try:
                if existing is None:
                    container.create_item(body=body, response_hook=self.charge)
                else:
                    container.replace_item(
                        item=item_id, body=body, etag=existing['_etag'],
                        match_condition=MatchConditions.IfNotModified, response_hook=self.charge,
                    )
                return True
            except (CosmosAccessConditionFailedError, CosmosResourceExistsError):
                existing = _read(container, item_id, self.key, self.charge)
        raise CosmosAccessConditionFailedError(message='A case record item kept changing.')


def _stored_fields(source):
    return {name: value for name, value in source.items() if not name.startswith('_')}


def _content_hash(source):
    return hashlib.sha256(json.dumps(
        _stored_fields(source), sort_keys=True, separators=(',', ':'), ensure_ascii=False, default=str,
    ).encode('utf-8')).hexdigest()


def _save_pointer(conversation_id, group_id, record_conversation_id, charge):
    container, key = _container(), pointer_key(conversation_id)
    entry = {'group_id': group_id, 'conversation_id': record_conversation_id}
    for _attempt in range(WRITE_ATTEMPTS):
        existing = _read(container, POINTER_ID, key, charge)
        if existing is not None and entry in existing['records']:
            return
        try:
            if existing is None:
                container.create_item(body={
                    'id': POINTER_ID, 'record_key': key, 'type': POINTER_TYPE,
                    'schema_version': CASE_RECORD_SCHEMA_VERSION, 'records': [entry],
                }, response_hook=charge)
            else:
                container.replace_item(
                    item=POINTER_ID, body={**existing, 'records': [*existing['records'], entry]},
                    etag=existing['_etag'], match_condition=MatchConditions.IfNotModified, response_hook=charge,
                )
            return
        except (CosmosAccessConditionFailedError, CosmosResourceExistsError):
            continue
    raise CosmosAccessConditionFailedError(message='A case record pointer kept changing.')


def _save_header(header, charge):
    """Save the header. If another sync saved it first, keep the progress of both."""
    container = _container()
    for _attempt in range(WRITE_ATTEMPTS):
        try:
            if '_etag' not in header:
                return dict(container.create_item(body=header, response_hook=charge))
            return dict(container.replace_item(
                item=HEADER_ID, body=header, etag=header['_etag'],
                match_condition=MatchConditions.IfNotModified, response_hook=charge,
            ))
        except (CosmosAccessConditionFailedError, CosmosResourceExistsError):
            other = _read(container, HEADER_ID, header['record_key'], charge)
            header = {
                **header, '_etag': other['_etag'],
                'since': other['since'], 'complete_from_first_use': other['complete_from_first_use'],
                'created_at': other['created_at'],
                'stores': {
                    name: {'through_ts': max(
                        (part.get(name) or {}).get('through_ts', 0) for part in (other['stores'], header['stores'])
                    )} for name in {**other['stores'], **header['stores']}
                },
                'pointers': sorted({*other['pointers'], *header['pointers']}),
                'too_large': sorted({*other['too_large'], *header['too_large']}),
            }
    raise CosmosAccessConditionFailedError(message='A case record header kept changing.')


def _message_item_id(store_key, message_id):
    return f'{KIND_MESSAGE}|{store_key}|{message_id}'


def _changed_messages(store_key, through_ts, record, since):
    """Return ``([(message id, is new)], newest _ts)`` of what the record doesn't hold as it is now."""
    container, conversation_id = _messages_of(store_key)
    recent = _query(
        container,
        'SELECT c.id, c.timestamp, c._ts, c._etag FROM c WHERE c.conversation_id = @conversation_id AND c._ts >= @since',
        {'@conversation_id': conversation_id, '@since': max(0, through_ts - CHANGE_OVERLAP_SECONDS)},
        record.charge, conversation_id,
    )
    newest = max([through_ts, *(int(row['_ts']) for row in recent)])
    wanted = {row['id']: row['_etag'] for row in recent if belongs_to_record(row, since)}
    held = {}
    for batch in _in_batches(wanted):
        held.update({row['message_id']: row.get('source_etag') for row in _query(
            _container(),
            'SELECT c.message_id, c.source_etag FROM c WHERE c.record_key = @record_key AND ARRAY_CONTAINS(@ids, c.id)',
            {'@record_key': record.key, '@ids': [_message_item_id(store_key, message_id) for message_id in batch]},
            record.charge, record.key,
        )})
    return [
        (message_id, message_id not in held) for message_id, etag in wanted.items() if held.get(message_id) != etag
    ], newest


def _read_messages(store_key, message_ids, charge):
    container, conversation_id = _messages_of(store_key)
    for batch in _in_batches(message_ids):
        yield from _query(
            container,
            'SELECT * FROM c WHERE c.conversation_id = @conversation_id AND ARRAY_CONTAINS(@ids, c.id)',
            {'@conversation_id': conversation_id, '@ids': batch}, charge, conversation_id,
        )


def _copy_thoughts(record, message_ids):
    """Copy the processing notes of these messages. Only answers have any."""
    for batch in _in_batches(message_ids):
        for thought in _query(
            _container('cosmos_thoughts_container'),
            'SELECT * FROM c WHERE ARRAY_CONTAINS(@conversation_ids, c.conversation_id) '
            'AND ARRAY_CONTAINS(@message_ids, c.message_id)',
            {'@conversation_ids': record.header['pointers'], '@message_ids': batch}, record.charge,
        ):
            record.save(
                f"{KIND_THOUGHT}|{thought['id']}",
                {'kind': KIND_THOUGHT, 'message_id': thought.get('message_id')}, thought,
            )


def _used_scopes(rows, conversations, group_id):
    """Everything but this case the conversation has drawn on so far: other groups and people's own."""
    used = {(_text(row.get('scope_type')), _text(row.get('scope_id'))) for row in rows}
    for conversation in conversations.values():
        used.update(
            (_text(entry.get('scope')), _text(entry.get('id')))
            for entry in conversation.get('locked_contexts') or [] if isinstance(entry, dict)
        )
    # Public workspaces are open to everyone, so using one mixes nothing in.
    return [
        {'scope_type': scope_type, 'scope_id': scope_id} for scope_type, scope_id in sorted(used)
        if scope_type in ('personal', 'group') and scope_id and (scope_type, scope_id) != ('group', group_id)
    ]


def _shown_store(store_keys, conversation_id):
    """The store people see: a shared conversation itself, not the hidden one behind it."""
    shared = f'{SHARED_STORE}:{conversation_id}'
    if shared in store_keys:
        return shared
    return next((store_key for store_key in store_keys if store_key.split(':', 1)[1] == conversation_id), '')


def _earlier_facts(group, conversation_id, conversations, since, charge):
    """What the conversation was before its record began, worked out once from the original.

    None of that is copied, but whether a kept turn may be read depends on it: when the conversation
    began, who wrote in it, and whether something private had been used.
    """
    earlier, first, times = {}, {}, []
    for store_key in conversations:
        rows = _message_times(store_key, charge)
        timed = [(sent, row['id']) for row in rows if (sent := parse_time(row.get('timestamp')))]
        times.extend(sent for sent, _message_id in timed)
        wanted = {row['id'] for row in rows if not belongs_to_record(row, since)}
        first_id = min(timed)[1] if timed else None
        found = {message['id']: message for message in _read_messages(
            store_key, wanted | ({first_id} if first_id else set()), charge,
        )}
        earlier[store_key] = [found[message_id] for message_id in sorted(wanted & set(found))]
        first[store_key] = [found[first_id]] if first_id in found else []
    shown_store = _shown_store(list(conversations), conversation_id)
    shown = conversations.get(shown_store) or {}
    uses = private_uses(earlier, shown_store, group['id'], _text(shown.get('user_id')))
    return {
        'started_at': min(times).isoformat() if times else None,
        'start_known': all(start_is_known(messages) for messages in first.values() if messages) and any(first.values()),
        'writers': writers_of(
            earlier.get(shown_store) or [], shared=shown_store.startswith(f'{SHARED_STORE}:'),
            owner_user_id=_text(shown.get('user_id')),
        ),
        'used_other_sources': bool(uses),
        # Which ones, or None when one of them can't be named.
        'other_sources': used_scopes(uses),
    }


def _new_header(group, conversation_id, usage, conversations, charge):
    if usage is None or usage.get('conversation_kind') not in _KEPT_KINDS or not conversations:
        return None
    start = _record_start(group, usage, list(conversations), charge)
    if start is None:
        return None
    return {
        'id': HEADER_ID, 'record_key': record_key(group['id'], conversation_id), 'type': HEADER_TYPE,
        'schema_version': CASE_RECORD_SCHEMA_VERSION, 'scope_key': usage_scope_key('group', group['id']),
        'group_id': group['id'], 'conversation_id': conversation_id,
        'conversation_kind': usage['conversation_kind'],
        'since': start[0].isoformat(), 'complete_from_first_use': start[1],
        'stores': {}, 'too_large': [], 'pointers': [], 'created_at': _now().isoformat(),
    }


def _sync(group, conversation_id, usage, rows, charge):
    """Return ``(header, items copied)``, or ``None`` when there is nothing this case may keep."""
    started_at = _now().isoformat()
    conversations = _live_conversations(conversation_id, charge)
    header = _read(_container(), HEADER_ID, record_key(group['id'], conversation_id), charge) \
        or _new_header(group, conversation_id, usage, conversations, charge)
    if header is None:
        return None
    if not conversations:
        # The conversation is gone, so there is nothing to compare with. What the header says about a
        # copy that failed stays true.
        return header, 0
    before = json.dumps(
        [header['stores'], header['pointers'], header['too_large'], header.get('earlier')], sort_keys=True,
    )
    record, since = _Record(header, charge), parse_time(header['since'])

    if 'earlier' not in header:
        header['earlier'] = _earlier_facts(group, conversation_id, conversations, since, charge)

    # Written first, so a turn can always find a record that exists.
    stored_ids = {conversation_id, *(name.split(':', 1)[1] for name in conversations)}
    for stored_id in sorted(stored_ids - set(header['pointers'])):
        _save_pointer(stored_id, group['id'], conversation_id, charge)
        header['pointers'] = [*header['pointers'], stored_id]

    other_scopes = None
    for store_key, conversation in conversations.items():
        through_ts = int((header['stores'].get(store_key) or {}).get('through_ts') or 0)
        changed, newest = _changed_messages(store_key, through_ts, record, since)
        if changed and other_scopes is None:
            rows = _usage_rows(header['pointers'], charge) if rows is None else rows
            other_scopes = _used_scopes(rows, conversations, group['id'])
        is_new = dict(changed)
        # Before the messages: a message that is held is not looked at again, so its notes must be too.
        _copy_thoughts(record, is_new)
        for message in _read_messages(store_key, is_new, charge):
            record.save(_message_item_id(store_key, message['id']), {
                'kind': KIND_MESSAGE, 'store': store_key, 'message_id': message['id'], 'role': message.get('role'),
                'message_timestamp': message.get('timestamp'), 'other_scopes': other_scopes,
            }, message, is_new=is_new[message['id']])
        record.save(f'{KIND_CONVERSATION}|{store_key}', {'kind': KIND_CONVERSATION, 'store': store_key}, conversation)
        header['stores'] = {**header['stores'], store_key: {'through_ts': newest}}

    shown = conversations.get(_shown_store(list(conversations), conversation_id)) or next(iter(conversations.values()), {})
    header.update({
        'owner_user_id': _text(shown.get('created_by_user_id') or shown.get('user_id')) or header.get('owner_user_id', ''),
        'title': _text(shown.get('title')) or header.get('title', ''),
        'too_large': sorted(record.too_large),
    })
    sync = header.get('sync') or {}
    unchanged = not record.copied and before == json.dumps(
        [header['stores'], header['pointers'], header['too_large'], header.get('earlier')], sort_keys=True,
    )
    recent = _text(sync.get('synced_at')) > (_now() - HEADER_REFRESH).isoformat()
    if not (unchanged and recent and sync.get('pending') is False):
        # Last, so the header never claims a message that was not written.
        header['sync'] = {'synced_at': started_at, 'pending': False, 'attempts': 0, 'last_error': ''}
        header = _save_header(header, charge)
    return header, record.copied


def sync_case_record(group, conversation_id, *, usage=None, rows=None):
    """Bring one case's copy of a conversation up to date and return its header.

    Returns ``None`` when the group keeps no record of it. Raises when the copy can't be completed: a
    caller that is about to rely on the record has to refuse then.
    """
    if not keeps_case_record(group, get_settings()):
        return None
    charge, started = _Charge(), time.monotonic()
    if usage is None:
        usage = _read(
            _container('cosmos_workspace_conversation_usage_container'),
            usage_item_id('group', group['id'], conversation_id), usage_scope_key('group', group['id']), charge,
        )
    result = _sync(group, conversation_id, usage, rows, charge)
    if result is None:
        return None
    header, copied = result
    if copied:
        log_event(
            '[CASE_RECORD] A conversation was copied to its case record.',
            extra={
                'group_id': group['id'], 'conversation_id': conversation_id, 'copied': copied,
                'request_units': round(charge.units, 1), 'elapsed_ms': round((time.monotonic() - started) * 1000),
            },
            level=logging.INFO,
        )
    return header


# ---------------------------------------------------------------------------
# When a turn ends
# ---------------------------------------------------------------------------

def _log_failure(stage, error, **fields):
    log_event(
        '[CASE_RECORD] A conversation could not be copied to its case record.',
        extra={'stage': stage, 'error_type': type(error).__name__, **fields},
        level=logging.WARNING, exceptionTraceback=True,
    )


def _mark_pending(group_id, conversation_id, error):
    """Note on an existing record that a copy failed, for the background pass. Never raises."""
    try:
        container, key = _container(), record_key(group_id, conversation_id)
        header = _read(container, HEADER_ID, key, None)
        if header is None:
            return
        container.patch_item(item=HEADER_ID, partition_key=key, patch_operations=[{
            'op': 'set', 'path': '/sync', 'value': {
                **(header.get('sync') or {}), 'pending': True, 'last_error': type(error).__name__,
                'attempts': int((header.get('sync') or {}).get('attempts') or 0) + 1,
                'failed_at': _now().isoformat(),
            },
        }])
    except Exception as failure:
        _log_failure('mark_pending', failure, group_id=group_id, conversation_id=conversation_id)


def keep_turn(conversation_id, *, used_workspace=False):
    """Copy a turn that just ended to every case the conversation is part of. Never raises.

    ``used_workspace`` is whether the turn drew on any group's documents. A turn that did not can
    still belong to a case, because an earlier one did.
    """
    conversation_id = _text(conversation_id)
    try:
        if not conversation_id or not case_records_enabled(get_settings()):
            return 0
        charge = _Charge()
        if not used_workspace and _read(_container(), POINTER_ID, pointer_key(conversation_id), charge) is None:
            return 0
        rows = _usage_rows(_conversation_ids(conversation_id, charge), charge)
    except Exception as error:
        _log_failure('find_cases', error, conversation_id=conversation_id)
        return 0
    kept, groups = 0, {}
    for row in rows:
        group_id, listed_id = _text(row.get('scope_id')), _text(row.get('conversation_id'))
        if row.get('scope_type') != 'group':
            continue
        try:
            if group_id not in groups:
                groups[group_id] = find_group_by_id(group_id)
            if sync_case_record(groups[group_id], listed_id, usage=row, rows=rows) is not None:
                kept += 1
        except Exception as error:
            _log_failure('turn', error, group_id=group_id, conversation_id=listed_id)
            _mark_pending(group_id, listed_id, error)
    return kept


def keep_collected_turn(collector):
    """``keep_turn`` for a run that collected its own document use."""
    return keep_turn(collector.conversation_id, used_workspace=bool(collector.group_ids))


def register_case_record_keeping(app):
    """Copy a chat turn to its cases when the app context it ran in closes.

    Register this before ``register_workspace_usage_recording``: Flask runs these functions last
    registered first, and the usage index has to be written before a turn's cases can be found in it.
    """
    @app.teardown_appcontext
    def keep_ended_turn(_error):
        from flask import g
        conversation_id = getattr(g, 'conversation_id', None)
        if conversation_id:
            keep_turn(conversation_id, used_workspace=bool(getattr(g, 'workspace_usage_groups', None)))


# ---------------------------------------------------------------------------
# What a record lacks
# ---------------------------------------------------------------------------

def record_is_complete(header, usage):
    """Whether the record holds everything since the conversation first used the case.

    ``usage`` is its row in the usage index. A row to which saved history was added shows use from
    before the record began. The conversation may be gone, so a copy that failed can't be made up for.
    """
    synced_at, used_at = parse_time(header['sync'].get('synced_at')), parse_time(usage.get('last_used_at'))
    return (
        header['complete_from_first_use'] is True and not header['too_large'] and header['sync'].get('pending') is False
        and usage.get('backfilled') is not True and bool(synced_at and used_at) and used_at <= synced_at
    )


# ---------------------------------------------------------------------------
# Whether a person may remove the conversation from their own list
# ---------------------------------------------------------------------------

def _has_content_elsewhere(conversation_ids, charge):
    """Whether deleting these conversations would destroy something a record can't hold yet."""
    for conversation_id in conversation_ids:
        for store_key, conversation in _live_conversations(conversation_id, charge).items():
            if conversation.get('m365_working_memory'):
                return True
            container, stored_id = _messages_of(store_key)
            # Every message, those from before the case included: one delete removes them all.
            if any(not holds_its_content(message) for message in _query(
                container,
                'SELECT c.id, c.role, c.file_content_source, c.blob_path, c.workspace_document_id, c.artifact_kind, '
                'LEFT(c.content, 5) AS content, LEFT(c.file_content, 1) AS file_content, '
                '{"workspace_attachment": IS_DEFINED(c.metadata.workspace_attachment), '
                '"image_revisions": IS_DEFINED(c.metadata.image_revisions), '
                '"saved_analysis": c.metadata.saved_analysis != null, '
                '"saved_analyses": ARRAY_LENGTH(c.metadata.saved_analyses) > 0, '
                '"analysis_attempt_message_id": c.metadata.analysis_attempt_message_id} AS metadata '
                'FROM c WHERE c.conversation_id = @conversation_id',
                {'@conversation_id': stored_id}, charge, stored_id,
            )):
                return True
    return False


def why_cases_still_need(conversation_ids, held_group_ids, named_group_ids):
    """Why the original of a held conversation has to stay, or ``''`` when every case has it all.

    ``named_group_ids`` are the held groups the conversation itself names. Each group whose hold
    covers it has to be a legal workspace whose record of it is complete as of now. Raises when that
    can't be checked.
    """
    settings = get_settings()
    if not case_records_enabled(settings):
        return STILL_HELD
    charge = _Charge()
    rows = _usage_rows(conversation_ids, charge)
    held_rows = [row for row in rows if row.get('scope_type') == 'group' and row.get('scope_id') in held_group_ids]
    listed = {row['scope_id'] for row in held_rows}
    # A hold can cover a conversation the index doesn't list. There is no record of that one.
    if not listed or set(named_group_ids) - listed:
        return STILL_HELD
    groups = {group_id: find_group_by_id(group_id) for group_id in listed}
    # While a package is built, everything stays where the package expects it.
    if any(archive_unfinished(group) or not keeps_case_record(group, settings) for group in groups.values()):
        return STILL_HELD
    if _has_content_elsewhere(conversation_ids, charge):
        return HAS_FILES
    for row in held_rows:
        header = sync_case_record(groups[row['scope_id']], row['conversation_id'], usage=row, rows=rows)
        if header is None or not record_is_complete(header, row):
            return STILL_HELD
    return ''


# ---------------------------------------------------------------------------
# For an archive package
# ---------------------------------------------------------------------------

def read_case_record(group, conversation_id, usage):
    """The header of a case's copy, brought up to date, or ``None`` when the group has none.

    Raises when the copy can't be brought up to date while the conversation still exists. A record
    made before copying was turned off is still the case's.
    """
    if not is_legal_workspace(group):
        return None
    return sync_case_record(group, conversation_id, usage=usage) or _read(
        _container(), HEADER_ID, record_key(group['id'], conversation_id), None,
    )


def iter_case_record(header, kind):
    """The stored originals of one kind, each with ``case_record``: when it was copied and its hashes."""
    for item in _container().query_items(
        query='SELECT * FROM c WHERE c.record_key = @record_key AND c.kind = @kind',
        parameters=[{'name': '@record_key', 'value': header['record_key']}, {'name': '@kind', 'value': kind}],
        partition_key=header['record_key'],
    ):
        yield {
            **item[kind], '_ts': item.get('source_ts'),
            'case_record': {name: item[name] for name in _COPY_FIELDS if name in item},
        }


def load_case_conversation(group, conversation_id, usage):
    """Everything a decision about reading needs, from the case's own copy, or ``None`` without one.

    The copy is brought up to date first, so a mask or a withdrawn answer counts. Raises when it can't
    be. The originals are never returned.
    """
    header = sync_case_record(group, conversation_id, usage=usage)
    if header is None:
        return None
    conversations = list(iter_case_record(header, KIND_CONVERSATION))
    stores = {conversation['case_record']['store']: [] for conversation in conversations}
    for message in iter_case_record(header, KIND_MESSAGE):
        stores.setdefault(message['case_record']['store'], []).append(message)
    shown_store = _shown_store(list(stores), conversation_id)
    shown = next((entry for entry in conversations if entry['case_record']['store'] == shown_store), {})
    return CaseConversation(
        group_id=group['id'], legal_since=parse_time(legal_since(group)), since=parse_time(header['since']),
        earlier=header.get('earlier'), shown_store=shown_store,
        owner_user_id=_text(shown.get('created_by_user_id') or shown.get('user_id')), stores=stores,
        conversations=conversations, usage_rows=_usage_rows(header['pointers'], None),
        complete=not header['too_large'] and (header.get('sync') or {}).get('pending') is False,
        answers=read_sources_answers(conversation_id),
    )


# ---------------------------------------------------------------------------
# What a member answered about combining a case with something else
# ---------------------------------------------------------------------------

def save_sources_answer(conversation_id, user_id, *, agreed, group_ids, scopes):
    """Store one answer. The same answer given again keeps the time of the first one."""
    said = {
        'user_id': user_id, 'agreed': agreed is True, 'group_ids': sorted(group_ids),
        'scopes': [{'scope_type': scope_type, 'scope_id': scope_id} for scope_type, scope_id in sorted(scopes)],
    }
    try:
        _container().create_item(body={
            'id': f'answer|{_content_hash(said)}', 'record_key': pointer_key(conversation_id), 'type': ANSWER_TYPE,
            'schema_version': CASE_RECORD_SCHEMA_VERSION, 'conversation_id': conversation_id, **said,
            'answered_at': _now().isoformat(),
        })
    except CosmosResourceExistsError:
        return


def read_sources_answers(conversation_id):
    """Every answer given in a conversation, oldest first."""
    rows = _query(
        _container(),
        'SELECT c.user_id, c.agreed, c.group_ids, c.scopes, c.answered_at FROM c '
        'WHERE c.record_key = @record_key AND c.type = @type',
        {'@record_key': pointer_key(conversation_id), '@type': ANSWER_TYPE}, None, pointer_key(conversation_id),
    )
    return [
        SourcesAnswer(
            user_id=row['user_id'], answered_at=parse_time(row['answered_at']), agreed=row['agreed'] is True,
            group_ids=frozenset(row['group_ids']),
            scopes=frozenset((scope['scope_type'], scope['scope_id']) for scope in row['scopes']),
        ) for row in sorted(rows, key=lambda row: row['answered_at'])
    ]


# ---------------------------------------------------------------------------
# What the search index was given
# ---------------------------------------------------------------------------

def read_index_state(group_id, conversation_id):
    """What was noted about this conversation's entries, or a new note that says there are none."""
    key = record_key(group_id, conversation_id)
    return _read(_container(), INDEX_STATE_ID, key, None) or {
        'id': INDEX_STATE_ID, 'record_key': key, 'type': INDEX_STATE_TYPE, 'schema_version': CASE_RECORD_SCHEMA_VERSION,
        'scope_key': usage_scope_key('group', group_id), 'conversation_id': conversation_id, 'entries': {},
    }


def save_index_state(state):
    """Save the note and return it. Raises when someone else saved it since it was read."""
    if '_etag' not in state:
        return dict(_container().create_item(body=state))
    return dict(_container().replace_item(
        item=INDEX_STATE_ID, body=state, etag=state['_etag'], match_condition=MatchConditions.IfNotModified,
    ))


def list_index_progress(group_id):
    """``[(usage row, header, index note)]`` for every record of a case. The last two can be ``None``."""
    scope_key = usage_scope_key('group', group_id)
    held = {HEADER_TYPE: {}, INDEX_STATE_TYPE: {}}
    for item_type, found in held.items():
        for row in _query(
            _container(),
            'SELECT c.conversation_id, c.stores, c.finished, c.generation, c.indexed_at, c.indexed_stores FROM c '
            'WHERE c.scope_key = @scope_key AND c.type = @type',
            {'@scope_key': scope_key, '@type': item_type}, None,
        ):
            found[row['conversation_id']] = row
    rows = _query(
        _container('cosmos_workspace_conversation_usage_container'),
        'SELECT c.conversation_id, c.conversation_kind, c.last_used_at FROM c WHERE c.scope_key = @scope_key',
        {'@scope_key': scope_key}, None, scope_key,
    )
    return [
        (row, held[HEADER_TYPE].get(row['conversation_id']), held[INDEX_STATE_TYPE].get(row['conversation_id']))
        for row in rows if row.get('conversation_kind') in _KEPT_KINDS
    ]


# ---------------------------------------------------------------------------
# Background pass
# ---------------------------------------------------------------------------

def _read_pass_state():
    return _read(_container('cosmos_settings_container'), PASS_STATE_ID, PASS_STATE_ID, None) or {}


def list_legal_groups():
    """Every legal workspace, as stored."""
    # Imported by name, not through _container, so the check on writes to groups can see it.
    from config import cosmos_groups_container
    return _query(cosmos_groups_container, "SELECT * FROM c WHERE c.workspace_type = 'legal'", {}, None)


def _due_conversations(group, since):
    """Usage rows of one case whose record is missing, behind, or waiting for another try."""
    scope_key = usage_scope_key('group', group['id'])
    headers = {
        row['conversation_id']: row.get('sync') or {} for row in _query(
            _container(), 'SELECT c.conversation_id, c.sync FROM c WHERE c.scope_key = @scope_key AND c.type = @type',
            {'@scope_key': scope_key, '@type': HEADER_TYPE}, None,
        )
    }
    for row in _query(
        _container('cosmos_workspace_conversation_usage_container'),
        'SELECT c.scope_type, c.scope_id, c.conversation_id, c.conversation_kind, c.first_used_at, '
        'c.last_used_at, c.backfilled, c.documents FROM c WHERE c.scope_key = @scope_key',
        {'@scope_key': scope_key}, None, scope_key,
    ):
        sync, used_at = headers.get(row['conversation_id']), _text(row.get('last_used_at'))
        if row.get('conversation_kind') not in _KEPT_KINDS:
            continue
        if sync is None:
            due = used_at >= since
        elif sync.get('pending'):
            wait = timedelta(minutes=min(5 * 2 ** min(int(sync.get('attempts') or 0), 10), 24 * 60))
            due = _text(sync.get('failed_at')) <= (_now() - wait).isoformat()
        else:
            due = used_at > _text(sync.get('synced_at'))
        if due:
            yield row


def run_case_record_pass_once(budget_seconds=240):
    """Copy what the end of a turn missed. Returns whether more is waiting.

    Most passes look only at recent use. Once a day, and after a gap, every conversation of every
    case is checked, which is also how a workspace that existed before the setting gets its records.
    """
    if not case_records_enabled(get_settings()):
        return False
    state, started = _read_pass_state(), _now()
    last_pass, last_full = parse_time(state.get('last_pass_at')), parse_time(state.get('last_full_at'))
    full = last_pass is None or last_full is None or started - last_pass > PASS_GAP_LIMIT \
        or started - last_full > FULL_PASS_INTERVAL
    since = '' if full else (last_pass - PASS_OVERLAP).isoformat()
    deadline, copied, failed = time.monotonic() + budget_seconds, 0, 0
    for group in list_legal_groups():
        if not keeps_case_record(group, get_settings()):
            continue
        for row in _due_conversations(group, since):
            if time.monotonic() >= deadline:
                # The next pass starts over and skips what this one finished.
                return True
            try:
                copied += sync_case_record(group, row['conversation_id'], usage=row) is not None
            except Exception as error:
                failed += 1
                _log_failure('pass', error, group_id=group['id'], conversation_id=row['conversation_id'])
                _mark_pending(group['id'], row['conversation_id'], error)
    _container('cosmos_settings_container').upsert_item({
        'id': PASS_STATE_ID, 'type': PASS_STATE_ID, 'last_pass_at': started.isoformat(),
        'last_full_at': started.isoformat() if full else state['last_full_at'],
    })
    if copied or failed:
        log_event(
            '[CASE_RECORD] A background pass finished.',
            extra={'full': full, 'copied': copied, 'failed': failed}, level=logging.INFO,
        )
    return False
