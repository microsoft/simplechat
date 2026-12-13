# functions_orchestration_workflow_context.py
"""Planning context for workflow proposals, runs, results and hand-offs from chat orchestration.

Version: 0.261.250

Chat orchestration can propose a personal workflow (the ``workflow_propose`` capability), start
one the user already has (the ``workflow_run`` capability), read the stored result of one of
the user's finished workflow runs (the ``workflow_results`` capability) and hand work too large
for a chat plan off to a one-time workflow (the ``workflow_handoff`` capability). The planner
writes a workflow blueprint, or names the workflow to start or read, by request-local handles
such as ``agent-mail-helper-3f2a1c``. This module builds those handles from what the requesting
user may use and keeps the map from each handle to its stored record on the server. The planner
sees names, kinds and limits as bounded data, never record ids, task instructions or credentials.

Everything here reads and never writes. Nothing is read unless at least one of the three
capabilities is configured, the user may use personal workflows, and the conversation is private
to the requester. They are independent: with only proposals on, a request plans exactly as it
did before workflow runs existed, and with all of them off it plans as it did before any existed.
A hand-off needs all three plus its own setting, and its part of the context is self-contained:
with hand-off off, the context is exactly what it was before hand-offs existed.
"""

import hashlib
import json
import logging
import re
import time
import unicodedata
from copy import deepcopy
from datetime import datetime, timezone

from functions_action_catalog import _eligible_record, _private_values, _safe_text, _stored_actions
from functions_action_manifest import resolve_action_type
from functions_appinsights import log_event
from functions_m365_enterprise import (
    M365_SOURCE_ORDER,
    M365_SOURCE_WORKFLOW_KINDS,
    get_m365_source_policy,
    m365_source_action,
    restrict_m365_functions,
)
from functions_m365_operations import (
    M365_ACTION_DEFINITIONS,
    M365_LEGACY_OPERATION_SOURCES,
    get_m365_enabled_function_names,
)
from functions_msgraph_operations import get_msgraph_enabled_function_names, resolve_msgraph_action_capabilities
from functions_orchestration_memory import conversation_is_private
# One definition of each: the step schema, the deliverables and this module read the same values.
from functions_orchestration_registry import (
    CAPABILITY_WORKFLOW_HANDOFF as WORKFLOW_HANDOFF_CAPABILITY_ID,
    CAPABILITY_WORKFLOW_PROPOSE as WORKFLOW_PROPOSE_CAPABILITY_ID,
    CAPABILITY_WORKFLOW_RESULTS as WORKFLOW_RESULTS_CAPABILITY_ID,
    CAPABILITY_WORKFLOW_RUN as WORKFLOW_RUN_CAPABILITY_ID,
    WORKFLOW_HANDOFF_SETTING,
    WORKFLOW_PROPOSAL_MAX_TASKS as WORKFLOW_BLUEPRINT_MAX_TASKS,
    WORKFLOW_PROPOSALS_SETTING,
    WORKFLOW_RESULTS_SETTING,
    WORKFLOW_RUNS_SETTING,
    WORKFLOW_TASK_ACTION_KINDS as WORKFLOW_ACTION_KINDS,
    WORKSPACE_SCOPE_SETTINGS,
)
from functions_tabular_merge import tabular_merge_format_for_file_name
from functions_workflow_limits import (
    get_chat_orchestration_max_workflows_per_user,
    get_orchestration_workflow_min_interval_seconds,
)
from functions_workflow_schedules import (
    workflow_run_time_context,
    workflow_schedule_label,
    workflow_schedule_summary,
    workflow_schedule_timezones,
)


# Closed reasons. They are mapped to application-owned text; none of them carries caller data.
WORKFLOW_REASON_DISABLED = 'workflow_proposals_disabled'
WORKFLOW_RUNS_REASON_DISABLED = 'workflow_runs_disabled'
WORKFLOW_RESULTS_REASON_DISABLED = 'workflow_results_disabled'
WORKFLOW_RESULTS_REASON_NO_WORKFLOWS = 'workflow_results_no_workflows'
WORKFLOW_HANDOFF_REASON_DISABLED = 'workflow_handoff_disabled'
WORKFLOW_REASON_ROLE_REQUIRED = 'workflow_role_required'
WORKFLOW_REASON_SHARED_CONVERSATION = 'workflow_shared_conversation'
WORKFLOW_REASON_QUOTA_REACHED = 'workflow_quota_reached'
WORKFLOW_REASON_CONTEXT_UNAVAILABLE = 'workflow_context_unavailable'

WORKFLOW_DEFAULT_TIME_ZONE = 'UTC'

CATALOG_MAX_AGENTS = 25
CATALOG_MAX_SOURCES = 25
CATALOG_MAX_DOCUMENTS = 25
CATALOG_MAX_WORKFLOWS = 20
CATALOG_MIN_WORKFLOWS = 5
CATALOG_MAX_AGENT_ACTIONS = 8
CATALOG_MAX_CHARACTERS = 12000
WORKFLOW_SCAN_LIMIT = 500
# The shortest workflow name that counts as named by a request, so "Go" does not match every "go".
WORKFLOW_NAME_MATCH_MIN_LENGTH = 3

NAME_MAX_LENGTH = 80
AGENT_DESCRIPTION_MAX_LENGTH = 200
WORKFLOW_DESCRIPTION_MAX_LENGTH = 160
# The saved limits of a task's name and instructions (functions_personal_workflows), which an
# answer that states an existing workflow is given whole (from 1.0.97).
TASK_NAME_MAX_LENGTH = 120
TASK_INSTRUCTIONS_MAX_LENGTH = 12000
DOCUMENT_NAME_MAX_LENGTH = 120
ACTION_NAME_MAX_LENGTH = 80
SOURCE_TYPE_MAX_LENGTH = 40
RECORD_ID_MAX_LENGTH = 128
DOCUMENT_ID_MAX_LENGTH = 256
HANDLE_SLUG_MAX_LENGTH = 40
TIME_ZONE_MAX_LENGTH = 64

# WORKFLOW_ACTION_KINDS, imported above, is the closed set of action kinds a task can be matched against.
WORKFLOW_M365_ACTION_KINDS = frozenset({'email', 'calendar', 'onedrive', 'sharepoint', 'directory'})
WORKFLOW_SEND_FUNCTIONS = frozenset({'send_mail', 'create_calendar_invite'})

WORKFLOW_SCOPE_TYPES = ('personal', 'group', 'public')

_HANDLE_PREFIXES = {
    'agents': 'agent', 'documents': 'doc', 'sources': 'source', 'workflows': 'workflow', 'scopes': 'scope',
    'proposals': 'proposal',
}
_HANDLE_RE = re.compile(r'^[a-z][a-z0-9_-]{0,63}$')
# Control, zero-width, line/paragraph separator and bidirectional formatting characters.
_TEXT_NOISE = re.compile('[\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]')
_M365_TYPE_KINDS = {
    'm365_calendar': 'calendar',
    'm365_email': 'email',
    'm365_onedrive': 'onedrive',
    'm365_sharepoint': 'sharepoint',
}
_DRAFT_HANDLE_KINDS = ('agents', 'documents', 'sources')


# ---------------------------------------------------------------------------
# Text, time zones and handles
# ---------------------------------------------------------------------------

def clean_catalog_text(value, limit):
    """Return user-authored text as one bounded, printable line, or '' for anything else."""
    if not isinstance(value, str):
        return ''
    text = ' '.join(_TEXT_NOISE.sub(' ', value).split())
    if len(text) <= limit:
        return text
    return text[:limit - 1].rstrip() + '\u2026'


