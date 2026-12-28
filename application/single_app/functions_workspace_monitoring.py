# functions_workspace_monitoring.py
"""A group's monitor: its setup, turning it on and off, and starting its runs.

One container, ``group_monitoring_records``, partitioned by group, holds the monitor's setup (one
record for each group), its findings (``functions_workspace_monitoring_findings``) and what it
looked up outside the workspace (``functions_workspace_monitoring_outside``).

The monitor runs as one group workflow that only this module changes. A run is always on the
authority of the group's current Owner, looked up when it starts, so monitoring goes on when the
Owner changes. The Owner sets it up. Every member can see it.

A monitor that can't run says why in ``attention``. Its next run time still moves on, the Owner and
Admins are told once for each reason, and it goes on by itself when the reason is gone.

``config`` is loaded inside functions, as in ``functions_follow_ups``.
"""

import logging
import time
import uuid
from datetime import datetime, timezone
from itertools import islice
from urllib.parse import quote

from azure.core import MatchConditions
from azure.cosmos.exceptions import CosmosHttpResponseError, CosmosResourceExistsError, CosmosResourceNotFoundError

from cosmos_document_utils import normalize_cosmos_document
from functions_appinsights import log_event
from functions_document_access_index import (
    DocumentAccessIndexEnumerationError, iter_document_access_index_candidates,
)
from functions_follow_ups import list_open_follow_ups, open_group
from functions_follow_ups_policy import MANAGER_ROLES
from functions_group import check_group_status_allows_operation, find_group_by_id
from functions_group_workflows import (
    delete_group_workflow, get_group_workflow, get_group_workflow_run, list_group_workflow_runs,
    save_managed_group_workflow, update_group_workflow_runtime_fields,
)
from functions_legal_hold import assert_group_data_deletable
from functions_notifications import create_notification
from functions_personal_workflows import compute_next_run_at
from functions_settings import get_settings, is_group_workflows_enabled_for_group
from functions_workflow_definitions import WorkflowDefinitionConflict, WorkflowPublicValidationError
from functions_workflow_document_selection import (
    MAX_RECENT_WINDOW_MINUTES, WINDOW_SINCE_LAST_RUN, normalize_document_selection, selection_digest,
)
from functions_workflow_runtime import cancel_durable_workflow_run, queue_durable_workflow_run
from functions_workflow_runtime_contract import WAITING_STATES, WorkflowRuntimeConflict
from functions_workflow_schedules import WORKFLOW_SCHEDULE_KIND_CALENDAR, normalize_workflow_schedule
from functions_workspace_agreement import needs_acceptance
from functions_workspace_agreement_policy import WorkspaceAgreementError
from functions_workspace_archive_state import archived_at, group_archive
from functions_workspace_monitoring_agent_policy import AGENT_MESSAGES, AGENT_MISSING
from functions_workspace_monitoring_agents import chosen_agents, describe_group_agent, list_group_agents
from functions_workspace_monitoring_policy import (
    AGENTS_MAX, AGENTS_OFF, ATTENTION_AGREEMENT, ATTENTION_MESSAGES, ATTENTION_OWNER, ATTENTION_READ_ONLY, BLOCKED_ARCHIVED,
    BLOCKED_ARCHIVING, BLOCKED_WORKFLOWS, DOCUMENTS_MARK_KEY, MANAGED_BY_MONITORING, MONITOR_RECORD_ID,
    FOLLOW_UPS_ALL, FOLLOW_UPS_CHOSEN, OUTSIDE_INTERVALS, RECORD_MONITOR, STATE_OFF, STATE_ON, STATE_PAUSED,
    WEB_SEARCH_OFF, admin_limits, agents_allowed, allowed_frequencies, effective_limits, looks_outside,
    monitor_workflow_id, monitoring_enabled, web_search_allowed,
)
from public_errors import PublicError, PublicLookupError, PublicPermissionError, PublicValueError


