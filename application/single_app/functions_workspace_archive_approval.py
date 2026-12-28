# functions_workspace_archive_approval.py
"""Archive a group with two people: the request, the approval, and the group's state around it.

Someone asks, a different person approves (``functions_approvals``), and only then is the group made
read-only and a package built. The request names the one package it is for. ``assert_archive_approved``
reads the approval and the group again each time that package's job runs or is retried, so no other way
of starting or repeating a job gets past it.

A group is marked archived once its package is confirmed. If the package has gaps, someone other than
the requester accepts them first. A package that failed leaves the group read-only, because a retry
carries on from what was copied. Stopping the archive puts the group back as it was.

``settle_group_archive`` brings the group in line with its job. It can be called at any time.

The data management engine loads this module, so nothing here loads the engine. Callers pass in the
functions that queue and cancel a job.
"""

import logging
import uuid
from datetime import datetime, timedelta, timezone

from azure.cosmos.exceptions import CosmosResourceNotFoundError

from functions_activity_logging import (
    log_group_status_change, log_legal_hold_placed, log_workspace_archive_event,
)
from functions_appinsights import log_event
from functions_approvals import TYPE_ARCHIVE_WORKSPACE, create_approval_request, find_pending_group_request
from functions_group import find_group_by_id, update_group_document_with_etag_guard
from functions_legal_hold import active_hold, legal_hold_enabled, new_legal_hold, with_legal_hold
from functions_notifications import create_notification
from functions_settings import get_settings
from functions_workspace_archive import (
    WorkspaceArchiveConflictError, archive_job_is_ready, group_state_of, plan_workspace_archive, public_workspace_archive,
)
from functions_workspace_archive_state import (
    STATE_ARCHIVED, STATE_ARCHIVING, STATE_GAPS, STATUSES_WITHOUT_CHANGES, UNFINISHED_STATES, USAGE_INDEX_SETTING,
    WORKSPACE_ARCHIVE_ENABLED_SETTING, begin_archive, close_archive, group_archive, update_archive, workspace_archive_enabled,
)
from public_errors import PublicLookupError, PublicPermissionError


# What the request says about a legal hold.
HOLD_ALREADY_PLACED = 'already_placed'
HOLD_WILL_BE_PLACED = 'will_be_placed'
HOLD_TURNED_OFF = 'turned_off'

APPROVED_STATUSES = ('approved', 'executed')
JOB_CANCELED = 'canceled'
# The group is made read-only just before its job is saved. Without a job by then, the start failed.
START_GRACE = timedelta(minutes=10)
NOTIFICATION_TYPE = 'workspace_archive_update'


def _now():
    return datetime.now(timezone.utc).isoformat()


def _person(user_id, email, name):
    return {'user_id': str(user_id or ''), 'email': str(email or ''), 'display_name': str(name or '')}


SYSTEM = _person('system', '', 'System')


def legal_hold_plan(group, settings):
    if active_hold(group):
        return HOLD_ALREADY_PLACED
    return HOLD_WILL_BE_PLACED if legal_hold_enabled(settings) else HOLD_TURNED_OFF


# ---------------------------------------------------------------------------
# Asking
# ---------------------------------------------------------------------------

def _assert_can_begin(group):
    marker = group_archive(group)
    if marker:
        raise WorkspaceArchiveConflictError(
            'This group is already archived.' if marker['state'] == STATE_ARCHIVED else 'This group is already being archived.'
        )


def ask_to_archive_group(group_id, *, user_id, user_email, user_name, reason, case_number=''):
    """Store a request for one package. Nothing changes until a different person approves it."""
    plan = plan_workspace_archive(
        group_id, user_id=user_id, user_email=user_email, user_name=user_name, reason=reason, case_number=case_number,
    )
    group = find_group_by_id(group_id)
    _assert_can_begin(group)
    if find_pending_group_request(group_id, TYPE_ARCHIVE_WORKSPACE):
        raise WorkspaceArchiveConflictError('Someone already asked to archive this group.')
    archive_id = str(uuid.uuid4())
    approval = create_approval_request(
        request_type=TYPE_ARCHIVE_WORKSPACE, group_id=group_id, requester_id=user_id, requester_email=user_email,
        requester_name=user_name or user_email, reason=plan['reason'],
        metadata={
            'archive_id': archive_id, 'case_number': plan['case_number'],
            'legal_hold': legal_hold_plan(group, get_settings()),
        },
    )
    log_workspace_archive_event(
        'requested', group_id=group_id, archive_id=archive_id, user_id=user_id, user_email=user_email,
        reason=plan['reason'], case_number=plan['case_number'],
    )
    return approval


