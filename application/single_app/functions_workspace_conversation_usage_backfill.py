# functions_workspace_conversation_usage_backfill.py
"""Add conversations the live recorder did not see to the workspace conversation usage index.

The first pass reads every saved conversation, the archived copies, and the activity log's
deletion entries, so history from before the index was turned on is listed too. After that, a
daily pass reads only what changed since the previous pass started. It picks up use that was not
recorded, renamed conversations, and deletions made while the index was off.

Only evidence that documents were returned counts: a conversation's document tags and its saved
source references. ``context`` and ``locked_contexts`` are not evidence, because a group agent
puts its group there without any of the group's documents being used.

Both passes work in pages and save their place after each one, so a restart carries on. Running
one again changes nothing that is already right.
"""

import logging
import time
from datetime import datetime, timedelta, timezone

from functions_workspace_conversation_usage import (
    MAX_DOCUMENTS_PER_ITEM,
    USAGE_INDEX_ENABLED_SETTING,
    USAGE_ITEM_TYPE,
    USAGE_KIND_COLLABORATION,
    USAGE_KIND_PERSONAL,
    USAGE_SCHEMA_VERSION,
    USAGE_SCOPE_TYPES,
    USAGE_STATE_ACTIVE,
    USAGE_STATE_ARCHIVED,
    USAGE_STATE_DELETED,
    USAGE_STATE_RETENTION_DELETED,
    USAGE_WRITE_ATTEMPTS,
    read_usage_user_snapshot,
    usage_item_id,
    usage_scope_key,
)


BACKFILL_STATE_ID = 'workspace_conversation_usage_backfill'
BACKFILL_REQUEST_ID = 'workspace_conversation_usage_backfill_request'
BACKFILL_PAGE_SIZE = 100
RECONCILE_INTERVAL = timedelta(hours=24)
# Pages overlap the previous pass, because a turn can finish while a pass is reading.
RECONCILE_OVERLAP = timedelta(hours=1)

_CONVERSATION_FIELDS = (
    'c.id, c.title, c.user_id, c.created_by_user_id, c.created_at, c.last_updated, c.updated_at, '
    'c.tags, c.last_grounded_document_refs, c.collaboration_conversation_id'
)
# (name, container attribute in config, projection, filter), read in this order.
BACKFILL_SOURCES = (
    ('conversations', 'cosmos_conversations_container', _CONVERSATION_FIELDS, ''),
    ('group_conversations', 'cosmos_group_conversations_container', _CONVERSATION_FIELDS, ''),
    ('collaboration_conversations', 'cosmos_collaboration_conversations_container', _CONVERSATION_FIELDS, ''),
    (
        'archived_conversations', 'cosmos_archived_conversations_container',
        f'{_CONVERSATION_FIELDS}, c.archived_at, c.collaboration_record_type', '',
    ),
    (
        'activity_log', 'cosmos_activity_logs_container',
        'c.id, c.user_id, c.timestamp, c.conversation, c.deletion_details, c.additional_context',
        "c.activity_type = 'conversation_deletion'",
    ),
)


def _text(value):
    return str(value or '').strip()


def _now():
    return datetime.now(timezone.utc)


def _known(value, unknown):
    value = _text(value)
    return '' if value == unknown else value


def _document_rows(conversation):
    """Return ``{(scope_type, scope_id): {document_id: row}}`` from what the conversation saved."""
    workspaces = {}

    def add(scope_type, scope_id, document):
        scope = (_text(scope_type).lower(), _text(scope_id))
        document_id = _text(document.get('document_id'))
        if scope[0] not in USAGE_SCOPE_TYPES or not scope[1] or not document_id:
            return
        row = workspaces.setdefault(scope, {}).setdefault(document_id, {
            'document_id': document_id, 'title': '', 'file_name': '', 'classification': '',
        })
        for field, unknown in (
            ('title', 'Unknown Document'), ('file_name', 'Unknown Document'), ('classification', 'None'),
        ):
            row[field] = row[field] or _known(document.get(field), unknown)

    for tag in conversation.get('tags') or []:
        # Very old conversations have plain text tags.
        if isinstance(tag, dict) and tag.get('category') == 'document':
            scope = tag.get('scope') if isinstance(tag.get('scope'), dict) else {}
            add(scope.get('type'), scope.get('id'), tag)
    for reference in conversation.get('last_grounded_document_refs') or []:
        if isinstance(reference, dict):
            add(reference.get('scope'), reference.get('scope_id'), reference)
    return workspaces


