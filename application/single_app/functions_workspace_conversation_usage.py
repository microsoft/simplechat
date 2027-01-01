# functions_workspace_conversation_usage.py
"""Which conversations used which workspace's documents.

One item per (workspace, conversation), partitioned by workspace, so "every conversation that
used this workspace" is a single-partition read. Items hold metadata only, never message text.

Recording happens where documents are retrieved, not where messages are saved: ``note_document_use``
is called by the search and document-read layers and only collects in memory. The collected use is
written once, when the turn ends:

- Chat, document actions and agents run inside a Flask app context that carries
  ``g.conversation_id``. The use is collected on ``g`` and written when that context closes.
- Orchestration runs and workflow runs open ``workspace_usage_scope`` themselves.

An item outlives its conversation: deleting a conversation changes ``conversation_state`` and
never removes the item. Recording never fails a turn.

``config`` and the modules that import it are loaded inside functions, so the retrieval layers can
import this module without creating an import cycle.
"""

import logging
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone

from functions_own_chat_search_state import note_chat_deleted, note_used_groups, own_chat_search_enabled


USAGE_ITEM_TYPE = 'workspace_conversation_usage'
USAGE_SCHEMA_VERSION = 1
USAGE_INDEX_ENABLED_SETTING = 'enable_workspace_conversation_usage_index'
USAGE_SCOPE_TYPES = ('personal', 'group', 'public')
USAGE_VISIBILITY_SETTINGS = {
    'personal': 'enable_personal_workspace_conversation_visibility',
    'group': 'enable_group_workspace_conversation_visibility',
    'public': 'enable_public_workspace_conversation_visibility',
}

USAGE_STATE_ACTIVE = 'active'
USAGE_STATE_ARCHIVED = 'archived'
USAGE_STATE_DELETED = 'deleted'
USAGE_STATE_RETENTION_DELETED = 'retention_deleted'
USAGE_STATES = (
    USAGE_STATE_ACTIVE, USAGE_STATE_ARCHIVED, USAGE_STATE_DELETED, USAGE_STATE_RETENTION_DELETED,
)

USAGE_KIND_PERSONAL = 'personal'
USAGE_KIND_COLLABORATION = 'collaboration'
USAGE_KIND_WORKFLOW_RUN = 'workflow_run'

# Keeps an item far below the Cosmos item size limit. The total is still counted.
MAX_DOCUMENTS_PER_ITEM = 500
MAX_ACTORS_PER_ITEM = 100
USAGE_WRITE_ATTEMPTS = 6

USAGE_DEFAULT_PAGE_SIZE = 25
USAGE_MAX_PAGE_SIZE = 100
USAGE_EXPORT_MAX_ROWS = 10000

_USAGE_COLLECTOR = ContextVar('workspace_usage_collector', default=None)
_USAGE_SUPPRESSED = ContextVar('workspace_usage_suppressed', default=False)


def _text(value):
    return str(value or '').strip()


def _utc_now_iso():
    return datetime.now(timezone.utc).isoformat()


def usage_scope_key(scope_type, scope_id):
    return f'{scope_type}:{scope_id}'


def usage_item_id(scope_type, scope_id, conversation_id):
    return f'{scope_type}:{scope_id}|{conversation_id}'


