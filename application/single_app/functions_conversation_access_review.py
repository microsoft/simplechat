# functions_conversation_access_review.py
"""Who may see and decide a request to read a group's conversations.

``functions_approvals`` asks here for its ``view_workspace_conversations`` requests, and
``functions_conversation_access_requests`` asks here before it shows or ends a grant.

- A request has a different person decide it: another Owner or Admin of the group, or a platform
  administrator, as ``conversation_access_second_approver`` says. Who runs the group is read when
  someone looks or decides, not from the request.
- ``hidden_from_subject`` is the one rule that keeps a request, and the access it leads to, from a
  person whose own conversation it covers. Changing that rule means changing this function.

Nothing here reads a grant or a conversation.
"""

from functions_group import find_group_by_id, get_user_role_in_group
from functions_settings import get_settings


SECOND_APPROVER_SETTING = 'conversation_access_second_approver'
SECOND_APPROVER_GROUP = 'group'
SECOND_APPROVER_PLATFORM = 'platform'
SECOND_APPROVER_EITHER = 'either'
OWNER_NOTICE_SETTING = 'conversation_access_notify_owner'
OWNER_NOTICE_ALWAYS = 'always'
OWNER_NOTICE_NEVER = 'never'
OWNER_NOTICE_APPROVER_DECIDES = 'approver_decides'
GROUP_ROLES = ('Owner', 'Admin')
PLATFORM_ROLES = frozenset({'Admin', 'admin', 'ControlCenterAdmin'})


def second_approver_rule(settings):
    """Who may be the second person. Anything not recognized is the default."""
    value = (settings or {}).get(SECOND_APPROVER_SETTING)
    return value if value in (SECOND_APPROVER_GROUP, SECOND_APPROVER_PLATFORM) else SECOND_APPROVER_EITHER


def owner_notice_rule(settings):
    """Whether the people in a conversation are told. Anything not recognized is the default."""
    value = (settings or {}).get(OWNER_NOTICE_SETTING)
    return value if value in (OWNER_NOTICE_ALWAYS, OWNER_NOTICE_NEVER) else OWNER_NOTICE_APPROVER_DECIDES


def owners_will_be_told(settings, approver_choice):
    """The outcome for one approval. An approver who said nothing leaves people told."""
    rule = owner_notice_rule(settings)
    if rule == OWNER_NOTICE_APPROVER_DECIDES:
        return approver_choice is not False
    return rule == OWNER_NOTICE_ALWAYS


def is_platform_administrator(user_roles):
    return bool(PLATFORM_ROLES.intersection(user_roles or ()))


def runs_group(group_id, user_id):
    """Whether the person is the group's Owner or an Admin now."""
    return bool(user_id) and get_user_role_in_group(find_group_by_id(group_id), user_id) in GROUP_ROLES


def hidden_from_subject(user_id, *, subject_user_ids, involved_user_ids):
    """Whether this is kept from someone because it covers their own conversation.

    ``involved_user_ids`` are the people who asked and decided: they know about it already.
    """
    return user_id in (subject_user_ids or ()) and user_id not in involved_user_ids


def _subjects(approval):
    return (approval.get('metadata') or {}).get('subject_user_ids') or []


def _hidden(approval, user_id):
    return hidden_from_subject(
        user_id, subject_user_ids=_subjects(approval),
        involved_user_ids=(approval.get('requester_id'), approval.get('approved_by_id')),
    )


def _group_approvers(group, approval):
    """The group's Owner and Admins who could decide this request now."""
    group = group or {}
    people = {(group.get('owner') or {}).get('id'), *(group.get('admins') or [])}
    return people - {None, '', approval.get('requester_id'), *_subjects(approval)}


def can_see_access_request(approval, user_id, user_roles):
    """Whether someone may see that the request exists."""
    if not user_id or _hidden(approval, user_id):
        return False
    return (
        user_id in (approval.get('requester_id'), approval.get('approved_by_id'))
        or is_platform_administrator(user_roles)
        or runs_group(approval.get('group_id'), user_id)
    )


def can_decide_access_request(approval, user_id, user_roles):
    """Whether someone may approve the request. Never the person who asked, whatever their roles."""
    if not user_id or user_id == approval.get('requester_id') or user_id in _subjects(approval):
        return False
    rule = second_approver_rule(get_settings())
    is_platform = is_platform_administrator(user_roles)
    if rule == SECOND_APPROVER_PLATFORM:
        return is_platform
    if runs_group(approval.get('group_id'), user_id):
        return True
    if not is_platform:
        return False
    # With nobody else in the group to decide it, the request would otherwise wait until it expires.
    return rule == SECOND_APPROVER_EITHER or not _group_approvers(find_group_by_id(approval.get('group_id')), approval)


def access_request_assignment(approval, group, platform_roles):
    """Who is told that the request waits for a decision: the people who can make it."""
    rule = second_approver_rule(get_settings())
    people = [] if rule == SECOND_APPROVER_PLATFORM else sorted(_group_approvers(group, approval))
    return {
        'roles': [] if rule == SECOND_APPROVER_GROUP and people else list(platform_roles),
        'user_ids': people,
        # An administrator told through their role can be the one it is about.
        'excluded_user_ids': sorted({approval.get('requester_id'), *_subjects(approval)} - {None, ''}),
    }