def validated_request_time_zone(value):
    """Return an exact IANA time zone name a calendar schedule may use, or None."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > TIME_ZONE_MAX_LENGTH or text not in workflow_schedule_timezones():
        return None
    return text


def resolve_turn_time_zone(*candidates):
    """Return the first valid time zone among ``candidates``, falling back to UTC."""
    for candidate in candidates:
        zone = validated_request_time_zone(candidate)
        if zone:
            return zone
    return WORKFLOW_DEFAULT_TIME_ZONE


def request_local_time_line(time_zone, now=None):
    """Name the current local time with the same wording a calendar workflow run uses.

    A scheduled run adds ``workflow_run_time_context`` to every task, so a preview answered now and
    the workflow's later runs resolve phrases such as "this week" the same way.
    """
    zone = resolve_turn_time_zone(time_zone)
    schedule = {'kind': 'calendar', 'frequency': 'daily', 'time_of_day': '00:00', 'timezone': zone}
    return workflow_run_time_context(schedule, now or datetime.now(timezone.utc))


def workflow_handle(kind, object_key, name, taken):
    """Return a new handle for one record, deterministic for the same record and name.

    The handle is a readable slug of ``name`` and a short digest of the record's key, so it never
    contains a record id. ``taken`` is the set of handles already issued for this request; a
    collision gets a numeric suffix, and the new handle is added to it.
    """
    prefix = _HANDLE_PREFIXES[kind]
    digest = hashlib.sha256(f'{kind}:{object_key}'.encode('utf-8')).hexdigest()[:6]
    slug = unicodedata.normalize('NFKD', name if isinstance(name, str) else '')
    slug = slug.encode('ascii', 'ignore').decode('ascii').lower()
    slug = re.sub(r'[^a-z0-9]+', '-', slug).strip('-')[:HANDLE_SLUG_MAX_LENGTH].strip('-')
    base = f'{prefix}-{slug}-{digest}' if slug else f'{prefix}-{digest}'
    handle = base
    suffix = 2
    while handle in taken:
        handle = f'{base}-{suffix}'
        suffix += 1
    if not _HANDLE_RE.fullmatch(handle):
        raise ValueError('A workflow handle could not be generated.')
    taken.add(handle)
    return handle


def _record_id(value, limit=RECORD_ID_MAX_LENGTH):
    if not isinstance(value, str):
        return ''
    text = value.strip()
    return text if len(text) <= limit else ''


# ---------------------------------------------------------------------------
# Gates
# ---------------------------------------------------------------------------

def workflow_proposals_configured(settings):
    """Whether an administrator turned on workflow proposals for chat orchestration.

    Only a real boolean ``True`` turns them on, so a stored string such as ``"false"`` leaves them off.
    """
    settings = settings if isinstance(settings, dict) else {}
    return bool(settings.get('enable_chat_orchestration')) and settings.get(WORKFLOW_PROPOSALS_SETTING) is True


def workflow_runs_configured(settings):
    """Whether an administrator turned on starting saved workflows from chat orchestration.

    Only a real boolean ``True`` turns it on. It is independent of workflow proposals: either can be
    on without the other.
    """
    settings = settings if isinstance(settings, dict) else {}
    return bool(settings.get('enable_chat_orchestration')) and settings.get(WORKFLOW_RUNS_SETTING) is True


def workflow_results_configured(settings):
    """Whether an administrator lets chat orchestration read stored workflow results.

    Only a real boolean ``True`` for Use Workflow Results In Chat turns it on. It is independent of
    workflow proposals and runs: any of the three can be on without the others.
    """
    settings = settings if isinstance(settings, dict) else {}
    return bool(settings.get('enable_chat_orchestration')) and settings.get(WORKFLOW_RESULTS_SETTING) is True


def workflow_planning_configured(settings):
    """Whether any workflow capability is configured, so a turn may need a workflow planning context."""
    return (
        workflow_proposals_configured(settings) or workflow_runs_configured(settings)
        or workflow_results_configured(settings)
    )


def workflow_time_zone_configured(settings):
    """Whether a turn's workflow planning needs the user's time zone.

    A proposal schedules in it and a workflow results step names the local day a run finished on.
    Starting a saved workflow needs neither, so with only runs on a turn is exactly what it was.
    """
    return workflow_proposals_configured(settings) or workflow_results_configured(settings)


def workflow_planning_option(workflow_planning):
    """``{'workflow_planning': ...}`` when the turn has one, else ``{}``.

    Callers spread this into their keyword arguments, so a request without workflow proposals
    calls every context builder with exactly the arguments it used before they existed.
    """
    return {'workflow_planning': workflow_planning} if isinstance(workflow_planning, dict) else {}


def workflow_run_options(workflow_planning, time_zone):
    """The optional run-context keywords for a turn's workflow planning and time zone.

    Callers pass the turn's saved zone on every turn, whatever workflow features are on:
    Microsoft 365 times are shown in it and their tools read a date in it (from 1.0.6).
    """
    options = workflow_planning_option(workflow_planning)
    if isinstance(time_zone, str) and time_zone:
        options['time_zone'] = time_zone
    return options


def workflow_planning_gate(settings, user_roles):
    """Return None when this user may be offered workflow proposals, else a closed reason."""
    settings = settings if isinstance(settings, dict) else {}
    if not workflow_proposals_configured(settings) or not settings.get('allow_user_workflows'):
        return WORKFLOW_REASON_DISABLED
    # Imported here because the registry's workflow capability gate imports this module.
    from functions_orchestration_registry import capability_allowlisted
    if not capability_allowlisted(settings, WORKFLOW_PROPOSE_CAPABILITY_ID):
        return WORKFLOW_REASON_DISABLED
    # Settings initialize application storage, so they are imported only once a gate is reached.
    from functions_settings import is_user_workflows_enabled_for_user
    roles = list(user_roles) if isinstance(user_roles, (list, tuple, set)) else []
    if not is_user_workflows_enabled_for_user(settings, user_roles=roles):
        return WORKFLOW_REASON_ROLE_REQUIRED
    return None


def workflow_run_settings_gate(settings):
    """Return None when the deployment lets a plan start a saved workflow, else a closed reason.

    Settings and the capability allowlist only. The caller's WorkflowUser role is checked by
    ``workflow_run_gate``; linking a run that already started needs only this part.
    """
    settings = settings if isinstance(settings, dict) else {}
    if not workflow_runs_configured(settings) or not settings.get('allow_user_workflows'):
        return WORKFLOW_RUNS_REASON_DISABLED
    # Imported here because the registry's workflow capability gates import this module.
    from functions_orchestration_registry import capability_allowlisted
    if not capability_allowlisted(settings, WORKFLOW_RUN_CAPABILITY_ID):
        return WORKFLOW_RUNS_REASON_DISABLED
    return None


def workflow_run_gate(settings, user_roles):
    """Return None when this user may be offered starting a saved workflow, else a closed reason."""
    reason = workflow_run_settings_gate(settings)
    if reason:
        return reason
    # Settings initialize application storage, so they are imported only once a gate is reached.
    from functions_settings import is_user_workflows_enabled_for_user
    roles = list(user_roles) if isinstance(user_roles, (list, tuple, set)) else []
    if not is_user_workflows_enabled_for_user(settings, user_roles=roles):
        return WORKFLOW_REASON_ROLE_REQUIRED
    return None


def workflow_results_settings_gate(settings):
    """Return None when the deployment lets a plan read stored workflow results, else a closed reason.

    Settings and the capability allowlist only; ``workflow_results_gate`` adds the caller's roles.
    """
    settings = settings if isinstance(settings, dict) else {}
    if not workflow_results_configured(settings) or not settings.get('allow_user_workflows'):
        return WORKFLOW_RESULTS_REASON_DISABLED
    # Imported here because the registry's workflow capability gates import this module.
    from functions_orchestration_registry import capability_allowlisted
    if not capability_allowlisted(settings, WORKFLOW_RESULTS_CAPABILITY_ID):
        return WORKFLOW_RESULTS_REASON_DISABLED
    return None


def workflow_results_gate(settings, user_roles):
    """Return None when this user may be offered reading their workflow results, else a closed reason.

    The role check is the one that decides whether chat answers from a finished run's result at all,
    so a plan never reads a result the user could not ask about in chat.
    """
    reason = workflow_results_settings_gate(settings)
    if reason:
        return reason
    # Settings initialize application storage, so they are imported only once a gate is reached.
    from functions_settings import is_chat_workflow_results_enabled_for_user
    roles = list(user_roles) if isinstance(user_roles, (list, tuple, set)) else []
    if not is_chat_workflow_results_enabled_for_user(settings, user_roles=roles):
        return WORKFLOW_REASON_ROLE_REQUIRED
    return None


def workflow_handoff_configured(settings):
    """Whether an administrator turned on handing large work off to a one-time workflow.

    A hand-off creates a workflow, starts its one run and posts that run's result back into the
    chat, so proposals, runs and results must be on as well. Only real booleans ``True`` count.
    """
    settings = settings if isinstance(settings, dict) else {}
    return (
        settings.get(WORKFLOW_HANDOFF_SETTING) is True and workflow_proposals_configured(settings)
        and workflow_runs_configured(settings) and workflow_results_configured(settings)
    )


def workflow_handoff_settings_gate(settings):
    """Return None when the deployment lets a plan hand work off to a one-time workflow, else a closed reason.

    Settings and the capability allowlist only; ``workflow_handoff_gate`` adds the caller's roles.
    With results in chat off, the run's summary could never be posted back, so that has its own
    reason.
    """
    settings = settings if isinstance(settings, dict) else {}
    if (
        settings.get(WORKFLOW_HANDOFF_SETTING) is not True or not workflow_proposals_configured(settings)
        or not workflow_runs_configured(settings) or not settings.get('allow_user_workflows')
    ):
        return WORKFLOW_HANDOFF_REASON_DISABLED
    if not workflow_results_configured(settings):
        return WORKFLOW_RESULTS_REASON_DISABLED
    # Imported here because the registry's workflow capability gates import this module.
    from functions_orchestration_registry import capability_allowlisted
    if not capability_allowlisted(settings, WORKFLOW_HANDOFF_CAPABILITY_ID):
        return WORKFLOW_HANDOFF_REASON_DISABLED
    return None


def workflow_handoff_gate(settings, user_roles):
    """Return None when this user may be offered a hand-off, else a closed reason.

    The role check is the one that decides whether chat answers from a finished run's result, so
    a hand-off is never offered to a user whose run's summary could not be posted back.
    """
    reason = workflow_handoff_settings_gate(settings)
    if reason:
        return reason
    # Settings initialize application storage, so they are imported only once a gate is reached.
    from functions_settings import is_chat_workflow_results_enabled_for_user
    roles = list(user_roles) if isinstance(user_roles, (list, tuple, set)) else []
    if not is_chat_workflow_results_enabled_for_user(settings, user_roles=roles):
        return WORKFLOW_REASON_ROLE_REQUIRED
    return None


# ---------------------------------------------------------------------------
# Default readers (lazy: each one needs initialized application storage)
# ---------------------------------------------------------------------------

_AGENT_FIELDS = (
    'c.id, c.name, c.display_name, c.description, c.is_enabled, c.actions_to_load, '
    'c.other_settings.action_capabilities AS action_capabilities, c.agent_type'
)


def _read_personal_agents(user_id):
    # A projected read: the agent getters hydrate Key Vault references, which a catalog never needs.
    from config import cosmos_personal_agents_container
    return list(cosmos_personal_agents_container.query_items(
        query=f'SELECT {_AGENT_FIELDS}, c.user_id FROM c WHERE c.user_id = @user_id',
        parameters=[{'name': '@user_id', 'value': user_id}],
        partition_key=user_id,
    ))


def _read_global_agents():
    from config import cosmos_global_agents_container
    return list(cosmos_global_agents_container.query_items(
        query=f'SELECT {_AGENT_FIELDS} FROM c WHERE NOT IS_DEFINED(c.is_enabled) OR c.is_enabled = true',
        enable_cross_partition_query=True,
    ))


def _read_actions(scope_type, scope_id):
    return list(_stored_actions(scope_type, scope_id))


def _govern_actions(user_id, scope_type, actions):
    import functions_governance
    if scope_type == 'global':
        return functions_governance.filter_governed_global_actions_for_user(user_id, actions)
    return functions_governance.filter_actions_by_action_type_access(
        user_id, actions, 'governance_user_actions', 'personal',
    )


def _read_organization_m365(user_id, policy):
    """The global action behind each Enterprise Connection switch that is on and this user may use."""
    if not any(policy.get(source) for source in M365_SOURCE_ORDER):
        return []
    stored = [action for action in _read_actions('global', 'global') if isinstance(action, dict)]
    actions = [
        action for action in (
            m365_source_action(source, stored) for source in M365_SOURCE_ORDER if policy.get(source)
        )
        if action is not None and _eligible_record(action, 'global', 'global')
    ]
    return list(_govern_actions(user_id, 'global', actions) or ()) if actions else []


def _read_sources(user_id, settings, user_info):
    from functions_settings import read_user_settings_snapshot
    from functions_workflow_file_sync_sources import (
        collect_personal_workflow_file_sync_sources,
        project_workflow_file_sync_source,
    )
    _enabled, sources = collect_personal_workflow_file_sync_sources(
        user_id, settings, user_info,
        serialize=project_workflow_file_sync_source,
        user_settings_reader=read_user_settings_snapshot,
    )
    return sources


# What the workflows catalog reads of each saved workflow (from 1.0.156): the name a catalog row
# holds it under, and the Cosmos expression that selects it. The catalog query is written from
# these, and ``_workflow_catalog_row`` keeps only these names, so the catalog is built from
# exactly what the query selects, whoever supplies the rows. Before, the documents a workflow
# reads were taken from ``reference_inputs`` and ``tasks``, which the query did not select: every
# handle record held no document ids, and the check that an answer naming a saved workflow reads
# its selected sources never found any (run 21, FAA-10). The two arrays are selected narrowly, as
# the ids of the reference inputs and the tasks' document actions, because up to
# WORKFLOW_SCAN_LIMIT workflows are read and a task's instructions can be long.
WORKFLOW_CATALOG_COLUMNS = (
    ('id', 'c.id'),
    ('name', 'c.name'),
    ('description', 'c.description'),
    ('trigger_type', 'c.trigger_type'),
    ('schedule', 'c.schedule'),
    ('is_enabled', 'c.is_enabled'),
    ('durable_execution', 'c.durable_execution'),
    ('deleting', 'c.deleting'),
    ('updated_at', 'c.updated_at'),
    ('created_at', 'c.created_at'),
    ('file_sync', 'c.file_sync'),
    ('one_time', 'c.origin.one_time AS one_time'),
    (
        'reference_document_ids',
        'ARRAY(SELECT VALUE r.document_id FROM r IN c.reference_inputs) AS reference_document_ids',
    ),
    (
        'task_document_actions',
        'ARRAY(SELECT VALUE t.document_action FROM t IN c.tasks) AS task_document_actions',
    ),
)
WORKFLOW_CATALOG_QUERY = (
    f'SELECT TOP {WORKFLOW_SCAN_LIMIT} '
    + ', '.join(expression for _, expression in WORKFLOW_CATALOG_COLUMNS)
    + ' FROM c WHERE c.user_id = @user_id'
)


def _read_workflows(user_id):
    from config import cosmos_personal_workflows_container
    return list(cosmos_personal_workflows_container.query_items(
        query=WORKFLOW_CATALOG_QUERY,
        parameters=[{'name': '@user_id', 'value': user_id}],
        partition_key=user_id,
    ))


def _workflow_catalog_row(workflow):
    """One saved workflow as the catalog query selects it: the catalog columns and nothing else."""
    return {name: workflow[name] for name, _ in WORKFLOW_CATALOG_COLUMNS if name in workflow}


def _read_wait_workflows(user_id, workflow_ids):
    """The full saved definitions of the named catalog workflows.

    Read to decide which are quick, and, from 1.0.97, to give an answer step the workflows its
    plan names (``existing_workflow_reports``).
    """
    from config import cosmos_personal_workflows_container
    ids = [value for value in workflow_ids or () if isinstance(value, str)]
    if not ids:
        return []
    return list(cosmos_personal_workflows_container.query_items(
        query='SELECT * FROM c WHERE c.user_id = @user_id AND ARRAY_CONTAINS(@ids, c.id)',
        parameters=[{'name': '@user_id', 'value': user_id}, {'name': '@ids', 'value': ids}],
        partition_key=user_id,
    ))


def _count_quota(user_id):
    from functions_personal_workflows import count_personal_orchestration_workflows
    return count_personal_orchestration_workflows(user_id, 'orchestration')


def _max_tasks(settings):
    from functions_personal_workflows import get_workflow_max_tasks
    return get_workflow_max_tasks(settings)


def _default_model_valid(settings):
    from functions_personal_workflows import _build_default_model_summary
    return bool(_build_default_model_summary(settings).get('valid'))


def _read_scope(scope_type, scope_id, user_id):
    """Return the stored name of a group or public workspace a hand-off may search.

    The checks a run's workspace query repeats before it searches: membership and status for a
    group, status for a public workspace. Public discovery also follows the UI's policy:
    V2 ignores classic curation without widening the explicitly chosen hand-off scope.
    Classic settings are read from a snapshot, which never writes. Raises ``PermissionError`` or
    ``LookupError`` for a workspace that cannot be offered.
    """
    from functions_workflow_loop_inputs import _default_authorize_scope
    if scope_type == 'group':
        _default_authorize_scope({'scope_type': 'group', 'scope_id': scope_id}, actor_user_id=user_id)
        from functions_group import find_group_by_id
        record = find_group_by_id(scope_id)
    elif scope_type == 'public':
        from functions_public_workspaces import (
            find_public_workspace_by_id,
            get_public_source_workspace_ids,
        )
        from functions_settings import read_user_settings_snapshot
        visible = get_public_source_workspace_ids(
            user_id, user_settings=read_user_settings_snapshot(user_id),
        )
        if scope_id not in (visible or ()):
            raise PermissionError('The public workspace is not available to this user.')
        _default_authorize_scope({'scope_type': 'public', 'scope_id': scope_id}, actor_user_id=user_id)
        record = find_public_workspace_by_id(scope_id)
    else:
        raise LookupError('Only group and public workspaces are read.')
    if not isinstance(record, dict):
        raise LookupError('The workspace was not found.')
    return str(record.get('name') or '')


_DEFAULT_READERS = {
    'personal_agents': _read_personal_agents,
    'global_agents': _read_global_agents,
    'actions': _read_actions,
    'govern': _govern_actions,
    'organization_m365': _read_organization_m365,
    'sources': _read_sources,
    'workflows': _read_workflows,
    'wait_workflows': _read_wait_workflows,
    'quota_count': _count_quota,
    'max_tasks': _max_tasks,
    'default_model': _default_model_valid,
    'scope': _read_scope,
}


def _readers(overrides):
    readers = dict(_DEFAULT_READERS)
    if isinstance(overrides, dict):
        readers.update({key: value for key, value in overrides.items() if key in readers and callable(value)})
    return readers


# ---------------------------------------------------------------------------
# Agents and the actions they can use
# ---------------------------------------------------------------------------

def _requested_actions(agent):
    requested = set()
    references = agent.get('actions_to_load')
    for reference in references if isinstance(references, (list, tuple)) else ():
        if isinstance(reference, str):
            requested.add(reference)
        elif isinstance(reference, dict):
            requested.update(value for value in (reference.get('id'), reference.get('name')) if isinstance(value, str))
    requested.discard('')
    return requested


def _requests(action, requested):
    return any(isinstance(value, str) and value in requested for value in (action.get('id'), action.get('name')))


def _m365_functions(action, overrides):
    """The enabled functions of a Microsoft 365 action, resolved exactly as a workflow run does."""
    action_type = action.get('type')
    fields = action.get('additionalFields') or {}
    if action_type == 'msgraph':
        defaults = fields.get('msgraph_capabilities', action.get('msgraph_capabilities'))
        saved = set(get_msgraph_enabled_function_names(defaults))
        if action.get('msgraph_capabilities') is not None:
            saved.intersection_update(get_msgraph_enabled_function_names(action['msgraph_capabilities']))
        if action.get('enabled_functions') is not None:
            saved.intersection_update(action['enabled_functions'])
        capabilities = resolve_msgraph_action_capabilities(
            overrides, action_defaults=defaults, action_id=action.get('id'), action_name=action.get('name'),
        )
        return sorted(saved.intersection(get_msgraph_enabled_function_names(capabilities)))
    override = overrides.get(action.get('id'), overrides.get(action.get('name')))
    return sorted(get_m365_enabled_function_names(action_type, action, agent_capabilities=override))


def _is_m365_action(action):
    action_type = action.get('type')
    return action_type == 'msgraph' or action_type in M365_ACTION_DEFINITIONS


def _m365_kinds(action, functions):
    action_type = action.get('type')
    if action_type in _M365_TYPE_KINDS:
        return {_M365_TYPE_KINDS[action_type]} if functions else set()
    return {M365_LEGACY_OPERATION_SOURCES.get(name, 'directory') for name in functions}


def _other_action_kinds(action):
    action_type = resolve_action_type(action)
    if action_type == 'mcp':
        return {'mcp'}
    if action_type.strip().lower() == 'openapi':
        return {'openapi'}
    return {'other'}


def _ordered_kinds(kinds):
    return [kind for kind in WORKFLOW_ACTION_KINDS if kind in kinds]


def _action_label(action):
    private_values = _private_values(action)
    for field in ('display_name', 'displayName', 'name'):
        label = clean_catalog_text(_safe_text(action.get(field), 200, private_values), ACTION_NAME_MAX_LENGTH)
        if label:
            return label
    return 'Action'


def _agent_overrides(agent):
    if 'action_capabilities' in agent:
        return agent.get('action_capabilities') or {}
    return (agent.get('other_settings') or {}).get('action_capabilities') or {}


def _agent_profile(agent, runtime_pool, governed_keys):
    """Describe what an agent can do in a workflow; raises when its actions cannot be resolved.

    ``runtime_pool`` is every ``(scope, action)`` a workflow run resolves for this agent, the pool
    the run's Microsoft 365 Run-as requirement comes from. ``governed_keys`` names the
    ``(scope, action id)`` pairs this user may use under governance, which is what the planner is
    told the agent can do.
    """
    requested = _requested_actions(agent)
    overrides = _agent_overrides(agent)
    kinds = set()
    actions = []
    m365_sources = set()
    can_send = False
    needs_run_as = False
    for scope, action in runtime_pool:
        if not _requests(action, requested):
            continue
        governed = (scope, action.get('id')) in governed_keys
        if _is_m365_action(action):
            functions = _m365_functions(action, overrides)
            if not functions:
                continue
            needs_run_as = True
            m365_sources.update(_m365_kinds(action, functions))
            can_send = can_send or bool(WORKFLOW_SEND_FUNCTIONS.intersection(functions))
            action_kinds = _m365_kinds(action, functions)
        elif governed:
            action_kinds = _other_action_kinds(action)
        else:
            continue
        if not governed or not action_kinds:
            continue
        kinds.update(action_kinds)
        if len(actions) < CATALOG_MAX_AGENT_ACTIONS:
            actions.append({'name': _action_label(action), 'kinds': _ordered_kinds(action_kinds)})
    return {
        'action_kinds': _ordered_kinds(kinds),
        'actions': actions,
        'm365_sources': _ordered_kinds(m365_sources),
        'can_send': can_send,
        'needs_run_as': needs_run_as,
    }


def _model_capabilities(user_id, readers):
    """What a task that runs on the default model can use: the organization's Microsoft 365.

    Each source an administrator turned on in Enterprise Connections serves a model task
    through the global action behind its switch, when this user may use that action. Returns
    None when there is none, so the planning context is then exactly what it was before.
    """
    policy = get_m365_source_policy()
    kinds, can_send = set(), False
    for action in readers['organization_m365'](user_id, policy) or ():
        functions = restrict_m365_functions(
            action['type'], get_m365_enabled_function_names(action['type'], action), policy,
        )
        if functions:
            kinds.add(M365_SOURCE_WORKFLOW_KINDS[M365_ACTION_DEFINITIONS[action['type']]['source']])
            can_send = can_send or bool(WORKFLOW_SEND_FUNCTIONS.intersection(functions))
    if not kinds:
        return None
    ordered = _ordered_kinds(kinds)
    return {'action_kinds': ordered, 'm365_sources': ordered, 'can_send': can_send, 'needs_run_as': True}


def _agent_entries(user_id, settings, readers, taken, *, request_text=None):
    if not (settings.get('enable_semantic_kernel') and settings.get('allow_user_agents')):
        return []
    merge_global = bool(settings.get('merge_global_semantic_kernel_with_workspace'))
    personal_agents = [agent for agent in readers['personal_agents'](user_id) or () if isinstance(agent, dict)]
    global_agents = []
    if settings.get('per_user_semantic_kernel') and merge_global:
        global_agents = [agent for agent in readers['global_agents']() or () if isinstance(agent, dict)]
    candidates = [(agent, False) for agent in personal_agents] + [(agent, True) for agent in global_agents]
    candidates = [
        (agent, is_global) for agent, is_global in candidates
        if agent.get('is_enabled', True)
        and _record_id(agent.get('id'))
        and len(str(agent.get('name') or '').strip()) <= RECORD_ID_MAX_LENGTH
        and (is_global or agent.get('user_id') in (None, user_id))
    ]
    if not candidates:
        return []

    wants_actions = any(_requested_actions(agent) for agent, _is_global in candidates)
    wants_global = wants_actions and (bool(global_agents) or merge_global)
    personal_actions = [
        action for action in (readers['actions']('personal', user_id) if wants_actions else ()) or ()
        if isinstance(action, dict)
    ]
    global_actions = [
        action for action in (readers['actions']('global', 'global') if wants_global else ()) or ()
        if isinstance(action, dict)
    ]
    governed_keys = set()
    if personal_actions and settings.get('allow_user_plugins') and settings.get('enable_user_workspace', True):
        eligible = [action for action in personal_actions if _eligible_record(action, 'personal', user_id)]
        governed = readers['govern'](user_id, 'personal', eligible) or ()
        governed_keys.update(('personal', action.get('id')) for action in governed if isinstance(action, dict))
    if global_actions:
        eligible = [action for action in global_actions if _eligible_record(action, 'global', 'global')]
        governed = readers['govern'](user_id, 'global', eligible) or ()
        governed_keys.update(('global', action.get('id')) for action in governed if isinstance(action, dict))
    personal_pool = [('personal', action) for action in personal_actions]
    global_pool = [('global', action) for action in global_actions]

    named = _named_by(request_text)
    entries = []
    for agent, is_global in sorted(
        candidates,
        key=lambda item: (
            not named(item[0]),
            item[1],
            str(item[0].get('display_name') or item[0].get('name') or '').casefold(),
            str(item[0].get('id')),
        ),
    ):
        runtime_pool = global_pool if is_global else [*personal_pool, *(global_pool if merge_global else ())]
        try:
            profile = _agent_profile(agent, runtime_pool, governed_keys)
        except (ValueError, TypeError, AttributeError, KeyError):
            # A run would fail to resolve this agent's actions too, so it is not offered.
            continue
        agent_id = _record_id(agent.get('id'))
        stored_name = str(agent.get('name') or '').strip()
        label = (
            clean_catalog_text(agent.get('display_name'), NAME_MAX_LENGTH)
            or clean_catalog_text(stored_name, NAME_MAX_LENGTH) or 'Agent'
        )
        handle = workflow_handle('agents', f"{'global' if is_global else 'personal'}:{agent_id}", label, taken)
        record = {'id': agent_id, 'is_global': is_global}
        if stored_name:
            record['name'] = stored_name
        entries.append({
            'entry': {
                'handle': handle,
                'name': label,
                'description': clean_catalog_text(agent.get('description'), AGENT_DESCRIPTION_MAX_LENGTH),
                'action_kinds': profile['action_kinds'],
                'actions': profile['actions'],
            },
            'record': record,
            'capabilities': {
                'action_kinds': profile['action_kinds'],
                'm365_sources': profile['m365_sources'],
                'can_send': profile['can_send'],
                'needs_run_as': profile['needs_run_as'],
            },
        })
        if len(entries) >= CATALOG_MAX_AGENTS:
            break
    return entries


# ---------------------------------------------------------------------------
# File Sync sources, documents and existing workflows
# ---------------------------------------------------------------------------

def _source_entries(user_id, settings, user_info, readers, taken, *, request_text=None):
    named = _named_by(request_text)
    sources = [
        source for source in readers['sources'](user_id, settings, user_info) or ()
        if isinstance(source, dict) and source.get('enabled') is not False
    ]
    sources.sort(key=lambda source: not named(source))
    entries = []
    seen = set()
    for source in sources:
        scope_type = source.get('scope_type')
        scope_id = _record_id(source.get('scope_id'))
        source_id = _record_id(source.get('source_id'))
        if scope_type not in WORKFLOW_SCOPE_TYPES or not scope_id or not source_id:
            continue
        if scope_type == 'personal' and scope_id != user_id:
            continue
        key = f'{scope_type}:{scope_id}:{source_id}'
        if key in seen:
            continue
        seen.add(key)
        name = clean_catalog_text(source.get('name'), NAME_MAX_LENGTH) or 'File Sync source'
        entries.append({
            'entry': {
                'handle': workflow_handle('sources', key, name, taken),
                'name': name,
                'source_type': clean_catalog_text(source.get('source_type'), SOURCE_TYPE_MAX_LENGTH),
                'scope': scope_type,
            },
            'record': {'scope_type': scope_type, 'scope_id': scope_id, 'source_id': source_id},
            'key': key,
        })
        if len(entries) >= CATALOG_MAX_SOURCES:
            break
    return entries


def workflow_planning_documents(source_scopes, labels=None, selected_ids=()):
    """The documents the user named in this turn, in their order, for the document catalog.

    Only the documents the user picked or referenced with ``#`` (the turn's ``document_ids`` seed)
    are offered: never a document the candidate probe found by searching, and never a workspace
    listing. ``source_scopes`` is the map ``enrich_planner_candidates`` filled from its current
    authority check, so a named document that failed it is left out; ``labels`` are the
    candidates' display names.
    """
    source_scopes = source_scopes if isinstance(source_scopes, dict) else {}
    labels = labels if isinstance(labels, dict) else {}
    named = [value for value in selected_ids or () if isinstance(value, str) and value in source_scopes]
    documents = []
    for document_id in dict.fromkeys(named):
        scope = source_scopes.get(document_id)
        if not isinstance(scope, dict):
            continue
        documents.append({
            'document_id': document_id,
            'scope': scope.get('scope'),
            'scope_id': scope.get('scope_id'),
            'name': labels.get(document_id) or scope.get('file_name'),
        })
    return documents


def _document_entries(user_id, documents, taken):
    entries = []
    seen = set()
    for document in documents or ():
        if not isinstance(document, dict):
            continue
        document_id = _record_id(document.get('document_id'), DOCUMENT_ID_MAX_LENGTH)
        scope_type = document.get('scope')
        scope_id = _record_id(document.get('scope_id'))
        if not document_id or scope_type not in WORKFLOW_SCOPE_TYPES or not scope_id:
            continue
        # A personal workflow can name the user's own personal documents, not ones shared with them.
        if scope_type == 'personal' and scope_id != user_id:
            continue
        key = f'{scope_type}:{scope_id}:{document_id}'
        if key in seen:
            continue
        seen.add(key)
        name = clean_catalog_text(document.get('name'), DOCUMENT_NAME_MAX_LENGTH) or 'Document'
        entries.append({
            'entry': {'handle': workflow_handle('documents', key, name, taken), 'name': name},
            'record': {'document_id': document_id, 'scope_type': scope_type, 'scope_id': scope_id},
            # What the hand-off admission counts against chat's own limits (from 1.0.208): the
            # server's own rule for a table it can calculate over. Kept beside the record, which
            # the draft service accepts with its own fields only.
            'source_kind': 'tabular' if tabular_merge_format_for_file_name(document.get('name')) else 'narrative',
        })
        if len(entries) >= CATALOG_MAX_DOCUMENTS:
            break
    return entries


def _trigger_summary(trigger_type, schedule):
    trigger = str(trigger_type or 'manual').strip().lower()
    if trigger == 'manual':
        return 'Manual'
    label = workflow_schedule_label(trigger, schedule)
    if trigger == 'file_sync':
        return label or 'Monitor File Sync'
    if trigger == 'interval':
        return label or 'Scheduled'
    return 'Unknown trigger'


def _workflow_source_keys(workflow):
    config = workflow.get('file_sync') if isinstance(workflow.get('file_sync'), dict) else {}
    keys = []
    for source in config.get('sources') if isinstance(config.get('sources'), list) else ():
        if isinstance(source, dict):
            keys.append(f"{source.get('scope_type')}:{source.get('scope_id')}:{source.get('source_id')}")
    return keys


# Placeholder a File Sync workflow's document action holds for the document each run syncs.
_DYNAMIC_DOCUMENT_ID = '__dynamic_file_sync_document__'
# The most document ids the server-only handle record keeps for one saved workflow (from 1.0.133).
WORKFLOW_RECORD_MAX_DOCUMENTS = 100


def _workflow_document_ids(workflow):
    """The ids of the documents a saved workflow reads, from its catalog row (from 1.0.133).

    Its shared reference inputs and each task's document action name them, and the catalog query
    selects exactly those (``reference_document_ids`` and ``task_document_actions``, from
    1.0.156). Kept only in the server-side handle record, never in the planner-facing catalog:
    the plan check reads them to find which of the turn's selected sources a workflow the answer
    names uses (run 20, FAA-10).
    """
    references = workflow.get('reference_document_ids')
    document_ids = list(references) if isinstance(references, list) else []
    actions = workflow.get('task_document_actions')
    for action in actions if isinstance(actions, list) else ():
        if not isinstance(action, dict):
            continue
        document_ids.extend(action.get('document_ids') if isinstance(action.get('document_ids'), list) else ())
        document_ids.extend(
            action.get('right_document_ids') if isinstance(action.get('right_document_ids'), list) else (),
        )
        document_ids.append(action.get('left_document_id'))
    kept = []
    for value in document_ids:
        document_id = _record_id(value, DOCUMENT_ID_MAX_LENGTH)
        if document_id and document_id != _DYNAMIC_DOCUMENT_ID and document_id not in kept:
            kept.append(document_id)
    return kept[:WORKFLOW_RECORD_MAX_DOCUMENTS]


def _match_text(value):
    """Casefolded text with whitespace runs collapsed, for finding a workflow's name in a request."""
    if not isinstance(value, str):
        return ''
    return ' '.join(_TEXT_NOISE.sub(' ', unicodedata.normalize('NFKC', value)).split()).casefold()