NOTIFICATION_TYPE = 'workspace_monitoring'
CRITERIA_MAX_LENGTH = 2000
MAX_LOOK_BACK_DAYS = MAX_RECENT_WINDOW_MINUTES // (24 * 60)
RUNS_LIMIT = 50
LOOK_BACK_COUNT_LIMIT = 10_000
READ_ONLY_MESSAGE = 'This group is read-only right now, so its monitoring can\'t be changed.'
SETUP_FIELDS = ('schedule', 'compare_earlier', 'what_matters', 'limits', 'web_search', 'agents')
WORKFLOW_NAME = 'Monitoring'
WORKFLOW_TASK = 'Compare new documents with this group\'s follow-ups and earlier documents.'
RUN_FIELDS = (
    'id', 'status', 'success', 'started_at', 'completed_at', 'trigger_source', 'response_preview', 'error', 'monitoring',
)


class MonitoringConflictError(PublicError):
    """Monitoring is not in the state the change needs, or someone else changed it first."""


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def monitoring_container():
    from config import cosmos_group_monitoring_records_container
    return cosmos_group_monitoring_records_container


# ---------------------------------------------------------------------------
# The monitor's own record
# ---------------------------------------------------------------------------

def read_monitor(group_id):
    """The stored monitor, or ``None`` while the group has never set one up."""
    try:
        return normalize_cosmos_document(
            monitoring_container().read_item(item=MONITOR_RECORD_ID, partition_key=group_id)
        )
    except CosmosResourceNotFoundError:
        return None


def _save_monitor(monitor):
    """Save the monitor as it was read, or refuse when someone else changed it first."""
    body = {key: value for key, value in monitor.items() if not key.startswith('_')}
    try:
        if monitor.get('_etag'):
            saved = monitoring_container().replace_item(
                item=body['id'], body=body, etag=monitor['_etag'], match_condition=MatchConditions.IfNotModified,
            )
        else:
            saved = monitoring_container().create_item(body=body)
    except CosmosResourceExistsError as error:
        raise _changed() from error
    except CosmosHttpResponseError as error:
        if error.status_code == 412:
            raise _changed() from error
        raise
    return normalize_cosmos_document(saved)


def _changed():
    return MonitoringConflictError('Someone else changed monitoring. Refresh to see the latest, then try again.')


def update_monitor(group_id, change):
    """Apply ``change`` to the stored monitor for a run, over any edit a person makes meanwhile."""
    for _attempt in range(5):
        monitor = read_monitor(group_id)
        if monitor is None:
            return None
        before = {key: value for key, value in monitor.items()}
        change(monitor)
        if monitor == before:
            return monitor
        try:
            return _save_monitor(monitor)
        except MonitoringConflictError:
            continue
    raise _changed()


# ---------------------------------------------------------------------------
# What the Owner sends
# ---------------------------------------------------------------------------

def _body(body, allowed):
    if not isinstance(body, dict):
        raise PublicValueError('Send the monitoring settings.')
    if set(body) - set(allowed):
        raise PublicValueError('The request has a field that is not recognized.')
    return body


def _clean_schedule(value, settings):
    if not isinstance(value, dict) or value.get('kind') != WORKFLOW_SCHEDULE_KIND_CALENDAR:
        raise PublicValueError('Choose the days and the time monitoring runs.')
    try:
        schedule = normalize_workflow_schedule(value)
    except WorkflowPublicValidationError as error:
        raise PublicValueError(error.public_message) from error
    allowed = allowed_frequencies(settings)
    if schedule['frequency'] not in allowed or ('daily' not in allowed and len(schedule.get('days_of_week') or []) > 1):
        raise PublicValueError('Your administrator allows monitoring to run once a week at most.')
    return schedule


def _clean_limits(value, settings):
    highest = admin_limits(settings)
    if not isinstance(value, dict) or set(value) - set(highest):
        raise PublicValueError('Review the limits for each run.')
    for name, number in value.items():
        if number is not None and (type(number) is not int or not 1 <= number <= highest[name]):
            raise PublicValueError(f'Choose a whole number from 1 to {highest[name]:,}.')
    return {name: number for name, number in value.items() if number is not None}