# ---------------------------------------------------------------------------
# Starting
# ---------------------------------------------------------------------------

def _assert_second_person(approval):
    requester_id, approver_id = approval.get('requester_id'), approval.get('approved_by_id')
    if not requester_id or not approver_id or requester_id == approver_id:
        raise PublicPermissionError('A second person has to approve archiving a group.')


def start_approved_archive(approval, queue_job):
    """Make the group read-only, place the hold, and queue the one package the request is for.

    ``queue_job(plan, archive_id)`` saves the job under that id, or returns the one already saved.
    """
    if approval.get('request_type') != TYPE_ARCHIVE_WORKSPACE or approval.get('status') != 'approved':
        raise PublicPermissionError('A second person has to approve archiving a group.')
    _assert_second_person(approval)
    group_id, asked = approval['group_id'], approval.get('metadata') or {}
    archive_id, settings = asked['archive_id'], get_settings()
    requester = _person(approval['requester_id'], approval.get('requester_email'), approval.get('requester_name'))
    approver = _person(approval['approved_by_id'], approval.get('approved_by_email'), approval.get('approved_by_name'))
    named = {
        'user_id': requester['user_id'], 'user_email': requester['email'], 'user_name': requester['display_name'],
        'reason': approval.get('reason'), 'case_number': asked.get('case_number'),
    }
    plan = {
        **plan_workspace_archive(group_id, **named),
        'approval_id': approval['id'], 'approved_by': approver, 'approved_at': approval.get('approved_at'),
    }
    if not legal_hold_enabled(settings) and asked.get('legal_hold') != HOLD_TURNED_OFF:
        # The approver agreed to an archive that also keeps the group's content.
        raise WorkspaceArchiveConflictError('Legal hold was turned off after this request was made. Ask again.')
    hold = new_legal_hold(settings, **named) if legal_hold_enabled(settings) else None
    before = {}

    def lock(group):
        _assert_can_begin(group)
        before.update(status=group.get('status') or 'active', name=group.get('name'), held=active_hold(group) is not None)
        begin_archive(group, {
            'archive_id': archive_id, 'approval_id': approval['id'], 'requested_by': requester, 'approved_by': approver,
        }, by=approver, at=_now())
        return with_legal_hold(group, hold) if hold and not before['held'] else group

    group = update_group_document_with_etag_guard(group_id, lock, cache_reason='group_status_updated')
    if group is None:
        raise PublicLookupError('Group not found.')
    _log_status(before, group, approver, 'The group is being archived.')
    if hold and not before['held']:
        log_legal_hold_placed(
            group_id=group_id, user_id=requester['user_id'], user_email=requester['email'],
            reason=hold['reason'], case_number=hold['case_number'],
        )
    plan['group_state'] = group_state_of(group)
    try:
        job = queue_job(plan, archive_id)
    except Exception:
        _reopen(group_id, archive_id, 'not_started', SYSTEM)
        raise
    log_workspace_archive_event(
        'approved', group_id=group_id, archive_id=archive_id, user_id=approver['user_id'], user_email=approver['email'],
        reason=plan['reason'], case_number=plan['case_number'],
    )
    return job


def assert_archive_approved(job):
    """Refuse to run a package's job unless two people agreed to it and its group is still waiting for it."""
    plan = job.get('archive_plan') or {}
    group_id = plan.get('group_id')
    approval = _read('cosmos_approvals_container', plan.get('approval_id'), group_id)
    if (
        not approval or approval.get('request_type') != TYPE_ARCHIVE_WORKSPACE
        or approval.get('status') not in APPROVED_STATUSES
        or (approval.get('metadata') or {}).get('archive_id') != job.get('id')
    ):
        raise PublicPermissionError('This package has no approved request. Ask for a new archive.')
    _assert_second_person(approval)
    group = find_group_by_id(group_id)
    marker = group_archive(group) or {}
    if marker.get('archive_id') != job.get('id') or marker.get('state') != STATE_ARCHIVING:
        raise WorkspaceArchiveConflictError('This archive was stopped or has finished. Ask for a new one.')
    if group.get('status') not in STATUSES_WITHOUT_CHANGES:
        raise WorkspaceArchiveConflictError('The group is no longer read-only, so the package can\'t be built.')


