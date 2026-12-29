# functions_conversation_access.py
"""Who may read a conversation that is not theirs, and for how long.

A group's Owner or Admin can be given a grant to read conversations that used the group's
documents. A grant is always the result of two people: the one who reads and a different one who
approved. It is read-only and time-limited, and it can be revoked.

``resolve_conversation_content_access`` is the one check. Every condition is read again each time,
so a revoked grant, a lost role, a changed workspace agreement or a setting turned off counts from
the next read. None of the functions that decide whether someone may use a conversation (send, edit,
delete, fork, export, join) know about grants, and they must not: that is what keeps a grant read-only.
``test_conversation_access_routes`` lists who may import this module.

Expiry is worked out from the dates and never stored, so no background task has to run for access
to end.

A legal workspace has a second way in: with case reading on, its Owner and Admins need no grant for
what ``functions_case_reading`` takes from the case's own copy. A grant that works is still used first,
because it covers more. No other kind of group has this.

``config`` is loaded inside functions, as in ``functions_workspace_conversation_usage``.
"""

import logging
from datetime import datetime, timedelta, timezone

from functions_activity_logging import log_conversation_access_event
from functions_appinsights import log_event
from functions_case_reading_policy import case_reading_enabled, case_team_may_read
from functions_group import check_group_status_allows_operation, find_group_by_id, get_user_role_in_group
from functions_settings import get_settings
from functions_workspace_conversation_usage import (
    USAGE_KIND_COLLABORATION,
    USAGE_KIND_PERSONAL,
    USAGE_STATE_ACTIVE,
    usage_item_id,
    usage_scope_key,
    workspace_conversation_list_enabled,
)
from functions_workspace_agreement import require_workspace_agreement
from functions_workspace_agreement_policy import ASK_ON_OPEN, WorkspaceAgreementError
from public_errors import PublicError, PublicValueError


# What a read rests on: an approval by someone else, or running the legal workspace whose record it is.
BASIS_GRANT = 'grant'
BASIS_CASE = 'case_record'
CONTENT_ACCESS_ENABLED_SETTING = 'enable_workspace_conversation_access_requests'
CONTENT_ACCESS_MAX_DAYS_SETTING = 'conversation_access_max_days'
CONTENT_ACCESS_DEFAULT_MAX_DAYS = 30
CONTENT_ACCESS_LONGEST_DAYS = 365
CONTENT_ACCESS_ROLES = ('Owner', 'Admin')
CONTENT_ACCESS_SCOPE_TYPE = 'group'

GRANT_ITEM_TYPE = 'conversation_access_grant'
GRANT_SCHEMA_VERSION = 1
GRANT_STATUS_ACTIVE = 'active'
GRANT_STATUS_REVOKED = 'revoked'
GRANT_STATUS_ENDED = 'ended'
GRANT_ENDED_ROLE_LOST = 'role_lost'
COVERAGE_CONVERSATIONS = 'conversations'
COVERAGE_WORKSPACE = 'workspace'
MAX_CONVERSATIONS_PER_GRANT = 200
JUSTIFICATION_MAX_LENGTH = 1000
CASE_NUMBER_MAX_LENGTH = 100
GRANT_WRITE_ATTEMPTS = 5
GRANTS_LISTED = 100
READABLE_KINDS = (USAGE_KIND_PERSONAL, USAGE_KIND_COLLABORATION)


class ConversationAccessError(PublicError):
    """The conversation may not be read. The message is written for the reader."""

    status_code = 403
    code = 'conversation_access_denied'
    message = 'You do not have approved access to this conversation.'

    def __init__(self):
        super().__init__(self.message)


class ConversationAccessNotFoundError(ConversationAccessError):
    """The feature is off here, or this conversation did not use the workspace."""

    status_code = 404
    code = 'conversation_access_not_found'
    message = 'Not found.'


class ConversationAccessDeletedError(ConversationAccessError):
    """The grant is good, but its conversation is gone."""

    status_code = 410
    code = 'conversation_deleted'
    message = 'This conversation was deleted, so it can no longer be read.'


class ConversationAccessUnavailableError(ConversationAccessError):
    """The check or its record could not be completed, so nothing is shown."""

    status_code = 503
    code = 'conversation_access_unavailable'
    message = 'This conversation can\'t be opened right now. Try again.'