def _clean_web_search(value):
    if (
        not isinstance(value, dict) or set(value) != set(WEB_SEARCH_OFF) or type(value['on']) is not bool
        or value['how_often'] not in tuple(OUTSIDE_INTERVALS)
        or value['follow_ups'] not in (FOLLOW_UPS_CHOSEN, FOLLOW_UPS_ALL)
    ):
        raise PublicValueError('Choose whether monitoring searches the web, how often, and for which follow-ups.')
    return dict(value)


def _clean_agents(value):
    if (
        not isinstance(value, dict) or set(value) != set(AGENTS_OFF) or not isinstance(value['agent_ids'], list)
        or not all(isinstance(agent_id, str) and agent_id for agent_id in value['agent_ids'])
        or value['how_often'] not in tuple(OUTSIDE_INTERVALS)
        or value['follow_ups'] not in (FOLLOW_UPS_CHOSEN, FOLLOW_UPS_ALL)
    ):
        raise PublicValueError('Choose which agents monitoring asks, how often, and about which follow-ups.')
    agent_ids = list(dict.fromkeys(value['agent_ids']))
    if len(agent_ids) > AGENTS_MAX:
        raise PublicValueError(f'Monitoring can ask up to {AGENTS_MAX} agents.')
    return {**value, 'agent_ids': agent_ids}


def _check_new_agents(group_id, before, after, settings):
    """Refuse an agent that is being added and can't be asked. One chosen earlier may stay, and its page says why."""
    added = [agent_id for agent_id in after['agent_ids'] if agent_id not in before['agent_ids']]
    if not added:
        return
    if not agents_allowed(settings):
        raise PublicPermissionError('Your administrator doesn\'t allow monitoring to ask agents.')
    for agent in chosen_agents(group_id, added):
        if agent['refused']:
            raise PublicValueError(AGENT_MESSAGES[agent['refused']])


def _clean_setup(body, settings):
    cleaned = {}
    if 'schedule' in body:
        cleaned['schedule'] = _clean_schedule(body['schedule'], settings)
    if 'compare_earlier' in body:
        if type(body['compare_earlier']) is not bool:
            raise PublicValueError('Choose whether new documents are compared with earlier ones.')
        cleaned['compare_earlier'] = body['compare_earlier']
    if 'what_matters' in body:
        text = body['what_matters']
        if not isinstance(text, str) or len(text.strip()) > CRITERIA_MAX_LENGTH:
            raise PublicValueError(f'What matters to the team can have up to {CRITERIA_MAX_LENGTH:,} characters.')
        cleaned['what_matters'] = text.strip()
    if 'limits' in body:
        cleaned['limits'] = _clean_limits(body['limits'], settings)
    if 'web_search' in body:
        cleaned['web_search'] = _clean_web_search(body['web_search'])
    if 'agents' in body:
        cleaned['agents'] = _clean_agents(body['agents'])
    return cleaned


# ---------------------------------------------------------------------------
# Who may do what
# ---------------------------------------------------------------------------

def _open_as_owner(user, group_id):
    group, role = open_group(user['user_id'], group_id, write=True, read_only_message=READ_ONLY_MESSAGE)
    if role != 'Owner':
        raise PublicPermissionError('Only the group\'s Owner can set up monitoring.')
    if not is_group_workflows_enabled_for_group(get_settings(), group_id):
        raise PublicPermissionError('Monitoring needs group workflows, which aren\'t available to this group.')
    return group


def _existing_monitor(group_id):
    monitor = read_monitor(group_id)
    if monitor is None:
        raise MonitoringConflictError('Save the monitoring settings first.')
    return monitor


def managers_of(group):
    """The Owner and Admins, who are told about findings and about a monitor that needs attention."""
    owner_id = (group.get('owner') or {}).get('id')
    return list(dict.fromkeys(user_id for user_id in (owner_id, *(group.get('admins') or [])) if user_id))