# ---------------------------------------------------------------------------
# Bringing the group in line with its job
# ---------------------------------------------------------------------------

def _read(container_name, record_id, partition_key):
    import config
    if not record_id or not partition_key:
        return None
    try:
        # bac-check: ignore reviewed: used to decide what may run, and never returned to a person.
        return getattr(config, container_name).read_item(item=record_id, partition_key=partition_key)
    except CosmosResourceNotFoundError:
        return None


def _log_status(before, group, person, reason):
    if before['status'] != group.get('status'):
        log_group_status_change(
            group_id=group['id'], group_name=before.get('name') or 'Unknown', old_status=before['status'],
            new_status=group.get('status'), changed_by_user_id=person['user_id'], changed_by_email=person['email'],
            reason=reason,
        )


def _change(group_id, archive_id, states, apply):
    """Change the group only while this archive is in one of ``states``. Returns the group, or None."""
    done, before = {}, {}

    def apply_changes(group):
        done.clear()
        marker = group_archive(group) or {}
        if marker.get('archive_id') != archive_id or marker.get('state') not in states:
            raise _ArchiveMovedOn()
        before.update(status=group.get('status') or 'active', name=group.get('name'), marker=marker)
        done['group'] = apply(group)
        return done['group']

    try:
        group = update_group_document_with_etag_guard(group_id, apply_changes, cache_reason='group_status_updated')
    except _ArchiveMovedOn:
        return None, before
    return group, before


class _ArchiveMovedOn(Exception):
    """The group is not in the state the change is for, so nothing is written."""


def _reopen(group_id, archive_id, outcome, person):
    """Put the group back as it was. Returns whether this call did it."""
    group, before = _change(
        group_id, archive_id, UNFINISHED_STATES,
        lambda current: close_archive(current, outcome, by=person, at=_now()),
    )
    if group is None:
        return False
    _log_status(before, group, person, 'The archive of the group was stopped.')
    return True


def _settle(group):
    marker = group_archive(group)
    if not marker or marker['state'] != STATE_ARCHIVING:
        return
    group_id, archive_id = group['id'], marker['archive_id']
    job = _read('cosmos_data_management_jobs_container', archive_id, archive_id)
    if job is None:
        if datetime.now(timezone.utc) - datetime.fromisoformat(marker['started_at']) > START_GRACE:
            _reopen(group_id, archive_id, 'not_started', SYSTEM)
        return
    if job.get('status') == JOB_CANCELED:
        _reopen(group_id, archive_id, 'stopped', _person(
            job.get('cancel_requested_by') or SYSTEM['user_id'], job.get('cancel_requested_by_email'), '',
        ))
        return
    if not archive_job_is_ready(job):
        return
    package = public_workspace_archive(job)
    state = STATE_GAPS if package['gap_count'] else STATE_ARCHIVED
    changed, _before = _change(group_id, archive_id, (STATE_ARCHIVING,), lambda current: update_archive(
        current, state=state, manifest_sha256=package['manifest_sha256'], sealed_at=package['sealed_at'],
        gap_count=package['gap_count'], finished_at=_now(),
    ))
    if changed is not None:
        _notify(job, state)
        if state == STATE_ARCHIVED:
            _log_archived(job)


def settle_group_archive(group_id):
    """Finish what the group's archive job left open, and return the group."""
    group = find_group_by_id(group_id)
    if group_archive(group):
        _settle(group)
        group = find_group_by_id(group_id)
    return group


def settle_open_archives():
    """Settle every group that is being archived. One that can't be settled is tried again next time."""
    if not workspace_archive_enabled(get_settings()):
        return
    from config import cosmos_groups_container
    for group in list(cosmos_groups_container.query_items(
        query='SELECT * FROM c WHERE c.lifecycle.archive.state = @state',
        parameters=[{'name': '@state', 'value': STATE_ARCHIVING}], enable_cross_partition_query=True,
    )):
        try:
            _settle(group)
        except Exception as error:
            _log_failure('[WORKSPACE_ARCHIVE] A group could not be settled after its archive.', group['id'], error)


