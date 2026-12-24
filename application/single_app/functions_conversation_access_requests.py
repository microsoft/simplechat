# functions_conversation_access_requests.py
"""Ask to read a group's conversations, carry out the approval, and end the access.

A group's Owner or Admin asks. The request is an approval of type ``view_workspace_conversations``,
decided through the approvals API by a different person (``functions_conversation_access_review``).
Approving it creates one grant (``functions_conversation_access``), which is only ever read-only.

``config`` is loaded inside functions, as in ``functions_conversation_access``.
"""

import logging
from datetime import timedelta

from functions_appinsights import log_event
from functions_approvals import (
    STATUS_APPROVED, STATUS_PENDING, TYPE_VIEW_WORKSPACE_CONVERSATIONS, create_approval_request, list_pending_group_requests,
)
from functions_conversation_access import (
    CONTENT_ACCESS_SCOPE_TYPE,
    COVERAGE_CONVERSATIONS,
    MAX_CONVERSATIONS_PER_GRANT,
    READABLE_KINDS,
    ConversationAccessError,
    ConversationAccessNotFoundError,
    assert_reader_may_read,
    assert_reader_runs_workspace,
    checked_access_terms,
    checked_coverage,
    content_access_max_days,
    create_conversation_access_grant,
    get_workspace_grant,
    grant_covers,
    grant_id_for_approval,
    grant_is_usable,
    list_workspace_grants,
    public_grant_row,
    revoke_conversation_access_grant,
    utc_now,
)
from functions_conversation_access_review import (
    can_decide_access_request,
    can_see_access_request,
    hidden_from_subject,
    is_platform_administrator,
    owner_notice_rule,
    owners_will_be_told,
    runs_group,
)
from functions_notifications import create_notification
from functions_settings import get_settings
from functions_workspace_conversation_usage import USAGE_KIND_COLLABORATION, USAGE_STATE_ACTIVE, usage_scope_key
from public_errors import PublicValueError


OFFERED_DAYS = (7, 30, 90)
OWNER_NOTICE_TYPE = 'conversation_access_approved'
MAX_NAMED_PEOPLE = 3


class ConversationAccessRequestConflictError(ConversationAccessError):
    """The same request already waits, or the access already ended."""

    status_code = 409
    code = 'conversation_access_conflict'

    def __init__(self, message):
        self.message = message
        super().__init__()


def _covered_conversations(group_id, coverage):
    """The conversations a grant with this coverage would open now, as the group's list has them."""
    from config import cosmos_workspace_conversation_usage_container as container

    scope_key = usage_scope_key(CONTENT_ACCESS_SCOPE_TYPE, group_id)
    where, parameters = 'c.scope_key = @scope_key', [{'name': '@scope_key', 'value': scope_key}]
    if coverage['mode'] == COVERAGE_CONVERSATIONS:
        where += ' AND ARRAY_CONTAINS(@conversation_ids, c.conversation_id)'
        parameters.append({'name': '@conversation_ids', 'value': coverage['conversation_ids']})
    rows = container.query_items(
        query=(
            'SELECT c.conversation_id, c.conversation_title, c.conversation_kind, c.conversation_state, '
            'c.first_used_at, c.user_id, c.user_display_name, c.user_email, c.actor_user_ids '
            f'FROM c WHERE {where}'
        ),
        parameters=parameters, partition_key=scope_key,
    )
    return [
        row for row in rows
        if row.get('conversation_kind') in READABLE_KINDS
        and (row.get('conversation_state') or USAGE_STATE_ACTIVE) == USAGE_STATE_ACTIVE
        and grant_covers({'coverage': coverage}, row)
    ]


def _people_in(conversations):
    """Everyone whose conversation this is: the owner, who asked in it, and who takes part."""
    from config import cosmos_collaboration_conversations_container as shared_container

    people = {
        person for row in conversations for person in (row.get('user_id'), *(row.get('actor_user_ids') or []))
    }
    shared_ids = [
        row['conversation_id'] for row in conversations if row['conversation_kind'] == USAGE_KIND_COLLABORATION
    ]
    if shared_ids:
        for participants in shared_container.query_items(
            query='SELECT VALUE c.accepted_participant_ids FROM c WHERE ARRAY_CONTAINS(@conversation_ids, c.id)',
            parameters=[{'name': '@conversation_ids', 'value': shared_ids}],
            enable_cross_partition_query=True,
        ):
            people.update(participants or [])
    return sorted(people - {None, ''})


def _people_to_tell(conversations, people, requester_id):
    """How many people an approver decides about, and the names the group's list has for the first few."""
    told = [person for person in people if person != requester_id]
    known = {row.get('user_id'): row.get('user_display_name') or row.get('user_email') for row in conversations}
    names = sorted({known[person] for person in told if known.get(person)})
    return {'count': len(told), 'names': names[:MAX_NAMED_PEOPLE]}