# ---------------------------------------------------------------------------
# What a person sees
# ---------------------------------------------------------------------------

def _run_payload(run):
    return {name: run.get(name) for name in RUN_FIELDS}


def _blocked(group, settings):
    """Why a run could not start now, or ``None``.

    ``attention`` says what happened at the last scheduled time. This is what is true now, so the
    page never says only that monitoring is on when it would not run.
    """
    if group_archive(group):
        return BLOCKED_ARCHIVED if archived_at(group) else BLOCKED_ARCHIVING
    refusal = run_refusal(group)
    if refusal:
        return refusal
    if not is_group_workflows_enabled_for_group(settings, group['id']):
        return BLOCKED_WORKFLOWS
    owner_id = (group.get('owner') or {}).get('id')
    if not owner_id:
        return ATTENTION_OWNER
    try:
        return ATTENTION_AGREEMENT if needs_acceptance(group, owner_id, 'chat', settings=settings) else None
    except WorkspaceAgreementError:
        return None  # It could not be read, and that was logged. It says nothing about the Owner.


def _outside_payload(group, monitor, settings):
    """What the Owner chose to look at outside the workspace: the web search and the group's agents."""
    web_allowed, asking_allowed = web_search_allowed(settings), agents_allowed(settings)
    follow_ups = list_open_follow_ups(group['id']) if web_allowed or asking_allowed else []
    agents = monitor.get('agents') or AGENTS_OFF
    selected = []
    if asking_allowed and agents['agent_ids']:
        known = {agent['id']: agent for agent in list_group_agents(
            group['id'], (group.get('owner') or {}).get('id'), settings,
        )}
        selected = [known.get(agent_id) or {
            'id': agent_id, 'name': '', 'description': '', 'actions': [],
            'refused': {'code': AGENT_MISSING, 'message': AGENT_MESSAGES[AGENT_MISSING]},
        } for agent_id in agents['agent_ids']]
    return {
        'web_search': _source_payload(monitor.get('web_search') or WEB_SEARCH_OFF, web_allowed, follow_ups),
        'agents': {**_source_payload(agents, asking_allowed, follow_ups), 'selected': selected, 'most': AGENTS_MAX},
    }


def _source_payload(setup, allowed, follow_ups):
    """The Owner's choice, whether the administrator allows it, and how many follow-ups it covers."""
    return {
        **setup, 'allowed': allowed, 'open_follow_ups': len(follow_ups) if allowed else None,
        # For each choice of ``follow_ups``, so the Owner sees what the other one would search for.
        'covered_follow_ups': {
            choice: sum(looks_outside(row, {'follow_ups': choice}) for row in follow_ups)
            for choice in (FOLLOW_UPS_CHOSEN, FOLLOW_UPS_ALL)
        } if allowed else None,
    }


def _monitoring_payload(group, role, monitor, settings):
    monitor = monitor or {}
    group_id, owner = group['id'], group.get('owner') or {}
    workflow = get_group_workflow(group_id, monitor_workflow_id(group_id)) or {}
    attention, blocked = monitor.get('attention'), _blocked(group, settings)
    writable = check_group_status_allows_operation(group, 'upload')[0] and not group_archive(group)
    return {
        'state': monitor.get('state', STATE_OFF),
        'schedule': monitor.get('schedule'),
        'compare_earlier': monitor.get('compare_earlier', True),
        'what_matters': monitor.get('what_matters', ''),
        **_outside_payload(group, monitor, settings),
        'limits': monitor.get('limits') or {},
        'effective_limits': effective_limits(monitor.get('limits'), settings),
        'highest_limits': admin_limits(settings),
        'allowed_frequencies': list(allowed_frequencies(settings)),
        'runs_as': {'user_id': owner.get('id'), 'display_name': owner.get('displayName') or owner.get('email')},
        'attention': attention and {**attention, 'message': ATTENTION_MESSAGES.get(attention['code'], '')},
        'blocked': blocked and {'code': blocked, 'message': ATTENTION_MESSAGES[blocked]},
        'next_run_at': workflow.get('next_run_at'),
        'last_run_at': workflow.get('last_run_at'),
        'last_run_status': workflow.get('last_run_status'),
        'active_run_id': workflow.get('active_run_id') or None,
        # Nobody answers it, so the next run takes its place.
        'run_is_waiting': bool(workflow.get('active_run_id')) and workflow.get('status') in WAITING_STATES,
        'updated_by': monitor.get('updated_by'), 'updated_at': monitor.get('updated_at'),
        'revision': monitor.get('revision'),
        'can_set_up': role == 'Owner' and writable,
        'can_review': role in MANAGER_ROLES and writable,
    }