def after_archive_job(job):
    """Called by the engine when an archive job stops for any reason."""
    group_id = (job.get('archive_plan') or {}).get('group_id')
    try:
        marker = group_archive(settle_group_archive(group_id)) or {}
        if job.get('status') == 'failed' and marker.get('archive_id') == job.get('id'):
            _notify(job, 'failed')
    except Exception as error:
        # The recovery pass settles the group later.
        _log_failure('[WORKSPACE_ARCHIVE] A group could not be settled after its archive.', group_id, error)


def _log_failure(message, group_id, error):
    log_event(
        message, extra={'group_id': group_id, 'error_type': type(error).__name__},
        level=logging.ERROR, exceptionTraceback=True,
    )


def _log_archived(job, person=None):
    plan = job['archive_plan']
    person = person or plan['requested_by']
    package = public_workspace_archive(job)
    log_workspace_archive_event(
        'archived', group_id=plan['group_id'], archive_id=job['id'], user_id=person['user_id'], user_email=person['email'],
        reason=plan['reason'], case_number=plan['case_number'],
        details={name: package[name] for name in ('completeness', 'gap_count', 'manifest_sha256')},
    )


MESSAGES = {
    STATE_ARCHIVED: ('Group archived', '{name} is archived, and its package passed every check.'),
    STATE_GAPS: ('Archive needs review', 'Some items are missing from the archive of {name}. Someone other than the person who asked for it needs to review them.'),
    'failed': ('Archive not finished', 'The archive of {name} could not be finished. The group is read-only until someone retries or stops the archive.'),
}


def _notify(job, outcome):
    """Tell the two people who agreed to the archive how it ended."""
    plan = job['archive_plan']
    title, message = MESSAGES[outcome]
    for user_id in {plan['requested_by']['user_id'], (plan.get('approved_by') or {}).get('user_id')} - {'', None}:
        try:
            create_notification(
                user_id=user_id, notification_type=NOTIFICATION_TYPE, title=title,
                message=message.format(name=plan['group_name'] or 'the group'), link_url='/approvals',
                metadata={'group_id': plan['group_id'], 'archive_id': job['id'], 'approval_id': plan.get('approval_id')},
            )
        except Exception as error:
            _log_failure('[WORKSPACE_ARCHIVE] A notice about an archive could not be sent.', plan['group_id'], error)


# ---------------------------------------------------------------------------
# Stopping, and accepting gaps
# ---------------------------------------------------------------------------

def _open_marker(group_id, archive_id, states, refusal):
    group = settle_group_archive(group_id)
    if not group:
        raise PublicLookupError('Group not found.')
    marker = group_archive(group) or {}
    if marker.get('archive_id') != archive_id or marker.get('state') not in states:
        raise WorkspaceArchiveConflictError(refusal)
    return marker


def stop_group_archive(group_id, archive_id, *, user_id, user_email, user_name, cancel_job):
    """End an unfinished archive. A job that is running stops at its next step, and the group opens then."""
    refusal = 'This group is not being archived. Refresh to see its state.'
    _open_marker(group_id, archive_id, UNFINISHED_STATES, refusal)
    person = _person(user_id, user_email, user_name)
    job = _read('cosmos_data_management_jobs_container', archive_id, archive_id) or {}
    if job.get('status') in ('queued', 'running'):
        cancel_job(archive_id, requested_by=user_id, requested_by_email=user_email)
    elif not _reopen(group_id, archive_id, 'stopped', person):
        raise WorkspaceArchiveConflictError(refusal)
    plan = job.get('archive_plan') or {}
    log_workspace_archive_event(
        'canceled', group_id=group_id, archive_id=archive_id, user_id=user_id, user_email=user_email,
        reason=plan.get('reason', ''), case_number=plan.get('case_number', ''),
    )