class UsageCollector:
    """The documents one turn used, held in memory until the turn ends."""

    def __init__(self, user_id='', conversation_id='', *, source='chat', run_id='', workflow_id=''):
        self.user_id = _text(user_id)
        self.conversation_id = _text(conversation_id)
        self.source = source
        self.run_id = _text(run_id)
        self.workflow_id = _text(workflow_id)
        # The groups whose items were written, once they are.
        self.group_ids = []
        # When the first document was used, which is inside the turn. The items are written after it.
        self.first_used_at = ''
        self._documents = {}
        self._searched_cases = []
        self._lock = threading.Lock()

    def add(self, entry):
        key = (entry['owner_scope_type'], entry['owner_scope_id'], entry['document_id'])
        with self._lock:
            self.first_used_at = self.first_used_at or _utc_now_iso()
            known = self._documents.get(key)
            if known is None:
                self._documents[key] = entry
                return
            for field in ('title', 'file_name', 'classification', 'reached_scope_type', 'reached_scope_id'):
                if not known.get(field) and entry.get(field):
                    known[field] = entry[field]
            for group_id in entry['reached_group_candidates']:
                if group_id not in known['reached_group_candidates']:
                    known['reached_group_candidates'].append(group_id)

    def add_searched_case(self, group_id):
        """Note a case whose conversations were searched. That uses the case without using a document."""
        with self._lock:
            self.first_used_at = self.first_used_at or _utc_now_iso()
            if group_id not in self._searched_cases:
                self._searched_cases.append(group_id)

    def searched_cases(self):
        with self._lock:
            return list(self._searched_cases)

    def absorb(self, other):
        for group_id in other.searched_cases():
            self.add_searched_case(group_id)
        for entry in other.documents():
            self.add(dict(entry, reached_group_candidates=list(entry['reached_group_candidates'])))

    def documents(self):
        with self._lock:
            return list(self._documents.values())


@contextmanager
def workspace_usage_scope(user_id, conversation_id='', *, source, run_id='', workflow_id='', after=None):
    """Collect document use for one run and write it when the run ends.

    A run started by another run (a workflow started from an orchestrated chat) writes its own
    use and also passes it to the outer one, because both conversations used the documents.

    ``after`` is called with the collector once the use is written, and must not raise.
    """
    outer = _USAGE_COLLECTOR.get()
    if outer is not None and _text(conversation_id) and outer.conversation_id == _text(conversation_id):
        yield outer
        return
    collector = UsageCollector(
        user_id, conversation_id, source=source, run_id=run_id, workflow_id=workflow_id,
    )
    token = _USAGE_COLLECTOR.set(collector)
    try:
        yield collector
    finally:
        _USAGE_COLLECTOR.reset(token)
        if outer is not None:
            outer.absorb(collector)
        # A run that joined its caller's conversation is part of the caller's turn.
        if outer is None or outer.conversation_id != collector.conversation_id:
            flush_workspace_usage(collector)
            if after is not None:
                after(collector)


def set_workspace_usage_conversation(conversation_id):
    """Name the conversation of an open scope that started before its conversation existed."""
    collector = _USAGE_COLLECTOR.get()
    if collector is not None and _text(conversation_id):
        collector.conversation_id = _text(conversation_id)


@contextmanager
def without_workspace_usage():
    """Retrieval that only looks for candidates, and gives nothing to the conversation."""
    token = _USAGE_SUPPRESSED.set(True)
    try:
        yield
    finally:
        _USAGE_SUPPRESSED.reset(token)


def _current_collector(user_id):
    collector = _USAGE_COLLECTOR.get()
    if collector is not None:
        return collector
    from flask import g, has_app_context
    if not has_app_context() or not getattr(g, 'conversation_id', None):
        return None
    collector = getattr(g, 'workspace_usage_collector', None)
    if collector is None:
        collector = UsageCollector(user_id, source='chat')
        g.workspace_usage_collector = collector
    return collector


def _usage_entry(item, user_id, active_group_ids):
    document_id = _text(item.get('document_id') or item.get('id'))
    public_workspace_id = _text(item.get('public_workspace_id'))
    group_id = _text(item.get('group_id'))
    owner_user_id = _text(item.get('user_id'))
    reached_type = reached_id = ''
    candidates = []
    if public_workspace_id:
        owner_type, owner_id = 'public', public_workspace_id
    elif group_id:
        owner_type, owner_id = 'group', group_id
        groups = [_text(value) for value in active_group_ids or [] if _text(value)]
        if groups and group_id not in groups:
            # Shared into one of the groups in use. Which one is settled when the turn ends.
            candidates = list(dict.fromkeys(groups))
    else:
        owner_type, owner_id = 'personal', owner_user_id
        if owner_user_id and _text(user_id) and owner_user_id != _text(user_id):
            reached_type, reached_id = 'personal', _text(user_id)
    if not document_id or not owner_id:
        return None
    return {
        'document_id': document_id,
        'owner_scope_type': owner_type,
        'owner_scope_id': owner_id,
        'reached_scope_type': reached_type,
        'reached_scope_id': reached_id,
        'reached_group_candidates': candidates,
        'title': _text(item.get('title')),
        'file_name': _text(item.get('file_name')),
        'classification': _text(item.get('document_classification')),
    }