def _named_by(request_text):
    """Return whether an entry's whole name appears in ``request_text``, as a predicate."""
    text = _match_text(request_text)

    def named(entry):
        for field in ('name', 'display_name'):
            name = _match_text(entry.get(field))
            if len(name) >= WORKFLOW_NAME_MATCH_MIN_LENGTH and text and (
                re.search(rf'(?<!\w){re.escape(name)}(?!\w)', text) is not None
            ):
                return True
        return False

    return named


def _workflow_entries(user_id, readers, taken, *, rank_for_runs=False, request_text=None):
    workflows = [
        _workflow_catalog_row(workflow) for workflow in readers['workflows'](user_id) or ()
        if isinstance(workflow, dict) and _record_id(workflow.get('id')) and workflow.get('deleting') is not True
    ]
    workflows.sort(
        key=lambda workflow: str(workflow.get('updated_at') or workflow.get('created_at') or ''), reverse=True,
    )
    if rank_for_runs:
        # Only the first CATALOG_MAX_WORKFLOWS can be started, so a workflow the request names comes
        # first, then durable ones; the sort is stable, so each group stays newest first.
        named = _named_by(request_text)
        workflows.sort(key=lambda workflow: (not named(workflow), workflow.get('durable_execution') is not True))
    entries = []
    for workflow in workflows[:CATALOG_MAX_WORKFLOWS]:
        workflow_id = _record_id(workflow.get('id'))
        name = clean_catalog_text(workflow.get('name'), NAME_MAX_LENGTH) or 'Workflow'
        trigger_type = str(workflow.get('trigger_type') or 'manual').strip().lower()
        entry = {
            'handle': workflow_handle('workflows', workflow_id, name, taken),
            'name': name,
            'description': clean_catalog_text(workflow.get('description'), WORKFLOW_DESCRIPTION_MAX_LENGTH),
            'trigger_summary': _trigger_summary(trigger_type, workflow.get('schedule')),
            'enabled': workflow.get('is_enabled') is True,
            'durable': workflow.get('durable_execution') is True,
        }
        # A hand-off's workflow already ran its one run. Absent rather than False for every other
        # workflow, so the catalog of a user with no hand-offs is unchanged.
        if workflow.get('one_time') is True:
            entry['one_time'] = True
        entries.append({
            'entry': entry,
            'record': {'id': workflow_id, 'document_ids': _workflow_document_ids(workflow)},
            'snapshot': {
                'name': name,
                'trigger_type': trigger_type,
                'schedule': workflow_schedule_summary(trigger_type, workflow.get('schedule')),
                'schedule_label': workflow_schedule_label(trigger_type, workflow.get('schedule')),
                'source_keys': _workflow_source_keys(workflow),
            },
        })
    return entries


