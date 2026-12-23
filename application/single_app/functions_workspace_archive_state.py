# functions_workspace_archive_state.py
"""What a group's record says about its archive, and the changes it goes through.

A group being archived has ``status`` ``locked``, the read-only status the rest of the application
already checks, and a marker in ``lifecycle.archive``:

- ``archiving``: a package is being built, or its build failed and can be retried
- ``gaps``: the package is confirmed, and someone other than the requester has to accept its gaps
- ``archived``: the package is confirmed, and the marker holds its hash

Stopping or reopening an archive puts the earlier status back and moves the marker to
``lifecycle.archive_history``. Neither touches a legal hold.

These functions only change the copy of the record they are given.
"""

WORKSPACE_ARCHIVE_ENABLED_SETTING = 'enable_workspace_archive'
# A package's list of conversations comes from this index.
USAGE_INDEX_SETTING = 'enable_workspace_conversation_usage_index'

STATE_ARCHIVING = 'archiving'
STATE_GAPS = 'gaps'
STATE_ARCHIVED = 'archived'
# While one of these is set, the group's status can't be changed and nothing in it can be deleted.
UNFINISHED_STATES = (STATE_ARCHIVING, STATE_GAPS)

READ_ONLY_STATUS = 'locked'
# Both refuse every change. An inactive group stays inactive, because locked would open it for reading.
STATUSES_WITHOUT_CHANGES = (READ_ONLY_STATUS, 'inactive')


def workspace_archive_enabled(settings):
    settings = settings or {}
    return settings.get(WORKSPACE_ARCHIVE_ENABLED_SETTING) is True and settings.get(USAGE_INDEX_SETTING) is True


def group_archive(group):
    """The group's archive marker, or None."""
    lifecycle = (group or {}).get('lifecycle')
    marker = lifecycle.get('archive') if isinstance(lifecycle, dict) else None
    return marker if isinstance(marker, dict) and marker.get('state') else None


def archive_unfinished(group):
    """Whether the group is being archived now."""
    return (group_archive(group) or {}).get('state') in UNFINISHED_STATES


def _change_status(group, new_status, *, by, at, reason):
    old_status = group.get('status') or 'active'
    if old_status == new_status:
        return
    group['status'], group['modifiedDate'] = new_status, at
    group['statusHistory'] = [*(group.get('statusHistory') or []), {
        'old_status': old_status, 'new_status': new_status, 'changed_by_user_id': by.get('user_id'),
        'changed_by_email': by.get('email'), 'changed_at': at, 'reason': reason,
    }]


def begin_archive(group, marker, *, by, at):
    """Make the group read-only and mark it as being archived."""
    status = group.get('status') or 'active'
    lifecycle = group.get('lifecycle')
    group['lifecycle'] = {
        **(lifecycle if isinstance(lifecycle, dict) else {}),
        'archive': {**marker, 'state': STATE_ARCHIVING, 'previous_status': status, 'started_at': at},
    }
    if status not in STATUSES_WITHOUT_CHANGES:
        _change_status(group, READ_ONLY_STATUS, by=by, at=at, reason='The group is being archived.')
    return group


def update_archive(group, **changes):
    """Change the marker in place."""
    group['lifecycle'] = {**group['lifecycle'], 'archive': {**group_archive(group), **changes}}
    return group


def close_archive(group, outcome, *, by, at, restore_status=True):
    """Move the marker to the history. ``restore_status`` puts back the status from before the archive."""
    marker = group_archive(group)
    lifecycle = {key: value for key, value in group['lifecycle'].items() if key != 'archive'}
    history = lifecycle.get('archive_history')
    lifecycle['archive_history'] = [
        *(history if isinstance(history, list) else []),
        {**marker, 'outcome': outcome, 'closed_at': at, 'closed_by': by},
    ]
    group['lifecycle'] = lifecycle
    if restore_status:
        _change_status(
            group, marker.get('previous_status') or 'active', by=by, at=at, reason='The archive of the group was stopped.',
        )
    return group


ARCHIVE_UNFINISHED_MESSAGE = 'This group is being archived, so its status can\'t be changed. Stop the archive first.'


def follow_status_change(group, new_status, *, by, at):
    """Reopen an archived group when its status is set to one that allows changes."""
    if group_archive(group) and new_status not in STATUSES_WITHOUT_CHANGES:
        close_archive(group, 'reopened', by=by, at=at, restore_status=False)
    return group