def note_document_use(items, user_id, *, active_group_ids=None):
    """Collect the workspace documents a retrieval returned. Never raises."""
    if _USAGE_SUPPRESSED.get() or not items:
        return
    try:
        collector = _current_collector(user_id)
        if collector is None:
            return
        if isinstance(active_group_ids, str):
            active_group_ids = [active_group_ids]
        for item in items:
            if isinstance(item, dict):
                entry = _usage_entry(item, user_id, active_group_ids)
                if entry is not None:
                    collector.add(entry)
    except Exception as error:
        _log_usage_failure('collect', error)


def note_case_conversation_use(group_ids, user_id):
    """Collect the cases whose conversations were searched for this turn. Never raises."""
    try:
        collector = _current_collector(user_id)
        for group_id in (group_ids or []) if collector is not None else []:
            collector.add_searched_case(group_id)
    except Exception as error:
        _log_usage_failure('collect', error)


def note_document_context_use(document_context, user_id):
    """Collect one document whose content was read directly. Never raises."""
    if not isinstance(document_context, dict) or document_context.get('scope') not in USAGE_SCOPE_TYPES:
        return
    document = document_context.get('document')
    if isinstance(document, dict):
        group_id = document_context.get('group_id')
        note_document_use([document], user_id, active_group_ids=[group_id] if group_id else None)


def _log_usage_failure(stage, error, **fields):
    from functions_appinsights import log_event
    log_event(
        '[WORKSPACE_CONVERSATION_USAGE] Conversation use of a workspace could not be recorded.',
        extra={'stage': stage, 'error_type': type(error).__name__, **fields},
        level=logging.WARNING,
        exceptionTraceback=True,
    )


def flush_workspace_usage(collector):
    """Write everything one turn collected. Never raises."""
    if collector is None:
        return 0
    try:
        documents = collector.documents()
        if not (documents or collector.searched_cases()) or not (collector.conversation_id or collector.run_id):
            return 0
        from functions_settings import get_settings
        settings = get_settings()
        finds_own_chats = own_chat_search_enabled(settings) and bool(collector.conversation_id)
        if settings.get(USAGE_INDEX_ENABLED_SETTING) is not True and not finds_own_chats:
            return 0
        workspaces = _group_use_by_workspace(documents)
        identity = _read_conversation_identity(collector)
        if finds_own_chats:
            # Separate from the usage index, which an admin can leave off. This only helps a person find
            # the chats they are in that used a group.
            note_used_groups(identity['conversation_id'], [
                *(scope_id for scope_type, scope_id in workspaces if scope_type == 'group'), *collector.searched_cases(),
            ])
        if settings.get(USAGE_INDEX_ENABLED_SETTING) is not True:
            return 0
        return _write_collected_usage(collector, workspaces, identity)
    except Exception as error:
        _log_usage_failure('flush', error, conversation_id=collector.conversation_id)
        return 0


def register_workspace_usage_recording(app):
    """Write the use collected on ``g`` when each app context closes."""
    @app.teardown_appcontext
    def write_collected_workspace_usage(_error):
        from flask import g
        collector = g.pop('workspace_usage_collector', None)
        if collector is None:
            return
        # Read now rather than when the search ran: a new conversation's id is settled later.
        collector.conversation_id = _text(getattr(g, 'conversation_id', None))
        flush_workspace_usage(collector)
        g.workspace_usage_groups = collector.group_ids


