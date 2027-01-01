# functions_group_workflows.py

"""
Group workflow CRUD helpers and schedule validation.
"""

import logging
import uuid
from datetime import datetime, timezone

from azure.core import MatchConditions
from azure.cosmos import exceptions

from config import (
    cosmos_conversations_container,
    cosmos_group_workflow_run_items_container,
    cosmos_group_workflow_runs_container,
    cosmos_group_workflows_container,
)
from functions_agent_scope import are_global_agents_available, filter_agents_by_governance
from functions_appinsights import log_event
from functions_ai_connections import require_model_capability
from functions_debug import debug_print
from functions_document_actions import DOCUMENT_ACTION_TYPE_ANALYZE, build_analyze_config
from functions_file_sync import (
    FILE_SYNC_SCOPE_GROUP,
    get_authorized_sync_source,
    is_file_sync_enabled_for_group,
    sanitize_file_sync_source,
)
from functions_global_agents import get_global_agents
from functions_governance import is_governance_access_allowed
from functions_group import assert_group_role, get_group_model_endpoints
from functions_group_agents import get_group_agents
# Defined in the pure policy module so the workspace context's workflow hint reads the same roles.
from functions_group_workflow_policy import GROUP_WORKFLOW_MEMBER_ROLES
from functions_workflow_tagging_policy import TaggingContractError, tagging_tasks
from functions_m365_workflow_binding import normalize_workflow_run_as
from functions_personal_workflows import (
    WORKFLOW_FILE_SYNC_CONTINUE_MODES,
    WORKFLOW_FILE_SYNC_MAX_SOURCES,
    WORKFLOW_FILE_SYNC_WAIT_MODES,
    WORKFLOW_RUNNER_TYPES,
    WORKFLOW_TASK_RUNNER_TYPES,
    WORKFLOW_TRIGGER_TYPES,
    _build_default_model_summary,
    _normalize_bool,
    _normalize_document_action_config,
    _normalize_schedule,
    _normalize_task_document_action_config,
    _normalize_text,
    _normalize_workflow_error_handling,
    _normalize_workflow_tasks,
    is_public_workflow_run_item,
    WORKFLOW_PUBLIC_RUN_ITEMS_FILTER,
    _strip_cosmos_metadata,
    _utc_now_iso,
    compute_next_run_at,
    get_workflow_max_tasks,
    WORKFLOW_PUBLIC_RUN_ITEMS_FILTER,
    is_public_workflow_run_item,
)
from functions_settings import get_settings, normalize_model_endpoints
from functions_workflow_alerts import normalize_workflow_alert_settings
from functions_workflow_result_store import delete_workflow_run_results
from functions_workflow_bindings import authorize_workflow_reference
from functions_workflow_definition_store import (
    WORKFLOW_RUNTIME_FIELDS,
    create_workflow_definition_record_if_absent,
    refuse_save_of_deleted_workflow,
    replace_workflow_person,
    save_workflow_definition_record,
    update_workflow_runtime_record,
)
from functions_workflow_definitions import (
    WorkflowDefinitionConflict,
    WorkflowPublicValidationError,
    WorkflowSourceUnavailableError,
    apply_workflow_origin,
    existing_server_created_workflow,
    normalize_workflow_definition,
    workflow_definition_for_editor,
)
from functions_workflow_runtime_store import workflow_runtime_store
from functions_workspace_monitoring_policy import MANAGED_WORKFLOW_MESSAGE, is_monitor_workflow


WORKFLOW_CONVERSATION_ACCESS_ERROR = 'Workflow conversation not found or access denied.'


def _apply_group_document_action_scope(group_id, action_config):
    """Force a normalized document action to stay inside the owning group workspace."""
    action_config = action_config if isinstance(action_config, dict) else {'type': 'none'}
    if action_config.get('type') == 'none' or action_config.get('target_mode') == 'current_item':
        return action_config

    action_config['doc_scope'] = 'group'
    action_config['active_group_ids'] = [group_id]
    action_config['active_public_workspace_id'] = []
    return action_config


def _normalize_group_document_action_config(group_id, workflow_data, existing_workflow=None, allow_empty_file_sync_targets=False,
                                            settings=None):
    action_config = _normalize_document_action_config(
        workflow_data,
        existing_workflow=existing_workflow,
        allow_empty_file_sync_targets=allow_empty_file_sync_targets,
        **({'settings': settings} if settings is not None else {}),
    )
    return _apply_group_document_action_scope(group_id, action_config)