def _reading_documents(entries):
    """How many catalog workflows' handle records name documents, for the context log (a count only)."""
    return sum(1 for item in entries if item['record']['document_ids'])


def _catalog_size(catalog):
    return len(json.dumps(catalog, ensure_ascii=False, separators=(',', ':')))


def _bounded_catalog(groups):
    """Drop the least useful entries until the planner-facing catalog fits its character budget."""
    def catalog():
        return {kind: [item['entry'] for item in items] for kind, items in groups.items()}

    for kind, floor in (('workflows', CATALOG_MIN_WORKFLOWS), ('documents', 0), ('sources', 0), ('agents', 0)):
        while len(groups[kind]) > floor and _catalog_size(catalog()) > CATALOG_MAX_CHARACTERS:
            groups[kind].pop()
    return catalog()


# ---------------------------------------------------------------------------
# The planning context
# ---------------------------------------------------------------------------

def _log_context(message, level, **fields):
    # Codes, counts and timing only: never names, descriptions or ids from the catalogs.
    log_event(f'[ORCHESTRATION_WORKFLOWS] {message}', extra={'stage': 'workflow_planning', **fields}, level=level)


def build_workflow_planning_context(settings, *, user_id, user_info, conversation, time_zone=None, now=None,
                                    documents=(), readers=None, request_text=None, scope_seeds=None):
    """Build the server-only context the planner needs to propose or start a workflow this turn.

    Returns ``{'conversation_private', 'quota_reached'}`` and nothing else when neither workflow
    capability is open to this user or the conversation is not private; nothing is read in that
    case.

    For proposals, a user at the per-user cap gets ``quota_reached: True`` and no proposal
    catalogs, and a failed read sets ``context_unavailable: True``; either leaves proposals
    unavailable for the turn (they fail closed). Otherwise the context also holds:

    * ``time_zone`` and ``request_local_time``: the validated browser time zone (UTC when it is
      missing or unknown) and the current time there;
    * ``limits``: task, cadence and quota limits;
    * ``catalog``: bounded, handle-only entries for agents, File Sync sources, documents and
      existing workflows, the only part the planner sees;
    * ``handles``, ``agent_capabilities`` and ``workflow_snapshots``: the server-side maps from
      each handle to its record, what each agent can do, and existing workflows' schedules.

    When starting saved workflows is open to the user, the context also carries
    ``workflow_runs: {'ready': True}`` and at least ``catalog.workflows`` and
    ``handles.workflows``. The per-user cap limits proposals only, so a user at the cap, or one
    without proposals, still gets the workflows. They are ranked for starting: a workflow whose
    whole name appears in ``request_text`` comes first, then durable ones, each group newest
    first. A failed workflows read leaves the marker off, so starting a workflow fails closed.

    Reading the results of the user's finished workflow runs works the same way with its own
    ``workflow_results: {'ready': True}`` marker, whether or not proposals or runs are open, and it
    always carries ``time_zone`` and ``request_local_time``: a results step names the local day a
    run finished on.

    When waiting for quick workflows is configured as well, and personal workflows don't require
    the WorkflowUser role, the catalog entries of quick workflows carry ``"waitable": true`` and
    the context carries the server-only ``workflow_run_wait: {'ready': True}``; see
    ``_with_run_wait``. With waiting off, the context is exactly what it was before.

    When handing work off to a one-time workflow is open to the user, the context also carries a
    self-contained ``workflow_handoff`` marker: its own catalog and handle map of the documents
    named this turn, the workspaces this chat searches (from ``scope_seeds``: the composer's
    ``doc_scope``, ``active_group_ids`` and ``active_public_workspace_ids``) and the agents a task
    may run as, plus its limits. It does not depend on the proposal cap or catalogs, and a failed
    read leaves it off. With hand-offs off, the context is exactly what it was before them.

    ``readers`` replaces the storage reads, for tests.
    """
    settings = settings if isinstance(settings, dict) else {}
    user_info = user_info if isinstance(user_info, dict) else {}
    readers = _readers(readers)
    handoff = (
        bool(user_id)
        and conversation_is_private(conversation, user_id) is True
        and workflow_handoff_gate(settings, user_info.get('roles')) is None
    )
    if handoff:
        readers = _shared_agent_readers(readers)
    context = _planning_context(
        settings, user_id=user_id, user_info=user_info, conversation=conversation, time_zone=time_zone,
        now=now, documents=documents, readers=readers, request_text=request_text,
    )
    context = _with_run_wait(context, settings=settings, user_id=user_id, readers=readers)
    if not handoff or context.get('conversation_private') is not True:
        return context
    return _with_handoff_marker(
        context, settings=settings, user_id=user_id, readers=readers, documents=documents,
        scope_seeds=scope_seeds, conversation=conversation, time_zone=time_zone, now=now,
        request_text=request_text,
    )