def _resolve_shared_group(document_id, candidates):
    """Return which of the groups in use the document's owner shared it with."""
    from azure.cosmos.exceptions import CosmosResourceNotFoundError
    from config import cosmos_group_documents_container
    try:
        document = cosmos_group_documents_container.read_item(item=document_id, partition_key=document_id)
    except CosmosResourceNotFoundError:
        return ''
    shared = {
        _text(entry).split(',')[0]
        for entry in document.get('shared_group_ids') or []
        if ',' not in _text(entry) or _text(entry).endswith(',approved')
    }
    return next((group_id for group_id in candidates if group_id in shared), '')


def _read_conversation_identity(collector):
    """Return the id, kind, title and owner the item shows for this use."""
    from azure.cosmos.exceptions import CosmosResourceNotFoundError
    from config import cosmos_collaboration_conversations_container, cosmos_conversations_container

    conversation_id = collector.conversation_id
    if not conversation_id:
        return {
            'conversation_id': collector.run_id, 'conversation_kind': USAGE_KIND_WORKFLOW_RUN,
            'title': '', 'user_id': collector.user_id,
        }

    identity = {
        'conversation_id': conversation_id, 'conversation_kind': USAGE_KIND_PERSONAL,
        'title': '', 'user_id': collector.user_id,
    }
    collaboration_id = conversation_id
    try:
        conversation = cosmos_conversations_container.read_item(
            item=conversation_id, partition_key=conversation_id,
        )
        identity['title'] = _text(conversation.get('title'))
        identity['user_id'] = _text(conversation.get('user_id')) or collector.user_id
        # A shared conversation runs its AI turns in a hidden source conversation.
        collaboration_id = _text(conversation.get('collaboration_conversation_id'))
    except CosmosResourceNotFoundError:
        # Not a personal conversation: the id may name a shared one, which is read next.
        pass
    if not collaboration_id:
        return identity
    try:
        shared = cosmos_collaboration_conversations_container.read_item(
            item=collaboration_id, partition_key=collaboration_id,
        )
    except CosmosResourceNotFoundError:
        return identity
    return {
        'conversation_id': collaboration_id, 'conversation_kind': USAGE_KIND_COLLABORATION,
        'title': _text(shared.get('title')) or identity['title'],
        'user_id': _text(shared.get('created_by_user_id')) or identity['user_id'],
    }


def read_usage_user_snapshot(user_id):
    """Return the name and email an item shows for its user."""
    from azure.cosmos.exceptions import CosmosResourceNotFoundError
    from config import cosmos_user_settings_container
    if not user_id:
        return {'user_display_name': '', 'user_email': ''}
    try:
        user = cosmos_user_settings_container.read_item(item=user_id, partition_key=user_id)
    except CosmosResourceNotFoundError:
        return {'user_display_name': '', 'user_email': ''}
    return {
        'user_display_name': _text(user.get('display_name')),
        'user_email': _text(user.get('email')),
    }


def _group_use_by_workspace(documents):
    """Return ``{(scope_type, scope_id): [document rows]}``, owner and reached workspace alike."""
    workspaces = {}
    for entry in documents:
        reached_type, reached_id = entry['reached_scope_type'], entry['reached_scope_id']
        if entry['reached_group_candidates']:
            reached_id = _resolve_shared_group(entry['document_id'], entry['reached_group_candidates'])
            reached_type = 'group' if reached_id else ''
        row = {field: entry[field] for field in ('document_id', 'title', 'file_name', 'classification')}
        owner = (entry['owner_scope_type'], entry['owner_scope_id'])
        reached = (reached_type, reached_id) if reached_type and reached_id else None
        workspaces.setdefault(owner, []).append({
            **row, 'relation': 'owner',
            'reached_through': {'scope_type': reached[0], 'scope_id': reached[1]} if reached else None,
        })
        if reached and reached != owner:
            workspaces.setdefault(reached, []).append({
                **row, 'relation': 'shared',
                'owned_by': {'scope_type': owner[0], 'scope_id': owner[1]},
            })
    return workspaces