def _normalize_group_workflow_conversation_id(group_id, workflow_data, existing_workflow=None):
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
    if str(conversation.get('group_id') or '').strip() != str(group_id or '').strip():
        raise PermissionError(WORKFLOW_CONVERSATION_ACCESS_ERROR)

    return conversation_id


def _normalize_file_sync_config(actor_user_id, group_id, workflow_data, existing_workflow=None, user_info=None,
                                settings=None, sanitize_source=None):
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

    settings = get_settings() if settings is None else settings
    if enabled and not is_file_sync_enabled_for_group(settings, group_id, user_info=user_info):
        raise WorkflowPublicValidationError(
            'Group File Sync must be enabled before a group workflow can use File Sync sources.'
        )

    raw_sources = payload.get('sources') if isinstance(payload.get('sources'), list) else []
    normalized_sources = []
    seen_source_keys = set()
    for raw_source in raw_sources[:WORKFLOW_FILE_SYNC_MAX_SOURCES]:
        if not isinstance(raw_source, dict):
            continue

        scope_type = _normalize_text(raw_source.get('scope_type') or FILE_SYNC_SCOPE_GROUP, 'File Sync scope').lower()
        source_id = _normalize_text(raw_source.get('source_id') or raw_source.get('id'), 'File Sync source id')
        scope_id = _normalize_text(raw_source.get('scope_id') or group_id, 'File Sync scope id')
        if scope_type != FILE_SYNC_SCOPE_GROUP or scope_id != group_id:
            raise WorkflowPublicValidationError('Group workflows can only use File Sync sources from this group.')
        if not source_id:
            continue

        source_key = f'{scope_type}:{scope_id}:{source_id}'
        if source_key in seen_source_keys:
            continue

        try:
            source = get_authorized_sync_source(scope_type, source_id, actor_user_id, scope_id=scope_id)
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
        raise WorkflowPublicValidationError('Select at least one group File Sync source for this workflow.')

    return {
        'enabled': enabled,
        'wait_mode': wait_mode,
        'continue_mode': continue_mode,
        'use_changed_documents': use_changed_documents,
        'sources': normalized_sources,
    }


def _build_selectable_agents(actor_user_id, group_id, settings):
    """The agents ``actor_user_id`` may choose in this group's workflows, under chat's rules.

    ``allow_group_agents`` covers the group's own agents only. The global agents an administrator
    published follow the rule chat uses, and the governance policies apply to every agent.
    """
    candidates = []

    if settings.get('allow_group_agents', False):
        for agent in get_group_agents(group_id):
            candidate = dict(agent)
            candidate['is_global'] = False
            candidate['is_group'] = True
            candidate['group_id'] = group_id
            candidates.append(candidate)

    if are_global_agents_available(settings):
        for agent in get_global_agents():
            candidate = dict(agent)
            candidate['is_global'] = True
            candidate['is_group'] = False
            candidate['group_id'] = None
            candidates.append(candidate)

    return filter_agents_by_governance(actor_user_id, candidates, is_governance_access_allowed)


def get_group_workflow_agent_options(actor_user_id, group_id, settings=None):
    settings = settings or get_settings()
    if not settings.get('enable_semantic_kernel', False):
        return []
    return _build_selectable_agents(actor_user_id, group_id, settings)


def _find_matching_agent(candidates, requested_agent, group_id):
    if not isinstance(requested_agent, dict):
        return None

    requested_id = str(requested_agent.get('id') or '').strip()
    requested_name = str(requested_agent.get('name') or '').strip()
    requested_is_global = bool(requested_agent.get('is_global', False))

    def scope_matches(candidate):
        if bool(candidate.get('is_global', False)) != requested_is_global:
            return False
        if requested_is_global:
            return True
        return bool(candidate.get('is_group', False)) and str(candidate.get('group_id') or '').strip() == group_id

    if requested_id:
        for candidate in candidates:
            if str(candidate.get('id') or '').strip() == requested_id and scope_matches(candidate):
                return candidate

    if requested_name:
        for candidate in candidates:
            if str(candidate.get('name') or '').strip() == requested_name and scope_matches(candidate):
                return candidate

    return None


