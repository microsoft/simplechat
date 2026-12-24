# functions_workspace_archive_state.py
"""What a group's record says about its archive, and the changes it goes through.

A group being archived has ``status`` ``locked``, the read-only status the rest of the application
already checks, and a marker in ``lifecycle.archive``:

- ``archiving``: a package is being built, or its build failed and can be retried
- ``gaps``: the package is confirmed, and someone other than the requester has to accept its gaps
- ``archived``: the package is confirmed, and the marker holds its hash

Stopping or reopening an archive puts the earlier status back and moves the marker to
``lifecycle.archive_history``. Neither touches a legal hold.

A legal workspace's case has the status ``archived`` for as long as the group is archived. Its
earlier status is kept in the marker and put back when the group is reopened.

These functions only change the copy of the record they are given.
"""

from functions_case_details_policy import CASE_DETAILS_FIELD, CASE_STATUS_ARCHIVED, stored_case_details
from functions_legal_workspace_policy import is_legal_workspace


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


def archived_at(group):
    """When the group was marked archived, or None.

    This is all that members see about an archive. Who asked for it, who approved it, the reason and
    the case number are for the people who may archive the group.
    """
    marker = group_archive(group) or {}
    if marker.get('state') != STATE_ARCHIVED:
        return None
    return marker.get('gaps_accepted_at') or marker.get('finished_at')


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


def _set_case_status(group, status):
    raw = group.get(CASE_DETAILS_FIELD)
    group[CASE_DETAILS_FIELD] = {**(raw if isinstance(raw, dict) else {}), 'status': status}


def _with_case_status(group, marker):
    """Make the case status follow the archive. Return the marker, which keeps the earlier status."""
    earlier = (group_archive(group) or {}).get('previous_case_status')
    if (marker or {}).get('state') == STATE_ARCHIVED:
        if earlier or not is_legal_workspace(group):
            return marker
        marker = {**marker, 'previous_case_status': stored_case_details(group)['status']}
        _set_case_status(group, CASE_STATUS_ARCHIVED)
    elif earlier:
        _set_case_status(group, earlier)
    return marker


def _set_archive(group, marker, history=None):
    """Set the group's archive marker, or clear it with ``None``.

    Every change of the marker goes through here, so whatever follows whether a group is archived
    belongs here too, like the status of a legal workspace's case.
    """
    marker = _with_case_status(group, marker)
    lifecycle = group.get('lifecycle')
    lifecycle = {**lifecycle} if isinstance(lifecycle, dict) else {}
    lifecycle.pop('archive', None)
    if marker is not None:
        lifecycle['archive'] = marker
    if history is not None:
        lifecycle['archive_history'] = history
    group['lifecycle'] = lifecycle
    return group


def _still_has_our_lock(group, marker):
    """Whether the group's last status change is the lock this archive set."""
    changes = group.get('statusHistory') or []
    return bool(
        group.get('status') == READ_ONLY_STATUS and changes
        and changes[-1].get('new_status') == READ_ONLY_STATUS
        and changes[-1].get('changed_at') == marker.get('started_at')
    )


def begin_archive(group, marker, *, by, at):
    """Make the group read-only and mark it as being archived."""
    status = group.get('status') or 'active'
    _set_archive(group, {**marker, 'state': STATE_ARCHIVING, 'previous_status': status, 'started_at': at})
    if status not in STATUSES_WITHOUT_CHANGES:
        _change_status(group, READ_ONLY_STATUS, by=by, at=at, reason='The group is being archived.')
    return group


def update_archive(group, **changes):
    """Change the marker in place."""
    return _set_archive(group, {**group_archive(group), **changes})


def close_archive(group, outcome, *, by, at, restore_status=True):
    """Move the marker to the history, with the package, the people, the outcome and who ended it.

    ``restore_status`` puts back the status from before the archive, but only while the group still
    has the lock the archive set. A status someone chose in between stays.
    """
    marker = group_archive(group)
    history = group['lifecycle'].get('archive_history')
    _set_archive(group, None, [
        *(history if isinstance(history, list) else []),
        {**marker, 'outcome': outcome, 'closed_at': at, 'closed_by': by},
    ])
    if restore_status and _still_has_our_lock(group, marker):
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