def _write_collected_usage(collector, workspaces, identity):
    searched_cases = {('group', group_id) for group_id in collector.searched_cases()}
    for scope in searched_cases:
        workspaces.setdefault(scope, [])
    written = 0
    for scope, rows in workspaces.items():
        others = [
            {'scope_type': other[0], 'scope_id': other[1]} for other in workspaces if other != scope
        ]
        try:
            _upsert_usage_item(scope, rows, others, identity, collector, scope in searched_cases)
            written += 1
            if scope[0] == 'group':
                collector.group_ids.append(scope[1])
        except Exception as error:
            _log_usage_failure(
                'write', error, scope_type=scope[0], scope_id=scope[1],
                conversation_id=identity['conversation_id'],
            )
    return written


def merge_usage_item(existing, scope, rows, others, identity, *, actor_user_id, source, now,
                     run_id='', workflow_id='', first_used_at='', searched_conversations=False):
    """Return the item after one more turn that used ``rows``."""
    scope_type, scope_id = scope
    item = dict(existing or {})
    if not existing:
        item.update({
            'id': usage_item_id(scope_type, scope_id, identity['conversation_id']),
            'type': USAGE_ITEM_TYPE,
            'schema_version': USAGE_SCHEMA_VERSION,
            'scope_key': usage_scope_key(scope_type, scope_id),
            'scope_type': scope_type,
            'scope_id': scope_id,
            'conversation_id': identity['conversation_id'],
            'conversation_kind': identity['conversation_kind'],
            'conversation_state': USAGE_STATE_ACTIVE,
            'user_id': identity['user_id'],
            'first_used_at': first_used_at or now,
            'turn_count': 0,
            'document_count': 0,
            'documents': [],
            'sources': [],
            'actor_user_ids': [],
            'other_workspaces': [],
        })
    if identity['title']:
        item['conversation_title'] = identity['title']
    item.setdefault('conversation_title', '')
    item['last_used_at'] = now
    item['turn_count'] = int(item.get('turn_count') or 0) + 1
    if workflow_id:
        item['workflow_id'] = workflow_id
    if run_id:
        item['last_run_id'] = run_id
    if searched_conversations:
        item['searched_conversations'] = True

    if source not in item['sources']:
        item['sources'] = [*item['sources'], source]
    if actor_user_id and actor_user_id not in item['actor_user_ids']:
        item['actor_user_ids'] = [*item['actor_user_ids'], actor_user_id][-MAX_ACTORS_PER_ITEM:]
    known_workspaces = {(entry['scope_type'], entry['scope_id']) for entry in item['other_workspaces']}
    item['other_workspaces'] = [
        *item['other_workspaces'],
        *(entry for entry in others if (entry['scope_type'], entry['scope_id']) not in known_workspaces),
    ]

    known_documents = {entry['document_id']: dict(entry) for entry in item['documents']}
    added = 0
    for row in rows:
        entry = known_documents.pop(row['document_id'], None)
        if entry is None:
            added += 1
            entry = {'first_used_at': now, 'turn_count': 0}
        entry.update({key: value for key, value in row.items() if value or key not in entry})
        entry['last_used_at'] = now
        entry['turn_count'] = int(entry.get('turn_count') or 0) + 1
        # Reinserted at the end, so the oldest use is the first to go past the limit.
        known_documents[row['document_id']] = entry
    documents = list(known_documents.values())
    item['document_count'] = int(item.get('document_count') or 0) + added
    item['documents'] = documents[-MAX_DOCUMENTS_PER_ITEM:]
    item['documents_truncated'] = (
        item.get('documents_truncated') is True or len(documents) > MAX_DOCUMENTS_PER_ITEM
    )
    return item