def _normalize_selected_agent(actor_user_id, group_id, settings, requested_agent, strict_permissions=False):
    candidates = _build_selectable_agents(actor_user_id, group_id, settings)
    if strict_permissions:
        candidates = [candidate for candidate in candidates if candidate.get('is_enabled', True)]
    matched_agent = _find_matching_agent(candidates, requested_agent, group_id)
    if not matched_agent:
        raise ValueError("Select an agent you can use in this group's workflows.")

    is_global = bool(matched_agent.get('is_global', False))
    return {
        'id': str(matched_agent.get('id') or '').strip(),
        'name': str(matched_agent.get('name') or '').strip(),
        'display_name': str(matched_agent.get('display_name') or matched_agent.get('name') or '').strip(),
        'description': str(matched_agent.get('description') or '').strip(),
        'is_global': is_global,
        'is_group': not is_global,
        'group_id': None if is_global else group_id,
    }


def _build_model_endpoint_candidates(group_id, settings):
    candidates = []

    if settings.get('allow_group_custom_endpoints', False):
        group_endpoints, _ = normalize_model_endpoints(get_group_model_endpoints(group_id) or [])
        for endpoint in group_endpoints:
            candidate = dict(endpoint)
            candidate['scope'] = 'group'
            candidate['scope_id'] = group_id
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
        and (
            not scope_id
            or candidate.get('scope_id') == scope_id
        )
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
    if not scope_id:
        scope_id = 'global' if scope == 'global' else ''
    scope_prefix = 'Group' if scope == 'group' else 'Global'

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


