# functions_personal_workflows.py

"""
Personal workflow CRUD helpers and schedule validation.
"""

import logging
import uuid
from datetime import datetime, timedelta, timezone

from azure.core import MatchConditions
from azure.cosmos import exceptions

from config import (
    cosmos_conversations_container,
    cosmos_personal_workflow_run_items_container,
    cosmos_personal_workflow_runs_container,
    cosmos_personal_workflows_container,
)
from functions_appinsights import log_event
from functions_ai_connections import require_model_capability, resolve_capability_model_selection
from functions_debug import debug_print
from functions_document_actions import (
    DOCUMENT_ACTION_TYPE_ANALYZE,
    DOCUMENT_ACTION_TYPE_MERGE,
    DOCUMENT_ACTION_CONTEXT_WORKFLOW,
    MERGE_TARGET_MODE_CHANGED,
    MergeActionError,
    build_analyze_config,
    get_document_action_max_documents_by_type,
    get_enabled_document_action_types,
    normalize_document_action_config,
)
from functions_file_sync import (
    FILE_SYNC_SCOPE_GROUP,
    FILE_SYNC_SCOPE_PERSONAL,
    FILE_SYNC_SCOPE_PUBLIC,
    get_authorized_sync_source,
    sanitize_file_sync_source,
)
from functions_global_agents import get_global_agents
from functions_personal_agents import get_personal_agents
from functions_m365_enterprise import normalize_m365_task_sources, require_m365_sources_enabled
from functions_m365_workflow_binding import normalize_workflow_run_as
from functions_settings import get_settings, get_user_settings, normalize_model_endpoints
from functions_workflow_tagging_policy import TaggingContractError, tagging_tasks
from functions_workflow_alerts import normalize_workflow_alert_settings
from functions_workflow_alert_safety import sanitize_workflow_alert_record
from functions_workflow_chat_delivery import delivery_log, merge_stored_run_fields, needs_guarded_run_save
from functions_workflow_result_store import delete_workflow_run_results
from functions_workflow_bindings import authorize_workflow_reference
from functions_workflow_configuration import workflow_requires_capability
from functions_workflow_definition_store import (
    create_workflow_definition_record_if_absent,
    refuse_save_of_deleted_workflow,
    save_workflow_definition_record,
    update_workflow_runtime_record,
)
from functions_workflow_definitions import (
    WorkflowPublicValidationError,
    WorkflowSourceUnavailableError,
    apply_workflow_origin,
    apply_workflow_revision_origin,
    existing_server_created_workflow,
    normalize_publication_completion_policy, normalize_publication_source_kind,
    normalize_workflow_definition, workflow_definition_for_editor,
)
from functions_workflow_limits import (
    get_workflow_min_schedule_interval_seconds,
)
from functions_workflow_runtime_store import workflow_runtime_store
from functions_workflow_schedules import (
    enforce_workflow_schedule_minimum,
    is_calendar_workflow_schedule,
    next_workflow_schedule_run,
    normalize_workflow_schedule,
    workflow_schedule_minimum_applies,
)


WORKFLOW_TRIGGER_TYPES = {'manual', 'interval', 'file_sync'}
WORKFLOW_RUNNER_TYPES = {'agent', 'model'}
WORKFLOW_ALERT_PRIORITIES = {'none', 'low', 'medium', 'high'}
WORKFLOW_FILE_SYNC_WAIT_MODES = {'complete', 'queued'}
WORKFLOW_FILE_SYNC_CONTINUE_MODES = {'always', 'changed'}
WORKFLOW_FILE_SYNC_MAX_SOURCES = 10
WORKFLOW_ERROR_STRATEGIES = {'halt', 'continue'}
WORKFLOW_TASK_LIMIT_DEFAULT = 50
WORKFLOW_TASK_LIMIT_MIN = 1
WORKFLOW_TASK_LIMIT_MAX = 100
WORKFLOW_MAX_TASKS = WORKFLOW_TASK_LIMIT_DEFAULT
WORKFLOW_TASK_INSTRUCTIONS_MAX_LENGTH = 12000
WORKFLOW_TASK_NAME_MAX_LENGTH = 120
WORKFLOW_TASK_RUNNER_TYPES = {'inherit', 'agent', 'model'}
WORKFLOW_CONVERSATION_ACCESS_ERROR = 'Workflow conversation not found or access denied.'
# A chat-started run's guarded save re-reads and retries at most this many times on a conflict.
_GUARDED_RUN_SAVE_ATTEMPTS = 8
def _utc_now():
    return datetime.now(timezone.utc)


def _utc_now_iso():
    return _utc_now().isoformat()


def _strip_cosmos_metadata(document):
    if not isinstance(document, dict):
        return {}
    cleaned = {key: value for key, value in document.items() if not str(key).startswith('_')}
    return sanitize_workflow_alert_record(cleaned)


def _normalize_text(value, field_name, required=False):
    normalized = str(value or '').strip()
    if required and not normalized:
        raise ValueError(f'{field_name} is required.')
    return normalized


def _normalize_bool(value, default=False):
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() in {'1', 'true', 'yes', 'on'}
    return bool(value)


def normalize_workflow_max_tasks(value=None):
    """Normalize configured workflow task limits to the supported range."""
    try:
        parsed_value = int(value)
    except (TypeError, ValueError):
        parsed_value = WORKFLOW_TASK_LIMIT_DEFAULT
    return min(WORKFLOW_TASK_LIMIT_MAX, max(WORKFLOW_TASK_LIMIT_MIN, parsed_value))


def get_workflow_max_tasks(settings=None):
    """Return the effective max task count for workflow authoring."""
    source_settings = settings if isinstance(settings, dict) else get_settings()
    return normalize_workflow_max_tasks(source_settings.get('workflow_max_tasks'))


def _normalize_personal_workflow_conversation_id(user_id, workflow_data, existing_workflow=None):
    existing_workflow = existing_workflow if isinstance(existing_workflow, dict) else {}
    conversation_id = _normalize_text(
        workflow_data.get('conversation_id') or existing_workflow.get('conversation_id'),
        'Conversation id',
    )
    if not conversation_id:
        return ''

    try:
        conversation = cosmos_conversations_container.read_item(
            item=conversation_id,
            partition_key=conversation_id,
        )
    except exceptions.CosmosResourceNotFoundError as exc:
        raise ValueError(WORKFLOW_CONVERSATION_ACCESS_ERROR) from exc

    if str(conversation.get('chat_type') or '').strip().lower() != 'workflow':
        raise ValueError(WORKFLOW_CONVERSATION_ACCESS_ERROR)
    if str(conversation.get('user_id') or '').strip() != str(user_id or '').strip():
        raise PermissionError(WORKFLOW_CONVERSATION_ACCESS_ERROR)
    if str(conversation.get('group_id') or '').strip():
        raise PermissionError(WORKFLOW_CONVERSATION_ACCESS_ERROR)

    return conversation_id


def _normalize_schedule(schedule_payload, existing_workflow=None, settings=None):
    """Normalize an interval or calendar schedule for saving.

    The administrator's minimum interval governs only a new or changed interval schedule, so a
    raised minimum never blocks re-saving a workflow on the interval it already runs on.
    """
    schedule = normalize_workflow_schedule(schedule_payload)
    if workflow_schedule_minimum_applies(schedule, existing_workflow):
        enforce_workflow_schedule_minimum(schedule, get_workflow_min_schedule_interval_seconds(settings))
    return schedule


def _normalize_alert_priority(value):
    normalized = str(value or 'none').strip().lower() or 'none'
    if normalized not in WORKFLOW_ALERT_PRIORITIES:
        raise ValueError('Alert priority must be none, low, medium, or high.')
    return normalized


def normalize_workflow_publication(publication):
    """Normalize an explicit file publication request, never a workspace preference."""
    if publication is None:
        return None
    if not isinstance(publication, dict) or set(publication) - {
        'artifact_format', 'workspace_scope', 'group_id', 'public_workspace_id', 'completion_policy', 'source_kind',
    }:
        raise ValueError('Task publication must specify an artifact format and destination.')
    output_format = _normalize_text(publication.get('artifact_format'), 'Artifact format', required=True).lower()
    if output_format == 'markdown':
        output_format = 'md'
    if output_format not in {'md', 'csv', 'json', 'xml', 'docx', 'pdf'}:
        raise ValueError('Choose an existing supported analysis artifact format.')
    scope = _normalize_text(publication.get('workspace_scope'), 'Publication destination', required=True).lower()
    if scope not in {'personal', 'group', 'public'}:
        raise ValueError('Publication destination must be personal, group, or public.')
    normalized = {'artifact_format': output_format, 'workspace_scope': scope}
    if 'source_kind' in publication:
        normalized['source_kind'] = normalize_publication_source_kind(publication['source_kind'])
        if normalized['source_kind'] == 'saved_output' and output_format != 'json':
            raise ValueError('Saved-output publication currently supports exact JSON records only.')
    if 'completion_policy' in publication:
        normalized['completion_policy'] = normalize_publication_completion_policy(publication['completion_policy'])
    target_field = {'group': 'group_id', 'public': 'public_workspace_id'}.get(scope)
    for field in ('group_id', 'public_workspace_id'):
        value = _normalize_text(publication.get(field), 'Publication workspace id')
        if field == target_field:
            if not value or len(value) > 256:
                raise ValueError('Choose an explicit publication workspace id.')
            normalized[field] = value
        elif value:
            raise ValueError('Publication must have exactly one destination.')
    return normalized