def request_access(group_id, *, user_id, email, name, coverage, justification, days, case_number=''):
    """Ask for access to some of a group's conversations. Returns the pending request."""
    settings = get_settings()
    group = assert_reader_may_read(user_id, CONTENT_ACCESS_SCOPE_TYPE, group_id, settings)
    justification, case_number, days = checked_access_terms(settings, justification, case_number, days)
    coverage = coverage if isinstance(coverage, dict) else {}
    if coverage.get('mode') != COVERAGE_CONVERSATIONS:
        # "Everything listed" means as of when the person asked, by the server's clock.
        coverage = {**coverage, 'as_of': utc_now().isoformat()}
    coverage = checked_coverage(group_id, coverage)
    conversations = _covered_conversations(group_id, coverage)
    if not conversations:
        raise PublicValueError('There is no conversation here that can be read.')
    if coverage['mode'] == COVERAGE_CONVERSATIONS and len(conversations) < len(coverage['conversation_ids']):
        raise PublicValueError('One of the conversations was deleted or can\'t be read. Refresh the list and choose again.')
    for pending in list_pending_group_requests(group_id, TYPE_VIEW_WORKSPACE_CONVERSATIONS):
        asked = pending['metadata']['coverage']
        if pending.get('requester_id') == user_id and asked['mode'] == coverage['mode'] and (
            asked.get('conversation_ids') == coverage.get('conversation_ids')
        ):
            raise ConversationAccessRequestConflictError('You already asked for this. It is waiting for a decision.')

    people = _people_in(conversations)
    metadata = {
        'coverage': coverage, 'days': days, 'case_number': case_number,
        'conversation_count': len(conversations), 'subject_user_ids': people,
        'people_to_tell': _people_to_tell(conversations, people, user_id),
    }
    if coverage['mode'] == COVERAGE_CONVERSATIONS:
        metadata['conversations'] = [
            {
                'id': row['conversation_id'], 'title': row.get('conversation_title') or '',
                'person': row.get('user_display_name') or row.get('user_email') or '',
            }
            for row in conversations
        ]
    approval = create_approval_request(
        request_type=TYPE_VIEW_WORKSPACE_CONVERSATIONS, group_id=group['id'], requester_id=user_id,
        requester_email=email, requester_name=name or email, reason=justification, metadata=metadata,
    )
    return _request_row(approval, user_id)


def _request_row(approval, user_id):
    metadata = approval['metadata']
    coverage = metadata['coverage']
    return {
        'id': approval['id'], 'reason': approval.get('reason') or '',
        'requested_by': approval.get('requester_name') or approval.get('requester_email') or '',
        'mine': approval.get('requester_id') == user_id,
        # In the form a grant has, so the list can mark the conversations that wait.
        'coverage': {
            'mode': coverage['mode'], 'conversation_ids': list(coverage.get('conversation_ids') or []),
            'as_of': coverage.get('as_of'),
        },
        'conversation_count': metadata['conversation_count'],
        'days': metadata['days'], 'case_number': metadata.get('case_number') or '',
        'created_at': approval.get('created_at'), 'expires_at': approval.get('expires_at'),
    }


def _people_notice(approval, expires_at):
    """What the people in the conversations are told. The approver reads the same words before deciding.

    It does not say who will read them.
    """
    group_name = approval.get('group_name') or 'a group'
    asked = approval['metadata'].get('conversations') or []
    title = asked[0]['title'] if len(asked) == 1 else ''
    which = f'your conversation "{title}", which' if title else 'one or more of your conversations that'
    return {
        'title': 'Your conversation can be read',
        'message': (
            f'An Owner or Admin of {group_name} was approved to read {which} used the group\'s documents. '
            f'Their access is read-only and ends on {expires_at[:10]}.'
        ),
    }


def _tell_people(approval, grant, people):
    return create_notification(
        notification_type=OWNER_NOTICE_TYPE, assignment={'user_ids': people},
        **_people_notice(approval, grant['expires_at']),
    ) is not None


def _days_given(approval, settings):
    """How long access would last. The limit can have been lowered since the request was made."""
    return min(approval['metadata']['days'], content_access_max_days(settings))


