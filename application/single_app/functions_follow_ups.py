# functions_follow_ups.py
"""Follow-ups: what a group is still waiting on or looking for.

One container, ``group_follow_ups``, partitioned by group, holds two kinds of record:

- ``follow_up``: a title, what would settle it, who it is assigned to, a due date and tags. It is
  open or closed.
- ``note``: one entry in a follow-up's history. A note someone wrote, or what an edit changed with
  the values before and after. A note is never changed.

A change to a follow-up and its history entry are saved in one transaction, so no change is ever
missing from the history. Nobody can delete a follow-up or a note: one added by mistake is closed
with that reason. Only deleting the whole group removes them, which a legal hold refuses.

Every member reads the list, adds follow-ups and writes notes. ``functions_follow_ups_policy``
decides the rest. ``open_group`` is the only place membership, the workspace agreement, the group's
status and an archive are checked, and every function a person reaches goes through it.

``config`` is loaded inside functions, as in ``functions_legal_hold``.
"""

import logging
import uuid
from datetime import date, datetime, timezone

from azure.cosmos.exceptions import CosmosBatchOperationError, CosmosResourceExistsError, CosmosResourceNotFoundError

from cosmos_document_utils import normalize_cosmos_document
from functions_appinsights import log_event
from functions_follow_ups_policy import (
    MANAGER_ROLES, MEMBER_ROLES, RECORD_FOLLOW_UP, RECORD_NOTE, STATUS_CLOSED, STATUS_OPEN, follow_up_operations,
)
from functions_group import assert_group_role, check_group_status_allows_operation, find_group_by_id
from functions_legal_hold import assert_group_data_deletable, assert_group_editable
from public_errors import PublicError, PublicLookupError, PublicPermissionError, PublicValueError


CLOSED_REASONS = ('resolved', 'no_longer_needed', 'added_by_mistake')

TITLE_MAX_LENGTH = 200
DETAIL_MAX_LENGTH = 4000
NOTE_MAX_LENGTH = 4000
RESOLUTION_MAX_LENGTH = 2000
MAX_TAGS = 20
MAX_SEARCH_TEXTS = 3
SEARCH_TEXT_MAX_LENGTH = 200
SEARCH_MAX_LENGTH = 200
DEFAULT_PAGE_SIZE = 25
MAX_PAGE_SIZE = 100
HISTORY_LIMIT = 100
READ_ONLY_MESSAGE = 'This group is read-only right now, so follow-ups can\'t be changed.'
MAX_HISTORY_LIMIT = 1000

EDITABLE_FIELDS = ('title', 'detail', 'assigned_to', 'due_on', 'tags', 'look_outside', 'search_text')
# What monitoring's web search looks for. A change to one of these can ask for earlier results again.
WORDING_FIELDS = ('title', 'detail', 'search_text')


class FollowUpConflictError(PublicError):
    """The follow-up is not in the state the change needs, or someone else changed it first."""


def _now():
    return datetime.now(timezone.utc).isoformat()


def _container():
    from config import cosmos_group_follow_ups_container
    return cosmos_group_follow_ups_container


# ---------------------------------------------------------------------------
# Who may do what
# ---------------------------------------------------------------------------

def open_group(user_id, group_id, *, write=False, read_only_message=READ_ONLY_MESSAGE):
    """Return the group and this member's role, or refuse.

    A change shows the follow-up and its history too, so it asks for the agreement as reading does.
    Monitoring's findings are about this list, so they are opened here too.
    """
    role = assert_group_role(user_id, group_id, allowed_roles=MEMBER_ROLES, agreement='open')
    group = find_group_by_id(group_id)
    if not group:
        raise PublicLookupError('Group not found.')
    allowed, reason = check_group_status_allows_operation(group, 'view')
    if not allowed:
        raise PublicPermissionError(reason)
    if write:
        assert_group_editable(group_id)
        if not _group_is_writable(group):
            raise PublicPermissionError(read_only_message)
    return group, role


