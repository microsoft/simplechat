# functions_follow_ups_policy.py
"""When a group has follow-ups, how their records are told apart, and what each member may do.

It has no storage or configuration of its own, so the workspace context and the routes read the same
rules.
"""


FOLLOW_UPS_ENABLED_SETTING = 'enable_workspace_follow_ups'
RECORD_FOLLOW_UP = 'follow_up'
RECORD_NOTE = 'note'
STATUS_OPEN = 'open'
STATUS_CLOSED = 'closed'
MEMBER_ROLES = ('Owner', 'Admin', 'DocumentManager', 'User')
MANAGER_ROLES = ('Owner', 'Admin')


def follow_ups_enabled(settings):
    settings = settings or {}
    return settings.get('enable_group_workspaces') is True and settings.get(FOLLOW_UPS_ENABLED_SETTING) is True


def follow_up_operations(follow_up, *, user_id, role, writable):
    """What this member may do with one follow-up."""
    if not writable:
        return []
    manager = role in MANAGER_ROLES
    assigned = (follow_up.get('assigned_to') or {}).get('user_id') == user_id
    created = (follow_up.get('created_by') or {}).get('user_id') == user_id
    is_open = follow_up.get('status') == STATUS_OPEN
    operations = ['add_note']
    if manager or assigned or (created and is_open):
        operations.append('edit')
    if manager:
        operations.append('assign')
    if manager or assigned:
        operations.append('close' if is_open else 'reopen')
    return operations