def carry_out_access_request(approval):
    """Create the grant an approved request stands for, and tell people if that was decided.

    Returns what to tell the approver. Raises ``PublicValueError`` when nothing was granted.
    """
    settings = get_settings()
    group_id, metadata = approval['group_id'], approval['metadata']
    approver_id = approval.get('approved_by_id')
    if approval.get('status') != STATUS_APPROVED:
        raise PublicValueError('Access needs an approved request.')
    conversations = _covered_conversations(group_id, metadata['coverage'])
    if not conversations:
        raise PublicValueError('The conversations were deleted, so there is nothing to read.')
    # Read again: someone can have joined a shared conversation since the request.
    people = _people_in(conversations)
    if approver_id in people:
        raise PublicValueError('You took part in one of these conversations, so someone else has to approve this.')
    tell = approval.get('notify_owner') is True
    grant = create_conversation_access_grant(
        group_id, approval_id=approval['id'],
        grantee={
            'user_id': approval.get('requester_id'), 'email': approval.get('requester_email'),
            'display_name': approval.get('requester_name'),
        },
        approved_by={
            'user_id': approver_id, 'email': approval.get('approved_by_email'),
            'display_name': approval.get('approved_by_name'),
        },
        coverage=metadata['coverage'], justification=approval.get('reason'),
        days=_days_given(approval, settings),
        case_number=metadata.get('case_number'), owner_notified=tell, subject_user_ids=people,
    )
    message = 'Access approved. It is read-only and ends automatically.'
    to_tell = [person for person in people if person != approval.get('requester_id')]
    if tell and to_tell and not _tell_people(approval, grant, to_tell):
        log_event(
            '[CONVERSATION_ACCESS] People could not be told that their conversation can be read.',
            extra={'group_id': group_id, 'approval_id': approval['id']}, level=logging.ERROR,
        )
        message += ' The people in the conversations could not be notified.'
    return message


def _grant_involves(grant):
    return tuple((grant.get(name) or {}).get('user_id') for name in ('grantee', 'approved_by'))


def _may_see_grant(grant, user_id):
    return not hidden_from_subject(
        user_id, subject_user_ids=grant.get('subject_user_ids'), involved_user_ids=_grant_involves(grant),
    )


def _may_end_grant(grant, user_id, user_roles):
    """Ending access only ever takes it away, so everyone who may know about it can."""
    return bool(user_id) and _may_see_grant(grant, user_id) and (
        user_id in _grant_involves(grant) or is_platform_administrator(user_roles)
        or runs_group(grant.get('scope_id'), user_id)
    )


def _grant_row(grant, settings, user_id, user_roles):
    usable = grant_is_usable(grant, settings)
    status = grant.get('status')
    return {
        **public_grant_row(grant, settings),
        'status': 'expired' if status == 'active' and not usable else status,
        'ended_at': grant.get('revoked_at') or grant.get('ended_at'),
        'ended_by': (grant.get('revoked_by') or {}).get('display_name') or (grant.get('revoked_by') or {}).get('email'),
        'owner_notified': grant.get('owner_notified') is True,
        'can_end': usable and _may_end_grant(grant, user_id, user_roles),
    }


def describe_group_access(group_id, user_id, user_roles):
    """What the group's Conversations tab needs: what can be asked, what waits, and who has access."""
    settings = get_settings()
    assert_reader_runs_workspace(user_id, CONTENT_ACCESS_SCOPE_TYPE, group_id, settings)
    max_days = content_access_max_days(settings)
    pending = list_pending_group_requests(group_id, TYPE_VIEW_WORKSPACE_CONVERSATIONS)
    return {
        'options': {
            'days': sorted({min(days, max_days) for days in OFFERED_DAYS}),
            'max_conversations': MAX_CONVERSATIONS_PER_GRANT,
        },
        'requests': [
            {**_request_row(entry, user_id), 'can_decide': can_decide_access_request(entry, user_id, user_roles)}
            for entry in pending if can_see_access_request(entry, user_id, user_roles)
        ],
        'grants': [
            _grant_row(grant, settings, user_id, user_roles)
            for grant in list_workspace_grants(group_id) if _may_see_grant(grant, user_id)
        ],
    }


def _if_approved_now(approval, settings):
    days = _days_given(approval, settings)
    expires_at = (utc_now() + timedelta(days=days)).isoformat()
    return {'days': days, 'expires_at': expires_at, 'notice': _people_notice(approval, expires_at)}


def describe_access_request(approval, user_id, user_roles):
    """What the Approvals page adds to one request the caller may already see."""
    settings = get_settings()
    grant = get_workspace_grant(approval['group_id'], grant_id_for_approval(approval['id']))
    return {
        'owner_notice': owner_notice_rule(settings),
        'if_approved': _if_approved_now(approval, settings) if approval.get('status') == STATUS_PENDING else None,
        'grant': _grant_row(grant, settings, user_id, user_roles) if grant and _may_see_grant(grant, user_id) else None,
    }


def end_access(group_id, grant_id, *, user_id, email, name, user_roles, reason=''):
    """End a grant now. This works while the feature is off too: it only takes access away."""
    grant = get_workspace_grant(group_id, grant_id)
    if not grant or not _may_end_grant(grant, user_id, user_roles):
        raise ConversationAccessNotFoundError()
    ended = revoke_conversation_access_grant(
        group_id, grant_id, revoked_by={'user_id': user_id, 'email': email, 'display_name': name}, reason=reason,
    )
    if not ended:
        raise ConversationAccessRequestConflictError('This access already ended.')
    return _grant_row(ended, get_settings(), user_id, user_roles)