def _normalize_workflow_tasks(
    workflow_data,
    existing_workflow=None,
    task_runner_normalizer=None,
    max_tasks=WORKFLOW_MAX_TASKS,
    task_document_action_normalizer=None,
    default_document_action=None,
):
    workflow_data = workflow_data if isinstance(workflow_data, dict) else {}
    existing_workflow = existing_workflow if isinstance(existing_workflow, dict) else {}
    configured_max_tasks = normalize_workflow_max_tasks(max_tasks)
    tasks_supplied = 'tasks' in workflow_data
    raw_tasks = workflow_data.get('tasks') if tasks_supplied else existing_workflow.get('tasks') or []
    if not isinstance(raw_tasks, list):
        raise ValueError('Workflow tasks must be a list.')
    if not raw_tasks:
        if not tasks_supplied:
            return []
        raise ValueError('Add at least one workflow task.')
    if len(raw_tasks) > configured_max_tasks:
        raise ValueError(f'Workflows support up to {configured_max_tasks} tasks.')

    normalized_tasks = []
    seen_task_ids = set()
    structured = workflow_data.get('definition_version') == 3
    for index, raw_task in enumerate(raw_tasks):
        if not isinstance(raw_task, dict):
            raise ValueError(f'Workflow task {index + 1} is invalid.')
        if structured and raw_task.keys() - {
            'id', 'type', 'name', 'instructions', 'order', 'runner', 'document_action', 'inputs',
            'reference_ids', 'output_contract', 'approval', 'publication', 'input_processing', 'chat_execution',
            'm365_sources', 'file_output',
        }:
            raise ValueError('A structured task contains unsupported executable fields.')

        task_type = _normalize_text(raw_task.get('type') or 'instructions', 'Task type').lower()
        if task_type != 'instructions':
            raise ValueError(f'Workflow task {index + 1} has an unsupported type.')

        task_id = _normalize_text(raw_task.get('id'), 'Task id') or str(uuid.uuid4())
        if task_id in seen_task_ids:
            raise ValueError('Workflow task ids must be unique.')
        seen_task_ids.add(task_id)

        name = _normalize_text(raw_task.get('name'), 'Task name') or f'Task {index + 1}'
        if len(name) > WORKFLOW_TASK_NAME_MAX_LENGTH:
            raise ValueError(f'Task name must be {WORKFLOW_TASK_NAME_MAX_LENGTH} characters or fewer.')

        publication = None
        if raw_task.get('publication') is not None:
            publication = normalize_workflow_publication(raw_task['publication'])
            if index == 0 and not structured:
                raise ValueError('Add an analysis task before its publication task.')
            publication_action = raw_task.get('document_action')
            if publication_action is not None and (
                not isinstance(publication_action, dict) or publication_action.get('type', 'none') != 'none'
            ):
                raise ValueError('A publication task reuses an existing artifact; it cannot analyze documents.')
        instructions = _normalize_text(
            raw_task.get('instructions') or ('Publish the existing analysis artifact.' if publication else ''),
            'Task instructions',
            required=True,
        )
        if len(instructions) > WORKFLOW_TASK_INSTRUCTIONS_MAX_LENGTH:
            raise ValueError(
                f'Task instructions must be {WORKFLOW_TASK_INSTRUCTIONS_MAX_LENGTH} characters or fewer.'
            )

        raw_runner = raw_task.get('runner') if isinstance(raw_task.get('runner'), dict) else {}
        if structured and raw_runner.keys() - {
            'type', 'selected_agent', 'model_endpoint_id', 'model_id', 'model_scope_type',
            'model_scope_id', 'model_provider', 'model_binding_summary',
        }:
            raise ValueError('A structured task runner contains unsupported executable fields.')
        runner_type = _normalize_text(raw_runner.get('type') or 'inherit', 'Task runner type').lower()
        if runner_type not in WORKFLOW_TASK_RUNNER_TYPES:
            raise ValueError(f'Workflow task {index + 1} has an unsupported runner type.')
        if publication and runner_type != 'inherit':
            raise ValueError('A publication task does not use a model or agent runner.')
        if runner_type == 'inherit':
            runner = {'type': 'inherit'}
        elif callable(task_runner_normalizer):
            runner = task_runner_normalizer(raw_runner)
        else:
            raise ValueError(f'Workflow task {index + 1} runner could not be authorized.')

        normalized_task = {
            'id': task_id,
            'type': task_type,
            'name': name,
            'instructions': instructions,
            'order': index + 1,
            'runner': runner,
        }
        if publication:
            normalized_task['publication'] = publication
        m365_sources = (
            normalize_m365_task_sources(raw_task['m365_sources']) if raw_task.get('m365_sources') else []
        )
        if m365_sources:
            # A model task reads Microsoft 365 through the organization's Enterprise Connections;
            # an agent task uses its agent's own actions.
            workflow_runner_type = workflow_data.get('runner_type', existing_workflow.get('runner_type'))
            if publication or runner_type == 'agent' or (runner_type == 'inherit' and workflow_runner_type == 'agent'):
                raise ValueError(
                    f'Workflow task {index + 1} runs on an agent, which uses its own actions. '
                    'Choose Microsoft 365 sources only for a task that runs on the model.'
                )
            require_m365_sources_enabled(m365_sources)
            normalized_task['m365_sources'] = m365_sources

        if callable(task_document_action_normalizer):
            raw_document_action = raw_task.get('document_action')
            if not isinstance(raw_document_action, dict) and index == 0 and not structured:
                # Workflows saved before per-task documents kept a single workflow-level
                # action that only ever executed on the first task.
                raw_document_action = default_document_action
            try:
                normalized_task['document_action'] = task_document_action_normalizer(raw_document_action)
            except WorkflowPublicValidationError as exc:
                # Reviewed messages stay public; the task is named by position, never by its name.
                raise WorkflowPublicValidationError(f'Workflow task {index + 1}: {exc.public_message}') from exc
            except ValueError as exc:
                raise ValueError(f'Workflow task {index + 1} ({name}): {exc}') from exc

        normalized_tasks.append(normalized_task)

    return normalized_tasks


def _normalize_workflow_error_handling(workflow_data, existing_workflow=None):
    workflow_data = workflow_data if isinstance(workflow_data, dict) else {}
    existing_workflow = existing_workflow if isinstance(existing_workflow, dict) else {}
    existing_config = existing_workflow.get('error_handling') if isinstance(existing_workflow.get('error_handling'), dict) else {}
    raw_config = workflow_data.get('error_handling') if isinstance(workflow_data.get('error_handling'), dict) else existing_config

    strategy = _normalize_text(raw_config.get('strategy') or 'halt', 'Error strategy').lower()
    if strategy not in WORKFLOW_ERROR_STRATEGIES:
        raise ValueError('Error strategy must be halt or continue.')

    try:
        retry_count = int(raw_config.get('retry_count', 0))
    except (TypeError, ValueError) as exc:
        raise ValueError('Task retry count must be an integer.') from exc
    if retry_count < 0 or retry_count > 5:
        raise ValueError('Task retry count must be between 0 and 5.')

    return {
        'strategy': strategy,
        'retry_count': retry_count,
    }


def _require_changed_file_merge_trigger(action_payload, allow_empty_file_sync_targets):
    """Merging the files a sync changed needs a File Sync trigger that passes them on."""
    if (
        isinstance(action_payload, dict)
        and str(action_payload.get('type') or '').strip().lower() == DOCUMENT_ACTION_TYPE_MERGE
        and str(action_payload.get('target_mode') or '').strip().lower() == MERGE_TARGET_MODE_CHANGED
        and not allow_empty_file_sync_targets
    ):
        raise WorkflowPublicValidationError(
            'Merging the files a sync changed needs a File Sync trigger that uses changed documents.'
        )


def _normalize_merge_errors_for_save(normalize):
    """Run a document action normalizer, showing a Merge or Tag action's reviewed reason as written."""
    try:
        return normalize()
    except (MergeActionError, TaggingContractError) as exc:
        raise WorkflowPublicValidationError(str(exc)) from exc