def _upsert_usage_item(scope, rows, others, identity, collector, searched_conversations=False):
    """Merge with an ETag guard: parallel runs can record for one conversation at once."""
    from azure.core import MatchConditions
    from azure.cosmos.exceptions import (
        CosmosAccessConditionFailedError, CosmosResourceExistsError, CosmosResourceNotFoundError,
    )
    from config import cosmos_workspace_conversation_usage_container as container

    item_id = usage_item_id(*scope, identity['conversation_id'])
    scope_key = usage_scope_key(*scope)
    for attempt in range(USAGE_WRITE_ATTEMPTS):
        try:
            existing = container.read_item(item=item_id, partition_key=scope_key)
        except CosmosResourceNotFoundError:
            existing = None
        item = merge_usage_item(
            existing, scope, rows, others, identity,
            actor_user_id=collector.user_id, source=collector.source, now=_utc_now_iso(),
            run_id=collector.run_id, workflow_id=collector.workflow_id, first_used_at=collector.first_used_at,
            searched_conversations=searched_conversations,
        )
        try:
            if existing is None:
                item.update(read_usage_user_snapshot(identity['user_id']))
                container.create_item(body=item)
            else:
                container.replace_item(
                    item=item_id, body=item, etag=existing['_etag'],
                    match_condition=MatchConditions.IfNotModified,
                )
            return
        except (CosmosAccessConditionFailedError, CosmosResourceExistsError, CosmosResourceNotFoundError):
            if attempt == USAGE_WRITE_ATTEMPTS - 1:
                raise


def mark_conversation_usage_state(conversation_id, state):
    """Record that a conversation was deleted or archived. The items stay. Never raises."""
    conversation_id = _text(conversation_id)
    if not conversation_id or state not in USAGE_STATES:
        return 0
    if state != USAGE_STATE_ACTIVE:
        note_chat_deleted(conversation_id)
    try:
        from functions_settings import get_settings
        if get_settings().get(USAGE_INDEX_ENABLED_SETTING) is not True:
            return 0
        from config import cosmos_workspace_conversation_usage_container as container
        rows = list(container.query_items(
            query='SELECT c.id, c.scope_key FROM c WHERE c.conversation_id = @conversation_id',
            parameters=[{'name': '@conversation_id', 'value': conversation_id}],
            enable_cross_partition_query=True,
        ))
        now = _utc_now_iso()
        for row in rows:
            container.patch_item(
                item=row['id'], partition_key=row['scope_key'],
                patch_operations=[
                    {'op': 'set', 'path': '/conversation_state', 'value': state},
                    {'op': 'set', 'path': '/state_changed_at', 'value': now},
                ],
            )
        return len(rows)
    except Exception as error:
        _log_usage_failure('state', error, conversation_id=conversation_id, state=state)
        return 0


def deleted_conversation_state(archiving_enabled, *, by_retention=False):
    """An archived copy is what an auditor can still read, so it wins over how it was deleted."""
    if archiving_enabled:
        return USAGE_STATE_ARCHIVED
    return USAGE_STATE_RETENTION_DELETED if by_retention else USAGE_STATE_DELETED


def _bounded_int(value, default, maximum):
    try:
        return max(1, min(int(value), maximum))
    except (TypeError, ValueError):
        return default


def workspace_conversation_list_enabled(settings, scope_type):
    """Whether an administrator lets this kind of workspace list its conversations."""
    settings = settings or {}
    return (
        scope_type in USAGE_VISIBILITY_SETTINGS
        and settings.get(USAGE_INDEX_ENABLED_SETTING) is True
        and settings.get(USAGE_VISIBILITY_SETTINGS[scope_type]) is True
    )


def _usage_filter(scope_key, filters):
    """Return the WHERE clause and its parameters. Values are always parameters."""
    clauses = ['c.scope_key = @scope_key']
    parameters = [{'name': '@scope_key', 'value': scope_key}]

    def add(clause, name, value):
        clauses.append(clause)
        parameters.append({'name': name, 'value': value})

    if _text(filters.get('user_id')):
        add('(c.user_id = @user_id OR ARRAY_CONTAINS(c.actor_user_ids, @user_id))', '@user_id', _text(filters['user_id']))
    if _text(filters.get('document_id')):
        add(
            'ARRAY_CONTAINS(c.documents, {"document_id": @document_id}, true)',
            '@document_id', _text(filters['document_id']),
        )
    if filters.get('state') in USAGE_STATES:
        add('c.conversation_state = @state', '@state', filters['state'])
    if _text(filters.get('search')):
        add('CONTAINS(c.conversation_title, @search, true)', '@search', _text(filters['search']))
    # Dates are whole days in UTC, both ends included.
    if _text(filters.get('date_from')):
        add('c.last_used_at >= @date_from', '@date_from', _text(filters['date_from']))
    if _text(filters.get('date_to')):
        add('c.first_used_at < @date_to', '@date_to', f"{_text(filters['date_to'])}T24")

    return ' AND '.join(clauses), parameters