def read_monitoring(user_id, group_id):
    group, role = open_group(user_id, group_id)
    return _monitoring_payload(group, role, read_monitor(group_id), get_settings())


def list_monitoring_agents(user, group_id):
    """The group's agents, for the Owner to choose from, with what each could use in a run."""
    group = _open_as_owner(user, group_id)
    settings = get_settings()
    allowed = agents_allowed(settings)
    return {
        'allowed': allowed,
        'agents': list_group_agents(group_id, group['owner']['id'], settings) if allowed else [],
    }


def read_monitoring_agent(user, group_id, agent_id):
    """One agent, with how many lookups each of its actions offers and how many functions are held back."""
    group = _open_as_owner(user, group_id)
    settings = get_settings()
    agent = describe_group_agent(group_id, agent_id, group['owner']['id'], settings) if agents_allowed(settings) else None
    if agent is None:
        raise PublicLookupError('This agent was not found.')
    return {'agent': agent}


def list_monitoring_runs(user_id, group_id):
    open_group(user_id, group_id)
    runs = list_group_workflow_runs(group_id, monitor_workflow_id(group_id), limit=RUNS_LIMIT)
    return {'runs': [_run_payload(run) for run in runs]}


def read_monitoring_run(user_id, group_id, run_id):
    open_group(user_id, group_id)
    run = get_group_workflow_run(group_id, run_id)
    if not run or run.get('workflow_id') != monitor_workflow_id(group_id):
        raise PublicLookupError('This run was not found.')
    return {'run': _run_payload(run)}


# ---------------------------------------------------------------------------
# Changes. ``user`` is the signed-in person: ``{'user_id', 'display_name'}``.
# ---------------------------------------------------------------------------

def _person(user):
    return {'user_id': user['user_id'], 'display_name': user.get('display_name') or 'Unknown member'}


def _changed_by(monitor, user):
    """Note a person's change. A run writes to the record too, and that must not undo an open form."""
    monitor.update(revision=str(uuid.uuid4()), updated_by=_person(user), updated_at=utc_now())


def _save_workflow(monitor, user_id):
    """Make the managed workflow match the monitor: its schedule, and whether it is on."""
    group_id = monitor['group_id']
    try:
        save_managed_group_workflow(group_id, monitor_workflow_id(group_id), MANAGED_BY_MONITORING, {
            'name': WORKFLOW_NAME, 'task_prompt': WORKFLOW_TASK,
            'tasks': [{'name': WORKFLOW_NAME, 'type': 'instructions', 'instructions': WORKFLOW_TASK}],
            'definition_version': 2, 'durable_execution': True, 'runner_type': 'model',
            'trigger_type': 'interval', 'schedule': monitor['schedule'], 'is_enabled': monitor['state'] == STATE_ON,
        }, user_id)
    except WorkflowDefinitionConflict as error:
        raise MonitoringConflictError(error.public_message) from error