def accept_archive_gaps(group_id, archive_id, *, user_id, user_email, user_name, check_rights=None):
    """Mark the group archived with a package that has gaps. The requester can't accept them.

    ``check_rights(group)`` raises when the person may not do this. It gets the copy of the group that
    is being changed, so a role removed a moment earlier counts.
    """
    refusal = 'This archive has no gaps to accept. Refresh to see its state.'
    marker = _open_marker(group_id, archive_id, (STATE_GAPS,), refusal)
    if marker['requested_by']['user_id'] == user_id:
        raise PublicPermissionError('Someone other than the person who asked for the archive has to accept its gaps.')
    person = _person(user_id, user_email, user_name)
    job = _read('cosmos_data_management_jobs_container', archive_id, archive_id)
    if not job:
        # Without the job nobody can say which gaps are being accepted.
        raise WorkspaceArchiveConflictError('The list of gaps could not be read. Try again.')

    def accept(current):
        if check_rights:
            check_rights(current)
        return update_archive(current, state=STATE_ARCHIVED, gaps_accepted_by=person, gaps_accepted_at=_now())

    group, before = _change(group_id, archive_id, (STATE_GAPS,), accept)
    if group is None:
        raise WorkspaceArchiveConflictError(refusal)
    package = public_workspace_archive(job)
    log_workspace_archive_event(
        'gaps_accepted', group_id=group_id, archive_id=archive_id, user_id=person['user_id'], user_email=person['email'],
        reason=package['reason'], case_number=package['case_number'],
        # The manifest with this hash lists every gap. The record names the ones the person was shown.
        details={
            'manifest_sha256': before['marker'].get('manifest_sha256'), 'gap_count': package['gap_count'],
            'gaps': package['gaps'],
        },
    )
    _log_archived(job, person)
    _notify(job, STATE_ARCHIVED)


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

def _pending_request(group_id):
    pending = find_pending_group_request(group_id, TYPE_ARCHIVE_WORKSPACE)
    if not pending:
        return None
    asked = pending.get('metadata') or {}
    return {
        'id': pending['id'], 'reason': pending.get('reason'), 'case_number': asked.get('case_number'),
        'legal_hold': asked.get('legal_hold'), 'requested_by': pending.get('requester_name') or pending.get('requester_email'),
        'created_at': pending.get('created_at'), 'expires_at': pending.get('expires_at'),
    }


def group_archive_view(group_id, *, user_id, with_location, job_stalled):
    """What the people who may archive a group see about it.

    ``job_stalled(job)`` says whether a job's worker stopped without saying so. Such a job can be
    retried or stopped like one that failed.
    """
    group = settle_group_archive(group_id)
    if not group:
        raise PublicLookupError('Group not found.')
    marker, package = group_archive(group), None
    if marker:
        job = _read('cosmos_data_management_jobs_container', marker['archive_id'], marker['archive_id'])
        if job:
            package = {**public_workspace_archive(job), 'stalled': job_stalled(job)}
            if not with_location:
                package.pop('location')
    return {
        'archive': marker and {
            'archive_id': marker['archive_id'], 'state': marker['state'], 'started_at': marker.get('started_at'),
            'finished_at': marker.get('finished_at'), 'manifest_sha256': marker.get('manifest_sha256'),
            'requested_by': marker.get('requested_by'), 'approved_by': marker.get('approved_by'),
            'gaps_accepted_by': marker.get('gaps_accepted_by'), 'gaps_accepted_at': marker.get('gaps_accepted_at'),
            'can_accept_gaps': marker['state'] == STATE_GAPS and marker['requested_by']['user_id'] != user_id,
        },
        'package': package,
        'request': _pending_request(group_id),
        'legal_hold': legal_hold_plan(group, get_settings()),
    }


def workspace_archive_setting_errors(updates, current_settings):
    """Field errors for a settings save that would strand a group in the middle of its archive."""
    turned_off = [
        name for name in (WORKSPACE_ARCHIVE_ENABLED_SETTING, USAGE_INDEX_SETTING)
        if name in updates and updates[name] is not True
    ]
    if not turned_off or not workspace_archive_enabled(current_settings):
        return {}
    from config import cosmos_groups_container
    try:
        open_archives = any(True for _ in cosmos_groups_container.query_items(
            query='SELECT TOP 1 VALUE c.id FROM c WHERE ARRAY_CONTAINS(@unfinished, c.lifecycle.archive.state)',
            parameters=[{'name': '@unfinished', 'value': list(UNFINISHED_STATES)}],
            enable_cross_partition_query=True,
        ))
    except Exception as error:
        _log_failure('[WORKSPACE_ARCHIVE] Unfinished archives could not be read for a settings change.', None, error)
        return {name: 'Unfinished archives could not be checked. Try again.' for name in turned_off}
    if not open_archives:
        return {}
    return {name: 'This can\'t be turned off while a group is being archived.' for name in turned_off}