def list_workspace_conversation_usage(scope_type, scope_id, filters=None):
    """Return one page of the conversations that used a workspace, newest use first."""
    from config import cosmos_workspace_conversation_usage_container as container

    filters = filters or {}
    scope_key = usage_scope_key(scope_type, scope_id)
    page = _bounded_int(filters.get('page'), 1, 100000)
    page_size = _bounded_int(filters.get('page_size'), USAGE_DEFAULT_PAGE_SIZE, USAGE_MAX_PAGE_SIZE)
    where, parameters = _usage_filter(scope_key, filters)
    total = next(iter(container.query_items(
        query=f'SELECT VALUE COUNT(1) FROM c WHERE {where}',
        parameters=parameters, partition_key=scope_key,
    )), 0)
    items = list(container.query_items(
        query=f'SELECT * FROM c WHERE {where} ORDER BY c.last_used_at DESC OFFSET @offset LIMIT @limit',
        parameters=[
            *parameters,
            {'name': '@offset', 'value': (page - 1) * page_size},
            {'name': '@limit', 'value': page_size},
        ],
        partition_key=scope_key,
    ))
    return {
        'conversations': [public_usage_row(item) for item in items],
        'page': page, 'page_size': page_size, 'total': int(total or 0),
    }


def iter_workspace_conversation_usage(scope_type, scope_id, filters=None):
    """Yield every matching conversation, newest use first, for an export.

    Yields one row more than the export limit when there are more, so the caller can say so.
    """
    from config import cosmos_workspace_conversation_usage_container as container

    scope_key = usage_scope_key(scope_type, scope_id)
    where, parameters = _usage_filter(scope_key, filters or {})
    items = container.query_items(
        query=f'SELECT * FROM c WHERE {where} ORDER BY c.last_used_at DESC OFFSET 0 LIMIT @limit',
        parameters=[*parameters, {'name': '@limit', 'value': USAGE_EXPORT_MAX_ROWS + 1}],
        partition_key=scope_key, max_item_count=USAGE_MAX_PAGE_SIZE,
    )
    for item in items:
        yield public_usage_row(item)


def public_usage_row(item):
    """Metadata only, field by field, so a field added to the item is not exposed by accident."""
    return {
        'conversation_id': item.get('conversation_id'),
        'conversation_kind': item.get('conversation_kind'),
        'conversation_title': item.get('conversation_title') or '',
        'conversation_state': item.get('conversation_state') or USAGE_STATE_ACTIVE,
        'state_changed_at': item.get('state_changed_at'),
        'user': {
            'id': item.get('user_id'),
            'display_name': item.get('user_display_name') or '',
            'email': item.get('user_email') or '',
        },
        'first_used_at': item.get('first_used_at'),
        'last_used_at': item.get('last_used_at'),
        'turn_count': item.get('turn_count') or 0,
        'sources': item.get('sources') or [],
        # Added from saved history: its dates are approximate and its turns were not counted.
        'backfilled': item.get('backfilled') is True,
        'document_count': item.get('document_count') or 0,
        'documents_truncated': item.get('documents_truncated') is True,
        'documents': [
            {
                'document_id': entry.get('document_id'),
                'title': entry.get('title') or '',
                'file_name': entry.get('file_name') or '',
                'classification': entry.get('classification') or '',
                'relation': entry.get('relation') or 'owner',
                'first_used_at': entry.get('first_used_at'),
                'last_used_at': entry.get('last_used_at'),
                'turn_count': entry.get('turn_count') or 0,
            }
            for entry in item.get('documents') or []
        ],
        # A count, not names: a reader of this workspace may have no access to the others.
        'other_workspace_count': len(item.get('other_workspaces') or []),
    }