def _normalize_document_action_config(workflow_data, existing_workflow=None, allow_empty_file_sync_targets=False,
                                      settings=None):
    workflow_data = workflow_data if isinstance(workflow_data, dict) else {}
    existing_workflow = existing_workflow if isinstance(existing_workflow, dict) else {}
    settings = get_settings() if settings is None else settings
    action_payload = workflow_data.get('document_action')
    _require_changed_file_merge_trigger(action_payload, allow_empty_file_sync_targets)
    if allow_empty_file_sync_targets and isinstance(action_payload, dict):
        action_type = str(action_payload.get('type') or '').strip().lower()
        document_ids = action_payload.get('document_ids') if isinstance(action_payload.get('document_ids'), list) else []
        if action_type == DOCUMENT_ACTION_TYPE_ANALYZE and not document_ids:
            action_payload = dict(action_payload)
            action_payload['document_ids'] = ['__dynamic_file_sync_document__']

            normalized_action = normalize_document_action_config(
                action_payload=action_payload,
                existing_action=existing_workflow.get('document_action'),
                legacy_analyze=workflow_data.get('analyze') or existing_workflow.get('analyze'),
                max_documents_by_type=get_document_action_max_documents_by_type(
                    DOCUMENT_ACTION_CONTEXT_WORKFLOW,
                    settings=settings,
                ),
                allowed_action_types=get_enabled_document_action_types(settings=settings, include_merge=True, include_tag=True),
            )
            normalized_action['document_ids'] = []
            return normalized_action

    return _normalize_merge_errors_for_save(lambda: normalize_document_action_config(
        action_payload=action_payload,
        existing_action=existing_workflow.get('document_action'),
        legacy_analyze=workflow_data.get('analyze') or existing_workflow.get('analyze'),
        max_documents_by_type=get_document_action_max_documents_by_type(
            DOCUMENT_ACTION_CONTEXT_WORKFLOW,
            settings=settings,
        ),
        allowed_action_types=get_enabled_document_action_types(settings=settings, include_merge=True, include_tag=True),
    ))


def _normalize_task_document_action_config(action_payload, allow_empty_file_sync_targets=False, settings=None,
                                           allow_current_item=False):
    """Normalize a single workflow task's document action payload."""
    source_settings = settings if isinstance(settings, dict) else get_settings()
    action_payload = action_payload if isinstance(action_payload, dict) else {'type': 'none'}
    _require_changed_file_merge_trigger(action_payload, allow_empty_file_sync_targets)
    max_documents_by_type = get_document_action_max_documents_by_type(
        DOCUMENT_ACTION_CONTEXT_WORKFLOW,
        settings=source_settings,
    )
    allowed_action_types = get_enabled_document_action_types(settings=source_settings, include_merge=True, include_tag=True)
    if action_payload.get('target_mode') == 'current_item':
        if (
            not allow_current_item or action_payload.get('type') != DOCUMENT_ACTION_TYPE_ANALYZE
            or DOCUMENT_ACTION_TYPE_ANALYZE not in allowed_action_types
        ):
            raise ValueError('Current-item Analyze requires an enabled structured document loop.')
        if action_payload.keys() - {'type', 'target_mode', 'loop_id', 'analysis_mode'}:
            raise ValueError('Current-item Analyze cannot supply another document selection.')
        if action_payload.get('analysis_mode', 'combined') != 'combined':
            raise ValueError('Current-item Analyze produces the current document as one analysis.')
        return {
            'type': DOCUMENT_ACTION_TYPE_ANALYZE, 'target_mode': 'current_item',
            'loop_id': _normalize_text(action_payload.get('loop_id'), 'Loop id', required=True),
            'analysis_mode': 'combined',
        }

    if allow_empty_file_sync_targets:
        action_type = str(action_payload.get('type') or '').strip().lower()
        document_ids = action_payload.get('document_ids') if isinstance(action_payload.get('document_ids'), list) else []
        if action_type == DOCUMENT_ACTION_TYPE_ANALYZE and not document_ids:
            placeholder_payload = dict(action_payload)
            placeholder_payload['document_ids'] = ['__dynamic_file_sync_document__']
            normalized_action = normalize_document_action_config(
                action_payload=placeholder_payload,
                max_documents_by_type=max_documents_by_type,
                allowed_action_types=allowed_action_types,
            )
            normalized_action['document_ids'] = []
            return normalized_action

    return _normalize_merge_errors_for_save(lambda: normalize_document_action_config(
        action_payload=action_payload,
        max_documents_by_type=max_documents_by_type,
        allowed_action_types=allowed_action_types,
        allow_runtime_choice=True,
    ))


def _normalize_file_sync_config(user_id, workflow_data, existing_workflow=None, sanitize_source=None):
    workflow_data = workflow_data if isinstance(workflow_data, dict) else {}
    existing_workflow = existing_workflow if isinstance(existing_workflow, dict) else {}
    existing_config = existing_workflow.get('file_sync') if isinstance(existing_workflow.get('file_sync'), dict) else {}
    payload = workflow_data.get('file_sync') if isinstance(workflow_data.get('file_sync'), dict) else existing_config
    payload = payload if isinstance(payload, dict) else {}

    enabled = _normalize_bool(payload.get('enabled', existing_config.get('enabled', False)), default=False)
    wait_mode = _normalize_text(payload.get('wait_mode', existing_config.get('wait_mode', 'complete')), 'File Sync wait mode').lower() or 'complete'
    if wait_mode not in WORKFLOW_FILE_SYNC_WAIT_MODES:
        raise WorkflowPublicValidationError('File Sync wait mode must be complete or queued.')

    continue_mode = _normalize_text(payload.get('continue_mode', existing_config.get('continue_mode', 'always')), 'File Sync continue mode').lower() or 'always'
    if continue_mode not in WORKFLOW_FILE_SYNC_CONTINUE_MODES:
        raise WorkflowPublicValidationError('File Sync continue mode must be always or changed.')
    if wait_mode == 'queued' and continue_mode == 'changed':
        raise WorkflowPublicValidationError(
            'To continue only when changes are found, File Sync must wait for the sync to complete.'
        )

    use_changed_documents = _normalize_bool(
        payload.get('use_changed_documents', existing_config.get('use_changed_documents', True)),
        default=True,
    )

    raw_sources = payload.get('sources') if isinstance(payload.get('sources'), list) else []
    normalized_sources = []
    seen_source_keys = set()
    for raw_source in raw_sources[:WORKFLOW_FILE_SYNC_MAX_SOURCES]:
        if not isinstance(raw_source, dict):
            continue

        scope_type = _normalize_text(raw_source.get('scope_type'), 'File Sync scope').lower()
        source_id = _normalize_text(raw_source.get('source_id') or raw_source.get('id'), 'File Sync source id')
        scope_id = _normalize_text(raw_source.get('scope_id'), 'File Sync scope id')
        if scope_type == FILE_SYNC_SCOPE_PERSONAL:
            scope_id = user_id
        if scope_type not in {FILE_SYNC_SCOPE_PERSONAL, FILE_SYNC_SCOPE_GROUP, FILE_SYNC_SCOPE_PUBLIC} or not source_id:
            continue

        source_key = f'{scope_type}:{scope_id}:{source_id}'
        if source_key in seen_source_keys:
            continue

        try:
            source = get_authorized_sync_source(scope_type, source_id, user_id, scope_id=scope_id)
        except LookupError as exc:
            # A PermissionError still propagates as a 403; only a deleted source becomes this 400.
            raise WorkflowSourceUnavailableError() from exc
        sanitized_source = (sanitize_source or sanitize_file_sync_source)(source)
        normalized_sources.append({
            'scope_type': scope_type,
            'scope_id': scope_id,
            'source_id': source_id,
            'name': sanitized_source.get('name') or source_id,
            'source_type': sanitized_source.get('source_type') or '',
        })
        seen_source_keys.add(source_key)

    if enabled and not normalized_sources:
        raise WorkflowPublicValidationError('Select at least one File Sync source for this workflow.')

    return {
        'enabled': enabled,
        'wait_mode': wait_mode,
        'continue_mode': continue_mode,
        'use_changed_documents': use_changed_documents,
        'sources': normalized_sources,
    }


def _build_schedule_delta(schedule_payload):
    unit = schedule_payload.get('unit')
    value = schedule_payload.get('value')
    if unit == 'seconds':
        return timedelta(seconds=value)
    if unit == 'minutes':
        return timedelta(minutes=value)
    return timedelta(hours=value)


def _build_selectable_agents(user_id, settings, requested_agent=None):
    requested_agent = requested_agent if isinstance(requested_agent, dict) else {}
    candidates = []

    for agent in get_personal_agents(user_id):
        candidate = dict(agent)
        candidate['is_global'] = False
        candidate['is_group'] = False
        candidates.append(candidate)

    merge_global = (
        settings.get('per_user_semantic_kernel', False)
        and settings.get('merge_global_semantic_kernel_with_workspace', False)
    )
    if merge_global or requested_agent.get('is_global'):
        for agent in get_global_agents():
            candidate = dict(agent)
            candidate['is_global'] = True
            candidate['is_group'] = False
            candidates.append(candidate)

    return candidates