def _text(value):
    return str(value or '').strip()


def utc_now():
    return datetime.now(timezone.utc)


def _parse_time(value):
    """An aware UTC time, or None when the stored value can't be read."""
    try:
        parsed = datetime.fromisoformat(_text(value))
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def _person(value):
    value = value if isinstance(value, dict) else {}
    return {name: _text(value.get(name)) for name in ('user_id', 'email', 'display_name')}


def content_access_enabled(settings, scope_type=CONTENT_ACCESS_SCOPE_TYPE):
    """Whether approved access works here. It needs the list that shows which conversations exist."""
    return (
        scope_type == CONTENT_ACCESS_SCOPE_TYPE
        and (settings or {}).get(CONTENT_ACCESS_ENABLED_SETTING) is True
        and workspace_conversation_list_enabled(settings, scope_type)
    )


def content_access_max_days(settings):
    """The longest a grant may last, in days."""
    value = (settings or {}).get(CONTENT_ACCESS_MAX_DAYS_SETTING)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return CONTENT_ACCESS_DEFAULT_MAX_DAYS
    return max(1, min(int(value), CONTENT_ACCESS_LONGEST_DAYS))


def grant_expires_at(grant, settings):
    """When the grant stops working: its own date, or sooner if the limit was lowered since."""
    granted_at, expires_at = _parse_time(grant.get('granted_at')), _parse_time(grant.get('expires_at'))
    if granted_at is None or expires_at is None:
        return None
    return min(expires_at, granted_at + timedelta(days=content_access_max_days(settings)))


def grant_is_usable(grant, settings, now=None):
    """Whether the grant itself still works. A grant whose dates can't be read does not."""
    expires_at = grant_expires_at(grant, settings)
    return (
        grant.get('status') == GRANT_STATUS_ACTIVE
        and expires_at is not None
        and (now or utc_now()) < expires_at
    )


def grant_covers(grant, usage):
    """Whether the grant includes this conversation, given its entry in the workspace's list."""
    coverage = grant.get('coverage') if isinstance(grant.get('coverage'), dict) else {}
    if coverage.get('mode') == COVERAGE_CONVERSATIONS:
        return usage.get('conversation_id') in (coverage.get('conversation_ids') or [])
    if coverage.get('mode') == COVERAGE_WORKSPACE:
        first_used, as_of = _parse_time(usage.get('first_used_at')), _parse_time(coverage.get('as_of'))
        return first_used is not None and as_of is not None and first_used <= as_of
    return False


def _active_grants(scope_key, user_id):
    from config import cosmos_conversation_access_grants_container as container
    return [
        grant for grant in container.query_items(
            query=(
                'SELECT * FROM c WHERE c.scope_key = @scope_key AND c.grantee.user_id = @user_id '
                'AND c.status = @status'
            ),
            parameters=[
                {'name': '@scope_key', 'value': scope_key},
                {'name': '@user_id', 'value': user_id},
                {'name': '@status', 'value': GRANT_STATUS_ACTIVE},
            ],
            partition_key=scope_key,
        )
        # Checked again here, so the answer does not rest on the query alone.
        if grant.get('type') == GRANT_ITEM_TYPE and grant.get('scope_key') == scope_key
        and (grant.get('grantee') or {}).get('user_id') == user_id
        and (grant.get('approved_by') or {}).get('user_id') not in (None, '', user_id)
    ]


def _update_active_grant(scope_key, grant_id, changes):
    """Apply ``changes`` to a grant that is still active. Returns the grant, or None if it was not."""
    from azure.core import MatchConditions
    from azure.cosmos.exceptions import CosmosAccessConditionFailedError, CosmosResourceNotFoundError
    from config import cosmos_conversation_access_grants_container as container

    for attempt in range(GRANT_WRITE_ATTEMPTS):
        try:
            grant = dict(container.read_item(item=grant_id, partition_key=scope_key))
        except CosmosResourceNotFoundError:
            return None
        if grant.get('type') != GRANT_ITEM_TYPE or grant.get('status') != GRANT_STATUS_ACTIVE:
            return None
        grant.update(changes)
        try:
            container.replace_item(
                item=grant_id, body=grant, etag=grant['_etag'], match_condition=MatchConditions.IfNotModified,
            )
            return grant
        except CosmosAccessConditionFailedError:
            if attempt == GRANT_WRITE_ATTEMPTS - 1:
                raise
    return None


