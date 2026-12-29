# functions_workspace_monitoring_policy.py
"""When a group can be monitored, within what limits, and how monitoring's records are named.

It has no storage or configuration of its own, so the scheduler, the workflow engine and the routes
read the same rules.

A monitor runs as a group workflow the server owns. That workflow has one fixed id for each group,
so it is recognized wherever a workflow is read, and nobody can save another workflow in its place.
"""

import hashlib
import uuid
from datetime import datetime, timezone

from functions_follow_ups_policy import FOLLOW_UPS_ENABLED_SETTING, follow_ups_enabled


MONITORING_ENABLED_SETTING = 'enable_workspace_monitoring'
OUTSIDE_SOURCES_SETTING = 'enable_workspace_monitoring_outside_sources'
AGENTS_SETTING = 'enable_workspace_monitoring_agents'
MOST_FREQUENT_SETTING = 'workspace_monitoring_most_frequent'
MANAGED_BY_MONITORING = 'workspace_monitoring'
MANAGED_WORKFLOW_MESSAGE = 'Monitoring manages this workflow. Change it in the group\'s Monitoring settings.'

RECORD_MONITOR = 'monitor'
RECORD_FINDING = 'finding'
# One request that was sent outside, one result that was judged, and when a follow-up was last checked.
RECORD_OUTSIDE_SEARCH = 'outside_search'
RECORD_SEEN_RESULT = 'seen_result'
RECORD_OUTSIDE_CHECK = 'outside_check'
# The source each of those is about. Any other source is one of the group's agents.
SOURCE_WEB = 'web'
MONITOR_RECORD_ID = 'monitor'
DOCUMENTS_MARK_KEY = 'monitor:documents'

STATE_ON = 'on'
STATE_PAUSED = 'paused'
STATE_OFF = 'off'

FINDING_NEW = 'new'
FINDING_ACCEPTED = 'accepted'
FINDING_DISMISSED = 'dismissed'
FINDING_STATES = (FINDING_NEW, FINDING_ACCEPTED, FINDING_DISMISSED)
DISMISS_REASONS = ('not_relevant', 'already_known', 'wrong', 'other')

RELATION_ANSWERS = 'answers_follow_up'
RELATION_ADDS = 'adds_to_follow_up'
RELATION_CONFLICTS = 'conflicts_with_earlier'
RELATION_CONNECTS = 'connects_to_earlier'
# The stronger relation comes first: it is the one kept when a subject is reported twice.
FOLLOW_UP_RELATIONS = (RELATION_ANSWERS, RELATION_ADDS)
EARLIER_RELATIONS = (RELATION_CONFLICTS, RELATION_CONNECTS)

# Why a monitor that is on could not run, or did not finish.
ATTENTION_READ_ONLY = 'workspace_read_only'
ATTENTION_OWNER = 'owner_unavailable'
ATTENTION_AGREEMENT = 'workspace_agreement'
ATTENTION_RUN_FAILED = 'run_failed'
ATTENTION_WEB_SEARCH = 'web_search_failed'
ATTENTION_AGENTS = 'agents_failed'
# Never recorded: they are read from the group when somebody opens the page.
BLOCKED_ARCHIVING = 'workspace_archiving'
BLOCKED_ARCHIVED = 'workspace_archived'
BLOCKED_WORKFLOWS = 'workflows_unavailable'
ATTENTION_MESSAGES = {
    ATTENTION_READ_ONLY: 'The group is read-only, so nothing can be added to it.',
    ATTENTION_OWNER: 'Monitoring runs with the access of the group\'s Owner, who can\'t run group workflows here right now.',
    ATTENTION_AGREEMENT: 'The group\'s Owner has to accept the workspace agreement first.',
    ATTENTION_RUN_FAILED: 'The last run failed. The next run will check the same documents again.',
    ATTENTION_WEB_SEARCH: 'The web search failed. The next run will try again.',
    ATTENTION_AGENTS: 'An agent monitoring asks couldn\'t answer. The next run will ask it again.',
    BLOCKED_ARCHIVING: 'The group is being archived, so monitoring has stopped.',
    BLOCKED_ARCHIVED: 'The group is archived, so monitoring has stopped.',
    BLOCKED_WORKFLOWS: 'Monitoring needs group workflows, which aren\'t available to this group.',
}

# name: (setting, default, lowest, highest)
LIMITS = {
    'max_tokens_per_run': ('workspace_monitoring_max_tokens_per_run', 1_000_000, 50_000, 10_000_000),
    'max_documents_per_run': ('workspace_monitoring_max_documents_per_run', 25, 1, 500),
    'max_run_minutes': ('workspace_monitoring_max_run_minutes', 30, 5, 240),
    'max_outside_checks_per_run': ('workspace_monitoring_max_outside_checks_per_run', 25, 1, 200),
    'max_tool_calls_per_request': ('workspace_monitoring_max_tool_calls_per_request', 8, 1, 60),
}
FREQUENCIES = {'daily': ('daily', 'weekdays', 'weekly', 'monthly'), 'weekly': ('weekly', 'monthly')}