def read_past_use(source, record):
    """Return what one stored record shows, or ``None`` when it shows no document use."""
    state, conversation = USAGE_STATE_ACTIVE, record
    kind = USAGE_KIND_PERSONAL
    last_used_at = _text(record.get('last_updated') or record.get('updated_at') or record.get('created_at'))
    if source == 'activity_log':
        conversation = record.get('conversation') or {}
        details, extra = record.get('deletion_details') or {}, record.get('additional_context') or {}
        if details.get('is_archived') is True:
            state = USAGE_STATE_ARCHIVED
        elif extra.get('deletion_reason') == 'retention_policy':
            state = USAGE_STATE_RETENTION_DELETED
        else:
            state = USAGE_STATE_DELETED
        if extra.get('conversation_kind') == 'collaboration':
            kind = USAGE_KIND_COLLABORATION
        last_used_at = _text(record.get('timestamp'))
    elif source == 'archived_conversations':
        state = USAGE_STATE_ARCHIVED
        if record.get('collaboration_record_type'):
            kind = USAGE_KIND_COLLABORATION
    elif source == 'collaboration_conversations':
        kind = USAGE_KIND_COLLABORATION

    workspaces = _document_rows(conversation)
    conversation_id = _text(conversation.get('conversation_id') or conversation.get('id'))
    hidden_source_of = _text(record.get('collaboration_conversation_id'))
    if not conversation_id or not workspaces:
        return None
    return {
        'conversation_id': hidden_source_of or conversation_id,
        'conversation_kind': USAGE_KIND_COLLABORATION if hidden_source_of else kind,
        'title': _text(conversation.get('title')),
        'user_id': _text(record.get('created_by_user_id') or record.get('user_id')),
        'state': state,
        'state_changed_at': _text(record.get('archived_at') or record.get('timestamp')),
        'first_used_at': _text(record.get('created_at')) or last_used_at,
        'last_used_at': last_used_at,
        'workspaces': workspaces,
        'source': source,
        'hidden_source': bool(hidden_source_of),
    }


def _name_shared_conversation(use):
    """Use the title and owner people see, not those of the hidden conversation behind it."""
    from azure.cosmos.exceptions import CosmosResourceNotFoundError
    from config import cosmos_collaboration_conversations_container
    try:
        shared = cosmos_collaboration_conversations_container.read_item(
            item=use['conversation_id'], partition_key=use['conversation_id'],
        )
    except CosmosResourceNotFoundError:
        return
    use['title'] = _text(shared.get('title')) or use['title']
    use['user_id'] = _text(shared.get('created_by_user_id')) or use['user_id']