def save_monitoring_setup(user, group_id, body):
    """Change the settings that were sent. Returns monitoring and the names of what changed."""
    group = _open_as_owner(user, group_id)
    settings = get_settings()
    body = _body(body, ('revision', *SETUP_FIELDS))
    cleaned = _clean_setup(body, settings)
    monitor = read_monitor(group_id)
    if monitor is None:
        if 'schedule' not in cleaned:
            raise PublicValueError('Choose the days and the time monitoring runs.')
        monitor = {
            'id': MONITOR_RECORD_ID, 'group_id': group_id, 'record_type': RECORD_MONITOR, 'state': STATE_OFF,
            'compare_earlier': True, 'what_matters': '', 'limits': {}, 'attention': None, 'unfinished': None,
            'created_by': _person(user), 'created_at': utc_now(),
        }
    elif body.get('revision') != monitor['revision']:
        raise _changed()
    if 'web_search' in cleaned:
        before = monitor.get('web_search') or WEB_SEARCH_OFF
        # A choice the administrator has since taken back may stay, so the rest of the page still saves.
        if cleaned['web_search']['on'] and not before['on'] and not web_search_allowed(settings):
            raise PublicPermissionError('Your administrator doesn\'t allow monitoring to search the web.')
        if cleaned['web_search'] == before:
            del cleaned['web_search']
    if 'agents' in cleaned:
        before = monitor.get('agents') or AGENTS_OFF
        _check_new_agents(group_id, before, cleaned['agents'], settings)
        if cleaned['agents'] == before:
            del cleaned['agents']
    changed = [name for name in cleaned if monitor.get(name) != cleaned[name]]
    if changed:
        monitor.update(cleaned)
        _changed_by(monitor, user)
        monitor = _save_monitor(monitor)
    if 'schedule' in cleaned and monitor['state'] == STATE_ON:
        # Also when the schedule is the same, so saving again repairs a save that stopped halfway.
        _save_workflow(monitor, user['user_id'])
    return _monitoring_payload(group, 'Owner', monitor, settings), changed


def _starting_mark(group_id, look_back_days):
    """Where the first run starts reading: now, or the number of days back the Owner chose."""
    now = int(time.time())
    selection = documents_action(group_id)['document_selection']
    return {DOCUMENTS_MARK_KEY: {
        'timestamp': now - look_back_days * 24 * 60 * 60, 'document_id': '', 'time_basis': selection['time_basis'],
        'selection_digest': selection_digest(selection), 'captured_at': now,
    }}


def documents_action(group_id):
    """The selection a run makes: this group's documents, added since the last run."""
    return {'type': 'analyze', 'document_selection': normalize_document_selection({
        'scopes': [{'scope_type': 'group', 'scope_id': group_id}],
        'window': {'kind': WINDOW_SINCE_LAST_RUN}, 'on_empty': 'report',
    })}


def _look_back_days(value):
    if type(value) is not int or not 0 <= value <= MAX_LOOK_BACK_DAYS:
        raise PublicValueError(f'Look back from 0 to {MAX_LOOK_BACK_DAYS} days.')
    return value


def count_look_back(user, group_id, days):
    """About how many documents looking back would read, before the Owner chooses it.

    It counts up to ``LOOK_BACK_COUNT_LIMIT``. ``documents`` is ``None`` when they can't be counted now.
    """
    _open_as_owner(user, group_id)
    days = _look_back_days(int(days) if str(days).isdecimal() else None)
    since = datetime.fromtimestamp(time.time() - days * 24 * 60 * 60, timezone.utc).strftime('%Y-%m-%dT%H:%M:%S')
    try:
        count = sum(1 for _row in islice(iter_document_access_index_candidates(
            'group', user_id=user['user_id'], group_ids=[group_id], settings=get_settings(), page_size=1000,
            uploaded_after=since,
        ), LOOK_BACK_COUNT_LIMIT))
    except DocumentAccessIndexEnumerationError as error:
        log_event(
            '[WORKSPACE_MONITORING] Documents could not be counted for looking back.',
            extra={'group_id': group_id, 'error_type': type(error).__name__}, level=logging.WARNING,
        )
        count = None
    return {'days': days, 'documents': count, 'more': count == LOOK_BACK_COUNT_LIMIT}


