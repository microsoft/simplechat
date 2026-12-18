# functions_workflow_plan_replay_contract.py
"""The saved form of a plan replay task: its type, its refusals and what an edit may change."""

import json
from copy import deepcopy

from functions_workflow_definitions import WorkflowPublicValidationError


PLAN_REPLAY_TASK_TYPE = 'plan_replay'
PLAN_REPLAY_TASK_NAME = 'Repeat saved plan'

REFUSAL_MESSAGES = {
    'replay_disabled': 'Repeating chat plans is turned off. Ask an admin to turn it on, then run the workflow again.',
    'orchestration_disabled': 'Chat orchestration is turned off, so this saved plan can\'t run.',
    'personal_workflows_disabled': 'Personal workflows are turned off, so this saved plan can\'t run.',
    'group_not_supported': 'Only personal workflows can repeat a chat plan.',
    'creator_mismatch': 'This saved plan can only run as the person who created it.',
    'plan_hash_mismatch': 'This saved plan changed after it was approved. Create it again from chat.',
    'allowlist_version_unsupported': 'This saved plan was made with rules this version doesn\'t support. Create it again from chat.',
    'capability_not_replayable': 'A step in this plan can\'t be repeated by a saved workflow.',
    'capability_unavailable': 'A step in this plan is turned off or no longer available.',
    'role_required': 'A step in this plan needs your signed-in session, which a repeated run doesn\'t have.',
    'elicitation_not_replayable': 'This plan asked you a question before it ran. Repeated runs can\'t stop to ask.',
    'source_unavailable': 'A document, group or public workspace this plan reads is no longer available to you.',
    'source_run_not_eligible': 'Only a completed plan that you approved can be saved as a workflow.',
    'shared_conversation_not_allowed': 'Plans from shared conversations can\'t be saved as a workflow.',
    'conversation_context_not_replayable': 'This plan relies on earlier messages in the chat, so it can\'t be repeated on its own.',
    'replay_wait_unsupported': 'A step in this plan waits for a file or result to finish, which a repeated run can\'t do yet.',
    'replay_budget_exceeded': 'The repeated plan took longer than its time limit and was stopped.',
    'replay_execution_failed': 'The repeated plan could not finish. Open the run for details.',
    'plan_replay_read_only': 'A saved plan can\'t be edited. Create it again from chat.',
    'workflow_replay_run_managed': 'This plan runs as part of a saved workflow. Open the workflow to run or cancel it.',
    'model_unavailable': 'The model this plan used is no longer available. Create it again from chat.',
    'quota_exceeded': 'You already have the most saved chat-plan workflows allowed. Delete one before adding another.',
    'workflow_conflict': 'This workflow is being changed or deleted. Reload and try again.',
    'workflow_unavailable': 'This workflow was deleted or is being deleted, so the saved plan didn\'t run.',
    'run_not_found': 'That plan could not be found.',
    'invalid_request': 'The request was not valid. Reload the plan and try again.',
    'service_unavailable': 'The plan could not be saved as a workflow right now. Try again.',
}

_PLAN_REPLAY_EDITABLE_KEYS = frozenset({
    'id', 'definition_revision', 'name', 'description', 'trigger_type', 'schedule', 'is_enabled',
    'alert_priority', 'alert_mode', 'alert_rules', 'alert_evaluation',
})


class PlanReplaySaveError(WorkflowPublicValidationError):
    """Raised when a replay workflow is created or saved. Routes return ``{error, code}``."""

    def __init__(self, code, message=None, *, refusals=None):
        text = message or REFUSAL_MESSAGES.get(code) or REFUSAL_MESSAGES['source_run_not_eligible']
        super().__init__(text)
        self.code = code
        self.refusals = list(refusals or [])


def attach_plan_replay(task, plan_replay):
    return {
        **(task if isinstance(task, dict) else {}),
        'type': PLAN_REPLAY_TASK_TYPE,
        'name': PLAN_REPLAY_TASK_NAME,
        'plan_replay': deepcopy(plan_replay),
    }


def stored_plan_replay_task(workflow):
    for task in (workflow or {}).get('tasks') or []:
        if isinstance(task, dict) and task.get('type') == PLAN_REPLAY_TASK_TYPE and isinstance(task.get('plan_replay'), dict):
            return task
    return None


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True, default=str)


def _browser_json(value):
    # A browser reads 1.0 as 1, so a whole float and its integer are the same saved value.
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {key: _browser_json(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_browser_json(item) for item in value]
    return value


def _same_json(left, right):
    return _canonical(_browser_json(left)) == _canonical(_browser_json(right))


def normalize_plan_replay_update(existing_workflow, payload):
    """Keep only editable replay-workflow fields and preserve the frozen plan."""
    existing = existing_workflow if isinstance(existing_workflow, dict) else {}
    payload = payload if isinstance(payload, dict) else {}
    stored = stored_plan_replay_task(existing)
    if not stored:
        return payload
    if 'plan_replay' in payload and not _same_json(payload.get('plan_replay'), stored.get('plan_replay')):
        raise PlanReplaySaveError('plan_replay_read_only')
    incoming_tasks = payload.get('tasks')
    if incoming_tasks is not None:
        if not isinstance(incoming_tasks, list) or len(incoming_tasks) != 1:
            raise PlanReplaySaveError('plan_replay_read_only')
        incoming = incoming_tasks[0] if isinstance(incoming_tasks[0], dict) else {}
        incoming_replay = incoming.get('plan_replay', stored.get('plan_replay'))
        if (
            incoming.get('type', PLAN_REPLAY_TASK_TYPE) != PLAN_REPLAY_TASK_TYPE
            or not _same_json(incoming_replay, stored.get('plan_replay'))
        ):
            raise PlanReplaySaveError('plan_replay_read_only')
    sanitized = {key: deepcopy(existing.get(key)) for key in (
        'task_prompt', 'runner_type', 'definition_version', 'durable_execution',
        'document_action', 'analyze', 'file_sync', 'chat_capabilities_enabled',
        'url_access_enabled', 'model_endpoint_id', 'model_id',
        'model_scope_type', 'model_scope_id', 'model_provider',
        'reference_inputs', 'error_handling',
    ) if key in existing}
    for key in _PLAN_REPLAY_EDITABLE_KEYS:
        if key in payload:
            sanitized[key] = deepcopy(payload[key])
        elif key in existing:
            sanitized[key] = deepcopy(existing[key])
    sanitized['tasks'] = [{
        'id': stored.get('id'),
        'type': 'instructions',
        'name': stored.get('name') or PLAN_REPLAY_TASK_NAME,
        'instructions': stored.get('instructions') or (stored.get('plan_replay') or {}).get('request') or '',
        'runner': deepcopy(stored.get('runner') or {'type': 'inherit'}),
    }]
    return sanitized