def _end_grants_after_role_loss(scope_id, user_id):
    """End the grants of someone who no longer runs the group. The read is refused either way."""
    scope_key = usage_scope_key(CONTENT_ACCESS_SCOPE_TYPE, scope_id)
    try:
        for grant in _active_grants(scope_key, user_id):
            ended = _update_active_grant(scope_key, grant['id'], {
                'status': GRANT_STATUS_ENDED, 'ended_at': utc_now().isoformat(),
                'ended_reason': GRANT_ENDED_ROLE_LOST,
            })
            if ended:
                log_conversation_access_event(
                    'conversation_access_ended', user_id=user_id, user_email=ended['grantee'].get('email', ''),
                    group_id=scope_id, details=_grant_log_details(ended),
                )
    except Exception as error:
        log_event(
            '[CONVERSATION_ACCESS] The grants of a former Owner or Admin could not be ended.',
            extra={'group_id': scope_id, 'error_type': type(error).__name__},
            level=logging.ERROR, exceptionTraceback=True,
        )


def _grant_log_details(grant):
    coverage = grant.get('coverage') or {}
    return {
        'grant_id': grant.get('id'), 'approval_id': grant.get('approval_id'),
        'grantee': grant.get('grantee'), 'approved_by': grant.get('approved_by'),
        'coverage': coverage.get('mode'),
        'conversation_count': len(coverage.get('conversation_ids') or []) or None,
        'expires_at': grant.get('expires_at'), 'case_number': grant.get('case_number'),
        'reason': grant.get('revoke_reason') or grant.get('ended_reason') or grant.get('justification'),
    }


def assert_reader_runs_workspace(user_id, scope_type, scope_id, settings):
    """Return the group, or refuse someone who does not run it now or a workspace without the feature."""
    if not content_access_enabled(settings, scope_type) or not _text(user_id):
        raise ConversationAccessNotFoundError()
    return _assert_runs_group(user_id, scope_id, find_group_by_id(scope_id))


def _assert_runs_group(user_id, scope_id, group):
    if not group:
        raise ConversationAccessNotFoundError()
    if get_user_role_in_group(group, user_id) not in CONTENT_ACCESS_ROLES:
        _end_grants_after_role_loss(scope_id, user_id)
        raise ConversationAccessError()
    if not check_group_status_allows_operation(group, 'view')[0]:
        raise ConversationAccessError()
    return group


def assert_reader_may_read(user_id, scope_type, scope_id, settings):
    """``assert_reader_runs_workspace``, and the reader has accepted the group's current agreement.

    For asking to read and for reading. Seeing who has access and ending it don't need the agreement.
    Raises ``WorkspaceAgreementError`` when it is missing or can't be checked.
    """
    group = assert_reader_runs_workspace(user_id, scope_type, scope_id, settings)
    require_workspace_agreement(group, user_id, ASK_ON_OPEN, settings=settings)
    return group


def _read_usage(scope_type, scope_id, conversation_id):
    from azure.cosmos.exceptions import CosmosResourceNotFoundError
    from config import cosmos_workspace_conversation_usage_container

    try:
        usage = dict(cosmos_workspace_conversation_usage_container.read_item(
            item=usage_item_id(scope_type, scope_id, conversation_id),
            partition_key=usage_scope_key(scope_type, scope_id),
        ))
    except CosmosResourceNotFoundError:
        raise ConversationAccessNotFoundError() from None
    if usage.get('conversation_id') != conversation_id or usage.get('conversation_kind') not in READABLE_KINDS:
        raise ConversationAccessNotFoundError()
    return usage


def _usable_grant(user_id, usage, settings):
    now = utc_now()
    grants = [
        grant for grant in _active_grants(usage_scope_key(usage['scope_type'], usage['scope_id']), user_id)
        if grant_is_usable(grant, settings, now) and grant_covers(grant, usage)
    ]
    return max(grants, key=lambda entry: grant_expires_at(entry, settings), default=None)