def _group_is_writable(group):
    return check_group_status_allows_operation(group, 'upload')[0]


def _require_operation(follow_up, operation, *, user_id, role):
    if operation not in follow_up_operations(follow_up, user_id=user_id, role=role, writable=True):
        raise PublicPermissionError({
            'edit': 'Only the Owner, Admins, the person it is assigned to, or the person who added it while it is '
                    'open can edit this follow-up.',
            'assign': 'Only the Owner and Admins can assign a follow-up.',
            'close': 'Only the Owner, Admins and the person it is assigned to can close a follow-up.',
            'reopen': 'Only the Owner, Admins and the person it is assigned to can reopen a follow-up.',
        }[operation])


def _member_names(group):
    """The group's current members as ``{user id: display name}``."""
    owner = group.get('owner') or {}
    names = {
        user['userId']: user.get('displayName') or user.get('email') or 'Unknown member'
        for user in group.get('users') or [] if user.get('userId')
    }
    if owner.get('id'):
        names[owner['id']] = owner.get('displayName') or owner.get('email') or names.get(owner['id']) or 'Owner'
    return names


# ---------------------------------------------------------------------------
# What a person sends
# ---------------------------------------------------------------------------

def _body(body, allowed):
    if not isinstance(body, dict):
        raise PublicValueError('Send the follow-up\'s details.')
    unknown = sorted(set(body) - set(allowed))
    if unknown:
        raise PublicValueError('The request has a field that is not recognized.')
    return body


def _clean_text(value, label, limit, *, required=False):
    if value is None:
        value = ''
    if not isinstance(value, str):
        raise PublicValueError(f'{label} must be text.')
    value = value.strip()
    if required and not value:
        raise PublicValueError(f'{label} is required.')
    if len(value) > limit:
        raise PublicValueError(f'{label} can have up to {limit:,} characters.')
    return value


def _clean_due_on(value):
    if value in (None, ''):
        return None
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError):
        parsed = None
    if parsed is None or parsed.isoformat() != value:
        raise PublicValueError('Write the due date as YYYY-MM-DD.')
    return value


def _clean_tags(value, group, current=()):
    """Tags come from the group's own tags. One the follow-up already has may stay."""
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(tag, str) for tag in value):
        raise PublicValueError('Tags must be a list of names.')
    tags = list(dict.fromkeys(value))
    if len(tags) > MAX_TAGS:
        raise PublicValueError(f'A follow-up can have up to {MAX_TAGS} tags.')
    if set(tags) - set(group.get('tag_definitions') or {}) - set(current):
        raise PublicValueError('Choose tags this group already has.')
    return tags


def _clean_assigned_to(value, group):
    if value in (None, ''):
        return None
    names = _member_names(group)
    if not isinstance(value, str) or value not in names:
        raise PublicValueError('Choose a current member of this group.')
    return {'user_id': value, 'display_name': names[value]}


def _clean_look_outside(value):
    if value is not None and type(value) is not bool:
        raise PublicValueError('Choose whether monitoring may look for this outside the workspace.')
    return value