def _planning_context(settings, *, user_id, user_info, conversation, time_zone, now, documents, readers,
                      request_text):
    """The proposal, run and results planning context: exactly what it was before hand-offs existed."""
    private = conversation_is_private(conversation, user_id)
    context = {'conversation_private': private, 'quota_reached': None}
    if not user_id or not private:
        return context
    proposals = workflow_planning_gate(settings, user_info.get('roles')) is None
    runs = workflow_run_gate(settings, user_info.get('roles')) is None
    results = workflow_results_gate(settings, user_info.get('roles')) is None
    if not proposals and not runs and not results:
        return context

    # Starting a workflow and reading its results both name a workflow the user already has.
    names_workflows = runs or results
    if proposals:
        context = _proposal_planning_context(
            settings, context, user_id=user_id, user_info=user_info, time_zone=time_zone, now=now,
            documents=documents, readers=readers, rank_for_runs=names_workflows, request_text=request_text,
        )
        if not names_workflows:
            return context
        if workflow_planning_ready(context):
            return _with_workflow_markers(context, runs=runs, results=results, time_zone=time_zone, now=now)
    return _with_run_catalog(
        context, user_id=user_id, readers=readers, request_text=request_text,
        runs=runs, results=results, time_zone=time_zone, now=now,
    )