def _is_live(usage):
    return (usage.get('conversation_state') or USAGE_STATE_ACTIVE) == USAGE_STATE_ACTIVE


def _granted(grant, usage, settings):
    return {
        'basis': BASIS_GRANT, 'grant': grant, 'usage': usage, 'settings': settings,
        'expires_at': grant_expires_at(grant, settings).isoformat(),
    }


def _resolve_for_case_team(user_id, group, conversation_id, settings):
    """The way in for a legal workspace. What it may show is decided turn by turn from the case's copy."""
    if not user_id:
        raise ConversationAccessNotFoundError()
    _assert_runs_group(user_id, group['id'], group)
    require_workspace_agreement(group, user_id, ASK_ON_OPEN, settings=settings)
    usage = _read_usage(CONTENT_ACCESS_SCOPE_TYPE, group['id'], conversation_id)
    can_ask = content_access_enabled(settings) and _is_live(usage)
    grant = _usable_grant(user_id, usage, settings) if can_ask else None
    if grant is not None:
        return _granted(grant, usage, settings)
    return {
        'basis': BASIS_CASE, 'grant': None, 'usage': usage, 'settings': settings, 'group': group,
        'expires_at': None, 'can_ask': can_ask,
    }


def assert_case_team_member(user_id, group, settings):
    """Refuse anyone who couldn't open this legal workspace's case record right now.

    For searching it. A grant doesn't count: it is for reading one conversation or a list of them.
    """
    if not _text(user_id) or not group or not case_team_may_read(group, settings):
        raise ConversationAccessNotFoundError()
    _assert_runs_group(user_id, group['id'], group)
    require_workspace_agreement(group, user_id, ASK_ON_OPEN, settings=settings)


def read_case_usage(group_id, conversation_id):
    """The entry of a conversation in a group's list, or a refusal when it isn't in it."""
    return _read_usage(CONTENT_ACCESS_SCOPE_TYPE, group_id, conversation_id)


def _resolve(user_id, scope_type, scope_id, conversation_id):
    settings = get_settings()
    if scope_type == CONTENT_ACCESS_SCOPE_TYPE and case_reading_enabled(settings):
        group = find_group_by_id(scope_id)
        if group and case_team_may_read(group, settings):
            return _resolve_for_case_team(user_id, group, conversation_id, settings)
    assert_reader_may_read(user_id, scope_type, scope_id, settings)
    usage = _read_usage(scope_type, scope_id, conversation_id)
    grant = _usable_grant(user_id, usage, settings)
    if grant is None:
        raise ConversationAccessError()
    # Last, so only someone with a grant learns this from here.
    if not _is_live(usage):
        raise ConversationAccessDeletedError()
    return _granted(grant, usage, settings)


def resolve_conversation_content_access(user_id, scope_type, scope_id, conversation_id):
    """Return what lets this person read the conversation, and its list entry, or refuse.

    Raises ``ConversationAccessError`` or one of its kinds, or ``WorkspaceAgreementError``. A check
    that can't be completed is a refusal.
    """
    try:
        return _resolve(_text(user_id), scope_type, scope_id, conversation_id)
    except (ConversationAccessError, WorkspaceAgreementError):
        raise
    except Exception as error:
        log_event(
            '[CONVERSATION_ACCESS] A read was refused because access could not be checked.',
            extra={'group_id': scope_id, 'conversation_id': conversation_id, 'error_type': type(error).__name__},
            level=logging.ERROR, exceptionTraceback=True,
        )
        raise ConversationAccessUnavailableError() from error


def public_grant_row(grant, settings):
    """A grant as its workspace may see it, field by field."""
    coverage = grant.get('coverage') or {}
    expires_at = grant_expires_at(grant, settings)
    return {
        'id': grant.get('id'),
        'status': grant.get('status'),
        'coverage': {
            'mode': coverage.get('mode'),
            'conversation_ids': list(coverage.get('conversation_ids') or []),
            'as_of': coverage.get('as_of'),
        },
        'grantee': _person(grant.get('grantee')),
        'approved_by': _person(grant.get('approved_by')),
        'justification': grant.get('justification') or '',
        'case_number': grant.get('case_number') or '',
        'granted_at': grant.get('granted_at'),
        'expires_at': expires_at.isoformat() if expires_at else None,
    }