def _clean_search_text(value):
    """The exact texts monitoring may send to a web search, instead of the title."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise PublicValueError('Send the search texts as a list.')
    texts = [' '.join(_clean_text(text, 'A search text', SEARCH_TEXT_MAX_LENGTH).split()) for text in value]
    texts = list(dict.fromkeys(text for text in texts if text))
    if len(texts) > MAX_SEARCH_TEXTS:
        raise PublicValueError(f'A follow-up can have up to {MAX_SEARCH_TEXTS} search texts.')
    return texts


def _clean_field(name, value, group, current=None):
    if name == 'title':
        return _clean_text(value, 'The title', TITLE_MAX_LENGTH, required=True)
    if name == 'detail':
        return _clean_text(value, 'The detail', DETAIL_MAX_LENGTH)
    if name == 'due_on':
        return _clean_due_on(value)
    if name == 'tags':
        return _clean_tags(value, group, (current or {}).get('tags') or ())
    if name == 'look_outside':
        return _clean_look_outside(value)
    if name == 'search_text':
        return _clean_search_text(value)
    return _clean_assigned_to(value, group)


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------

def _person(user):
    return {'user_id': user['user_id'], 'display_name': user.get('display_name') or 'Unknown member'}


def _history_entry(follow_up, kind, user, moment, *, text='', reason='', changes=()):
    return {
        'id': str(uuid.uuid4()), 'group_id': follow_up['group_id'], 'record_type': RECORD_NOTE,
        'follow_up_id': follow_up['id'], 'kind': kind, 'text': text, 'reason': reason,
        'changes': list(changes), 'by': _person(user), 'at': moment,
    }


def _stored_follow_up(group_id, follow_up_id):
    try:
        follow_up = normalize_cosmos_document(
            _container().read_item(item=follow_up_id, partition_key=group_id)
        )
    except CosmosResourceNotFoundError:
        follow_up = {}
    if follow_up.get('record_type') != RECORD_FOLLOW_UP or follow_up.get('group_id') != group_id:
        raise PublicLookupError('This follow-up was not found.')
    return follow_up


def _opened_follow_up(group_id, follow_up_id, revision):
    """The stored follow-up, when it is still the one the person was looking at."""
    follow_up = _stored_follow_up(group_id, follow_up_id)
    if not isinstance(revision, str) or not revision:
        raise PublicValueError('Send the revision you opened.')
    if follow_up.get('_etag') != revision:
        raise _changed()
    return follow_up


def _changed():
    return FollowUpConflictError('Someone else changed this follow-up. Refresh to see the latest, then try again.')


def _save_change(follow_up, entry):
    """Save the follow-up and its history entry together, or neither."""
    body = {key: value for key, value in follow_up.items() if not key.startswith('_')}
    try:
        _container().execute_item_batch(
            batch_operations=[
                ('replace', (follow_up['id'], body), {'if_match_etag': follow_up['_etag']}),
                ('create', (entry,)),
            ],
            partition_key=follow_up['group_id'],
        )
    except CosmosBatchOperationError as error:
        if error.status_code == 412:
            raise _changed() from error
        raise
    return _stored_follow_up(follow_up['group_id'], follow_up['id'])


def _query(group_id, select, conditions, parameters, tail=''):
    return _container().query_items(
        query=f'SELECT {select} FROM c WHERE {" AND ".join(conditions)}{tail}',
        parameters=[{'name': name, 'value': value} for name, value in parameters.items()],
        partition_key=group_id,
    )


def _count(group_id, conditions, parameters):
    return int(next(iter(_query(group_id, 'VALUE COUNT(1)', conditions, parameters)), 0))


# ---------------------------------------------------------------------------
# What a person sees
# ---------------------------------------------------------------------------

def _payload(follow_up, *, user_id, role, writable):
    return {
        **{name: follow_up.get(name) for name in (
            'id', 'title', 'detail', 'status', 'closed_reason', 'resolution_note', 'assigned_to', 'due_on',
            'tags', 'created_by', 'created_at', 'updated_by', 'updated_at', 'closed_by', 'closed_at',
            'look_outside',
        )},
        'search_text': follow_up.get('search_text') or [],
        'revision': follow_up.get('_etag'),
        'operations': follow_up_operations(follow_up, user_id=user_id, role=role, writable=writable),
    }


def _entry_payload(entry):
    return {name: entry.get(name) for name in ('id', 'kind', 'text', 'reason', 'changes', 'finding_id', 'by', 'at')}


def _whole_number(value, default, limit):
    try:
        return min(max(int(value), 1), limit)
    except (TypeError, ValueError):
        return default


def list_follow_ups(user_id, group_id, filters):
    """One page of the group's follow-ups, with how many are open, closed and assigned to the reader."""
    group, role = open_group(user_id, group_id)
    status = filters.get('status') or STATUS_OPEN
    if status not in (STATUS_OPEN, STATUS_CLOSED):
        raise PublicValueError('The status is open or closed.')
    page = _whole_number(filters.get('page'), 1, 100000)
    page_size = _whole_number(filters.get('page_size'), DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE)

    kind = 'c.record_type = @record_type'
    has_status, is_assigned = 'c.status = @status', 'c.assigned_to.user_id = @assigned_to'
    conditions = [kind, has_status]
    parameters = {'@record_type': RECORD_FOLLOW_UP, '@status': status}
    if filters.get('assigned_to'):
        conditions.append(is_assigned)
        parameters['@assigned_to'] = user_id if filters['assigned_to'] == 'me' else filters['assigned_to']
    if filters.get('tag'):
        conditions.append('ARRAY_CONTAINS(c.tags, @tag)')
        parameters['@tag'] = filters['tag']
    if filters.get('search'):
        conditions.append('(CONTAINS(c.title, @search, true) OR CONTAINS(c.detail, @search, true))')
        parameters['@search'] = filters['search'][:SEARCH_MAX_LENGTH]

    rows = _query(
        group_id, '*', conditions, {**parameters, '@offset': (page - 1) * page_size, '@limit': page_size},
        ' ORDER BY c.updated_at DESC OFFSET @offset LIMIT @limit',
    )
    writable = _group_is_writable(group)
    return {
        'follow_ups': [
            _payload(normalize_cosmos_document(row), user_id=user_id, role=role, writable=writable) for row in rows
        ],
        'page': page, 'page_size': page_size, 'total': _count(group_id, conditions, parameters),
        'counts': {
            STATUS_OPEN: _count(group_id, [kind, has_status], {
                '@record_type': RECORD_FOLLOW_UP, '@status': STATUS_OPEN}),
            STATUS_CLOSED: _count(group_id, [kind, has_status], {
                '@record_type': RECORD_FOLLOW_UP, '@status': STATUS_CLOSED}),
            'mine': _count(group_id, [kind, has_status, is_assigned], {
                '@record_type': RECORD_FOLLOW_UP, '@status': STATUS_OPEN, '@assigned_to': user_id}),
        },
        'can_add': writable,
    }