def _with_run_wait(context, *, settings, user_id, readers):
    """Mark the catalog's quick workflows, the ones a plan may wait for, when waiting is configured.

    Only for a context that can start saved workflows, with Wait For Quick Workflows In Chat
    configured, and only when personal workflows don't require the WorkflowUser role: a waiting
    plan resumes without the user's sign-in, where that role can't be checked again. Each catalog
    entry whose saved definition ``quick_run_eligibility`` accepts gets ``"waitable": true``, and
    the context gets the server-only marker ``workflow_run_wait: {'ready': True}``. A failed read
    leaves the context exactly as it was, so nothing waits. With waiting off, nothing changes.
    """
    if not user_id or not workflow_run_ready(context):
        return context
    from functions_orchestration_workflow_run_wait import quick_run_eligibility, wait_configured
    settings = settings if isinstance(settings, dict) else {}
    if not wait_configured(settings) or settings.get('require_member_of_workflow_user'):
        return context
    handles = context['handles']['workflows']
    entries = context['catalog']['workflows']
    ids = {}
    for entry in entries:
        handle = entry.get('handle') if isinstance(entry, dict) else None
        record = handles.get(handle) if isinstance(handle, str) else None
        if isinstance(record, dict) and _record_id(record.get('id')):
            ids[handle] = record['id']
    try:
        workflows = {
            workflow['id']: workflow
            for workflow in readers['wait_workflows'](user_id, sorted(set(ids.values()))) or ()
            if isinstance(workflow, dict) and isinstance(workflow.get('id'), str)
            and workflow.get('user_id') == user_id
        }
    except Exception as exc:
        _log_context(
            'The saved workflows could not be read; no plan waits for one this turn.',
            logging.WARNING, reason=WORKFLOW_REASON_CONTEXT_UNAVAILABLE, error_type=type(exc).__name__,
        )
        return context
    marked = []
    for entry in entries:
        workflow = workflows.get(ids.get(entry.get('handle'))) if isinstance(entry, dict) else None
        if workflow is not None and quick_run_eligibility(workflow, settings)[0] is True:
            entry = {**entry, 'waitable': True}
        marked.append(entry)
    return {
        **context,
        'catalog': {**context['catalog'], 'workflows': marked},
        'workflow_run_wait': {'ready': True},
    }


def _with_workflow_markers(context, *, runs, results, time_zone=None, now=None):
    """Mark which of starting and reading saved workflows the stored catalog supports.

    Reading results also needs the user's local time, which a ready proposal context already has.
    """
    markers = {}
    if runs:
        markers['workflow_runs'] = {'ready': True}
    if results:
        markers['workflow_results'] = {'ready': True}
        if not context.get('time_zone'):
            zone = resolve_turn_time_zone(time_zone)
            markers['time_zone'] = zone
            markers['request_local_time'] = request_local_time_line(zone, now)
    return {**context, **markers}