def turn_on_monitoring(user, group_id, body):
    """Start looking from now on, or from some days back. Nothing older is read."""
    group = _open_as_owner(user, group_id)
    look_back_days = _look_back_days(_body(body, ('look_back_days',)).get('look_back_days', 0))
    monitor = _existing_monitor(group_id)
    if monitor['state'] != STATE_OFF:
        raise MonitoringConflictError('Monitoring is already turned on.')
    _clean_schedule(monitor['schedule'], get_settings())
    if not _without_waiting_run(get_group_workflow(group_id, monitor_workflow_id(group_id)), user['user_id']):
        # That run would put its own place over the starting point when it ends.
        raise MonitoringConflictError('The last run is still finishing. Try again when it has ended.')
    # The workflow is saved while it is still off, so no run can start before its starting point is set.
    _save_workflow(monitor, user['user_id'])
    update_group_workflow_runtime_fields(
        group_id, monitor_workflow_id(group_id), {'selection_watermarks': _starting_mark(group_id, look_back_days)},
    )
    monitor.update(unfinished=None, attention=None)
    return _set_state(group, monitor, STATE_ON, user)


def _without_waiting_run(workflow, actor_user_id):
    """Whether no run is under way, after ending one that waits for a person.

    Nobody answers a question a monitor's run asks. The next run reads the same documents again.
    """
    if not workflow or not workflow.get('active_run_id'):
        return True
    if workflow.get('status') not in WAITING_STATES:
        return False
    cancel_durable_workflow_run(workflow, workflow['active_run_id'], actor_user_id=actor_user_id)
    return True


def _set_state(group, monitor, state, user):
    monitor['state'] = state
    _changed_by(monitor, user)
    # The workflow first: if the second save fails, the state is unchanged and the person can try again.
    _save_workflow(monitor, user['user_id'])
    monitor = _save_monitor(monitor)
    return _monitoring_payload(group, 'Owner', monitor, get_settings())


def pause_monitoring(user, group_id):
    """Stop scheduled runs. Documents added while it is paused are read when it goes on."""
    group = _open_as_owner(user, group_id)
    monitor = _existing_monitor(group_id)
    if monitor['state'] != STATE_ON:
        raise MonitoringConflictError('Monitoring is not running.')
    return _set_state(group, monitor, STATE_PAUSED, user)


def resume_monitoring(user, group_id):
    group = _open_as_owner(user, group_id)
    monitor = _existing_monitor(group_id)
    if monitor['state'] != STATE_PAUSED:
        raise MonitoringConflictError('Monitoring is not paused.')
    _clean_schedule(monitor['schedule'], get_settings())
    return _set_state(group, monitor, STATE_ON, user)


def turn_off_monitoring(user, group_id):
    """Stop it. The setup, the findings and the runs are kept."""
    group = _open_as_owner(user, group_id)
    monitor = _existing_monitor(group_id)
    if monitor['state'] == STATE_OFF:
        raise MonitoringConflictError('Monitoring is already turned off.')
    return _set_state(group, monitor, STATE_OFF, user)


def run_monitoring_now(user, group_id):
    _open_as_owner(user, group_id)
    monitor = _existing_monitor(group_id)
    if monitor['state'] != STATE_ON:
        raise MonitoringConflictError('Turn monitoring on before running it.')
    workflow = get_group_workflow(group_id, monitor_workflow_id(group_id))
    if not workflow:
        raise MonitoringConflictError('Turn monitoring off and on again before running it.')
    if not _without_waiting_run(workflow, user['user_id']):
        raise MonitoringConflictError('A run is already under way.')
    try:
        queued = queue_durable_workflow_run(workflow, actor_user_id=user['user_id'], trigger_source='manual')
    except WorkflowRuntimeConflict as error:
        raise MonitoringConflictError(error.public_message) from error
    return {'run': _run_payload(queued['run'])}


# ---------------------------------------------------------------------------
# Runs nobody started by hand
# ---------------------------------------------------------------------------

def run_refusal(group):
    """Why a run can't add findings to this group now, or ``None``."""
    if not check_group_status_allows_operation(group, 'upload')[0] or group_archive(group):
        return ATTENTION_READ_ONLY
    return None