def list_reader_grants(user_id, scope_type, scope_id):
    """The person's own grants in this workspace that still work, for marking what they can open."""
    try:
        settings = get_settings()
        user_id = _text(user_id)
        assert_reader_runs_workspace(user_id, scope_type, scope_id, settings)
        now = utc_now()
        return [
            public_grant_row(grant, settings)
            for grant in _active_grants(usage_scope_key(scope_type, scope_id), user_id)
            if grant_is_usable(grant, settings, now)
        ]
    except ConversationAccessError:
        raise
    except Exception as error:
        log_event(
            '[CONVERSATION_ACCESS] A reader\'s grants could not be listed.',
            extra={'group_id': scope_id, 'error_type': type(error).__name__},
            level=logging.ERROR, exceptionTraceback=True,
        )
        raise ConversationAccessUnavailableError() from error


def grant_id_for_approval(approval_id):
    """One grant per approval: carrying the same approval out twice finds the first."""
    return f'approval:{approval_id}'


def get_workspace_grant(group_id, grant_id):
    """One of the group's grants in any state, or None. The caller decides who may see it."""
    from azure.cosmos.exceptions import CosmosResourceNotFoundError
    from config import cosmos_conversation_access_grants_container as container

    try:
        grant = dict(container.read_item(
            item=grant_id, partition_key=usage_scope_key(CONTENT_ACCESS_SCOPE_TYPE, group_id),
        ))
    except CosmosResourceNotFoundError:
        return None
    return grant if grant.get('type') == GRANT_ITEM_TYPE else None


def list_workspace_grants(group_id, limit=GRANTS_LISTED):
    """The group's newest grants in any state. The caller decides who may see each one."""
    from config import cosmos_conversation_access_grants_container as container

    scope_key = usage_scope_key(CONTENT_ACCESS_SCOPE_TYPE, group_id)
    return list(container.query_items(
        query=(
            'SELECT * FROM c WHERE c.scope_key = @scope_key AND c.type = @type '
            'ORDER BY c.granted_at DESC OFFSET 0 LIMIT @limit'
        ),
        parameters=[
            {'name': '@scope_key', 'value': scope_key}, {'name': '@type', 'value': GRANT_ITEM_TYPE},
            {'name': '@limit', 'value': limit},
        ],
        partition_key=scope_key,
    ))


def checked_access_terms(settings, justification, case_number, days):
    """The reason, case number and length of a request or grant, or say what to correct."""
    justification, case_number = _text(justification), _text(case_number)
    if not justification:
        raise PublicValueError('Enter a reason for the request.')
    if len(justification) > JUSTIFICATION_MAX_LENGTH or len(case_number) > CASE_NUMBER_MAX_LENGTH:
        raise PublicValueError('The reason or case number is too long.')
    max_days = content_access_max_days(settings)
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= max_days:
        raise PublicValueError(f'Access can last between 1 and {max_days} days.')
    return justification, case_number, days


def checked_coverage(group_id, coverage):
    """What a request or grant covers, or say what to correct."""
    scope_key = usage_scope_key(CONTENT_ACCESS_SCOPE_TYPE, group_id)
    coverage = coverage if isinstance(coverage, dict) else {}
    if coverage.get('mode') == COVERAGE_WORKSPACE:
        as_of = _parse_time(coverage.get('as_of'))
        if as_of is None or as_of > utc_now():
            raise PublicValueError('The date the request covers is not valid.')
        return {'mode': COVERAGE_WORKSPACE, 'as_of': as_of.isoformat()}
    if coverage.get('mode') != COVERAGE_CONVERSATIONS or not isinstance(coverage.get('conversation_ids'), list):
        raise PublicValueError('Choose which conversations the request covers.')
    ids = sorted({_text(value) for value in coverage['conversation_ids']} - {''})
    if not ids or len(ids) > MAX_CONVERSATIONS_PER_GRANT:
        raise PublicValueError(f'Choose between 1 and {MAX_CONVERSATIONS_PER_GRANT} conversations.')
    from config import cosmos_workspace_conversation_usage_container as container
    listed = set(container.query_items(
        query=(
            'SELECT VALUE c.conversation_id FROM c WHERE c.scope_key = @scope_key '
            'AND ARRAY_CONTAINS(@conversation_ids, c.conversation_id)'
        ),
        parameters=[
            {'name': '@scope_key', 'value': scope_key}, {'name': '@conversation_ids', 'value': ids},
        ],
        partition_key=scope_key,
    ))
    if set(ids) - listed:
        raise PublicValueError('One of the conversations did not use this workspace\'s documents.')
    return {'mode': COVERAGE_CONVERSATIONS, 'conversation_ids': ids}