def read_follow_up(user_id, group_id, follow_up_id, history_limit=None):
    """One follow-up with its history, newest entry first."""
    group, role = open_group(user_id, group_id)
    return _with_history(
        _stored_follow_up(group_id, follow_up_id), user_id=user_id, role=role,
        writable=_group_is_writable(group), limit=_whole_number(history_limit, HISTORY_LIMIT, MAX_HISTORY_LIMIT),
    )


def _with_history(follow_up, *, user_id, role, writable=True, limit=HISTORY_LIMIT):
    entries = [normalize_cosmos_document(entry) for entry in _query(
        follow_up['group_id'], '*', ['c.record_type = @record_type', 'c.follow_up_id = @follow_up_id'],
        # One more than is shown says whether there are earlier ones.
        {'@record_type': RECORD_NOTE, '@follow_up_id': follow_up['id'], '@limit': limit + 1},
        ' ORDER BY c.at DESC OFFSET 0 LIMIT @limit',
    )]
    return {
        'follow_up': _payload(follow_up, user_id=user_id, role=role, writable=writable),
        'history': [_entry_payload(entry) for entry in entries[:limit]],
        'history_has_more': len(entries) > limit,
    }


def follow_up_form_options(user_id, group_id):
    """The tags and, for someone who can assign, the people a follow-up can use."""
    group, role = open_group(user_id, group_id)
    people = _member_names(group) if role in MANAGER_ROLES else {}
    return {
        'tags': sorted(group.get('tag_definitions') or {}, key=str.casefold),
        'people': sorted(
            ({'user_id': member_id, 'display_name': name} for member_id, name in people.items()),
            key=lambda person: person['display_name'].casefold(),
        ),
        'can_assign': role in MANAGER_ROLES,
    }


# ---------------------------------------------------------------------------
# Changes. ``user`` is the signed-in person: ``{'user_id', 'display_name'}``.
# ---------------------------------------------------------------------------