def merge_past_use(existing, scope, use):
    """Return the item with past use added, or ``None`` when it already shows all of it.

    What the live recorder wrote is kept: past use has no turn counts and only rough dates.
    """
    others = [
        {'scope_type': other[0], 'scope_id': other[1]} for other in use['workspaces'] if other != scope
    ]
    rows = list(use['workspaces'][scope].values())
    if existing is None:
        item = {
            'id': usage_item_id(*scope, use['conversation_id']),
            'type': USAGE_ITEM_TYPE,
            'schema_version': USAGE_SCHEMA_VERSION,
            'scope_key': usage_scope_key(*scope),
            'scope_type': scope[0],
            'scope_id': scope[1],
            'conversation_id': use['conversation_id'],
            'conversation_kind': use['conversation_kind'],
            'conversation_state': use['state'],
            'conversation_title': use['title'],
            'user_id': use['user_id'],
            'first_used_at': use['first_used_at'],
            'last_used_at': use['last_used_at'],
            'turn_count': 0,
            'document_count': 0,
            'documents': [],
            'documents_truncated': False,
            'sources': [],
            'actor_user_ids': [use['user_id']] if use['user_id'] else [],
            'other_workspaces': [],
            'backfilled': True,
            'backfill_source': use['source'],
        }
        if use['state'] != USAGE_STATE_ACTIVE:
            item['state_changed_at'] = use['state_changed_at'] or use['last_used_at']
        changed = True
    else:
        item, changed = dict(existing), False
        if use['state'] != USAGE_STATE_ACTIVE and item.get('conversation_state') == USAGE_STATE_ACTIVE:
            item['conversation_state'] = use['state']
            item['state_changed_at'] = use['state_changed_at'] or use['last_used_at']
            changed = True
        if use['title'] and use['title'] != item.get('conversation_title'):
            item['conversation_title'] = use['title']
            changed = True

    # The item keeps a limited list, so a document missing from a full list may be counted already.
    if item.get('documents_truncated') is not True:
        known = {entry['document_id'] for entry in item['documents']}
        added = [
            {
                **row, 'relation': 'owner', 'reached_through': None, 'turn_count': 0,
                'first_used_at': use['first_used_at'], 'last_used_at': use['last_used_at'],
            }
            for row in rows if row['document_id'] not in known
        ]
        if added:
            # In front of the recorded ones: the front of the list is the first to go.
            documents = [*added, *item['documents']]
            item['documents'] = documents[-MAX_DOCUMENTS_PER_ITEM:]
            item['document_count'] = int(item.get('document_count') or 0) + len(added)
            item['documents_truncated'] = len(documents) > MAX_DOCUMENTS_PER_ITEM
            if use['first_used_at'] and use['first_used_at'] < _text(item.get('first_used_at')):
                item['first_used_at'] = use['first_used_at']
            item['backfilled'] = True
            changed = True

    known_workspaces = {(entry['scope_type'], entry['scope_id']) for entry in item['other_workspaces']}
    new_workspaces = [
        entry for entry in others if (entry['scope_type'], entry['scope_id']) not in known_workspaces
    ]
    if new_workspaces:
        item['other_workspaces'] = [*item['other_workspaces'], *new_workspaces]
        changed = True
    return item if changed else None


def _write_past_use(scope, use, users):
    """Create or update one item. Returns whether it changed."""
    from azure.core import MatchConditions
    from azure.cosmos.exceptions import (
        CosmosAccessConditionFailedError, CosmosResourceExistsError, CosmosResourceNotFoundError,
    )
    from config import cosmos_workspace_conversation_usage_container as container

    item_id, scope_key = usage_item_id(*scope, use['conversation_id']), usage_scope_key(*scope)
    for attempt in range(USAGE_WRITE_ATTEMPTS):
        try:
            existing = container.read_item(item=item_id, partition_key=scope_key)
        except CosmosResourceNotFoundError:
            existing = None
        item = merge_past_use(existing, scope, use)
        if item is None:
            return False
        try:
            if existing is None:
                user_id = use['user_id']
                if user_id not in users:
                    users[user_id] = read_usage_user_snapshot(user_id)
                container.create_item(body={**item, **users[user_id]})
            else:
                container.replace_item(
                    item=item_id, body=item, etag=existing['_etag'],
                    match_condition=MatchConditions.IfNotModified,
                )
            return True
        except (CosmosAccessConditionFailedError, CosmosResourceExistsError, CosmosResourceNotFoundError):
            if attempt == USAGE_WRITE_ATTEMPTS - 1:
                raise
    return False


def _read_page(source, since, continuation_token):
    import config
    _name, container_name, fields, condition = source
    clauses, parameters = [condition] if condition else [], []
    if since:
        clauses.append('c._ts >= @since')
        parameters.append({'name': '@since', 'value': since})
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ''
    # No ORDER BY: the SDK gives a cross-partition query a continuation token only without one.
    pages = getattr(config, container_name).query_items(
        query=f'SELECT {fields} FROM c{where}', parameters=parameters,
        enable_cross_partition_query=True, max_item_count=BACKFILL_PAGE_SIZE,
    ).by_page(continuation_token)
    records = list(next(pages, []))
    return records, getattr(pages, 'continuation_token', None)


def _read_settings_item(item_id):
    from azure.cosmos.exceptions import CosmosResourceNotFoundError
    from config import cosmos_settings_container
    try:
        return cosmos_settings_container.read_item(item=item_id, partition_key=item_id)
    except CosmosResourceNotFoundError:
        return None


def _save_state(state):
    from config import cosmos_settings_container
    cosmos_settings_container.upsert_item({
        **state, 'id': BACKFILL_STATE_ID, 'type': BACKFILL_STATE_ID, 'updated_at': _now().isoformat(),
    })