# How often each follow-up is looked up outside the workspace, in days. The time between two scheduled runs
# varies a little, so a check is due half a day early rather than one run late.
OUTSIDE_INTERVALS = {'every_run': 0, 'weekly': 6.5, 'monthly': 27.5}
# Which open follow-ups: those a person chose, or all but those a person left out.
FOLLOW_UPS_CHOSEN, FOLLOW_UPS_ALL = 'chosen', 'all'
WEB_SEARCH_OFF = {'on': False, 'how_often': 'weekly', 'follow_ups': FOLLOW_UPS_CHOSEN}
# The group's agents that are asked. With none chosen, no agent is.
AGENTS_OFF = {'agent_ids': [], 'how_often': 'weekly', 'follow_ups': FOLLOW_UPS_CHOSEN}
AGENTS_MAX = 5


def monitoring_enabled(settings):
    settings = settings or {}
    return (
        follow_ups_enabled(settings)
        and settings.get('allow_group_workflows') is True
        and settings.get(MONITORING_ENABLED_SETTING) is True
    )


def web_search_allowed(settings):
    """Whether the administrator lets monitoring search the web. The Owner still has to turn it on."""
    settings = settings or {}
    return (
        monitoring_enabled(settings)
        and settings.get(OUTSIDE_SOURCES_SETTING) is True
        and settings.get('enable_web_search') is True
    )


def agents_allowed(settings):
    """Whether the administrator lets monitoring ask a group's agents. The Owner still has to choose them."""
    settings = settings or {}
    return monitoring_enabled(settings) and all(settings.get(name) is True for name in (
        AGENTS_SETTING, 'enable_semantic_kernel', 'per_user_semantic_kernel', 'allow_group_agents',
    ))


def looks_outside(follow_up, source):
    """Whether monitoring may look for this follow-up outside the workspace, in the web search or an agent's setup."""
    chosen = follow_up.get('look_outside')
    return source['follow_ups'] == FOLLOW_UPS_ALL if chosen is None else chosen is True


def monitor_workflow_id(group_id):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f'simplechat:workspace-monitoring:{group_id}'))


def is_monitor_workflow(workflow):
    """Whether this is a group's managed monitoring workflow, whatever else its record says."""
    workflow = workflow if isinstance(workflow, dict) else {}
    group_id = workflow.get('group_id')
    return bool(group_id) and workflow.get('id') == monitor_workflow_id(group_id)


def admin_limits(settings):
    """The most a group's Owner may set, from the administrator's settings."""
    settings = settings or {}
    limits = {}
    for name, (setting, default, lowest, highest) in LIMITS.items():
        value = settings.get(setting)
        limits[name] = min(max(value, lowest), highest) if type(value) is int else default
    return limits


def effective_limits(chosen, settings):
    """What a run may use: the Owner's choice, never above the administrator's."""
    chosen = chosen or {}
    return {name: min(chosen.get(name) or highest, highest) for name, highest in admin_limits(settings).items()}


def allowed_frequencies(settings):
    return FREQUENCIES.get((settings or {}).get(MOST_FREQUENT_SETTING), FREQUENCIES['daily'])


def finding_id(group_id, trigger, subject):
    """A finding is what set it off and what it is about, never its wording."""
    encoded = '|'.join((group_id, trigger, subject)).encode('utf-8')
    return f'f_{hashlib.sha256(encoded).hexdigest()}'


def trigger_key(trigger):
    """What set a finding off, as its id uses it.

    A document's new version is another document. A web page has one address, so it counts as
    something new only with a newer date, or after a person asked for it to be checked again. A result
    from an agent is known by the agent and the reference it gave, and follows the same rule.
    """
    if trigger['kind'] == 'web':
        return f'web:{trigger["address"]}|{trigger["source_date"]}|{trigger["round"]}'
    if trigger['kind'] == 'agent':
        return f'{trigger["family_id"]}|{trigger["source_date"]}|{trigger["round"]}'
    return f'document:{trigger["document_id"]}'


def sortable_date(value):
    """A date as a source gave it, in one form that sorts by time, or ``''``."""
    try:
        moment = datetime.fromisoformat(str(value or '').strip().replace('Z', '+00:00'))
    except ValueError:
        return ''
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat()


def workspace_monitoring_setting_errors(updates, current_settings):
    """Field errors for a settings save that would leave monitoring on without what it needs."""
    names = (MONITORING_ENABLED_SETTING, FOLLOW_UPS_ENABLED_SETTING, 'allow_group_workflows', 'enable_group_workspaces')
    after = {**(current_settings or {}), **updates}
    if after.get(MONITORING_ENABLED_SETTING) is not True or not any(name in updates for name in names):
        return {}
    if monitoring_enabled(after):
        return {}
    message = 'Monitoring needs group workspaces, Follow-ups and group workflows turned on.'
    if updates.get(MONITORING_ENABLED_SETTING) is True:
        return {MONITORING_ENABLED_SETTING: message}
    return {
        name: 'Workspace monitoring needs this setting. Turn monitoring off first.'
        for name in names[1:] if name in updates and updates[name] is not True
    }