def create_follow_up(user, group_id, body):
    group, role = open_group(user['user_id'], group_id, write=True)
    body = _body(body, EDITABLE_FIELDS)
    fields = {name: _clean_field(name, body.get(name), group) for name in EDITABLE_FIELDS}
    if fields['assigned_to'] and role not in MANAGER_ROLES:
        raise PublicPermissionError('Only the Owner and Admins can assign a follow-up.')
    moment, person = _now(), _person(user)
    follow_up = {
        'id': str(uuid.uuid4()), 'group_id': group_id, 'record_type': RECORD_FOLLOW_UP, **fields,
        'status': STATUS_OPEN, 'closed_reason': None, 'resolution_note': '',
        'created_by': person, 'created_at': moment, 'updated_by': person, 'updated_at': moment,
        'closed_by': None, 'closed_at': None,
    }
    assigned = [{'field': 'assigned_to', 'before': None, 'after': fields['assigned_to']}] if fields['assigned_to'] else []
    entry = _history_entry(follow_up, 'created', user, moment, changes=assigned)
    _container().execute_item_batch(
        batch_operations=[('create', (follow_up,)), ('create', (entry,))], partition_key=group_id,
    )
    return _with_history(_stored_follow_up(group_id, follow_up['id']), user_id=user['user_id'], role=role)


def update_follow_up(user, group_id, follow_up_id, body):
    """Change the fields that were sent. Returns the follow-up and the names of what changed.

    ``check_outside_again`` goes with a change to the wording. Web results that were not relevant to
    the old wording, or whose finding was dismissed, are then judged again. Without it they are not.
    """
    group, role = open_group(user['user_id'], group_id, write=True)
    body = _body(body, ('revision', 'check_outside_again', *EDITABLE_FIELDS))
    if type(body.get('check_outside_again', False)) is not bool:
        raise PublicValueError('Choose whether earlier results are checked again.')
    follow_up = _opened_follow_up(group_id, follow_up_id, body.get('revision'))
    _require_operation(follow_up, 'edit', user_id=user['user_id'], role=role)
    changes = []
    for name in EDITABLE_FIELDS:
        if name not in body:
            continue
        before = follow_up.get(name) or ([] if name == 'search_text' else follow_up.get(name))
        # Someone who has left stays on the follow-up until it is assigned to someone else.
        if name == 'assigned_to' and body[name] and (before or {}).get('user_id') == body[name]:
            continue
        after = _clean_field(name, body[name], group, follow_up)
        if after != before:
            changes.append({'field': name, 'before': before, 'after': after})
    if any(change['field'] == 'assigned_to' for change in changes):
        _require_operation(follow_up, 'assign', user_id=user['user_id'], role=role)
    if body.get('check_outside_again'):
        if not any(change['field'] in WORDING_FIELDS for change in changes):
            raise PublicValueError('Change the title, the detail or the search text to check earlier results again.')
        before = follow_up.get('outside_round') or 0
        changes.append({'field': 'outside_round', 'before': before, 'after': before + 1})
    if changes:
        moment = _now()
        follow_up.update({change['field']: change['after'] for change in changes})
        follow_up.update({'updated_by': _person(user), 'updated_at': moment})
        follow_up = _save_change(follow_up, _history_entry(follow_up, 'edited', user, moment, changes=changes))
    return (
        _with_history(follow_up, user_id=user['user_id'], role=role),
        [change['field'] for change in changes],
    )


def add_follow_up_note(user, group_id, follow_up_id, body):
    """Add a note. The follow-up itself is not changed, so an edit someone has open still saves."""
    _group, role = open_group(user['user_id'], group_id, write=True)
    text = _clean_text(_body(body, ('text',)).get('text'), 'The note', NOTE_MAX_LENGTH, required=True)
    follow_up = _stored_follow_up(group_id, follow_up_id)
    _container().create_item(body=_history_entry(follow_up, 'note', user, _now(), text=text))
    return _with_history(follow_up, user_id=user['user_id'], role=role)