def _new_pass(since=0, full_completed_at=''):
    return {
        'status': 'running', 'mode': 'changes' if since else 'full', 'since': since,
        'source_index': 0, 'continuation_token': None,
        'started_at': _now().isoformat(), 'completed_at': '', 'full_completed_at': full_completed_at,
        'counts': {source[0]: {'read': 0, 'written': 0, 'failed': 0} for source in BACKFILL_SOURCES},
    }


def _due_pass(state, request):
    """Return the pass to work on now, or ``None`` when the next one is not due."""
    if state is None or _text((request or {}).get('requested_at')) > state['started_at']:
        return _new_pass()
    if state['status'] == 'running':
        return state
    if _now() < datetime.fromisoformat(state['completed_at']) + RECONCILE_INTERVAL:
        return None
    since = datetime.fromisoformat(state['started_at']) - RECONCILE_OVERLAP
    return _new_pass(int(since.timestamp()), state['full_completed_at'])


def run_usage_backfill_once(budget_seconds=240):
    """Work through due pages until the time is up. Returns whether more is waiting."""
    from functions_appinsights import log_event
    from functions_settings import get_settings
    if get_settings().get(USAGE_INDEX_ENABLED_SETTING) is not True:
        return False
    state = _due_pass(_read_settings_item(BACKFILL_STATE_ID), _read_settings_item(BACKFILL_REQUEST_ID))
    if state is None:
        return False

    deadline, users = time.monotonic() + budget_seconds, {}
    while state['source_index'] < len(BACKFILL_SOURCES):
        source = BACKFILL_SOURCES[state['source_index']]
        try:
            records, token = _read_page(source, state['since'], state['continuation_token'])
        except Exception as error:
            log_event(
                '[WORKSPACE_CONVERSATION_USAGE] A backfill page could not be read.',
                extra={'source': source[0], 'error_type': type(error).__name__}, level=logging.ERROR,
            )
            # A saved place can stop being valid; reading the source again is harmless.
            state['continuation_token'] = None
            _save_state(state)
            return False
        counts = state['counts'][source[0]]
        for record in records:
            counts['read'] += 1
            try:
                use = read_past_use(source[0], record)
                if use and use['hidden_source']:
                    _name_shared_conversation(use)
                for scope in (use or {}).get('workspaces', ()):
                    counts['written'] += _write_past_use(scope, use, users)
            except Exception as error:
                counts['failed'] += 1
                log_event(
                    '[WORKSPACE_CONVERSATION_USAGE] A past conversation could not be added.',
                    extra={
                        'source': source[0], 'record_id': _text(record.get('id')),
                        'error_type': type(error).__name__,
                    },
                    level=logging.ERROR,
                )
        state['continuation_token'] = token
        if not token:
            state['source_index'] += 1
        _save_state(state)
        if time.monotonic() >= deadline and state['source_index'] < len(BACKFILL_SOURCES):
            return True

    state['status'], state['completed_at'] = 'completed', _now().isoformat()
    if state['mode'] == 'full':
        state['full_completed_at'] = state['completed_at']
    _save_state(state)
    log_event(
        '[WORKSPACE_CONVERSATION_USAGE] A backfill pass finished.',
        extra={'mode': state['mode'], 'counts': state['counts']}, level=logging.INFO,
    )
    return False


def request_usage_backfill():
    """Ask the background task to read all history again."""
    from config import cosmos_settings_container
    requested_at = _now().isoformat()
    cosmos_settings_container.upsert_item({
        'id': BACKFILL_REQUEST_ID, 'type': BACKFILL_REQUEST_ID, 'requested_at': requested_at,
    })
    return requested_at


def get_usage_backfill_status():
    """Return the progress an administrator can see."""
    state = _read_settings_item(BACKFILL_STATE_ID)
    requested_at = _text((_read_settings_item(BACKFILL_REQUEST_ID) or {}).get('requested_at'))
    waiting = bool(requested_at) and (state is None or requested_at > state['started_at'])
    if state is None:
        return {'status': 'requested' if waiting else 'not_started'}
    source_index = state['source_index']
    return {
        'status': 'requested' if waiting else state['status'],
        'mode': state['mode'],
        'current_source': (
            BACKFILL_SOURCES[source_index][0] if source_index < len(BACKFILL_SOURCES) else ''
        ),
        'started_at': state['started_at'],
        'completed_at': state['completed_at'],
        'full_completed_at': state['full_completed_at'],
        'counts': state['counts'],
    }