def _find_matching_agent(candidates, requested_agent):
    if not isinstance(requested_agent, dict):
        return None

    requested_id = str(requested_agent.get('id') or '').strip()
    requested_name = str(requested_agent.get('name') or '').strip()
    requested_is_global = bool(requested_agent.get('is_global', False))

    def scope_matches(candidate):
        return bool(candidate.get('is_global', False)) == requested_is_global

    if requested_id:
        for candidate in candidates:
            if str(candidate.get('id') or '').strip() == requested_id and scope_matches(candidate):
                return candidate

    if requested_name:
        for candidate in candidates:
            if str(candidate.get('name') or '').strip() == requested_name and scope_matches(candidate):
                return candidate

    return None


def _normalize_selected_agent(user_id, settings, requested_agent, strict_permissions=False):
    candidates = _build_selectable_agents(
        user_id,
        settings,
        requested_agent=None if strict_permissions else requested_agent,
    )
    if strict_permissions:
        candidates = [candidate for candidate in candidates if candidate.get('is_enabled', True)]
    matched_agent = _find_matching_agent(candidates, requested_agent)
    if not matched_agent:
        raise ValueError('Select a valid personal or merged global agent.')

    return {
        'id': str(matched_agent.get('id') or '').strip(),
        'name': str(matched_agent.get('name') or '').strip(),
        'display_name': str(matched_agent.get('display_name') or matched_agent.get('name') or '').strip(),
        'description': str(matched_agent.get('description') or '').strip(),
        'is_global': bool(matched_agent.get('is_global', False)),
        'is_group': False,
    }


def resolve_personal_workflow_agent_type(user_id, requested_agent, settings):
    """Return the ``agent_type`` of the enabled agent a task runner selects, ``'local'`` by default.

    The same candidates a strict task-runner save accepts. Raises ``ValueError`` when no enabled
    personal or merged global agent matches.
    """
    candidates = [
        candidate for candidate in _build_selectable_agents(user_id, settings, requested_agent=None)
        if candidate.get('is_enabled', True)
    ]
    matched_agent = _find_matching_agent(candidates, requested_agent)
    if not matched_agent:
        raise ValueError('Select a valid personal or merged global agent.')
    return str(matched_agent.get('agent_type') or 'local')


def _build_default_model_summary(settings):
    default_selection = settings.get('default_model_selection', {}) if isinstance(settings, dict) else {}
    endpoint_id = str(default_selection.get('endpoint_id') or '').strip()
    model_id = str(default_selection.get('model_id') or '').strip()
    provider = str(default_selection.get('provider') or '').strip().lower()

    if endpoint_id or model_id:
        selection, error = resolve_capability_model_selection(
            default_selection, settings.get('model_endpoints') or [], 'chat',
        )
        valid = bool(selection.get('endpoint_id') and selection.get('model_id'))
        return {
            'mode': 'default_selection',
            'valid': valid,
            'endpoint_id': endpoint_id,
            'model_id': model_id,
            'provider': selection.get('provider') or provider,
            'scope': 'global',
            'scope_type': 'global',
            'scope_id': 'global',
            'label': 'Default app model selection' if valid else error or 'Default app model is unavailable',
        }

    selected_models = (settings.get('gpt_model') or {}).get('selected') or []
    default_model = selected_models[0] if selected_models else {}
    default_label = (
        default_model.get('displayName')
        or default_model.get('deploymentName')
        or default_model.get('modelName')
        or 'Default app model'
    )

    return {
        'mode': 'legacy_default',
        'valid': bool(
            settings.get('enable_gpt_apim', False)
            or settings.get('azure_openai_gpt_endpoint')
            or first_if_comma(settings.get('azure_openai_gpt_deployment'))
        ),
        'endpoint_id': '',
        'model_id': '',
        'provider': 'aoai',
        'label': default_label,
    }


def _build_model_endpoint_candidates(user_id, settings, user_settings_reader=None):
    candidates = []
    user_settings = (user_settings_reader or get_user_settings)(user_id)

    if settings.get('allow_user_custom_endpoints', False):
        personal_endpoints, _ = normalize_model_endpoints(
            user_settings.get('settings', {}).get('personal_model_endpoints', []) or []
        )
        for endpoint in personal_endpoints:
            candidate = dict(endpoint)
            candidate['scope'] = 'user'
            candidate['scope_id'] = user_id
            candidates.append(candidate)

    global_endpoints, _ = normalize_model_endpoints(settings.get('model_endpoints', []) or [])
    for endpoint in global_endpoints:
        candidate = dict(endpoint)
        candidate['scope'] = 'global'
        candidate['scope_id'] = 'global'
        candidates.append(candidate)

    return candidates


def _summarize_model_binding(
    candidates, endpoint_id, model_id, scope_type='', scope_id=''
):
    endpoint_id = str(endpoint_id or '').strip()
    model_id = str(model_id or '').strip()
    if not endpoint_id and not model_id:
        return None
    if not endpoint_id or not model_id:
        raise ValueError('Select both an endpoint and model, or choose the default app model.')

    matching_endpoints = [
        candidate for candidate in candidates
        if candidate.get('id') == endpoint_id
        and (not scope_type or candidate.get('scope') == scope_type)
        and (not scope_id or candidate.get('scope_id') == scope_id)
    ]
    if len(matching_endpoints) > 1:
        raise ValueError('The selected model endpoint scope is required.')
    if not matching_endpoints:
        raise ValueError('The selected model endpoint is no longer available.')
    endpoint_cfg = matching_endpoints[0]
    if not endpoint_cfg.get('enabled', True):
        raise ValueError('The selected model endpoint is disabled.')

    model_cfg = next(
        (model for model in endpoint_cfg.get('models', []) if model.get('id') == model_id),
        None,
    )
    if not model_cfg:
        raise ValueError('The selected model is no longer available on that endpoint.')
    if not model_cfg.get('enabled', True):
        raise ValueError('The selected model is disabled.')
    require_model_capability(model_cfg, provider=endpoint_cfg.get('provider') or 'aoai')

    endpoint_name = endpoint_cfg.get('name') or endpoint_id
    model_name = (
        model_cfg.get('displayName')
        or model_cfg.get('deploymentName')
        or model_cfg.get('modelName')
        or model_id
    )
    provider = str(endpoint_cfg.get('provider') or '').strip().lower()
    scope = str(endpoint_cfg.get('scope') or 'global').strip().lower()
    scope_id = str(endpoint_cfg.get('scope_id') or '').strip()
    if not scope_id and scope == 'global':
        scope_id = 'global'
    scope_prefix = 'Workspace' if scope == 'user' else 'Global'

    return {
        'mode': 'custom',
        'valid': True,
        'endpoint_id': endpoint_id,
        'model_id': model_id,
        'provider': provider,
        'scope': scope,
        'scope_type': scope,
        'scope_id': scope_id,
        'label': f'{scope_prefix}: {endpoint_name} / {model_name}',
    }


def normalize_personal_workflow_task_runner(user_id, requested_runner, settings=None, user_settings_reader=None):
    """Resolve a task runner against the user's currently authorized options."""
    requested_runner = requested_runner if isinstance(requested_runner, dict) else {}
    runner_type = _normalize_text(requested_runner.get('type') or 'inherit', 'Task runner type').lower()
    if runner_type not in WORKFLOW_TASK_RUNNER_TYPES:
        raise ValueError('Task runner type must be inherit, model, or agent.')
    if runner_type == 'inherit':
        return {'type': 'inherit'}

    settings = settings or get_settings()
    if runner_type == 'agent':
        if not settings.get('enable_semantic_kernel', False):
            raise ValueError('Agents must be enabled before selecting a task agent.')
        if not settings.get('allow_user_agents', False):
            raise ValueError('User agents must be enabled before selecting a task agent.')
        selected_agent = _normalize_selected_agent(
            user_id,
            settings,
            requested_runner.get('selected_agent'),
            strict_permissions=True,
        )
        return {
            'type': 'agent',
            'selected_agent': selected_agent,
        }

    model_endpoint_id = _normalize_text(requested_runner.get('model_endpoint_id'), 'Task model endpoint')
    model_id = _normalize_text(requested_runner.get('model_id'), 'Task model')
    reader_options = {'user_settings_reader': user_settings_reader} if user_settings_reader is not None else {}
    requested_binding = (
        requested_runner.get('model_binding_summary')
        if isinstance(requested_runner.get('model_binding_summary'), dict)
        else {}
    )
    model_binding_summary = _summarize_model_binding(
        _build_model_endpoint_candidates(user_id, settings, **reader_options),
        model_endpoint_id,
        model_id,
        str(requested_runner.get('model_scope_type') or requested_binding.get('scope_type') or requested_binding.get('scope') or '').strip(),
        str(requested_runner.get('model_scope_id') or requested_binding.get('scope_id') or '').strip(),
    )
    if not model_binding_summary:
        raise ValueError('Select a model endpoint and model for the task override.')
    return {
        'type': 'model',
        'model_endpoint_id': model_endpoint_id,
        'model_id': model_id,
        'model_scope_type': model_binding_summary.get('scope_type') or '',
        'model_scope_id': model_binding_summary.get('scope_id') or '',
        'model_provider': str(model_binding_summary.get('provider') or '').strip().lower(),
        'model_binding_summary': model_binding_summary,
    }