def link_finding(user, group_id, follow_up_id, finding_id, statement):
    """Note on a follow-up that ``user`` accepted a finding about it. The follow-up stays as it is.

    The caller has already decided that ``user`` may accept it. Linking a finding again changes nothing.
    """
    follow_up = _stored_follow_up(group_id, follow_up_id)
    entry = _history_entry(follow_up, 'finding_linked', user, _now(), text=statement)
    entry.update(id=f'finding:{finding_id}', finding_id=finding_id)
    try:
        _container().create_item(body=entry)
    except CosmosResourceExistsError:
        pass  # The finding was accepted before, reopened and accepted again.


def list_open_follow_ups(group_id):
    """Every open follow-up of the group, for its monitor. Not for a request: it checks no one."""
    rows = _query(
        group_id, 'c.id, c.title, c.detail, c.look_outside, c.search_text, c.outside_round', ['c.record_type = @record_type', 'c.status = @status'],
        {'@record_type': RECORD_FOLLOW_UP, '@status': STATUS_OPEN},
    )
    return sorted((normalize_cosmos_document(row) for row in rows), key=lambda row: row['id'])


def close_follow_up(user, group_id, follow_up_id, body):
    _group, role = open_group(user['user_id'], group_id, write=True)
    body = _body(body, ('revision', 'reason', 'note'))
    reason = body.get('reason')
    if reason not in CLOSED_REASONS:
        raise PublicValueError('Choose why the follow-up is being closed.')
    note = _clean_text(body.get('note'), 'The note', RESOLUTION_MAX_LENGTH)
    follow_up = _opened_follow_up(group_id, follow_up_id, body.get('revision'))
    if follow_up['status'] != STATUS_OPEN:
        raise FollowUpConflictError('This follow-up is already closed.')
    _require_operation(follow_up, 'close', user_id=user['user_id'], role=role)
    moment, person = _now(), _person(user)
    follow_up.update({
        'status': STATUS_CLOSED, 'closed_reason': reason, 'resolution_note': note,
        'closed_by': person, 'closed_at': moment, 'updated_by': person, 'updated_at': moment,
    })
    follow_up = _save_change(follow_up, _history_entry(follow_up, 'closed', user, moment, text=note, reason=reason))
    return _with_history(follow_up, user_id=user['user_id'], role=role)


def reopen_follow_up(user, group_id, follow_up_id, body):
    """Open it again. Why it was closed stays in the history."""
    _group, role = open_group(user['user_id'], group_id, write=True)
    follow_up = _opened_follow_up(group_id, follow_up_id, _body(body, ('revision',)).get('revision'))
    if follow_up['status'] != STATUS_CLOSED:
        raise FollowUpConflictError('This follow-up is already open.')
    _require_operation(follow_up, 'reopen', user_id=user['user_id'], role=role)
    moment = _now()
    follow_up.update({
        'status': STATUS_OPEN, 'closed_reason': None, 'resolution_note': '', 'closed_by': None, 'closed_at': None,
        'updated_by': _person(user), 'updated_at': moment,
    })
    follow_up = _save_change(follow_up, _history_entry(follow_up, 'reopened', user, moment))
    return _with_history(follow_up, user_id=user['user_id'], role=role)


def delete_group_follow_ups(group_id):
    """Remove a deleted group's follow-ups and their history. Returns whether all of them are gone.

    Call it only after the group's own record was deleted: that delete is the one a legal hold placed
    at the last moment can still stop.
    """
    try:
        assert_group_data_deletable(group_id)
        for record_id in list(_query(group_id, 'VALUE c.id', ['c.group_id = @group_id'], {'@group_id': group_id})):
            _container().delete_item(item=record_id, partition_key=group_id)
        return True
    except Exception as error:
        log_event(
            '[FOLLOW_UPS] A deleted group\'s follow-ups could not all be removed.',
            extra={'group_id': group_id, 'error_type': type(error).__name__},
            level=logging.ERROR, exceptionTraceback=True,
        )
        return False