def need_attention(group, code, run_id=None):
    """Record why the monitor could not do its work, and tell the Owner and Admins once.

    Nothing is recorded for a group that is being archived or is archived. Its page says so, and a
    record that changed would be a gap in the package.
    """
    if group_archive(group):
        return
    told = []

    def change(monitor):
        told.clear()
        if (monitor.get('attention') or {}).get('code') != code:
            monitor['attention'] = {'code': code, 'since': utc_now(), 'run_id': run_id}
            told.append(monitor['attention'])

    update_monitor(group['id'], change)
    for attention in told:
        notify_managers(
            group, 'Monitoring needs attention', ATTENTION_MESSAGES[code], f'attention:{code}:{attention["since"]}',
        )


def notify_managers(group, title, message, key):
    """One notice each for the Owner and Admins. Sending the same ``key`` again adds none."""
    for user_id in managers_of(group):
        create_notification(
            user_id=user_id, notification_type=NOTIFICATION_TYPE, title=f'{title}: {group.get("name") or "group"}',
            message=message, link_url=f'/v2/groups/{quote(group["id"], safe="")}/monitoring',
            link_context={'workspace_type': 'group', 'group_id': group['id']},
            metadata={'group_id': group['id']},
            idempotency_key=f'workspace_monitoring:{group["id"]}:{key}:{user_id}',
        )


def queue_due_monitor_run(workflow):
    """Start a monitor's scheduled run, or record why it can't start. Returns whether it started.

    The next run time moves on before anything can fail, so a monitor that can't run waits for its
    next time instead of being tried again at once.
    """
    group_id, workflow_id = workflow['group_id'], workflow['id']
    update_group_workflow_runtime_fields(group_id, workflow_id, {
        'next_run_at': compute_next_run_at(workflow, from_time=datetime.now(timezone.utc)),
    })
    settings = get_settings()
    if not monitoring_enabled(settings) or not is_group_workflows_enabled_for_group(settings, group_id):
        return False
    group, monitor = find_group_by_id(group_id), read_monitor(group_id)
    if not group or not monitor or monitor['state'] != STATE_ON:
        return False
    owner_id = (group.get('owner') or {}).get('id')
    if not _without_waiting_run(workflow, owner_id):
        return False
    code = run_refusal(group)
    if code is None:
        try:
            queue_durable_workflow_run(workflow, actor_user_id=owner_id, trigger_source='scheduled')
            return True
        except WorkflowRuntimeConflict:
            return False  # Another run started or is still ending, and it does this work.
        except WorkspaceAgreementError:
            code = ATTENTION_AGREEMENT
        except (PermissionError, LookupError) as error:
            code = ATTENTION_OWNER
            log_event(
                '[WORKSPACE_MONITORING] A scheduled run could not start for the group\'s Owner.',
                extra={'group_id': group_id, 'error_type': type(error).__name__}, level=logging.WARNING,
            )
    need_attention(group, code)
    return False


def delete_group_monitoring(group_id):
    """Remove a deleted group's monitoring: its records, and the managed workflow with its runs.

    Call it only after the group's own record was deleted, as ``delete_group_follow_ups`` says.
    Returns whether all of it is gone.
    """
    try:
        assert_group_data_deletable(group_id)
        delete_group_workflow(group_id, monitor_workflow_id(group_id))
        for record_id in list(monitoring_container().query_items(
            query='SELECT VALUE c.id FROM c WHERE c.group_id = @group_id',
            parameters=[{'name': '@group_id', 'value': group_id}], partition_key=group_id,
        )):
            monitoring_container().delete_item(item=record_id, partition_key=group_id)
        return True
    except Exception as error:
        log_event(
            '[WORKSPACE_MONITORING] A deleted group\'s monitoring could not all be removed.',
            extra={'group_id': group_id, 'error_type': type(error).__name__},
            level=logging.ERROR, exceptionTraceback=True,
        )
        return False