def normalize_group_workflow_task_runner(actor_user_id, group_id, requested_runner, settings=None):
    """Resolve a task runner against the group's currently authorized options."""
    assert_group_role(
        actor_user_id,
        group_id,
        allowed_roles=GROUP_WORKFLOW_MEMBER_ROLES,
    )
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
        selected_agent = _normalize_selected_agent(
            actor_user_id,
            group_id,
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
    requested_binding = (
        requested_runner.get('model_binding_summary')
        if isinstance(requested_runner.get('model_binding_summary'), dict)
        else {}
    )
    model_binding_summary = _summarize_model_binding(
        _build_model_endpoint_candidates(group_id, settings),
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


def get_group_workflows(group_id):
    """Fetch all workflows for a group."""
    try:
        items = list(cosmos_group_workflows_container.query_items(
            query='SELECT * FROM c WHERE c.group_id = @group_id',
            parameters=[{'name': '@group_id', 'value': group_id}],
            partition_key=group_id,
        ))
        cleaned = [workflow_definition_for_editor(_strip_cosmos_metadata(item)) for item in items]
        cleaned.sort(key=lambda item: item.get('updated_at') or item.get('created_at') or '', reverse=True)
        return cleaned
    except exceptions.CosmosResourceNotFoundError:
        return []
    except Exception as exc:
        log_event(
            "[GROUP_WORKFLOW_STORE] Error fetching workflows for group",
            extra={"error": str(exc), 'group_id': group_id},
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        return []


def get_group_workflow(group_id, workflow_id):
    """Fetch a specific group workflow."""
    try:
        workflow = cosmos_group_workflows_container.read_item(item=workflow_id, partition_key=group_id)
        return workflow_definition_for_editor(_strip_cosmos_metadata(workflow))
    except exceptions.CosmosResourceNotFoundError:
        return None
    except Exception as exc:
        log_event(
            "[GROUP_WORKFLOW_STORE] Error fetching workflow",
            extra={"error": str(exc), 'group_id': group_id, 'workflow_id': workflow_id},
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        return None


def get_due_group_workflows(limit=20):
    """Return scheduled group workflows whose next run timestamp is due."""
    now_iso = _utc_now_iso()
    try:
        items = list(cosmos_group_workflows_container.query_items(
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
            f'[GROUP_WORKFLOW_STORE] Error fetching due workflows: {exc}',
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        return []


def _refuse_managed_workflow_id(group_id, workflow_id):
    if is_monitor_workflow({'group_id': group_id, 'id': workflow_id}):
        raise WorkflowDefinitionConflict(MANAGED_WORKFLOW_MESSAGE)


def build_group_workflow_document(group_id, workflow_data, actor_user_id, user_info=None, *, settings=None,
                                  workflow_id=None, origin=None, resolve_document=None, sanitize_source=None):
    """Normalize and authorize a group workflow exactly as saving it would, without writing.

    Returns ``(workflow, existing_workflow)``. Like ``build_personal_workflow_document``, it writes
    nothing and needs no request context; a write-free caller passes ``settings``, the actor's
    ``user_info`` (File Sync enablement reads the actor's roles from it), and the read-only
    ``resolve_document`` and ``sanitize_source`` seams. A save passes none of them. ``workflow_id``
    and ``origin`` belong to a server create path, never to a save payload.
    """
    workflow_data = workflow_data if isinstance(workflow_data, dict) else {}
    if workflow_data.get('plan_replay') is not None or any(
        isinstance(task, dict) and task.get('type') == 'plan_replay'
        for task in (workflow_data.get('tasks') if isinstance(workflow_data.get('tasks'), list) else [])
    ):
        # Plan replay is personal-only; only a workflow that asks for it loads its contract.
        from functions_workflow_plan_replay_contract import PlanReplaySaveError

        raise PlanReplaySaveError('group_not_supported')
    settings_options = {'settings': settings} if settings is not None else {}
    settings = get_settings() if settings is None else settings
    now_iso = _utc_now_iso()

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
        _refuse_managed_workflow_id(group_id, workflow_id)
        existing_workflow = get_group_workflow(group_id, workflow_id) if workflow_id else None
        refuse_save_of_deleted_workflow(cosmos_group_workflows_container, group_id, workflow_data, existing_workflow)

    workflow_name = _normalize_text(workflow_data.get('name'), 'Workflow name', required=True)
    description = _normalize_text(workflow_data.get('description'), 'Description')
    file_sync = _normalize_file_sync_config(
        actor_user_id,
        group_id,
        workflow_data,
        existing_workflow=existing_workflow,
        user_info=user_info,
        **settings_options,
        **({'sanitize_source': sanitize_source} if sanitize_source is not None else {}),
    )
    allow_empty_file_sync_targets = bool(file_sync.get('enabled') and file_sync.get('use_changed_documents'))
    document_action = _normalize_group_document_action_config(
        group_id,
        workflow_data,
        existing_workflow=existing_workflow,
        allow_empty_file_sync_targets=allow_empty_file_sync_targets,
        **settings_options,
    )
    tasks = _normalize_workflow_tasks(
        workflow_data,
        existing_workflow=existing_workflow,
        task_runner_normalizer=lambda runner: normalize_group_workflow_task_runner(
            actor_user_id,
            group_id,
            runner,
            settings=settings,
        ),
        max_tasks=get_workflow_max_tasks(settings),
        task_document_action_normalizer=lambda action_payload: _apply_group_document_action_scope(
            group_id,
            _normalize_task_document_action_config(
                action_payload,
                allow_empty_file_sync_targets=allow_empty_file_sync_targets,
                settings=settings,
                allow_current_item=workflow_data.get('definition_version') == 3,
            ),
        ),
        default_document_action=document_action,
    )
    reference_owner_id = (existing_workflow or {}).get('user_id') or actor_user_id
    definition_fields = normalize_workflow_definition(
        workflow_data, existing_workflow, tasks, user_id=reference_owner_id, group_id=group_id,
        settings=settings, new_defaults=origin is None,
    )
    tasks = definition_fields['tasks']
    reference_options = {'resolve_document': resolve_document} if resolve_document is not None else {}
    for reference in definition_fields.get('reference_inputs', []):
        authorize_workflow_reference(
            {'user_id': reference_owner_id, 'group_id': group_id},
            reference, actor_user_id=actor_user_id, **reference_options,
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
    url_access_authorized = _normalize_bool(
        workflow_data.get(
            'url_access_authorized',
            existing_workflow.get('url_access_authorized', False) if existing_workflow else False,
        ),
        default=False,
    ) if url_access_enabled else False
    alert_settings = normalize_workflow_alert_settings(
        workflow_data,
        existing_workflow=existing_workflow,
        task_ids=[task.get('id') for task in tasks],
        workflow_scope='group',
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
        selected_agent = _normalize_selected_agent(
            actor_user_id, group_id, settings, workflow_data.get('selected_agent'),
        )
    else:
        model_candidates = _build_model_endpoint_candidates(group_id, settings)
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

    owner_user_id = (existing_workflow or {}).get('user_id') or (existing_workflow or {}).get('created_by') or actor_user_id
    workflow = {
        'id': workflow_id or str(uuid.uuid4()),
        'group_id': group_id,
        'user_id': owner_user_id,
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
        'conversation_id': _normalize_group_workflow_conversation_id(
            group_id,
            workflow_data,
            existing_workflow=existing_workflow,
        ),
        'created_at': (existing_workflow or {}).get('created_at') or now_iso,
        'created_by': (existing_workflow or {}).get('created_by') or actor_user_id,
        'modified_at': now_iso,
        'modified_by': actor_user_id,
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
            check_tagging_workflow(workflow, actor_user_id=actor_user_id, existing_workflow=existing_workflow)
        except TaggingContractError as error:
            raise WorkflowPublicValidationError(error.public_message) from error
    if workflow.get('definition_version') == 3:
        from functions_workflow_loop_runners import validate_workflow_loop_runners

        validate_workflow_loop_runners(workflow, actor_user_id=actor_user_id, settings=settings)
    if origin is not None or (existing_workflow or {}).get('origin'):
        apply_workflow_origin(workflow, existing_workflow, origin)
    return workflow, existing_workflow


def save_group_workflow(group_id, workflow_data, actor_user_id, user_info=None):
    """Create or update a group workflow."""
    workflow, existing_workflow = build_group_workflow_document(
        group_id, workflow_data, actor_user_id, user_info=user_info,
    )
    result = save_workflow_definition_record(
        cosmos_group_workflows_container, group_id, workflow, existing_workflow,
    )
    cleaned_result = _strip_cosmos_metadata(result)
    debug_print(f"[GROUP_WORKFLOW_STORE] Saved workflow {cleaned_result.get('id')} for group {group_id}")
    return cleaned_result


def take_over_tagging_workflow(group_id, workflow_id, actor_user_id):
    """Make a workflow that tags documents run as ``actor_user_id``, who has to be able to tag here."""
    from functions_workflow_tagging_access import check_tagging_workflow

    workflow = get_group_workflow(group_id, workflow_id)
    if not workflow or not tagging_tasks(workflow):
        raise LookupError('Workflow not found.')
    if workflow.get('conversation_reference_inputs'):
        raise WorkflowPublicValidationError(
            'This workflow reads private conversations of the person it runs as. Remove them before you run it as yourself.')
    candidate = {**workflow, 'user_id': actor_user_id}
    try:
        check_tagging_workflow(candidate, actor_user_id=actor_user_id, existing_workflow=workflow)
        for reference in workflow.get('reference_inputs') or []:
            authorize_workflow_reference(candidate, reference, actor_user_id=actor_user_id)
    except TaggingContractError as error:
        raise WorkflowPublicValidationError(error.public_message) from error
    except (ValueError, LookupError, PermissionError) as error:
        raise WorkflowPublicValidationError(
            'This workflow uses a reference document you can\'t open. Ask for access to it, or remove it first.') from error
    return _strip_cosmos_metadata(replace_workflow_person(
        cosmos_group_workflows_container, group_id, workflow_id, actor_user_id, datetime.now(timezone.utc).isoformat(),
    ))


def create_group_workflow_if_absent(group_id, workflow_data, actor_user_id, user_info=None, *, workflow_id, origin,
                                    settings=None, resolve_document=None, sanitize_source=None):
    """Create a group workflow under a server-chosen id and origin, at most once.

    The group counterpart of ``create_personal_workflow_if_absent``: repeating the create returns the
    workflow the first one stored, and a different workflow under that id, or one being deleted, is
    a conflict. Like ``save_group_workflow``, it trusts the payload's URL Access authorization
    fields, so callers prepare them as the save route does. Returns ``(workflow, created)``.
    """
    proposal_id = str((origin or {}).get('proposal_id') or '').strip() if isinstance(origin, dict) else ''
    try:
        workflow_id = str(uuid.UUID(str(workflow_id)))
    except ValueError as exc:
        raise ValueError('A server-created workflow id must be a UUID.') from exc

    existing = get_group_workflow(group_id, workflow_id)
    if existing:
        return existing_server_created_workflow(existing, proposal_id), False
    workflow, _existing = build_group_workflow_document(
        group_id, {} if workflow_data is None else workflow_data, actor_user_id, user_info=user_info,
        settings=settings, workflow_id=workflow_id, origin=origin, resolve_document=resolve_document,
        sanitize_source=sanitize_source,
    )
    record, created = create_workflow_definition_record_if_absent(
        cosmos_group_workflows_container, group_id, workflow,
    )
    record = _strip_cosmos_metadata(record)
    if not created:
        return existing_server_created_workflow(record, proposal_id), False
    debug_print(f"[GROUP_WORKFLOW_STORE] Created workflow {record.get('id')} for group {group_id}")
    return record, True


def save_managed_group_workflow(group_id, workflow_id, managed_by, workflow_data, actor_user_id):
    """Create or change the workflow a feature owns, under the id that feature gives it.

    Its schedule and whether it is on can change while a run is active: that run keeps the copy it
    started with. The next run time is worked out again on every save, and where each selection got
    to is kept.
    """
    document, _existing = build_group_workflow_document(group_id, workflow_data, actor_user_id)
    document.update(id=workflow_id, managed_by=managed_by)
    kept = WORKFLOW_RUNTIME_FIELDS - {'next_run_at'} | {'created_at', 'created_by'}
    for _attempt in range(5):
        try:
            current = cosmos_group_workflows_container.read_item(item=workflow_id, partition_key=group_id)
        except exceptions.CosmosResourceNotFoundError:
            try:
                return _strip_cosmos_metadata(cosmos_group_workflows_container.create_item(body=document))
            except exceptions.CosmosResourceExistsError:
                continue
        if current.get('deleting'):
            break
        body = {**document, **{name: current[name] for name in kept if name in current}}
        try:
            return _strip_cosmos_metadata(cosmos_group_workflows_container.replace_item(
                item=workflow_id, body=body, etag=current['_etag'], match_condition=MatchConditions.IfNotModified,
            ))
        except exceptions.CosmosHttpResponseError as exc:
            if exc.status_code != 412:
                raise
    raise WorkflowDefinitionConflict('This workflow is being updated. Try again.')


def update_group_workflow_runtime_fields(group_id, workflow_id, updates):
    """Apply runtime fields such as status and last-run metadata."""
    updates = updates if isinstance(updates, dict) else {}
    result = update_workflow_runtime_record(
        cosmos_group_workflows_container, group_id, workflow_id, updates, _utc_now_iso(),
    )
    return _strip_cosmos_metadata(result)


def list_group_workflow_runs(group_id, workflow_id, limit=25):
    """List recent workflow runs for a group workflow."""
    try:
        items = list(cosmos_group_workflow_runs_container.query_items(
            query=(
                'SELECT * FROM c '
                'WHERE c.group_id = @group_id AND c.workflow_id = @workflow_id '
                'ORDER BY c.started_at DESC'
            ),
            parameters=[
                {'name': '@group_id', 'value': group_id},
                {'name': '@workflow_id', 'value': workflow_id},
            ],
            partition_key=group_id,
        ))
        return [_strip_cosmos_metadata(item) for item in items[:limit]]
    except Exception as exc:
        log_event(
            "[GROUP_WORKFLOW_STORE] Error fetching workflow runs",
            extra={"error": str(exc), 'group_id': group_id, 'workflow_id': workflow_id},
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        return []


def get_group_workflow_run(group_id, run_id):
    """Fetch a group workflow run record by id."""
    try:
        item = cosmos_group_workflow_runs_container.read_item(item=run_id, partition_key=group_id)
        return _strip_cosmos_metadata(item)
    except exceptions.CosmosResourceNotFoundError:
        return None
    except Exception as exc:
        log_event(
            "[GROUP_WORKFLOW_STORE] Error fetching workflow run",
            extra={"error": str(exc), 'group_id': group_id, 'run_id': run_id},
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        return None


def get_latest_group_workflow_run_for_conversation(group_id, conversation_id, workflow_id=None):
    """Return the latest run for a group workflow conversation."""
    try:
        query = (
            'SELECT TOP 1 * FROM c '
            'WHERE c.group_id = @group_id AND c.conversation_id = @conversation_id '
        )
        parameters = [
            {'name': '@group_id', 'value': group_id},
            {'name': '@conversation_id', 'value': conversation_id},
        ]

        if str(workflow_id or '').strip():
            query += 'AND c.workflow_id = @workflow_id '
            parameters.append({'name': '@workflow_id', 'value': workflow_id})

        query += 'ORDER BY c.started_at DESC'

        items = list(cosmos_group_workflow_runs_container.query_items(
            query=query,
            parameters=parameters,
            partition_key=group_id,
        ))
        if not items:
            return None
        return _strip_cosmos_metadata(items[0])
    except Exception as exc:
        log_event(
            "[GROUP_WORKFLOW_STORE] Error fetching latest run for conversation",
            extra={"error": str(exc), 'group_id': group_id, 'conversation_id': conversation_id, 'workflow_id': workflow_id},
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        return None


def save_group_workflow_run(group_id, run_record):
    """Create or update a group workflow run record."""
    run_record = run_record if isinstance(run_record, dict) else {}
    run_record['group_id'] = group_id
    run_record.setdefault('id', str(uuid.uuid4()))
    result = cosmos_group_workflow_runs_container.upsert_item(body=run_record)
    return _strip_cosmos_metadata(result)


def save_group_workflow_run_item(group_id, item_record):
    """Create or update a per-item group workflow run record."""
    item_record = item_record if isinstance(item_record, dict) else {}
    item_record['group_id'] = group_id
    item_record.setdefault('id', str(uuid.uuid4()))
    result = cosmos_group_workflow_run_items_container.upsert_item(body=item_record)
    return _strip_cosmos_metadata(result)


def get_group_workflow_run_item(run_id, item_id):
    """Fetch a group workflow run item by id."""
    try:
        item = cosmos_group_workflow_run_items_container.read_item(item=item_id, partition_key=run_id)
        if not is_public_workflow_run_item(item):
            return None
        return _strip_cosmos_metadata(item)
    except exceptions.CosmosResourceNotFoundError:
        return None
    except Exception as exc:
        log_event(
            "[GROUP_WORKFLOW_STORE] Error fetching workflow run item",
            extra={"error": str(exc), 'run_id': run_id, 'item_id': item_id},
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        return None


def list_group_workflow_run_items(run_id, limit=1000):
    """List per-item group workflow run records for a run."""
    try:
        items = list(cosmos_group_workflow_run_items_container.query_items(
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
            "[GROUP_WORKFLOW_STORE] Error fetching workflow run items",
            extra={"error": str(exc), 'run_id': run_id},
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        return []


def delete_group_workflow(group_id, workflow_id):
    """Delete a group workflow and its run history."""
    workflow = get_group_workflow(group_id, workflow_id)
    if not workflow:
        return False

    update_workflow_runtime_record(
        cosmos_group_workflows_container, group_id, workflow_id,
        {"deleting": True, "status": "deleting"}, datetime.now(timezone.utc).isoformat(),
    )
    runs = cosmos_group_workflow_runs_container.query_items(
        query='SELECT c.id FROM c WHERE c.group_id = @group_id AND c.workflow_id = @workflow_id',
        parameters=[{'name': '@group_id', 'value': group_id}, {'name': '@workflow_id', 'value': workflow_id}],
        partition_key=group_id,
    )
    for run in runs:
        run_id = run.get('id')
        workflow_runtime_store(workflow, run_id).tombstone()
        delete_workflow_run_results(workflow, run_id)
        items = cosmos_group_workflow_run_items_container.query_items(
            query='SELECT c.id, c.type, c.item_type FROM c WHERE c.run_id = @run_id ' + WORKFLOW_PUBLIC_RUN_ITEMS_FILTER,
            parameters=[{'name': '@run_id', 'value': run_id}],
            partition_key=run_id,
        )
        for item in items:
            if not is_public_workflow_run_item(item):
                continue
            try:
                cosmos_group_workflow_run_items_container.delete_item(item=item.get('id'), partition_key=run_id)
            except exceptions.CosmosResourceNotFoundError:
                continue
        try:
            cosmos_group_workflow_runs_container.delete_item(item=run.get('id'), partition_key=group_id)
        except exceptions.CosmosResourceNotFoundError:
            continue

    cosmos_group_workflows_container.delete_item(item=workflow_id, partition_key=group_id)
    return True