def _with_run_catalog(context, *, user_id, readers, request_text, runs=True, results=False, time_zone=None,
                      now=None):
    """Add the saved workflows a plan may start or read to a context that has no ready proposal catalog.

    Proposals may be off, unavailable to this user, at the per-user cap or unreadable; starting an
    existing workflow, or reading its results, needs only the workflows themselves. The proposal
    fields keep their meaning, so proposals stay unavailable for the same reason. A failed read
    returns ``context`` unchanged, without a marker, so both fail closed.
    """
    started = time.monotonic()
    try:
        entries = _workflow_entries(user_id, readers, set(), rank_for_runs=True, request_text=request_text)
    except Exception as exc:
        _log_context(
            'The workflows could not be read; starting a workflow is unavailable for this turn.',
            logging.WARNING, reason=WORKFLOW_REASON_CONTEXT_UNAVAILABLE, error_type=type(exc).__name__,
        )
        return context
    # _bounded_catalog trims ``entries`` in place, so the handle map matches the catalog.
    workflows = _bounded_catalog({'workflows': entries, 'documents': [], 'sources': [], 'agents': []})['workflows']
    _log_context(
        'Workflow run planning context built.', logging.INFO,
        workflow_count=len(workflows), workflows_reading_documents=_reading_documents(entries),
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    return _with_workflow_markers({
        **context,
        'catalog': {'workflows': workflows},
        'handles': {'workflows': {item['entry']['handle']: item['record'] for item in entries}},
    }, runs=runs, results=results, time_zone=time_zone, now=now)


def _proposal_planning_context(settings, context, *, user_id, user_info, time_zone, now, documents, readers,
                               rank_for_runs, request_text):
    """The proposal planning context: exactly what it was before workflow runs existed.

    ``rank_for_runs`` orders the workflows catalog for starting a workflow, and is only set when
    that is open to the user as well.
    """
    started = time.monotonic()
    try:
        quota_limit = get_chat_orchestration_max_workflows_per_user(settings)
        quota_used = int(readers['quota_count'](user_id))
    except Exception as exc:
        _log_context(
            'The workflow quota could not be read; proposals are unavailable for this turn.',
            logging.WARNING, reason=WORKFLOW_REASON_CONTEXT_UNAVAILABLE, error_type=type(exc).__name__,
        )
        return {**context, 'context_unavailable': True}
    if quota_used >= quota_limit:
        return {**context, 'quota_reached': True, 'limits': {'quota_used': quota_used, 'quota_limit': quota_limit}}

    zone = resolve_turn_time_zone(time_zone)
    taken = set()
    try:
        limits = {
            'max_tasks': min(WORKFLOW_BLUEPRINT_MAX_TASKS, int(readers['max_tasks'](settings))),
            'min_interval_seconds': get_orchestration_workflow_min_interval_seconds(settings),
            'quota_used': quota_used,
            'quota_limit': quota_limit,
        }
        default_model_valid = bool(readers['default_model'](settings))
        model_capabilities = _model_capabilities(user_id, readers)
        groups = {
            'agents': _agent_entries(user_id, settings, readers, taken, request_text=request_text),
            'sources': _source_entries(
                user_id, settings, user_info, readers, taken, request_text=request_text,
            ),
            'documents': _document_entries(user_id, documents, taken),
            'workflows': _workflow_entries(
                user_id, readers, taken, rank_for_runs=rank_for_runs, request_text=request_text,
            ),
        }
    except Exception as exc:
        _log_context(
            'The workflow planning catalogs could not be read; proposals are unavailable for this turn.',
            logging.WARNING, reason=WORKFLOW_REASON_CONTEXT_UNAVAILABLE, error_type=type(exc).__name__,
        )
        return {**context, 'context_unavailable': True}

    catalog = _bounded_catalog(groups)
    context.update({
        'quota_reached': False,
        'time_zone': zone,
        'request_local_time': request_local_time_line(zone, now),
        'limits': limits,
        'default_model_valid': default_model_valid,
        'catalog': catalog,
        'handles': {
            kind: {item['entry']['handle']: item['record'] for item in groups[kind]}
            for kind in ('agents', 'documents', 'sources', 'workflows')
        },
        'agent_capabilities': {item['entry']['handle']: item['capabilities'] for item in groups['agents']},
        'workflow_snapshots': {item['entry']['handle']: item['snapshot'] for item in groups['workflows']},
        'source_keys': {item['entry']['handle']: item['key'] for item in groups['sources']},
    })
    if model_capabilities:
        context['model_capabilities'] = model_capabilities
    _log_context(
        'Workflow planning context built.', logging.INFO,
        agent_count=len(catalog['agents']), source_count=len(catalog['sources']),
        document_count=len(catalog['documents']), workflow_count=len(catalog['workflows']),
        workflows_reading_documents=_reading_documents(groups['workflows']),
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    return context


# ---------------------------------------------------------------------------
# Hand-offs to a one-time workflow
# ---------------------------------------------------------------------------

def _scope_entries(user_id, settings, readers, scope_seeds, conversation, taken):
    """The workspaces a hand-off's workspace query may search: the ones this turn's chat searches.

    The composer's document scope with the group and public workspaces it sent, each workspace
    kind turned on, each workspace rechecked now and, in a scope-locked conversation, only the
    workspaces the lock allows. A workspace that fails a check is left out.
    """
    from functions_orchestration_context import conversation_workspace_lock
    from functions_workflow_handoff_builder import HANDOFF_MAX_SCOPES, HANDOFF_SCOPE_LABELS

    seeds = scope_seeds if isinstance(scope_seeds, dict) else {}
    doc_scope = str(seeds.get('doc_scope') or 'all').strip().lower()
    if doc_scope != 'all' and doc_scope not in WORKFLOW_SCOPE_TYPES:
        return []
    candidates = [('personal', user_id)] if doc_scope in ('all', 'personal') else []
    for scope_type, key in (('group', 'active_group_ids'), ('public', 'active_public_workspace_ids')):
        values = seeds.get(key) if doc_scope in ('all', scope_type) else None
        for value in values if isinstance(values, (list, tuple)) else ():
            scope_id = _record_id(value)
            if scope_id:
                candidates.append((scope_type, scope_id))
    lock = conversation_workspace_lock(conversation)
    entries = []
    seen = set()
    for scope_type, scope_id in candidates:
        if (scope_type, scope_id) in seen or not settings.get(WORKSPACE_SCOPE_SETTINGS[scope_type], False):
            continue
        seen.add((scope_type, scope_id))
        if lock is not None and not any(
            isinstance(item, dict) and item.get('scope') == scope_type and item.get('id') == scope_id
            for item in lock
        ):
            continue
        stored_name = ''
        if scope_type != 'personal':
            try:
                stored_name = readers['scope'](scope_type, scope_id, user_id)
            except Exception:
                # No longer a member, the workspace is locked or gone, or it could not be read.
                continue
        name = clean_catalog_text(stored_name, NAME_MAX_LENGTH) or HANDOFF_SCOPE_LABELS[scope_type]
        entries.append({
            'entry': {
                'handle': workflow_handle('scopes', f'{scope_type}:{scope_id}', name, taken),
                'name': name,
                'scope': scope_type,
            },
            'record': {'scope_type': scope_type, 'scope_id': scope_id, 'name': name},
        })
        if len(entries) >= HANDOFF_MAX_SCOPES:
            break
    return entries


def _shared_agent_readers(readers):
    """Readers that read the agents and their actions once per context, for a context that lists them twice.

    The proposal catalog and the hand-off part each list the agents. Each caller gets its own
    copy of the stored records, and a failed read is not remembered, so it is tried again.
    """
    stored = {}

    def shared(name):
        reader = readers[name]

        def call(*args):
            key = (name, *args)
            if key not in stored:
                stored[key] = list(reader(*args) or ())
            return deepcopy(stored[key])
        return call

    return {**readers, **{name: shared(name) for name in ('personal_agents', 'global_agents', 'actions')}}


def _handoff_agent_entries(user_id, settings, readers, taken, *, request_text=None):
    """The agents a hand-off task may name, each marked with whether a hand-off can run it.

    The proposal catalog's agents, listed again from the same reads so the hand-off part stands
    alone. A hand-off runs without Microsoft 365 and without Run as, so an agent that needs
    either, or that is not a local agent, is marked ``local: False``; a blueprint that names one
    is refused.
    """
    stored = {}

    def remembered(is_global, agents):
        agents = [agent for agent in agents or () if isinstance(agent, dict)]
        for agent in agents:
            stored.setdefault((is_global, _record_id(agent.get('id'))), agent)
        return agents

    agent_readers = {
        **readers,
        'personal_agents': lambda owner_id: remembered(False, readers['personal_agents'](owner_id)),
        'global_agents': lambda: remembered(True, readers['global_agents']()),
    }
    items = []
    for item in _agent_entries(user_id, settings, agent_readers, taken, request_text=request_text):
        record = item['record']
        agent = stored.get((record['is_global'], record['id'])) or {}
        local = str(agent.get('agent_type') or 'local') == 'local' and not item['capabilities']['needs_run_as']
        items.append({
            'entry': {
                'handle': item['entry']['handle'],
                'name': item['entry']['name'],
                'description': item['entry']['description'],
                'local': local,
            },
            'record': deepcopy(record),
        })
    return items


def _bounded_handoff_catalog(groups):
    """Drop the least useful hand-off entries until its planner-facing catalog fits the character budget."""
    def catalog():
        return {kind: [item['entry'] for item in items] for kind, items in groups.items()}

    for kind, floor in (('agents', 0), ('scopes', 1), ('documents', 0)):
        while len(groups[kind]) > floor and _catalog_size(catalog()) > CATALOG_MAX_CHARACTERS:
            groups[kind].pop()
    return catalog()


def _with_handoff_marker(context, *, settings, user_id, readers, documents, scope_seeds, conversation,
                         time_zone=None, now=None, request_text=None):
    """Add the self-contained part a hand-off needs: its documents, workspaces, agents and limits.

    The documents the user named this turn, the workspaces this chat searches and the agents a
    task may run as, each under a handle issued for the hand-off alone. The proposal and workflow
    catalogs, and their handles, are left exactly as they are. A failed read returns ``context``
    unchanged, without the marker, so a hand-off fails closed.
    """
    from functions_workflow_handoff_builder import HANDOFF_MAX_DOCUMENTS, handoff_effective_loop_limit

    started = time.monotonic()
    taken = set()
    try:
        max_loop_items = handoff_effective_loop_limit(settings)
        groups = {
            'documents': _document_entries(user_id, documents, taken)[:HANDOFF_MAX_DOCUMENTS],
            'scopes': _scope_entries(user_id, settings, readers, scope_seeds, conversation, taken),
            'agents': _handoff_agent_entries(
                user_id, settings, readers, taken, request_text=request_text,
            ),
        }
    except Exception as exc:
        _log_context(
            'The hand-off planning context could not be read; handing work off is unavailable for this turn.',
            logging.WARNING, reason=WORKFLOW_REASON_CONTEXT_UNAVAILABLE, error_type=type(exc).__name__,
        )
        return context
    # _bounded_handoff_catalog trims ``groups`` in place, so the handle map matches the catalog.
    catalog = _bounded_handoff_catalog(groups)
    zone = resolve_turn_time_zone(time_zone, context.get('time_zone'))
    marker = {
        'ready': True,
        'max_loop_items': max_loop_items,
        'documents_max': HANDOFF_MAX_DOCUMENTS,
        'time_zone': zone,
        'request_local_time': request_local_time_line(zone, now),
        'catalog': catalog,
        'handles': {
            kind: {item['entry']['handle']: item['record'] for item in items} for kind, items in groups.items()
        },
        'agent_local': {item['entry']['handle']: item['entry']['local'] for item in groups['agents']},
        'document_kinds': {item['entry']['handle']: item['source_kind'] for item in groups['documents']},
    }
    _log_context(
        'Workflow hand-off planning context built.', logging.INFO,
        document_count=len(catalog['documents']), scope_count=len(catalog['scopes']),
        agent_count=len(catalog['agents']), duration_ms=int((time.monotonic() - started) * 1000),
    )
    return {**context, 'workflow_handoff': marker}


def workflow_planning_ready(context):
    """Whether a stored planning context can support a proposal in this turn."""
    return (
        isinstance(context, dict)
        and context.get('conversation_private') is True
        and context.get('quota_reached') is False
        and not context.get('context_unavailable')
        and isinstance(context.get('catalog'), dict)
        and isinstance(context.get('handles'), dict)
    )


def workflow_planning_unavailable_reason(settings, request_context):
    """Return None when this request may propose a workflow, else a closed reason. Never raises.

    ``request_context`` is the capability request context: its ``user_roles`` gate personal
    workflows, and its ``workflow_planning`` is the context stored with the turn. A context that
    is missing or could not be built fails closed, so a proposal is never offered on a guess.
    """
    try:
        request_context = request_context if isinstance(request_context, dict) else {}
        reason = workflow_planning_gate(settings, request_context.get('user_roles'))
        if reason is not None:
            return reason
        planning = request_context.get('workflow_planning')
        if not isinstance(planning, dict):
            return WORKFLOW_REASON_CONTEXT_UNAVAILABLE
        if planning.get('conversation_private') is not True:
            return WORKFLOW_REASON_SHARED_CONVERSATION
        if planning.get('quota_reached') is True:
            return WORKFLOW_REASON_QUOTA_REACHED
        if not workflow_planning_ready(planning):
            return WORKFLOW_REASON_CONTEXT_UNAVAILABLE
        return None
    except Exception as exc:
        _log_context(
            'Workflow proposal access could not be checked; proposals are unavailable for this request.',
            logging.WARNING, reason=WORKFLOW_REASON_CONTEXT_UNAVAILABLE, error_type=type(exc).__name__,
        )
        return WORKFLOW_REASON_CONTEXT_UNAVAILABLE


def workflow_planner_projection(context):
    """The part of the planning context the planner may see: catalogs, limits and the time."""
    if not workflow_planning_ready(context):
        return None
    projection = {
        'time_zone': context.get('time_zone') or WORKFLOW_DEFAULT_TIME_ZONE,
        'request_local_time': context.get('request_local_time') or '',
        'limits': context.get('limits') or {},
        'catalog': context.get('catalog') or {},
    }
    model_kinds = (context.get('model_capabilities') or {}).get('action_kinds')
    if model_kinds:
        # The Microsoft 365 a task on the default model can read, from Enterprise Connections.
        projection['default_model'] = {'action_kinds': list(model_kinds)}
    # This conversation's latest proposals and their states (from 1.0.179). Absent when there are
    # none, so a conversation without proposals plans exactly as before.
    facts = context.get('conversation_proposals')
    entries = facts.get('entries') if isinstance(facts, dict) else None
    if isinstance(entries, list) and entries:
        projection['conversation_proposals'] = entries
    return deepcopy(projection)


def workflow_run_ready(context):
    """Whether a stored planning context can support starting a saved workflow in this turn."""
    if not isinstance(context, dict) or context.get('conversation_private') is not True:
        return False
    marker = context.get('workflow_runs')
    catalog = context.get('catalog')
    handles = context.get('handles')
    return (
        isinstance(marker, dict) and marker.get('ready') is True
        and isinstance(catalog, dict) and isinstance(catalog.get('workflows'), list)
        and isinstance(handles, dict) and isinstance(handles.get('workflows'), dict)
    )


def workflow_run_unavailable_reason(settings, request_context):
    """Return None when this request may start a saved workflow, else a closed reason. Never raises.

    Like ``workflow_planning_unavailable_reason``, but the per-user cap does not apply: it limits
    workflows created from chat, not runs of workflows the user already has.
    """
    try:
        request_context = request_context if isinstance(request_context, dict) else {}
        reason = workflow_run_gate(settings, request_context.get('user_roles'))
        if reason is not None:
            return reason
        planning = request_context.get('workflow_planning')
        if not isinstance(planning, dict):
            return WORKFLOW_REASON_CONTEXT_UNAVAILABLE
        if planning.get('conversation_private') is not True:
            return WORKFLOW_REASON_SHARED_CONVERSATION
        if not workflow_run_ready(planning):
            return WORKFLOW_REASON_CONTEXT_UNAVAILABLE
        return None
    except Exception as exc:
        _log_context(
            'Workflow run access could not be checked; starting a workflow is unavailable for this request.',
            logging.WARNING, reason=WORKFLOW_REASON_CONTEXT_UNAVAILABLE, error_type=type(exc).__name__,
        )
        return WORKFLOW_REASON_CONTEXT_UNAVAILABLE


def workflow_run_projection(context):
    """What the planner may see to start a saved workflow: the handle-only workflows catalog."""
    if not workflow_run_ready(context):
        return None
    return deepcopy({'catalog': {'workflows': context['catalog']['workflows']}})


def workflow_results_ready(context):
    """Whether a stored planning context can support reading a saved workflow's results in this turn."""
    if not isinstance(context, dict) or context.get('conversation_private') is not True:
        return False
    marker = context.get('workflow_results')
    catalog = context.get('catalog')
    handles = context.get('handles')
    return (
        isinstance(marker, dict) and marker.get('ready') is True
        and isinstance(catalog, dict) and isinstance(catalog.get('workflows'), list)
        and isinstance(handles, dict) and isinstance(handles.get('workflows'), dict)
    )


def workflow_results_unavailable_reason(settings, request_context):
    """Return None when this request may read a saved workflow's results, else a closed reason. Never raises.

    Like ``workflow_run_unavailable_reason``, plus at least one saved workflow to name: a user with
    none has no result a plan could read.
    """
    try:
        request_context = request_context if isinstance(request_context, dict) else {}
        reason = workflow_results_gate(settings, request_context.get('user_roles'))
        if reason is not None:
            return reason
        planning = request_context.get('workflow_planning')
        if not isinstance(planning, dict):
            return WORKFLOW_REASON_CONTEXT_UNAVAILABLE
        if planning.get('conversation_private') is not True:
            return WORKFLOW_REASON_SHARED_CONVERSATION
        if not workflow_results_ready(planning):
            return WORKFLOW_REASON_CONTEXT_UNAVAILABLE
        if not planning['catalog']['workflows']:
            return WORKFLOW_RESULTS_REASON_NO_WORKFLOWS
        return None
    except Exception as exc:
        _log_context(
            'Workflow results access could not be checked; reading workflow results is unavailable for this request.',
            logging.WARNING, reason=WORKFLOW_REASON_CONTEXT_UNAVAILABLE, error_type=type(exc).__name__,
        )
        return WORKFLOW_REASON_CONTEXT_UNAVAILABLE


def workflow_results_projection(context):
    """What the planner may see to read a saved workflow's results.

    The same handle-only workflows catalog a plan may start from, and the user's local time, so the
    planner can turn "yesterday" into a date. Nothing else from the stored context.
    """
    if not workflow_results_ready(context) or not context['catalog']['workflows']:
        return None
    return deepcopy({
        'time_zone': context.get('time_zone') or WORKFLOW_DEFAULT_TIME_ZONE,
        'request_local_time': context.get('request_local_time') or '',
        'catalog': {'workflows': context['catalog']['workflows']},
    })


def workflow_handoff_ready(context):
    """Whether a stored planning context can support handing work off to a one-time workflow in this turn.

    The hand-off part is self-contained under ``workflow_handoff``: it does not depend on the
    proposal catalogs, so a user at the proposal cap can still hand work off.
    """
    if not isinstance(context, dict) or context.get('conversation_private') is not True:
        return False
    marker = context.get('workflow_handoff')
    return (
        isinstance(marker, dict) and marker.get('ready') is True
        and isinstance(marker.get('catalog'), dict) and isinstance(marker.get('handles'), dict)
    )


def workflow_handoff_unavailable_reason(settings, request_context):
    """Return None when this request may hand work off to a one-time workflow, else a closed reason. Never raises.

    Like ``workflow_run_unavailable_reason``, with the hand-off gate: proposals, runs and results
    must all be open to the user as well.
    """
    try:
        request_context = request_context if isinstance(request_context, dict) else {}
        reason = workflow_handoff_gate(settings, request_context.get('user_roles'))
        if reason is not None:
            return reason
        planning = request_context.get('workflow_planning')
        if not isinstance(planning, dict):
            return WORKFLOW_REASON_CONTEXT_UNAVAILABLE
        if planning.get('conversation_private') is not True:
            return WORKFLOW_REASON_SHARED_CONVERSATION
        if not workflow_handoff_ready(planning):
            return WORKFLOW_REASON_CONTEXT_UNAVAILABLE
        return None
    except Exception as exc:
        _log_context(
            'Workflow hand-off access could not be checked; handing work off is unavailable for this request.',
            logging.WARNING, reason=WORKFLOW_REASON_CONTEXT_UNAVAILABLE, error_type=type(exc).__name__,
        )
        return WORKFLOW_REASON_CONTEXT_UNAVAILABLE


def workflow_handoff_projection(context):
    """What the planner may see to hand work off: the hand-off's limits, the time and its handle-only catalog.

    Handles, names, workspace kinds and whether a hand-off can run each agent; never an id.
    """
    if not workflow_handoff_ready(context):
        return None
    marker = context['workflow_handoff']
    return deepcopy({
        'time_zone': marker.get('time_zone') or WORKFLOW_DEFAULT_TIME_ZONE,
        'request_local_time': marker.get('request_local_time') or '',
        'max_loop_items': marker.get('max_loop_items'),
        'documents_max': marker.get('documents_max'),
        'catalog': marker['catalog'],
    })


def workflow_answer_time_line(workflow_planning, time_zone, now=None):
    """The user's local time for an answer written in a turn that may propose a workflow, else ''.

    The wording is the line a calendar workflow's run gives each task, so an answer that previews
    a proposed workflow now resolves words such as "this week" the way the workflow's runs will.
    A turn without a ready planning context gets '', so its answers are written exactly as before.
    ``time_zone`` is the turn's validated browser zone; the planning context's zone stands in for
    it. Never raises.
    """
    if not workflow_planning_ready(workflow_planning):
        return ''
    return request_local_time_line(resolve_turn_time_zone(time_zone, workflow_planning.get('time_zone')), now)


def existing_workflow_reports(workflow_planning, handles, *, user_id, readers=None):
    """What an answer step is given of each saved workflow its plan names, or None (from 1.0.97).

    ``handles`` are the step's ``workflows`` argument, handles from the turn's
    ``workflow_planning.catalog.workflows``. Each workflow is read as it is saved now, in one
    query of the user's own partition, and given in the order named as
    ``{'name', 'schedule', 'enabled', 'tasks': [{'name', 'instructions'}]}``: no record, task,
    agent or document id. A workflow deleted since the turn was planned is given as
    ``{'name': <its catalog name>, 'saved': False}``. Returns None when a handle names no
    workflow the turn's catalog offered. A failed read raises.

    Before 1.0.97 an answer that relied on a saved workflow was given nothing of it, so it could
    neither state nor cite the workflow (run 19, FAA-10).
    """
    # The catalog lookup lives with the plan checks, which name the same workflows.
    from functions_orchestration_schema import workflow_run_catalog_entry

    named = []
    for handle in handles or ():
        entry = workflow_run_catalog_entry(workflow_planning, handle)
        if entry is None:
            return None
        named.append((entry, workflow_planning['handles']['workflows'][handle]['id']))
    if not named:
        return []
    saved = {
        workflow['id']: workflow
        for workflow in _readers(readers)['wait_workflows'](user_id, sorted({record_id for _, record_id in named})) or ()
        if isinstance(workflow, dict) and isinstance(workflow.get('id'), str) and workflow.get('user_id') == user_id
        and workflow.get('deleting') is not True
    }
    reports = []
    for entry, record_id in named:
        workflow = saved.get(record_id)
        name = clean_catalog_text(entry.get('name'), NAME_MAX_LENGTH) or 'Workflow'
        if workflow is None:
            reports.append({'name': name, 'saved': False})
            continue
        reports.append({
            'name': clean_catalog_text(workflow.get('name'), NAME_MAX_LENGTH) or name,
            'schedule': _trigger_summary(workflow.get('trigger_type'), workflow.get('schedule')),
            'enabled': workflow.get('is_enabled') is True,
            'tasks': [
                {
                    'name': clean_catalog_text(task.get('name'), TASK_NAME_MAX_LENGTH)
                    or f'Task {position}',
                    'instructions': clean_catalog_text(task.get('instructions'), TASK_INSTRUCTIONS_MAX_LENGTH),
                }
                for position, task in enumerate(
                    (task for task in workflow.get('tasks') or () if isinstance(task, dict)), start=1,
                )
            ],
        })
    return reports


def workflow_draft_handles(context):
    """The handle map the workflow draft service accepts: agents, documents and sources only."""
    handles = (context or {}).get('handles') if isinstance(context, dict) else None
    handles = handles if isinstance(handles, dict) else {}
    return {
        kind: deepcopy(handles.get(kind)) if isinstance(handles.get(kind), dict) else {}
        for kind in _DRAFT_HANDLE_KINDS
    }


def refresh_workflow_planning_privacy(context, conversation, user_id):
    """Return a copy of a stored planning context with its privacy re-read from the conversation."""
    if not isinstance(context, dict):
        return None
    refreshed = deepcopy(context)
    refreshed['conversation_private'] = bool(context.get('conversation_private') is True) and conversation_is_private(
        conversation, user_id,
    )
    return refreshed