def compute_next_run_at(workflow, from_time=None):
    """Return the next scheduled run timestamp for a scheduled workflow."""
    workflow = workflow if isinstance(workflow, dict) else {}
    if workflow.get('trigger_type') not in {'interval', 'file_sync'} or not workflow.get('is_enabled', False):
        return None

    schedule = workflow.get('schedule') if isinstance(workflow.get('schedule'), dict) else {}
    if not schedule:
        return None

    reference_time = from_time or _utc_now()
    if isinstance(reference_time, str):
        reference_time = datetime.fromisoformat(reference_time)
    if reference_time.tzinfo is None:
        reference_time = reference_time.replace(tzinfo=timezone.utc)

    if is_calendar_workflow_schedule(schedule):
        try:
            return next_workflow_schedule_run(schedule, reference_time)
        except (ValueError, OverflowError, LookupError) as exc:
            # A stored calendar schedule that no longer validates stays unscheduled rather than
            # running at a guessed time; saving the workflow again reports what to fix.
            log_event(
                '[Workflows] Calendar schedule could not compute a next run.',
                extra={
                    'workflow_id': str(workflow.get('id') or ''),
                    'error_type': type(exc).__name__,
                },
                level=logging.WARNING,
            )
            return None

    return (reference_time + _build_schedule_delta(schedule)).isoformat()