def create_conversation_access_grant(
    group_id, *, approval_id, grantee, approved_by, coverage, justification, days, case_number='',
    owner_notified=False, subject_user_ids=(),
):
    """Create the grant an approved request stands for, once, and return it.

    The caller has decided that ``approved_by`` may approve. This still refuses a grant with one
    person behind it, one with no approval, and one for somebody who does not run the group.
    ``subject_user_ids`` are the people whose conversations it covers, kept so that the grant can be
    hidden from them.
    """
    from azure.cosmos.exceptions import CosmosResourceExistsError
    from config import cosmos_conversation_access_grants_container as container

    settings = get_settings()
    if not content_access_enabled(settings):
        raise PublicValueError('Approved access to conversations is not turned on.')
    approval_id, grantee, approved_by = _text(approval_id), _person(grantee), _person(approved_by)
    if not approval_id or not grantee['user_id'] or not approved_by['user_id']:
        raise PublicValueError('Access needs an approved request.')
    if grantee['user_id'].lower() == approved_by['user_id'].lower():
        raise PublicValueError('Someone else has to approve this request.')
    justification, case_number, days = checked_access_terms(settings, justification, case_number, days)
    if get_user_role_in_group(find_group_by_id(group_id), grantee['user_id']) not in CONTENT_ACCESS_ROLES:
        raise PublicValueError('Only the group\'s Owner and Admins can be given access.')

    scope_key = usage_scope_key(CONTENT_ACCESS_SCOPE_TYPE, group_id)
    now = utc_now()
    grant = {
        'id': grant_id_for_approval(approval_id),
        'type': GRANT_ITEM_TYPE,
        'schema_version': GRANT_SCHEMA_VERSION,
        'scope_key': scope_key,
        'scope_type': CONTENT_ACCESS_SCOPE_TYPE,
        'scope_id': group_id,
        'status': GRANT_STATUS_ACTIVE,
        'coverage': checked_coverage(group_id, coverage),
        'grantee': grantee,
        'approved_by': approved_by,
        'approval_id': approval_id,
        'justification': justification,
        'case_number': case_number,
        'granted_at': now.isoformat(),
        'expires_at': (now + timedelta(days=days)).isoformat(),
        'owner_notified': owner_notified is True,
        'subject_user_ids': sorted({_text(value) for value in subject_user_ids} - {''}),
    }
    try:
        container.create_item(body=grant)
    except CosmosResourceExistsError:
        return dict(container.read_item(item=grant['id'], partition_key=scope_key))
    log_conversation_access_event(
        'conversation_access_granted', user_id=approved_by['user_id'], user_email=approved_by['email'],
        group_id=group_id, details=_grant_log_details(grant),
    )
    return grant


def revoke_conversation_access_grant(group_id, grant_id, *, revoked_by, reason=''):
    """End a grant now. The caller has decided that ``revoked_by`` may. Returns None if none was active."""
    revoked_by, reason = _person(revoked_by), _text(reason)[:JUSTIFICATION_MAX_LENGTH]
    if not revoked_by['user_id']:
        raise PublicValueError('Say who is ending the access.')
    grant = _update_active_grant(usage_scope_key(CONTENT_ACCESS_SCOPE_TYPE, group_id), grant_id, {
        'status': GRANT_STATUS_REVOKED, 'revoked_at': utc_now().isoformat(),
        'revoked_by': revoked_by, 'revoke_reason': reason,
    })
    if grant:
        log_conversation_access_event(
            'conversation_access_revoked', user_id=revoked_by['user_id'], user_email=revoked_by['email'],
            group_id=group_id, details=_grant_log_details(grant),
        )
    return grant
