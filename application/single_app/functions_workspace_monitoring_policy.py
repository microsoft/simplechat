# functions_workspace_monitoring_policy.py
"""When a group can be monitored, within what limits, and how monitoring's records are named.

It has no storage or configuration of its own, so the scheduler, the workflow engine and the routes
read the same rules.

A monitor runs as a group workflow the server owns. That workflow has one fixed id for each group,
so it is recognized wherever a workflow is read, and nobody can save another workflow in its place.
"""

import hashlib
import uuid

from functions_follow_ups_policy import FOLLOW_UPS_ENABLED_SETTING, follow_ups_enabled


MONITORING_ENABLED_SETTING = 'enable_workspace_monitoring'
MOST_FREQUENT_SETTING = 'workspace_monitoring_most_frequent'
MANAGED_BY_MONITORING = 'workspace_monitoring'
MANAGED_WORKFLOW_MESSAGE = 'Monitoring manages this workflow. Change it in the group\'s Monitoring settings.'

RECORD_MONITOR = 'monitor'
RECORD_FINDING = 'finding'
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
# Never recorded: they are read from the group when somebody opens the page.
BLOCKED_ARCHIVING = 'workspace_archiving'
BLOCKED_ARCHIVED = 'workspace_archived'
BLOCKED_WORKFLOWS = 'workflows_unavailable'
ATTENTION_MESSAGES = {
    ATTENTION_READ_ONLY: 'The group is read-only, so nothing can be added to it.',
    ATTENTION_OWNER: 'Monitoring runs on the authority of the group\'s Owner, who can\'t run group workflows here now.',
    ATTENTION_AGREEMENT: 'The group\'s Owner has to accept the workspace agreement first.',
    ATTENTION_RUN_FAILED: 'The last run failed. The next run looks at the same documents again.',
    BLOCKED_ARCHIVING: 'The group is being archived, so monitoring doesn\'t run.',
    BLOCKED_ARCHIVED: 'The group is archived, so monitoring doesn\'t run.',
    BLOCKED_WORKFLOWS: 'Group workflows are not available to this group, and monitoring needs them.',
}

# name: (setting, default, lowest, highest)
LIMITS = {
    'max_tokens_per_run': ('workspace_monitoring_max_tokens_per_run', 1_000_000, 50_000, 10_000_000),
    'max_documents_per_run': ('workspace_monitoring_max_documents_per_run', 25, 1, 500),
    'max_run_minutes': ('workspace_monitoring_max_run_minutes', 30, 5, 240),
}
FREQUENCIES = {'daily': ('daily', 'weekdays', 'weekly', 'monthly'), 'weekly': ('weekly', 'monthly')}


def monitoring_enabled(settings):
    settings = settings or {}
    return (
        follow_ups_enabled(settings)
        and settings.get('allow_group_workflows') is True
        and settings.get(MONITORING_ENABLED_SETTING) is True
    )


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
        name: 'Turn off workspace monitoring first. It needs this.'
        for name in names[1:] if name in updates and updates[name] is not True
    }