def get_personal_workflows(user_id):
    """Fetch all workflows for a user."""
    try:
        items = list(cosmos_personal_workflows_container.query_items(
            query='SELECT * FROM c WHERE c.user_id = @user_id',
            parameters=[{'name': '@user_id', 'value': user_id}],
            partition_key=user_id,
        ))
        cleaned = [workflow_definition_for_editor(_strip_cosmos_metadata(item)) for item in items]
        cleaned.sort(key=lambda item: item.get('updated_at') or item.get('created_at') or '', reverse=True)
        return cleaned
    except exceptions.CosmosResourceNotFoundError:
        return []
    except Exception as exc:
        log_event(
            "[WORKFLOW_STORE] Error fetching workflows for user",
            extra={"error": str(exc), 'user_id': user_id},
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        return []


def get_personal_workflow(user_id, workflow_id):
    """Fetch a specific personal workflow."""
    try:
        workflow = cosmos_personal_workflows_container.read_item(item=workflow_id, partition_key=user_id)
        return workflow_definition_for_editor(_strip_cosmos_metadata(workflow))
    except exceptions.CosmosResourceNotFoundError:
        return None
    except Exception as exc:
        log_event(
            "[WORKFLOW_STORE] Error fetching workflow",
            extra={"error": str(exc), 'user_id': user_id, 'workflow_id': workflow_id},
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        return None


def get_due_personal_workflows(limit=20):
    """Return scheduled workflows whose next run timestamp is due."""
    now_iso = _utc_now_iso()
    try:
        items = list(cosmos_personal_workflows_container.query_items(
            query=(
                'SELECT * FROM c '
                'WHERE ARRAY_CONTAINS(@trigger_types, c.trigger_type) '
                'AND c.is_enabled = true '
                'AND IS_DEFINED(c.next_run_at) '
                'AND c.next_run_at != null '
                'AND c.next_run_at <= @now_iso'
            ),
            parameters=[
                {'name': '@trigger_types', 'value': ['interval', 'file_sync']},
                {'name': '@now_iso', 'value': now_iso},
            ],
            enable_cross_partition_query=True,
        ))
        cleaned = [_strip_cosmos_metadata(item) for item in items]
        cleaned.sort(key=lambda item: item.get('next_run_at') or '')
        return cleaned[:limit]
    except Exception as exc:
        log_event(
            f'[WORKFLOW_STORE] Error fetching due workflows: {exc}',
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        return []


def build_personal_workflow_document(user_id, workflow_data, actor_user_id=None, *, settings=None, workflow_id=None,
                                     origin=None, user_settings_reader=None, resolve_document=None,
                                     sanitize_source=None, one_time=False, plan_replay_task=None, revision=None):
    """Normalize and authorize a personal workflow exactly as saving it would, without writing.

    ``revision`` (from 1.0.326) belongs only to the chat revise path: ``{'proposal_id', 'revised_at'}``
    of the revision proposal the user applied to a workflow chat created. The origin then records
    it and keeps ``edited`` as stored, instead of marking the change as an editor edit.

    Returns ``(workflow, existing_workflow)``: the document a save persists and the stored workflow
    it replaces, or ``None`` for a new one. The build reads what authorization needs and writes
    nothing: no workflow record, no conversation, no notification. It needs no request context.

    A write-free caller, such as a dry run on an executor thread, passes ``settings`` and the
    read-only seams: ``user_settings_reader`` (settings lookups can repair the settings document),
    ``resolve_document`` for shared references and ``sanitize_source`` for File Sync sources (the
    full sanitizer resolves workspace identities, which can read Key Vault). A save passes none of
    them, so it performs the same reads, in the same order, as it always has.

    ``workflow_id`` and ``origin`` belong to a server create path: the workflow is new, takes that
    id, records where it came from and must meet the schedule minimum for workflows created from
    chat. No save payload can set either. Only the hand-off create path passes ``one_time=True``.
    """
    workflow_data = workflow_data if isinstance(workflow_data, dict) else {}
    settings_options = {'settings': settings} if settings is not None else {}
    reader_options = {'user_settings_reader': user_settings_reader} if user_settings_reader is not None else {}
    settings = get_settings() if settings is None else settings
    now_iso = _utc_now_iso()
    modifying_user_id = actor_user_id or user_id

    if workflow_id is not None:
        if str(workflow_data.get('id') or '').strip():
            raise ValueError('A workflow created by the server cannot name its own id.')
        try:
            workflow_id = str(uuid.UUID(str(workflow_id)))
        except ValueError as exc:
            raise ValueError('A server-created workflow id must be a UUID.') from exc
        existing_workflow = None
    else:
        workflow_id = str(workflow_data.get('id') or '').strip()
        existing_workflow = get_personal_workflow(user_id, workflow_id) if workflow_id else None
        refuse_save_of_deleted_workflow(cosmos_personal_workflows_container, user_id, workflow_data, existing_workflow)

    incoming_tasks = workflow_data.get('tasks') if isinstance(workflow_data.get('tasks'), list) else []
    existing_plan_replay_task = next((
        task for task in (existing_workflow or {}).get('tasks') or []
        if isinstance(task, dict) and task.get('type') == 'plan_replay' and isinstance(task.get('plan_replay'), dict)
    ), None)
    incoming_replay_task = any(
        isinstance(task, dict) and task.get('type') == 'plan_replay'
        for task in incoming_tasks
    )
    has_replay_payload = (
        plan_replay_task is not None
        or existing_plan_replay_task is not None
        or workflow_data.get('plan_replay') is not None
        or incoming_replay_task
    )
    attach_plan_replay = None
    if has_replay_payload:
        # Plan replay is a server-owned task envelope; only a workflow with one loads its contract.
        from functions_workflow_plan_replay_contract import (
            PlanReplaySaveError,
            attach_plan_replay,
            normalize_plan_replay_update,
        )

        if plan_replay_task is not None and existing_workflow is not None:
            raise PlanReplaySaveError('plan_replay_read_only')
        if existing_plan_replay_task:
            workflow_data = normalize_plan_replay_update(existing_workflow, workflow_data)
        elif plan_replay_task is None:
            raise PlanReplaySaveError('plan_replay_read_only')

    workflow_name = _normalize_text(workflow_data.get('name'), 'Workflow name', required=True)
    description = _normalize_text(workflow_data.get('description'), 'Description')
    file_sync = _normalize_file_sync_config(
        user_id,
        workflow_data,
        existing_workflow=existing_workflow,
        **({'sanitize_source': sanitize_source} if sanitize_source is not None else {}),
    )
    allow_empty_file_sync_targets = bool(file_sync.get('enabled') and file_sync.get('use_changed_documents'))
    document_action = _normalize_document_action_config(
        workflow_data,
        existing_workflow=existing_workflow,
        allow_empty_file_sync_targets=allow_empty_file_sync_targets,
        **settings_options,
    )
    tasks = _normalize_workflow_tasks(
        workflow_data,
        existing_workflow=existing_workflow,
        task_runner_normalizer=lambda runner: normalize_personal_workflow_task_runner(
            user_id,
            runner,
            settings=settings,
            **reader_options,
        ),
        max_tasks=get_workflow_max_tasks(settings),
        task_document_action_normalizer=lambda action_payload: _normalize_task_document_action_config(
            action_payload,
            allow_empty_file_sync_targets=allow_empty_file_sync_targets,
            settings=settings,
            allow_current_item=workflow_data.get('definition_version') == 3,
        ),
        default_document_action=document_action,
    )
    if plan_replay_task is not None:
        tasks = [attach_plan_replay(tasks[0], plan_replay_task)]
    elif existing_plan_replay_task:
        tasks = [attach_plan_replay(tasks[0], existing_plan_replay_task['plan_replay'])]
    definition_fields = normalize_workflow_definition(
        workflow_data, existing_workflow, tasks, user_id=user_id, settings=settings,
        new_defaults=origin is None and not has_replay_payload,
    )
    tasks = definition_fields['tasks']
    reference_options = {'resolve_document': resolve_document} if resolve_document is not None else {}
    for reference in definition_fields.get('reference_inputs', []):
        authorize_workflow_reference(
            {'user_id': user_id}, reference, actor_user_id=modifying_user_id, **reference_options,
        )
    task_prompt = _normalize_text(
        workflow_data.get('task_prompt') or (
            workflow_name if definition_fields['definition_version'] == 3
            else tasks[0].get('instructions') if tasks else ''
        ),
        'Task prompt',
        required=True,
    )
    runner_type = _normalize_text(workflow_data.get('runner_type'), 'Runner type', required=True).lower()
    if runner_type not in WORKFLOW_RUNNER_TYPES:
        raise ValueError('Runner type must be agent or model.')

    trigger_type = _normalize_text(workflow_data.get('trigger_type'), 'Trigger type').lower()
    if not trigger_type:
        raise WorkflowPublicValidationError('Trigger type is required.')
    if trigger_type not in WORKFLOW_TRIGGER_TYPES:
        raise WorkflowPublicValidationError('Trigger type must be manual, interval or file_sync.')

    is_enabled = bool(workflow_data.get('is_enabled', existing_workflow.get('is_enabled', True) if existing_workflow else True))
    url_access_enabled = _normalize_bool(
        workflow_data.get(
            'url_access_enabled',
            existing_workflow.get('url_access_enabled', False) if existing_workflow else False,
        ),
        default=False,
    )
    if url_access_enabled:
        url_access_authorized = _normalize_bool(
            workflow_data.get(
                'url_access_authorized',
                existing_workflow.get('url_access_authorized', False) if existing_workflow else False,
            ),
            default=False,
        )
    else:
        # A task that reads linked pages needs the grant without the workflow-wide switch (from
        # 1.0.326). Callers write it from the saving user's roles and drop any a client sent. The
        # stored grant is never inherited here, so it does not outlive the role.
        url_access_authorized = (
            workflow_data.get('url_access_authorized') is True
            and workflow_requires_capability(definition_fields, 'url_fetch')
        )
    alert_settings = normalize_workflow_alert_settings(
        workflow_data,
        existing_workflow=existing_workflow,
        task_ids=[task.get('id') for task in tasks],
        workflow_scope='personal',
    )
    alert_priority = alert_settings['alert_priority']
    error_handling = _normalize_workflow_error_handling(workflow_data, existing_workflow=existing_workflow)
    default_chat_capabilities_enabled = (
        (existing_workflow or {}).get('chat_capabilities_enabled', False)
        if existing_workflow
        else True
    )
    chat_capabilities_enabled = _normalize_bool(
        workflow_data.get('chat_capabilities_enabled', default_chat_capabilities_enabled),
        default=default_chat_capabilities_enabled,
    )
    if trigger_type == 'file_sync':
        if not file_sync.get('enabled'):
            raise WorkflowPublicValidationError('Monitor File Sync Changes workflows require File Sync before run.')
        if file_sync.get('wait_mode') != 'complete':
            raise WorkflowPublicValidationError('Monitor File Sync Changes workflows must wait for sync completion.')
        if file_sync.get('continue_mode') != 'changed':
            raise WorkflowPublicValidationError(
                'Monitor File Sync Changes workflows must continue only when changes are found.'
            )
    analyze = build_analyze_config(document_action)
    selected_agent = {}
    model_binding_summary = None
    model_endpoint_id = ''
    model_id = ''
    model_provider = ''

    if runner_type == 'agent':
        if not settings.get('enable_semantic_kernel', False):
            raise ValueError('Agents must be enabled before creating agent-based workflows.')
        if not settings.get('allow_user_agents', False):
            raise ValueError('User agents must be enabled before creating agent-based workflows.')
        selected_agent = _normalize_selected_agent(user_id, settings, workflow_data.get('selected_agent'))
    else:
        model_candidates = _build_model_endpoint_candidates(user_id, settings, **reader_options)
        model_endpoint_id = _normalize_text(workflow_data.get('model_endpoint_id'), 'Model endpoint')
        model_id = _normalize_text(workflow_data.get('model_id'), 'Model')
        if model_endpoint_id or model_id:
            model_binding_summary = _summarize_model_binding(
                model_candidates,
                model_endpoint_id,
                model_id,
                str(workflow_data.get('model_scope_type') or '').strip(),
                str(workflow_data.get('model_scope_id') or '').strip(),
            )
            model_provider = str(model_binding_summary.get('provider') or '').strip().lower()
        else:
            model_binding_summary = _build_default_model_summary(settings)
            model_provider = str(model_binding_summary.get('provider') or '').strip().lower()

    schedule = {}
    if trigger_type in {'interval', 'file_sync'}:
        schedule = _normalize_schedule(
            workflow_data.get('schedule'),
            existing_workflow=existing_workflow,
            settings=settings,
        )

    workflow = {
        'id': workflow_id or str(uuid.uuid4()),
        'user_id': user_id,
        'name': workflow_name,
        'description': description,
        'task_prompt': task_prompt,
        'tasks': tasks,
        'error_handling': error_handling,
        'runner_type': runner_type,
        'chat_capabilities_enabled': chat_capabilities_enabled,
        'trigger_type': trigger_type,
        'is_enabled': is_enabled,
        'url_access_enabled': url_access_enabled,
        'url_access_authorized': url_access_authorized,
        'url_access_authorized_by': _normalize_text(
            workflow_data.get('url_access_authorized_by') or (existing_workflow or {}).get('url_access_authorized_by'),
            'URL Access authorized by',
        ) if url_access_authorized else '',
        'url_access_authorized_at': _normalize_text(
            workflow_data.get('url_access_authorized_at') or (existing_workflow or {}).get('url_access_authorized_at'),
            'URL Access authorized at',
        ) if url_access_authorized else '',
        'alert_priority': alert_priority,
        'alert_mode': alert_settings['alert_mode'],
        'alert_rules': alert_settings['alert_rules'],
        'alert_evaluation': alert_settings['alert_evaluation'],
        'schedule': schedule,
        'document_action': document_action,
        'analyze': analyze,
        'file_sync': file_sync,
        'selected_agent': selected_agent,
        'model_endpoint_id': model_endpoint_id,
        'model_id': model_id,
        'model_scope_type': str((model_binding_summary or {}).get('scope_type') or '').strip(),
        'model_scope_id': str((model_binding_summary or {}).get('scope_id') or '').strip(),
        'model_provider': model_provider,
        'model_binding_summary': model_binding_summary,
        'conversation_id': _normalize_personal_workflow_conversation_id(
            user_id,
            workflow_data,
            existing_workflow=existing_workflow,
        ),
        'created_at': (existing_workflow or {}).get('created_at') or now_iso,
        'created_by': (existing_workflow or {}).get('created_by') or user_id,
        'modified_at': now_iso,
        'modified_by': modifying_user_id,
        'updated_at': now_iso,
        'status': (existing_workflow or {}).get('status') or 'idle',
        'last_run_started_at': (existing_workflow or {}).get('last_run_started_at'),
        'last_run_at': (existing_workflow or {}).get('last_run_at'),
        'last_run_status': (existing_workflow or {}).get('last_run_status'),
        'last_run_error': (existing_workflow or {}).get('last_run_error', ''),
        'last_run_response_preview': (existing_workflow or {}).get('last_run_response_preview', ''),
        'last_run_trigger_source': (existing_workflow or {}).get('last_run_trigger_source', ''),
        'run_count': int((existing_workflow or {}).get('run_count') or 0),
        'active_run_id': (existing_workflow or {}).get('active_run_id', ''),
        'cancellation_requested_at': (existing_workflow or {}).get('cancellation_requested_at'),
        'cancellation_requested_by': (existing_workflow or {}).get('cancellation_requested_by', ''),
    }

    if trigger_type in {'interval', 'file_sync'} and is_enabled:
        schedule_changed = (
            not existing_workflow
            or existing_workflow.get('trigger_type') != trigger_type
            or not existing_workflow.get('is_enabled', False)
            or existing_workflow.get('schedule') != schedule
        )
        workflow['next_run_at'] = (existing_workflow or {}).get('next_run_at')
        if schedule_changed or not workflow.get('next_run_at'):
            workflow['next_run_at'] = compute_next_run_at(workflow)
    else:
        workflow['next_run_at'] = None

    workflow.update(definition_fields)
    if 'deep_research_authorized' in workflow_data or 'deep_research_authorized' in (existing_workflow or {}):
        workflow['deep_research_authorized'] = _normalize_bool(
            workflow_data.get('deep_research_authorized', (existing_workflow or {}).get('deep_research_authorized', False)),
        )
        for field in ('deep_research_authorized_by', 'deep_research_authorized_at'):
            workflow[field] = _normalize_text(
                workflow_data.get(field, (existing_workflow or {}).get(field)), 'Deep research authorization',
            ) if workflow['deep_research_authorized'] else ''
    normalize_workflow_run_as(workflow, workflow_data, existing_workflow)
    if tagging_tasks(workflow):
        # Loads the document services, which no other workflow needs to be saved.
        from functions_workflow_tagging_access import check_tagging_workflow

        try:
            check_tagging_workflow(workflow, actor_user_id=modifying_user_id, existing_workflow=existing_workflow)
        except TaggingContractError as error:
            raise WorkflowPublicValidationError(error.public_message) from error
    if workflow.get('definition_version') == 3:
        from functions_workflow_loop_runners import validate_workflow_loop_runners

        validate_workflow_loop_runners(workflow, actor_user_id=modifying_user_id, settings=settings)
    if revision is not None:
        if origin is not None or not existing_workflow:
            raise ValueError('Only a stored workflow can take a chat revision.')
        apply_workflow_revision_origin(workflow, existing_workflow, revision)
    elif origin is not None or (existing_workflow or {}).get('origin'):
        apply_workflow_origin(workflow, existing_workflow, origin, one_time=one_time)
    return workflow, existing_workflow


def save_personal_workflow(user_id, workflow_data, actor_user_id=None):
    """Create or update a personal workflow."""
    workflow, existing_workflow = build_personal_workflow_document(user_id, workflow_data, actor_user_id)
    result = save_workflow_definition_record(
        cosmos_personal_workflows_container, user_id, workflow, existing_workflow,
    )
    cleaned_result = _strip_cosmos_metadata(result)
    debug_print(f"[WORKFLOW_STORE] Saved workflow {cleaned_result.get('id')} for user {user_id}")
    return cleaned_result


def revise_personal_workflow(user_id, workflow_data, *, revision, actor_user_id=None, settings=None,
                             user_settings_reader=None, resolve_document=None, sanitize_source=None):
    """Save a chat revision of a workflow chat created (from 1.0.326).

    ``workflow_data`` names the stored workflow and the ``definition_revision`` it was built
    from, so the save refuses a workflow that changed, was deleted or has an active run, exactly
    as an editor save does. The origin records ``revision`` and keeps ``edited`` as stored.
    """
    workflow, existing_workflow = build_personal_workflow_document(
        user_id, workflow_data, actor_user_id, settings=settings, user_settings_reader=user_settings_reader,
        resolve_document=resolve_document, sanitize_source=sanitize_source, revision=revision,
    )
    result = save_workflow_definition_record(
        cosmos_personal_workflows_container, user_id, workflow, existing_workflow,
    )
    return _strip_cosmos_metadata(result)


def create_personal_workflow_if_absent(user_id, workflow_data, *, workflow_id, origin, actor_user_id=None,
                                       settings=None, user_settings_reader=None, resolve_document=None,
                                       sanitize_source=None, one_time=False, plan_replay_task=None):
    """Create a personal workflow under a server-chosen id and origin, at most once.

    Chat orchestration derives ``workflow_id`` from the proposal the user accepted, so accepting the
    same proposal again returns the workflow the first accept created. Returns ``(workflow,
    created)``. A different workflow already stored under that id, or one being deleted, is a
    conflict. The read-only seams are those ``build_personal_workflow_document`` accepts. Like
    ``save_personal_workflow``, it trusts the payload's URL Access authorization fields, so callers
    prepare them as the save route does. Only the hand-off create passes ``one_time=True``, and a
    one-time record is adopted only by a one-time create.
    """
    proposal_id = str((origin or {}).get('proposal_id') or '').strip() if isinstance(origin, dict) else ''
    try:
        workflow_id = str(uuid.UUID(str(workflow_id)))
    except ValueError as exc:
        raise ValueError('A server-created workflow id must be a UUID.') from exc

    existing = get_personal_workflow(user_id, workflow_id)
    if existing:
        return existing_server_created_workflow(existing, proposal_id, one_time=one_time), False
    workflow, _existing = build_personal_workflow_document(
        user_id, {} if workflow_data is None else workflow_data, actor_user_id,
        settings=settings, workflow_id=workflow_id, origin=origin,
        user_settings_reader=user_settings_reader, resolve_document=resolve_document,
        sanitize_source=sanitize_source, one_time=one_time, plan_replay_task=plan_replay_task,
    )
    record, created = create_workflow_definition_record_if_absent(
        cosmos_personal_workflows_container, user_id, workflow,
    )
    record = _strip_cosmos_metadata(record)
    if not created:
        return existing_server_created_workflow(record, proposal_id, one_time=one_time), False
    debug_print(f"[WORKFLOW_STORE] Created workflow {record.get('id')} for user {user_id}")
    return record, True


def count_personal_orchestration_workflows(user_id, source='orchestration'):
    """Count a user's personal workflows that chat orchestration created, for its per-user cap.

    A workflow being deleted no longer counts, and neither does a one-time hand-off workflow, which
    has its own rolling daily limit. A failed count raises, so a caller enforcing the cap fails
    closed rather than treating an unknown count as zero.
    """
    try:
        results = list(cosmos_personal_workflows_container.query_items(
            query=(
                'SELECT VALUE COUNT(1) FROM c '
                'WHERE c.user_id = @user_id AND c.origin.source = @source '
                'AND (NOT IS_DEFINED(c.deleting) OR c.deleting != true) '
                'AND (NOT IS_DEFINED(c.origin.one_time) OR c.origin.one_time != true)'
            ),
            parameters=[
                {'name': '@user_id', 'value': user_id},
                {'name': '@source', 'value': source},
            ],
            partition_key=user_id,
        ))
    except Exception as exc:
        log_event(
            f'[WORKFLOW_STORE] Error counting orchestration workflows: {exc}',
            extra={'user_id': user_id},
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        raise
    return int(results[0]) if results else 0


def count_personal_handoff_workflows_since(user_id, since_iso, source='orchestration'):
    """Count a user's one-time hand-off workflows created at or after ``since_iso``.

    For the rolling daily hand-off limit. ``since_iso`` is a UTC ISO 8601 timestamp in the format
    the store writes ``created_at`` in, so the strings compare in time order. A workflow being
    deleted still counts until it is gone. A failed count raises, so the limit fails closed.
    """
    try:
        results = list(cosmos_personal_workflows_container.query_items(
            query=(
                'SELECT VALUE COUNT(1) FROM c '
                'WHERE c.user_id = @user_id AND c.origin.source = @source '
                'AND c.origin.one_time = true AND c.created_at >= @since'
            ),
            parameters=[
                {'name': '@user_id', 'value': user_id},
                {'name': '@source', 'value': source},
                {'name': '@since', 'value': since_iso},
            ],
            partition_key=user_id,
        ))
    except Exception:
        log_event(
            '[WORKFLOW_STORE] Error counting hand-off workflows.',
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        raise
    return int(results[0]) if results else 0


def update_personal_workflow_runtime_fields(user_id, workflow_id, updates):
    """Apply runtime fields such as status and last-run metadata."""
    updates = updates if isinstance(updates, dict) else {}
    result = update_workflow_runtime_record(
        cosmos_personal_workflows_container, user_id, workflow_id, updates, _utc_now_iso(),
    )
    return _strip_cosmos_metadata(result)


def list_personal_workflow_runs(user_id, workflow_id, limit=25):
    """List recent workflow runs for a workflow."""
    try:
        items = list(cosmos_personal_workflow_runs_container.query_items(
            query=(
                'SELECT * FROM c '
                'WHERE c.user_id = @user_id AND c.workflow_id = @workflow_id '
                'ORDER BY c.started_at DESC'
            ),
            parameters=[
                {'name': '@user_id', 'value': user_id},
                {'name': '@workflow_id', 'value': workflow_id},
            ],
            partition_key=user_id,
        ))
        return [_strip_cosmos_metadata(item) for item in items[:limit]]
    except Exception as exc:
        log_event(
            "[WORKFLOW_STORE] Error fetching workflow runs",
            extra={"error": str(exc), 'user_id': user_id, 'workflow_id': workflow_id},
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        return []


def get_personal_workflow_run(user_id, run_id):
    """Fetch a workflow run record by id."""
    try:
        item = cosmos_personal_workflow_runs_container.read_item(item=run_id, partition_key=user_id)
        return _strip_cosmos_metadata(item)
    except exceptions.CosmosResourceNotFoundError:
        return None
    except Exception as exc:
        log_event(
            "[WORKFLOW_STORE] Error fetching workflow run",
            extra={"error": str(exc), 'user_id': user_id, 'run_id': run_id},
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        return None


def get_latest_personal_workflow_run_for_conversation(user_id, conversation_id, workflow_id=None):
    """Return the latest run for a workflow conversation."""
    try:
        query = (
            'SELECT TOP 1 * FROM c '
            'WHERE c.user_id = @user_id AND c.conversation_id = @conversation_id '
        )
        parameters = [
            {'name': '@user_id', 'value': user_id},
            {'name': '@conversation_id', 'value': conversation_id},
        ]

        if str(workflow_id or '').strip():
            query += 'AND c.workflow_id = @workflow_id '
            parameters.append({'name': '@workflow_id', 'value': workflow_id})

        query += 'ORDER BY c.started_at DESC'

        items = list(cosmos_personal_workflow_runs_container.query_items(
            query=query,
            parameters=parameters,
            partition_key=user_id,
        ))
        if not items:
            return None
        return _strip_cosmos_metadata(items[0])
    except Exception as exc:
        log_event(
            "[WORKFLOW_STORE] Error fetching latest run for conversation",
            extra={"error": str(exc), 'user_id': user_id, 'conversation_id': conversation_id, 'workflow_id': workflow_id},
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        return None


def save_personal_workflow_run(user_id, run_record):
    """Create or update a workflow run record."""
    run_record = run_record if isinstance(run_record, dict) else {}
    run_record['user_id'] = user_id
    run_record.setdefault('id', str(uuid.uuid4()))
    if needs_guarded_run_save(run_record):
        return _strip_cosmos_metadata(_save_chat_started_workflow_run(user_id, run_record))
    result = cosmos_personal_workflow_runs_container.upsert_item(body=run_record)
    return _strip_cosmos_metadata(result)


def _save_chat_started_workflow_run(user_id, run_record):
    """Save a run a chat plan started without undoing what another writer stored meanwhile.

    The stored chat delivery record, chat invocation and cancellation request win over this copy,
    and each replace lands only on the stored document it was merged from. A save that cannot be
    guarded falls back to an upsert of the best merge it has, which the delivery's own message id,
    notification key and unread rules keep from posting or announcing a result twice.
    """
    merged = run_record
    for _attempt in range(_GUARDED_RUN_SAVE_ATTEMPTS):
        try:
            stored = cosmos_personal_workflow_runs_container.read_item(
                item=run_record['id'], partition_key=user_id,
            )
        except exceptions.CosmosResourceNotFoundError:
            return cosmos_personal_workflow_runs_container.upsert_item(body=run_record)
        except Exception as exc:
            delivery_log(
                'A chat-started workflow run was saved without its guard.', level=logging.WARNING,
                run_id=run_record.get('id'), reason='read_failed', error_type=type(exc).__name__,
            )
            return cosmos_personal_workflow_runs_container.upsert_item(body=merged)
        merged = merge_stored_run_fields(run_record, stored)
        try:
            return cosmos_personal_workflow_runs_container.replace_item(
                item=run_record['id'], body=merged, etag=stored.get('_etag'),
                match_condition=MatchConditions.IfNotModified,
            )
        except exceptions.CosmosResourceNotFoundError:
            return cosmos_personal_workflow_runs_container.upsert_item(body=merged)
        except exceptions.CosmosHttpResponseError as exc:
            if exc.status_code != 412:
                raise
    delivery_log(
        'A chat-started workflow run was saved without its guard.', level=logging.WARNING,
        run_id=run_record.get('id'), reason='conflicts_exhausted',
    )
    return cosmos_personal_workflow_runs_container.upsert_item(body=merged)


def save_personal_workflow_run_item(user_id, item_record):
    """Create or update a per-item workflow run record."""
    item_record = item_record if isinstance(item_record, dict) else {}
    item_record['user_id'] = user_id
    item_record.setdefault('id', str(uuid.uuid4()))
    result = cosmos_personal_workflow_run_items_container.upsert_item(body=item_record)
    return _strip_cosmos_metadata(result)


def get_personal_workflow_run_item(run_id, item_id):
    """Fetch a workflow run item by id."""
    try:
        item = cosmos_personal_workflow_run_items_container.read_item(item=item_id, partition_key=run_id)
        if not is_public_workflow_run_item(item):
            return None
        return _strip_cosmos_metadata(item)
    except exceptions.CosmosResourceNotFoundError:
        return None
    except Exception as exc:
        log_event(
            "[WORKFLOW_STORE] Error fetching workflow run item",
            extra={"error": str(exc), 'run_id': run_id, 'item_id': item_id},
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        return None


def is_public_workflow_run_item(item):
    """Keep private payloads and writer tokens out of ordinary workflow history."""
    private_types = (
        "workflow_result_chunk", "chat_analysis_result_chunk",
        "orchestration_analysis_result_chunk", "analysis_work_unit_checkpoint",
        "workflow_runtime_control", "workflow_runtime_journal",
    )
    return isinstance(item, dict) and not any(
        item.get(field) in private_types for field in ("type", "item_type")
    )


WORKFLOW_PUBLIC_RUN_ITEMS_FILTER = (
    'AND (NOT IS_DEFINED(c.type) OR c.type NOT IN '
    '("workflow_result_chunk", "chat_analysis_result_chunk", '
    '"orchestration_analysis_result_chunk", "analysis_work_unit_checkpoint", "workflow_runtime_control", "workflow_runtime_journal")) '
    'AND (NOT IS_DEFINED(c.item_type) OR c.item_type NOT IN '
    '("workflow_result_chunk", "chat_analysis_result_chunk", '
    '"orchestration_analysis_result_chunk", "analysis_work_unit_checkpoint", "workflow_runtime_control", "workflow_runtime_journal")) '
)


def list_personal_workflow_run_items(run_id, limit=1000):
    """List per-item workflow run records for a run."""
    try:
        items = list(cosmos_personal_workflow_run_items_container.query_items(
            query=(
                'SELECT * FROM c '
                'WHERE c.run_id = @run_id '
                + WORKFLOW_PUBLIC_RUN_ITEMS_FILTER +
                'ORDER BY c.created_at ASC'
            ),
            parameters=[{'name': '@run_id', 'value': run_id}],
            partition_key=run_id,
        ))
        visible_items = [item for item in items if is_public_workflow_run_item(item)]
        return [_strip_cosmos_metadata(item) for item in visible_items[:limit]]
    except Exception as exc:
        log_event(
            "[WORKFLOW_STORE] Error fetching workflow run items",
            extra={"error": str(exc), 'run_id': run_id},
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        return []


def delete_personal_workflow(user_id, workflow_id):
    """Delete a workflow and its run history."""
    workflow = get_personal_workflow(user_id, workflow_id)
    if not workflow:
        return False

    update_workflow_runtime_record(
        cosmos_personal_workflows_container, user_id, workflow_id,
        {"deleting": True, "status": "deleting"}, datetime.now(timezone.utc).isoformat(),
    )
    runs = cosmos_personal_workflow_runs_container.query_items(
        query='SELECT c.id FROM c WHERE c.user_id = @user_id AND c.workflow_id = @workflow_id',
        parameters=[{'name': '@user_id', 'value': user_id}, {'name': '@workflow_id', 'value': workflow_id}],
        partition_key=user_id,
    )
    for run in runs:
        run_id = run.get('id')
        workflow_runtime_store(workflow, run_id).tombstone()
        delete_workflow_run_results(workflow, run_id)
        items = cosmos_personal_workflow_run_items_container.query_items(
            query='SELECT c.id, c.type, c.item_type FROM c WHERE c.run_id = @run_id ' + WORKFLOW_PUBLIC_RUN_ITEMS_FILTER,
            parameters=[{'name': '@run_id', 'value': run_id}],
            partition_key=run_id,
        )
        for item in items:
            if not is_public_workflow_run_item(item):
                continue
            try:
                cosmos_personal_workflow_run_items_container.delete_item(item=item.get('id'), partition_key=run_id)
            except exceptions.CosmosResourceNotFoundError:
                continue
        try:
            cosmos_personal_workflow_runs_container.delete_item(item=run.get('id'), partition_key=user_id)
        except exceptions.CosmosResourceNotFoundError:
            continue

    cosmos_personal_workflows_container.delete_item(item=workflow_id, partition_key=user_id)
    return True


def first_if_comma(val):
    """Return the first item from a comma-separated string."""
    if isinstance(val, str) and ',' in val:
        return val.split(',')[0].strip()
    return val