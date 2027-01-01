# route_backend_workflows.py

"""
Backend routes for personal and group workflows.
"""

import json
import logging
import re
import time
from datetime import datetime, timezone

from flask import Response, current_app, jsonify, request, session, stream_with_context
from azure.core.exceptions import AzureError
from azure.cosmos.exceptions import CosmosResourceNotFoundError

import config
from background_tasks import acquire_distributed_task_lock, release_distributed_task_lock
from functions_activity_logging import (
    log_workflow_creation,
    log_workflow_deletion,
    log_workflow_update,
)
from functions_appinsights import log_event
from functions_authentication import get_current_user_id, get_current_user_info, login_required, user_required
from functions_file_sync import (
    FILE_SYNC_MANAGER_ROLES,
    FILE_SYNC_SCOPE_GROUP,
    FILE_SYNC_SCOPE_PERSONAL,
    FILE_SYNC_SCOPE_PUBLIC,
    is_file_sync_enabled_for_group,
    list_file_sync_sources,
    sanitize_file_sync_source,
)
from functions_group import find_group_by_id, require_active_group
from functions_workflow_file_sync_sources import collect_personal_workflow_file_sync_sources
from functions_workflow_tagging_policy import is_tagging_action, tagging_tasks
from functions_document_actions import DOCUMENT_ACTION_TYPE_ANALYZE, DOCUMENT_ACTION_TYPE_NONE, build_analyze_config
from functions_thoughts import get_thoughts_for_message
from functions_workflow_activity import build_workflow_activity_snapshot
from functions_msgraph_pending_actions import list_msgraph_pending_actions, sanitize_msgraph_pending_action_for_client
from functions_m365_workflow_binding import (
    M365_ACTIVE_STATES,
    workflow_result_is_waiting,
    workflow_result_runtime_status,
)
from functions_m365_context import M365PolicyError
from functions_m365_runtime import cancel_m365_workflow_requests, require_m365_workflow_admission
from functions_personal_workflows import (
    compute_next_run_at,
    delete_personal_workflow,
    get_latest_personal_workflow_run_for_conversation,
    get_personal_workflow,
    get_personal_workflow_run,
    get_personal_workflow_run_item,
    get_personal_workflows,
    list_personal_workflow_run_items,
    list_personal_workflow_runs,
    save_personal_workflow,
    save_personal_workflow_run,
    update_personal_workflow_runtime_fields,
)
from functions_group import assert_group_role
from functions_group_workflows import (
    GROUP_WORKFLOW_MEMBER_ROLES,
    delete_group_workflow,
    get_group_workflow,
    get_group_workflow_agent_options,
    get_group_workflow_run,
    get_group_workflow_run_item,
    get_group_workflows,
    get_latest_group_workflow_run_for_conversation,
    list_group_workflow_run_items,
    list_group_workflow_runs,
    save_group_workflow,
    take_over_tagging_workflow,
    save_group_workflow_run,
    update_group_workflow_runtime_fields,
)
from functions_settings import (
    enabled_required,
    get_group_workflow_management_roles,
    get_settings,
    is_user_workflows_enabled_for_user,
    is_group_workflows_enabled_for_group,
    workflow_results_required,
    workflow_user_required,
)
from functions_source_review import (
    URL_ACCESS_CONTEXT_WORKFLOW,
    get_url_access_max_urls,
    has_url_access_app_role,
    has_deep_research_app_role,
    is_url_access_enabled,
    is_url_access_enabled_for_user,
    is_source_review_enabled_for_user,
    validate_url_access_request,
)
from functions_workflow_runner import create_workflow_run_id, run_group_workflow, run_personal_workflow
from functions_workflow_task_run_items import _workflow_task_run_item_id
from functions_workflow_result_store import (
    AnalysisWorkUnitConflictError,
    WorkflowResultIntegrityError,
    WorkflowResultStorageUnavailableError,
    read_workflow_task_result_page,
)
from functions_workflow_definitions import (
    WorkflowDefinitionConflict,
    WorkflowDefinitionError,
    WorkflowPublicValidationError,
)
from functions_workflow_editor import get_workflow_editor_options, workflow_assist_available
from functions_analysis_access import AnalysisResultUnavailable
from functions_workflow_results import authorize_workflow_task_result_read
from functions_workflow_policy_errors import (
    WORKFLOW_FAILURE_FIELDS, safe_workflow_failure_summary, workflow_result_availability,
)
from functions_workflow_result_reader import WorkflowResultUnavailable, read_workflow_result, workflow_result_error_payload
from functions_saved_analysis import sanitize_workflow_analysis_history
from functions_workflow_runtime import (
    cancel_durable_workflow_run,
    decide_workflow_runtime,
    queue_durable_workflow_run,
    workflow_runtime_status,
)
from functions_workflow_runtime_store import RuntimeUnavailable, WorkflowRuntimeConflict
from functions_workflow_execution_history import (
    workflow_execution_history, workflow_execution_result_page, workflow_execution_summary_entries,
)
from functions_workflow_run_steps import MAX_SUMMARY_EXECUTIONS, workflow_run_steps
from functions_workflow_inspection import (
    WorkflowFlowDetailTooLarge, WorkflowFlowUnsupported, preview_workflow_flow,
    workflow_flow_inspection, workflow_run_flow_inspection,
)
from functions_workflow_node_results import WorkflowRecordPageTooLarge
from functions_workflow_loop_history import (
    workflow_execution_records_page, workflow_execution_provenance_page, workflow_loop_items_page,
)
from functions_workflow_repeat_history import workflow_repeat_iterations_page, workflow_repeat_state_page
from functions_settings import workflow_assistant_required, is_workflow_assistant_enabled_for_user
from functions_workflow_assist import ASSIST_MAX_BODY_BYTES, WorkflowAssistError, parse_assist_body, run_workflow_assist
from functions_workflow_assist_runtime import build_workflow_assist_services
from werkzeug.exceptions import BadRequest, RequestEntityTooLarge
from route_backend_agents import (
    _build_agent_instruction_api_params,
    _resolve_agent_instruction_client,
)
from swagger_wrapper import swagger_route, get_auth_security
from functions_workspace_monitoring_policy import MANAGED_WORKFLOW_MESSAGE, is_monitor_workflow
from public_errors import PublicLookupError, PublicPermissionError, PublicValueError, public_error_message


# Names other modules take from this one, through `from route_backend_workflows import *` or by name.
# functional_tests/test_module_all_exports.py fails when a module uses a name from
# here that is missing, or when a name here has no user. Modules import what this
# module imports (logging, os, log_event, config names) themselves.
__all__ = [
    "register_route_backend_workflows",
]


WORKFLOW_INSTRUCTION_FIELD_LIMIT = 6000


WORKFLOW_DELETE_PENDING_MESSAGE = (
    'This workflow is being deleted, so its runs can no longer be cancelled. '
    'Delete the workflow again to finish cleanup.'
)
WORKFLOW_RUNTIME_MISSING_MESSAGE = (
    'This workflow run can no longer be cancelled because its runtime state was removed. '
    'If you were deleting the workflow, delete it again to finish cleanup.'
)
# Cleanup failures that leave the workflow retryable; anything else still surfaces as a 500.
WORKFLOW_DELETE_FAILURE_ERRORS = (
    AnalysisWorkUnitConflictError,
    AzureError,
    RuntimeUnavailable,
    WorkflowResultIntegrityError,
    WorkflowResultStorageUnavailableError,
    WorkflowRuntimeConflict,
)
WORKFLOW_DELETE_FAILED_MESSAGE = (
    'The workflow could not be fully deleted. Try deleting it again; '
    'if the problem continues, contact an administrator.'
)


class WorkflowCancellationConflictError(RuntimeError):
    """Raised when a workflow run cannot transition into cancellation."""

    def __init__(self, public_message='Workflow run cannot be cancelled in its current state.'):
        self.public_message = public_message
        super().__init__(public_message)


def _workflow_delete_failure_response(exc, workflow_id, *, workspace_type, group_id=None):
    log_event(
        '[WORKFLOW_ROUTES] Workflow delete failed',
        extra={
            'workflow_id': workflow_id,
            'workspace_type': workspace_type,
            'group_id': group_id or '',
            'error_type': type(exc).__name__,
        },
        level=logging.ERROR,
        exceptionTraceback=True,
    )
    return jsonify({'error': WORKFLOW_DELETE_FAILED_MESSAGE}), 500


def _normalize_identifier(value):
    return str(value or '').strip()


def _normalize_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {'1', 'true', 'yes', 'on'}
    return bool(value)


def _workflow_definition_response(workflow):
    """Keep definitions editable without exposing a cached preview that no run owns."""
    if not workflow.get('last_run_response_preview') and not workflow.get('last_run_error'):
        return workflow
    # A run's preview takes its access from the workflow the caller already read;
    # it is not re-checked against the documents the run used.
    if workflow.get('last_run_id'):
        return workflow
    return {
        **workflow,
        'last_run_response_preview': '',
        'last_run_error': '',
        'result_access': 'legacy_preview_unbound',
    }


def _workflow_task_result_page_response(workflow, run_record, task_id, get_item):
    if (run_record or {}).get('definition_version') == 3 or ((run_record or {}).get('runtime') or {}).get('schema_version') == 2:
        return jsonify({'error': 'Select an exact execution and attempt for this structured run.'}), 409
    run_id = _normalize_identifier((run_record or {}).get('id'))
    workflow_id = _normalize_identifier((workflow or {}).get('id'))
    if not workflow_id or not run_id or _normalize_identifier(run_record.get('workflow_id')) != workflow_id:
        return jsonify({'error': 'Workflow run not found.'}), 404
    item = get_item(run_id, _workflow_task_run_item_id(run_id, task_id))
    if not item or any((
        _normalize_identifier(item.get('workflow_id')) != workflow_id,
        _normalize_identifier(item.get('run_id')) != run_id,
        _normalize_identifier(item.get('task_id')) != _normalize_identifier(task_id),
    )):
        return jsonify({'error': 'Workflow task result not found.'}), 404
    summary = item.get('workflow_result') or {}
    if summary.get('contract_version') == 'workflow-result-v2':
        return jsonify({'error': 'Select an exact execution and attempt for this structured run.'}), 409
    result_ref = summary.get('result_ref')
    if not isinstance(result_ref, dict):
        availability = workflow_result_availability(
            item, legacy=not run_record.get('durable_execution') and not item.get('error_code'),
        )
        reason = availability['reason']
        message = {
            'legacy_preview_only': 'This older run contains previews only, without a durable result.',
            'candidate_unverified': 'A generated candidate has not passed verification. No result artifact was committed.',
        }.get(reason, 'No result artifact was committed for this task attempt. Generated work may still exist.')
        return jsonify({'error': message, 'code': 'workflow_result_unavailable', 'reason': reason}), 409
    output_name = _normalize_identifier(request.args.get('output') or 'manifest')
    try:
        offset = int(request.args.get('offset', '0'))
        limit = int(request.args.get('limit', '65536'))
    except ValueError:
        return jsonify({'error': 'Result page offset and limit must be integers.'}), 400
    if offset < 0 or not 1 <= limit <= 65536:
        return jsonify({'error': 'Invalid result page range.'}), 400
    try:
        manifest, _ = authorize_workflow_task_result_read(
            workflow, run_id, task_id, result_ref, reader_user_id=get_current_user_id(),
        )
        if output_name == 'authoritative':
            output_name = manifest.get('authoritative_output')
        if output_name != 'manifest':
            output = (manifest.get('outputs') or {}).get(output_name)
            if not isinstance(output, dict) or not isinstance(output.get('result_ref'), dict):
                return jsonify({'error': 'The requested task output is not available.'}), 404
            result_ref = output['result_ref']
        page = read_workflow_task_result_page(
            workflow, run_id, task_id, result_ref, offset=offset, limit=limit,
        )
        return jsonify({**page, 'output_name': output_name})
    except AnalysisResultUnavailable:
        # Lineage or integrity; the result takes its access from the workflow and run above.
        return jsonify({'error': 'The saved result or requested page is unavailable.'}), 409
    except PermissionError:
        return jsonify({'error': 'Access to this task result is not allowed.'}), 403
    except LookupError:
        return jsonify({'error': 'The saved task result is unavailable.'}), 404
    except ValueError:
        return jsonify({'error': 'The saved result or requested page is unavailable.'}), 409
    except WorkflowResultStorageUnavailableError:
        return jsonify({'error': 'The storage for this task result is not available.'}), 503
    except AzureError as exc:
        log_event(
            '[WORKFLOW_STORE] Task result read failed',
            extra={'workflow_id': workflow_id, 'run_id': run_id, 'error_type': type(exc).__name__},
            level=logging.ERROR,
        )
        return jsonify({'error': 'Unable to read the saved task result.'}), 503


def _workflow_run_item_response(item, run_record):
    result = {key: value for key, value in item.items() if key not in WORKFLOW_FAILURE_FIELDS}
    result.update(safe_workflow_failure_summary(item))
    result['result_availability'] = workflow_result_availability(
        item, legacy=not run_record.get('durable_execution') and not item.get('error_code'),
    )
    return result


def _request_workflow_run_cancellation(
    workflow,
    run_id,
    requested_by,
    get_run,
    save_run,
    update_runtime_fields,
):
    workflow = workflow if isinstance(workflow, dict) else {}
    workflow_id = _normalize_identifier(workflow.get('id'))
    active_run_id = _normalize_identifier(workflow.get('active_run_id'))
    target_run_id = _normalize_identifier(run_id) or active_run_id
    if workflow.get('deleting') is True or _normalize_identifier(workflow.get('status')).lower() == 'deleting':
        raise WorkflowCancellationConflictError(WORKFLOW_DELETE_PENDING_MESSAGE)
    if not target_run_id:
        raise WorkflowCancellationConflictError('No active workflow run is available to cancel.')
    if active_run_id and active_run_id != target_run_id:
        raise WorkflowCancellationConflictError('A different workflow run is currently active.')

    run_record = get_run(target_run_id)
    if run_record and _normalize_identifier(run_record.get('workflow_id')) != workflow_id:
        raise PublicLookupError('Workflow run not found.')
    if not run_record and target_run_id != active_run_id:
        raise PublicLookupError('Workflow run not found.')
    if run_record and run_record.get('durable_execution') is True:
        try:
            cancelled = cancel_durable_workflow_run(workflow, target_run_id, actor_user_id=requested_by)
        except WorkflowRuntimeConflict as exc:
            # A deleted runtime control usually means an earlier delete already fenced this run.
            if exc.code == 'not_found':
                raise WorkflowCancellationConflictError(WORKFLOW_RUNTIME_MISSING_MESSAGE) from exc
            raise WorkflowCancellationConflictError(exc.public_message) from exc
        safe_run = {key: cancelled['run'].get(key) for key in ('id', 'workflow_id', 'status', 'durable_execution', 'runtime')}
        return _workflow_definition_response(cancelled['workflow']), safe_run

    run_status = _normalize_identifier((run_record or {}).get('status')).lower()
    if run_status in {'completed', 'completed_partial', 'failed', 'invalid', 'incomplete', 'skipped', 'cancelled', 'canceled'}:
        raise WorkflowCancellationConflictError('This workflow run has already finished.')

    requested_at = datetime.now(timezone.utc).isoformat()
    if run_status in M365_ACTIVE_STATES:
        run_record = {
            **run_record,
            'status': 'cancelled',
            'completed_at': requested_at,
            'cancellation_requested_at': requested_at,
            'cancellation_requested_by': requested_by,
        }
        run_record = save_run(run_record)
        updated_workflow = update_runtime_fields({
            'status': 'idle', 'last_run_status': 'cancelled',
            'active_run_id': '', 'cancellation_requested_at': requested_at,
            'cancellation_requested_by': requested_by,
        })
        cancel_m365_workflow_requests(workflow_id, target_run_id)
        return updated_workflow, run_record
    if run_record:
        run_record = dict(run_record)
        run_record.update({
            'status': 'cancelling',
            'cancellation_requested_at': run_record.get('cancellation_requested_at') or requested_at,
            'cancellation_requested_by': run_record.get('cancellation_requested_by') or requested_by,
        })
        run_record = save_run(run_record)
    else:
        run_record = {
            'id': target_run_id,
            'workflow_id': workflow_id,
            'status': 'cancelling',
            'cancellation_requested_at': requested_at,
            'cancellation_requested_by': requested_by,
        }
        run_record = save_run(run_record)

    updated_workflow = update_runtime_fields({
        'status': 'cancelling',
        'last_run_status': 'cancelling',
        'active_run_id': target_run_id,
        'cancellation_requested_at': run_record.get('cancellation_requested_at') or requested_at,
        'cancellation_requested_by': run_record.get('cancellation_requested_by') or requested_by,
    })
    return updated_workflow, run_record


def _workflow_runtime_response(workflow_id, run_id, *, group=False, action=None):
    user_id = get_current_user_id()
    try:
        if group:
            group_id, settings = _resolve_group_workflow_request_group(user_id)
            workflow = get_group_workflow(group_id, workflow_id)
            try:
                assert_group_role(user_id, group_id, allowed_roles=get_group_workflow_management_roles(settings))
                can_decide = True
            except PermissionError:
                can_decide = False
        else:
            workflow = get_personal_workflow(user_id, workflow_id)
            can_decide = True
        if not workflow:
            return jsonify({'error': 'Workflow not found.'}), 404
        if action:
            if not can_decide:
                return jsonify({'error': 'You cannot make decisions for this workflow.'}), 403
            data = request.get_json(silent=True)
            allowed = {'expected_version', 'request_id'} | ({'gate_id', 'choice'} if action == 'decision' else set())
            if not isinstance(data, dict) or data.keys() - allowed:
                return jsonify({'error': 'Invalid workflow decision.'}), 400
            refusal = _m365_admission_refusal(workflow)
            if refusal:
                return refusal
            runtime = decide_workflow_runtime(workflow, run_id, data, actor_user_id=user_id, resume=action == 'resume')
        else:
            runtime = workflow_runtime_status(workflow, run_id, reader_user_id=user_id)
        return jsonify({'runtime': runtime, 'can_decide': can_decide})
    except WorkflowRuntimeConflict as exc:
        return jsonify({'error': exc.public_message, 'code': exc.code}), 409
    except PermissionError as exc:
        if isinstance(exc, AnalysisResultUnavailable):
            # A saved record behind the progress view failed its own check, not the caller's access.
            return jsonify({'error': f'Workflow progress is unavailable. {exc.public_message}'}), 403
        return jsonify({'error': 'Workflow progress is unavailable because current access could not be confirmed.'}), 403
    except (LookupError, CosmosResourceNotFoundError):
        return jsonify({'error': 'Durable workflow run not found.'}), 404
    except ValueError:
        return jsonify({'error': 'Invalid workflow decision or request identifier.'}), 400
    except (AzureError, RuntimeUnavailable) as exc:
        log_event(
            '[WORKFLOW_ROUTES] Durable workflow operation failed',
            extra={'workflow_id': workflow_id, 'run_id': run_id, 'error_type': type(exc).__name__},
            level=logging.ERROR,
        )
        return jsonify({'error': 'Workflow progress is temporarily unavailable.'}), 503


def _assert_workflow_flow_reader_scope(workflow, workflow_id, user_id, *, group_id=None, run=None, run_id=None):
    if not isinstance(workflow, dict) or workflow.get('id') != workflow_id or workflow.get('deleting'):
        raise PublicLookupError('Workflow not found.')
    if group_id:
        if workflow.get('group_id') != group_id:
            raise PublicLookupError('Workflow not found.')
    elif workflow.get('user_id') != user_id or workflow.get('group_id'):
        raise PublicLookupError('Workflow not found.')
    if run_id is not None:
        if not isinstance(run, dict) or run.get('id') != run_id or run.get('workflow_id') != workflow_id:
            raise PublicLookupError('Workflow run not found.')
        if group_id:
            if run.get('group_id') != group_id:
                raise PublicLookupError('Workflow run not found.')
        elif run.get('user_id') != user_id or run.get('group_id'):
            raise PublicLookupError('Workflow run not found.')


def _workflow_inspection_cache_response(response):
    """Prevent cached inspection responses from bypassing current access checks."""
    endpoint = (request.endpoint or '').rsplit('.', 1)[-1]
    prefix, _, operation = endpoint.partition('_workflow_')
    if (
        prefix in {'get_user', 'get_group'} and operation in {
            'flow', 'run_flow', 'executions', 'execution_attempts', 'execution_result',
            'execution_records', 'execution_provenance', 'loop_items',
            'repeat_iterations', 'repeat_state', 'decisions', 'runtime', 'run_steps',
        }
        or prefix in {'preview_user', 'preview_group'} and operation in {'flow', 'document_selection'}
    ):
        response.headers['Cache-Control'] = 'no-store, private'
    return response


def _workflow_flow_response(workflow_id=None, run_id=None, *, group=False, preview=False):
    user_id = get_current_user_id()
    try:
        if group and not request.args.get('group_id'):
            raise PublicValueError('An explicit group scope is required.')
        group_id = None
        if group:
            resolver = _resolve_active_group_for_workflow_management if preview else _resolve_group_workflow_request_group
            group_id, _ = resolver(user_id)
        elif preview:
            _assert_personal_workflow_draft_access(get_settings())
        allowed = {'node_id', 'section', 'revision', 'cursor', 'limit'}
        if preview:
            if set(request.args) - {'group_id'} or any(len(values) != 1 for _, values in request.args.lists()):
                raise PublicValueError('Invalid preview query.')
            data = request.get_json(silent=True)
            if not isinstance(data, dict) or data.keys() - (allowed | {'definition'}) or 'definition' not in data:
                raise PublicValueError('Invalid Flow preview.')
            selectors = {key: data[key] for key in allowed if key in data}
            response = preview_workflow_flow(data['definition'], user_id=user_id, group_id=group_id, **selectors)
        else:
            if set(request.args) - (allowed | {'group_id'}) or any(len(values) != 1 for _, values in request.args.lists()):
                raise PublicValueError('Invalid Flow query.')
            selectors = {key: request.args[key] for key in allowed if key in request.args}
            if 'limit' in selectors:
                selectors['limit'] = int(selectors['limit'])
            workflow = get_group_workflow(group_id, workflow_id) if group else get_personal_workflow(user_id, workflow_id)
            run = (
                get_group_workflow_run(group_id, run_id) if group else get_personal_workflow_run(user_id, run_id)
            ) if run_id is not None else None
            _assert_workflow_flow_reader_scope(
                workflow, workflow_id, user_id, group_id=group_id, run=run, run_id=run_id,
            )
            if run_id is not None:
                if run.get('durable_execution') is not True:
                    raise WorkflowFlowUnsupported()
                response = workflow_run_flow_inspection(workflow, run_id, reader_user_id=user_id, **selectors)
            else:
                # The definition takes its access from the workflow; an unavailable
                # authored source is marked on its own row instead of denying the definition.
                response = workflow_flow_inspection(workflow, reader_user_id=user_id, **selectors)
        return jsonify(response)
    except WorkflowFlowDetailTooLarge as exc:
        return jsonify({'error': exc.public_message, 'code': exc.code}), 413
    except WorkflowFlowUnsupported as exc:
        return jsonify({'error': exc.public_message, 'code': exc.code}), 409
    except WorkflowDefinitionConflict as exc:
        return jsonify({'error': exc.public_message, 'code': 'workflow_flow_revision_changed'}), 409
    except WorkflowDefinitionError as exc:
        return jsonify({'error': exc.public_message, 'code': 'invalid_workflow_definition'}), 400
    except WorkflowRuntimeConflict as exc:
        return jsonify({'error': exc.public_message, 'code': exc.code}), 409
    except PermissionError:
        return jsonify({'error': 'Current access to this workflow could not be confirmed.'}), 403
    except (LookupError, CosmosResourceNotFoundError):
        return jsonify({'error': 'The selected workflow definition, run or structural node was not found.'}), 404
    except (ValueError, TypeError, RecursionError):
        return jsonify({'error': 'Invalid Flow definition or inspection request.'}), 400
    except (AzureError, RuntimeUnavailable, WorkflowResultStorageUnavailableError) as exc:
        log_event(
            '[WORKFLOW_ROUTES] Flow definition inspection failed',
            extra={'workflow_id': workflow_id, 'run_id': run_id, 'error_type': type(exc).__name__},
            level=logging.ERROR,
        )
        return jsonify({'error': 'Workflow Flow inspection is temporarily unavailable.'}), 503


# A tagging run can hold 2,000 documents, and its tasks are listed with them.
RUN_ITEMS_SHOWN = 2500


def _workflow_run_steps_response(workflow_id, run_id, *, group=False):
    """One status per step for a run, read through the run history's own access checks."""
    user_id = get_current_user_id()
    try:
        group_id = None
        if group:
            group_id, _ = _resolve_group_workflow_request_group(user_id)
            workflow = get_group_workflow(group_id, workflow_id)
            run = get_group_workflow_run(group_id, run_id)
            list_items = list_group_workflow_run_items
        else:
            workflow = get_personal_workflow(user_id, workflow_id)
            run = get_personal_workflow_run(user_id, run_id)
            list_items = list_personal_workflow_run_items
        if not workflow or not run or _normalize_identifier(run.get('workflow_id')) != _normalize_identifier(workflow_id):
            return jsonify({'error': 'Workflow run not found.'}), 404
        # The frozen definition is read here, so the run must belong to this reader as on the run's flow.
        _assert_workflow_flow_reader_scope(workflow, workflow_id, user_id, group_id=group_id, run=run, run_id=run_id)

        def read_items():
            return [_workflow_run_item_response(item, run) for item in sanitize_workflow_analysis_history(
                workflow, run, user_id, items=list_items(run_id, limit=RUN_ITEMS_SHOWN),
            )[1]]

        since = request.args.get('since')
        if since is not None and (len(since) > 64 or not since.isalnum()):
            raise PublicValueError('Invalid run summary marker.')
        response = workflow_run_steps(
            workflow, run,
            read_journal=lambda since, marker_of: workflow_execution_summary_entries(
                workflow, run_id, reader_user_id=user_id, limit=MAX_SUMMARY_EXECUTIONS,
                since=since, marker_of=marker_of,
            ),
            read_runtime=lambda: workflow_runtime_status(workflow, run_id, reader_user_id=user_id),
            read_items=read_items,
            since=since,
        )
        return jsonify({'workflow_id': workflow_id, 'run_id': run_id, **response})
    except WorkflowRuntimeConflict as exc:
        return jsonify({'error': exc.public_message, 'code': exc.code}), 409
    except AnalysisResultUnavailable:
        return jsonify({'error': 'This saved execution record could not be verified.'}), 409
    except PermissionError:
        return jsonify({'error': 'Current access to this run could not be confirmed.'}), 403
    except (LookupError, CosmosResourceNotFoundError):
        return jsonify({'error': 'Workflow run not found.'}), 404
    except (ValueError, TypeError):
        return jsonify({'error': 'This run cannot be shown step by step.'}), 400
    except (AzureError, RuntimeUnavailable, WorkflowResultStorageUnavailableError) as exc:
        log_event('[WORKFLOW_ROUTES] Run steps read failed',
                  extra={'workflow_id': workflow_id, 'run_id': run_id, 'error_type': type(exc).__name__},
                  level=logging.ERROR)
        return jsonify({'error': 'Workflow run steps are temporarily unavailable.'}), 503


def _workflow_execution_history_response(workflow_id, run_id, *, group=False, kind='execution',
                                         execution_id=None, attempt=None, representation=None, iteration=None):
    user_id = get_current_user_id()
    try:
        group_id = None
        if group:
            group_id, _ = _resolve_group_workflow_request_group(user_id)
            workflow = get_group_workflow(group_id, workflow_id)
            run = get_group_workflow_run(group_id, run_id)
        else:
            workflow = get_personal_workflow(user_id, workflow_id)
            run = get_personal_workflow_run(user_id, run_id)
        if not workflow or not run or run.get('workflow_id') != workflow_id:
            return jsonify({'error': 'Workflow run not found.'}), 404
        selectors = {}
        if 'node_id' in request.args or 'iteration_path' in request.args:
            if (
                kind != 'execution' or execution_id is not None or attempt is not None
                or 'node_id' not in request.args or 'iteration_path' not in request.args
                or set(request.args) - {'node_id', 'iteration_path', 'limit', 'group_id'}
                or any(len(values) != 1 for _, values in request.args.lists())
                or group and not request.args.get('group_id')
                or len(request.args['iteration_path']) > 2048
            ):
                raise PublicValueError('Invalid exact execution selector.')
            _assert_workflow_flow_reader_scope(
                workflow, workflow_id, user_id, group_id=group_id, run=run, run_id=run_id,
            )
            selectors = {'node_id': request.args['node_id'], 'iteration_path': json.loads(request.args['iteration_path'])}
            if not isinstance(selectors['iteration_path'], list):
                raise PublicValueError('An exact iteration path must be a JSON list.')
        if kind == 'iterations':
            response = workflow_repeat_iterations_page(
                workflow, run_id, execution_id, reader_user_id=user_id,
                cursor=request.args.get('cursor'), limit=int(request.args.get('limit', '50')),
            )
        elif kind == 'states':
            response = workflow_repeat_state_page(
                workflow, run_id, execution_id, iteration, reader_user_id=user_id,
                phase=request.args.get('phase', 'before'),
                cursor=request.args.get('cursor'), limit=int(request.args.get('limit', '50')),
            )
        elif kind == 'items':
            response = workflow_loop_items_page(
                workflow, run_id, execution_id, reader_user_id=user_id,
                cursor=request.args.get('cursor'), limit=int(request.args.get('limit', '50')),
            )
        elif attempt is not None and representation in {'records', 'provenance'}:
            reader = workflow_execution_records_page if representation == 'records' else workflow_execution_provenance_page
            response = reader(
                workflow, run_id, execution_id, attempt, reader_user_id=user_id,
                cursor=request.args.get('cursor'), limit=int(request.args.get('limit', '50')),
                **({'output': request.args.get('output', 'authoritative')} if representation == 'records' else {}),
            )
        elif attempt is not None:
            offset, limit = int(request.args.get('offset', '0')), int(request.args.get('limit', '2000'))
            if offset < 0 or not 1 <= limit <= 65536 or attempt < 1:
                raise PublicValueError('Invalid result page.')
            response = workflow_execution_result_page(
                workflow, run_id, execution_id, attempt, reader_user_id=user_id,
                output=request.args.get('output', 'authoritative'), offset=offset, limit=limit,
            )
        else:
            response = workflow_execution_history(
                workflow, run_id, reader_user_id=user_id, kind=kind, execution_id=execution_id,
                cursor=request.args.get('cursor'), limit=int(request.args.get('limit', '50')),
                **selectors,
            )
        return jsonify(response)
    except WorkflowRuntimeConflict as exc:
        return jsonify({
            'error': exc.public_message, 'code': exc.code,
            **({'reason': exc.reason} if getattr(exc, 'reason', None) in ('not_committed', 'candidate_unverified') else {}),
        }), 409
    except AnalysisResultUnavailable:
        # Lineage or integrity: a saved record doesn't check out. Sources are never re-checked here.
        return jsonify({'error': 'This saved execution record could not be verified.'}), 409
    except PermissionError:
        return jsonify({'error': 'Current access to this execution could not be confirmed.'}), 403
    except (LookupError, CosmosResourceNotFoundError):
        return jsonify({'error': 'Workflow execution or attempt not found.'}), 404
    except WorkflowRecordPageTooLarge as exc:
        return jsonify({'error': exc.public_message, 'code': exc.code, 'record_offset': exc.record_offset}), 413
    except (ValueError, TypeError, RecursionError):
        return jsonify({'error': 'Invalid execution, attempt or page request.'}), 400
    except (AzureError, RuntimeUnavailable, WorkflowResultStorageUnavailableError) as exc:
        log_event('[WORKFLOW_ROUTES] Execution history read failed',
                  extra={'workflow_id': workflow_id, 'run_id': run_id, 'error_type': type(exc).__name__},
                  level=logging.ERROR)
        return jsonify({'error': 'Workflow execution history is temporarily unavailable.'}), 503


def _workflow_loop_preview_response(*, group=False):
    # Query selection is authorized independently of a saved definition or run.
    from functions_workflow_limits import get_workflow_loop_item_limit
    from functions_workflow_loop_schema import normalize_workflow_iterable
    from functions_workflow_loop_inputs import iter_workflow_loop_documents, WorkflowLoopInputError

    user_id = get_current_user_id()
    try:
        if group:
            group_id, settings = _resolve_active_group_for_workflow_management(user_id)
            context = {'user_id': user_id, 'group_id': group_id}
        else:
            settings = get_settings()
            _assert_personal_workflow_draft_access(settings)
            context = {'user_id': user_id}
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or data.keys() - {'iterable', 'max_items'}:
            return jsonify({'error': 'Invalid loop input preview.'}), 400
        authored_limit = data.get('max_items', get_workflow_loop_item_limit(settings))
        if type(authored_limit) is not int or not 1 <= authored_limit <= 5000:
            return jsonify({'error': 'The item maximum must be an integer from 1 to 5,000.'}), 400
        limit = min(authored_limit, get_workflow_loop_item_limit(settings))
        iterable = normalize_workflow_iterable(data.get('iterable'), max_items=authored_limit)
        if iterable['kind'] == 'input':
            return jsonify({'error': 'Saved collection counts are available when their producer finishes during execution.'}), 400
        items, count, capture = [], 0, {}
        for count, entry in enumerate(iter_workflow_loop_documents(
            context, iterable, actor_user_id=user_id, max_items=limit, settings=settings, capture_metadata=capture,
        ), start=1):
            if count > limit:
                return jsonify({
                    'error': f'This selection contains at least {count} documents. Select {limit} or fewer before running.',
                    'code': 'loop_item_limit_exceeded', 'count': count, 'count_exact': False,
                    'limit': limit, 'within_limit': False,
                }), 422
            if len(items) < 50:
                items.append(entry['document'])
        if capture.get('complete') is not True or capture.get('count') != count or capture.get('count_exact') is not True:
            raise WorkflowLoopInputError(
                'The complete document selection could not be confirmed. Try the preview again.',
                code='workflow_loop_capture_incomplete',
            )
        return jsonify({
            'count': count, 'count_exact': True, 'limit': limit, 'within_limit': True,
            'items': items, 'advisory': True,
            'selection': {
                key: value for key, value in capture.items()
                if key in {'query_mode', 'exhaustive', 'ranking', 'candidate_limitations', 'candidate_window',
                           'semantic_rerank_window', 'candidate_expansion', 'candidate_expansion_rounds'}
            },
        })
    except WorkflowLoopInputError as exc:
        response = {'error': exc.public_message, 'code': getattr(exc, 'code', 'workflow_loop_input_unavailable')}
        for name in ('count', 'count_exact', 'limit'):
            if hasattr(exc, name):
                response[name] = getattr(exc, name)
        response['within_limit'] = False
        return jsonify(response), 422
    except WorkflowDefinitionError as exc:
        return jsonify({'error': exc.public_message}), 400
    except PermissionError:
        return jsonify({'error': 'Current access to the selected workspace or documents could not be confirmed.'}), 403
    except ValueError:
        return jsonify({'error': 'Invalid loop document selection or query.'}), 400
    except (AzureError, RuntimeUnavailable) as exc:
        log_event(
            '[WORKFLOW_ROUTES] Loop input preview failed',
            extra={'error_type': type(exc).__name__}, level=logging.ERROR,
        )
        return jsonify({'error': 'Loop input selection is temporarily unavailable.'}), 503


def _workflow_document_selection_preview_response(*, group=False):
    # Preview uses the same authorized read boundary as dispatch and never starts a task.
    # Keep cloud-backed selection imports at the authorized request boundary.
    from functions_document_actions import get_workflow_document_selection_limit
    from functions_workflow_document_selection import (
        DocumentSelectionError, resolve_document_selection, selection_mark_key,
    )
    from functions_workflow_limits import WorkflowLoopInputError, WorkflowLoopLimitError
    from functions_workflow_loop_inputs import iter_workflow_loop_documents

    user_id = get_current_user_id()
    try:
        if set(request.args) - ({'group_id'} if group else set()) or any(
            len(values) != 1 for _, values in request.args.lists()
        ) or (group and not request.args.get('group_id')):
            raise PublicValueError('An explicit, unambiguous workspace scope is required.')
        if group:
            group_id, settings = _resolve_active_group_for_workflow_management(user_id)
            context = {'user_id': user_id, 'group_id': group_id}
        else:
            settings = get_settings()
            _assert_personal_workflow_draft_access(settings)
            context = {'user_id': user_id}
        action = request.get_json(silent=True)
        if not isinstance(action, dict) or action.keys() - {
            'type', 'recent_window_minutes', 'document_selection', 'merge_kind', 'tagging', 'workflow_id', 'task_id',
        } or action.get('type') not in {'analyze', 'search', 'comparison', 'merge', 'choose', 'tag'} or (
            'tagging' in action and not isinstance(action['tagging'], dict)
        ):
            return jsonify({'error': 'Invalid task document selection.'}), 400
        workflow_id, task_id = action.pop('workflow_id', None), action.pop('task_id', None)
        if any(value is not None and (not isinstance(value, str) or not 1 <= len(value) <= 256)
               for value in (workflow_id, task_id)):
            return jsonify({'error': 'Invalid task document selection.'}), 400
        if workflow_id:
            # A saved task's own last run decides what is new for it. A draft has none yet.
            saved = get_group_workflow(group_id, workflow_id) if group else get_personal_workflow(user_id, workflow_id)
            context['selection_watermarks'] = (saved or {}).get('selection_watermarks') or {}
        limit = get_workflow_document_selection_limit(action['type'], settings=settings)
        details = {}
        result = resolve_document_selection(
            context, action, settings, actor_user_id=user_id, limit=limit, iter_documents=iter_workflow_loop_documents,
            mark_key=selection_mark_key(task_id), details=details,
        )
        return jsonify({
            'count': result['count'], 'count_exact': True, 'limit': limit, 'within_limit': True,
            'cutoff_ts': result['cutoff_ts'], 'items': [
                {**entry['document'], **details.get(entry['document']['document_id'], {})}
                # A tagging task reads its documents oldest first, so its author sees them in that order.
                for entry in (result['entries'][::-1] if action['type'] == 'tag' else result['entries'])[:50]
            ],
            **({'window': result['window']} if 'window' in result else {}),
            'advisory': True,
        })
    except DocumentSelectionError as exc:
        result = {'error': exc.public_message, 'code': exc.code, 'within_limit': False}
        for field in ('count', 'count_exact', 'limit'):
            if hasattr(exc, field):
                result[field] = getattr(exc, field)
        return jsonify(result), 422 if hasattr(exc, 'count') else 400
    except (WorkflowLoopInputError, WorkflowLoopLimitError) as exc:
        result = {'error': exc.public_message, 'code': exc.code, 'within_limit': False}
        for field in ('count', 'count_exact', 'limit'):
            if hasattr(exc, field):
                result[field] = getattr(exc, field)
        return jsonify(result), 422
    except PermissionError:
        return jsonify({'error': 'Current workspace access could not be confirmed.'}), 403
    except (KeyError, TypeError, ValueError):
        log_event('[WORKFLOW_DOCUMENT_SELECTION] Preview validation refused',
                  extra={'validation_code': 'document_selection_invalid'})
        return jsonify({'error': 'Invalid task document selection.'}), 400
    except (AzureError, RuntimeUnavailable) as exc:
        log_event('[WORKFLOW_ROUTES] Task selection preview unavailable',
                  extra={'error_type': type(exc).__name__}, level=logging.ERROR)
        return jsonify({'error': 'Document selection is temporarily unavailable.'}), 503


def _workflow_tagging_retry_response(workflow_id, run_id, task_id, *, group=False):
    """Have the next run try again the documents this run gave up on."""
    from functions_workflow_document_selection import selection_mark_key
    from functions_workflow_tagging import retry_given_up

    user_id = get_current_user_id()
    try:
        if group:
            group_id, _ = _resolve_active_group_for_workflow_management(user_id)
            workflow, run = get_group_workflow(group_id, workflow_id), get_group_workflow_run(group_id, run_id)
            list_items = list_group_workflow_run_items
        else:
            workflow, run = get_personal_workflow(user_id, workflow_id), get_personal_workflow_run(user_id, run_id)
            list_items = list_personal_workflow_run_items
        if not workflow or not run or _normalize_identifier(run.get('workflow_id')) != _normalize_identifier(workflow_id):
            return jsonify({'error': 'Workflow run not found.'}), 404
        if not any(str((task or {}).get('id') or '') == task_id for task, _action in tagging_tasks(workflow)):
            return jsonify({'error': 'This task no longer tags documents.'}), 404
        if workflow.get('active_run_id'):
            return jsonify({'error': 'This workflow is running. Wait until it has finished, then try again.'}), 409
        key = selection_mark_key(task_id)
        mark = (workflow.get('selection_watermarks') or {}).get(key)
        if not mark:
            return jsonify({'error': 'The next run reads all of this task\'s documents again.'}), 409
        mark, count = retry_given_up(mark, [
            item['tagging'] for item in list_items(run_id, limit=RUN_ITEMS_SHOWN)
            if item.get('task_id') == task_id and isinstance(item.get('tagging'), dict)
        ])
        if count:
            updates = {'selection_watermarks': {key: mark}}
            if group:
                update_group_workflow_runtime_fields(group_id, workflow_id, updates)
            else:
                update_personal_workflow_runtime_fields(user_id, workflow_id, updates)
        return jsonify({'success': True, 'count': count})
    except WorkflowDefinitionConflict as exc:
        return jsonify({'error': exc.public_message, 'code': exc.code}), 409
    except (LookupError, ValueError):
        return jsonify({'error': 'Workflow run not found.'}), 404
    except PermissionError:
        return jsonify({'error': 'You can\'t change this group\'s workflows.'}), 403


def _workflow_tag_creation_response(group_id=None):
    """Read or change whether workflows may create tags in a workspace."""
    from functions_workflow_tag_creation import CHANGE_ROLES, set_workspace_allows_new_tags, workspace_allows_new_tags
    from functions_workflow_tagging_policy import tag_creation_enabled

    user_id = get_current_user_id()
    try:
        if request.args:
            return jsonify({'error': 'Invalid request.'}), 400
        role = assert_group_role(
            user_id, group_id, allowed_roles=('Owner', 'Admin', 'DocumentManager', 'User'),
        ) if group_id else 'Owner'
        if request.method == 'PATCH':
            payload = request.get_json(silent=True)
            if not isinstance(payload, dict) or payload.keys() != {'allowed'} or not isinstance(payload['allowed'], bool):
                return jsonify({'error': 'Choose whether workflows can create tags.'}), 400
            if not tag_creation_enabled(get_settings()):
                return jsonify({'error': 'Your administrator doesn\'t currently allow workflows to create tags.'}), 409
            set_workspace_allows_new_tags(payload['allowed'], user_id=user_id, group_id=group_id)
        response = jsonify({
            'available': tag_creation_enabled(get_settings()), 'allowed': workspace_allows_new_tags(user_id, group_id),
            'can_change': role in CHANGE_ROLES,
        })
        response.headers['Cache-Control'] = 'no-store'
        return response
    except LookupError:
        return jsonify({'error': 'Group not found.'}), 404
    except PermissionError as exc:
        if getattr(exc, 'status_code', None) == 409:
            return jsonify({'error': 'This group is archived, so its settings can\'t be changed.'}), 409
        return jsonify({'error': 'You can\'t change this for the group.'}), 403
    except Exception as exc:
        log_event('[WORKFLOW_TAGGING] The tag creation setting could not be read or saved', extra={
            'group_id': group_id, 'error_type': type(exc).__name__,
        }, level=logging.ERROR, exceptionTraceback=True)
        return jsonify({'error': 'That couldn\'t be saved. Try again.' if request.method == 'PATCH' else 'That couldn\'t be loaded.'}), 500


def _workflow_tagging_try_response(*, group=False):
    """Ask the model about one document as a tagging task would, and change nothing."""
    from functions_workflow_runner import try_document_tagging
    from functions_workflow_tagging import TaggingBlocked
    from functions_workflow_tagging_policy import BLOCKED_MESSAGES_FOR_AUTHOR, TaggingContractError, normalize_tagging

    user_id = get_current_user_id()
    try:
        if set(request.args) - ({'group_id'} if group else set()) or (group and not request.args.get('group_id')):
            raise PublicValueError('An explicit, unambiguous workspace scope is required.')
        if group:
            group_id, settings = _resolve_active_group_for_workflow_management(user_id)
            workflow = {'user_id': user_id, 'group_id': group_id}
        else:
            settings = get_settings()
            _assert_personal_workflow_draft_access(settings)
            workflow = {'user_id': user_id}
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or payload.keys() - {'tagging', 'document_id', 'model'}:
            return jsonify({'error': 'Invalid tagging request.'}), 400
        document_id, model = payload.get('document_id'), payload.get('model') or {}
        names = ('model_endpoint_id', 'model_id', 'model_scope_type', 'model_scope_id')
        if not isinstance(document_id, str) or not 1 <= len(document_id) <= 256 or not isinstance(model, dict) or (
            model.keys() - set(names) or not all(isinstance(value, str) and len(value) <= 256 for value in model.values())
        ):
            return jsonify({'error': 'Invalid tagging request.'}), 400
        if model.get('model_id'):
            workflow.update(model, runner_type='model')
        else:
            workflow.update(runner_type='model', model_binding_summary={'mode': 'default_selection'})
        return jsonify(try_document_tagging(workflow, normalize_tagging(payload.get('tagging')), document_id, settings))
    except TaggingContractError as exc:
        return jsonify({'error': exc.public_message, 'code': exc.code}), 400
    except TaggingBlocked as exc:
        return jsonify({'error': BLOCKED_MESSAGES_FOR_AUTHOR.get(exc.code, exc.public_message), 'code': exc.code}), 409
    except PublicValueError as exc:
        return jsonify({'error': str(exc)}), 400
    except (LookupError, PermissionError):
        return jsonify({'error': 'You can\'t try this in this workspace.'}), 403
    except Exception as exc:
        log_event('[WORKFLOW_TAGGING] Trying a tagging task failed', extra={'error_type': type(exc).__name__},
                  level=logging.ERROR, exceptionTraceback=True)
        return jsonify({'error': 'The model could not be reached. Check the task\'s model and try again.'}), 502


def _group_workflow_response(workflow, user_id):
    """A group's workflow as its editor and list show it. One that tags documents says who it runs as."""
    response = _workflow_definition_response(workflow)
    if not any(is_tagging_action(action) for _task, action in tagging_tasks(workflow)):
        return response
    from functions_workflow_tagging_access import tagging_run_as

    return {**response, 'tagging_run_as': tagging_run_as(workflow, user_id=user_id)}


def _m365_admission_refusal(workflow):
    """Refuse the signed-in person before a run of a workflow that uses Microsoft 365 starts.

    Checked here because queued, durable and group runs execute later without this person.
    """
    try:
        require_m365_workflow_admission(workflow, (session.get('user') or {}).get('roles', []))
    except M365PolicyError as exc:
        return jsonify({'error': exc.payload['message'], 'code': exc.code}), 403
    except PermissionError:
        return jsonify({'error': 'You cannot run this workflow.'}), 403
    except (AzureError, RuntimeUnavailable) as exc:
        log_event('[WORKFLOW_ROUTES] Microsoft 365 run admission unavailable',
                  extra={'workflow_id': workflow.get('id'), 'error_type': type(exc).__name__}, level=logging.ERROR)
        return jsonify({'error': 'The workflow could not be started right now.'}), 503
    return None


def _queue_workflow_response(workflow, user_id):
    data = request.get_json(silent=True)
    if data is None and not request.data:
        data = {}
    if not isinstance(data, dict) or data.keys() - {'request_id'}:
        return jsonify({'error': 'Invalid workflow run request.'}), 400
    try:
        queued = queue_durable_workflow_run(
            workflow, actor_user_id=user_id, request_id=data.get('request_id'),
        )
        queued['workflow'] = _workflow_definition_response(queued['workflow'])
        queued['run'] = {key: queued['run'].get(key) for key in (
            'id', 'workflow_id', 'status', 'success', 'durable_execution', 'started_at', 'completed_at',
        )}
        return jsonify(queued), 202
    except WorkflowRuntimeConflict as exc:
        return jsonify({'error': exc.public_message, 'code': exc.code}), 409
    except (ValueError, LookupError):
        return jsonify({'error': 'The workflow could not be queued. Reload its saved definition.'}), 400
    except PermissionError:
        return jsonify({'error': 'You cannot run this workflow.'}), 403
    except (AzureError, RuntimeUnavailable) as exc:
        log_event(
            '[WORKFLOW_ROUTES] Durable workflow submission failed',
            extra={'workflow_id': workflow['id'], 'error_type': type(exc).__name__}, level=logging.ERROR,
        )
        return jsonify({'error': 'The workflow could not be queued right now.'}), 503


def _normalize_workflow_instruction_draft_input(value, max_length=WORKFLOW_INSTRUCTION_FIELD_LIMIT):
    normalized_value = re.sub(r'\s+', ' ', str(value or '')).strip()
    return normalized_value[:max_length]


def _build_workflow_instruction_messages(name, description, brief, existing_instructions):
    name = _normalize_workflow_instruction_draft_input(name, 500)
    description = _normalize_workflow_instruction_draft_input(description)
    brief = _normalize_workflow_instruction_draft_input(brief)
    existing_instructions = _normalize_workflow_instruction_draft_input(existing_instructions)

    user_sections = [
        f'Workflow name: {name or "Not provided"}',
        f'Workflow description: {description or "Not provided"}',
        f'Task brief: {brief or "Not provided"}',
    ]
    if existing_instructions:
        user_sections.append(
            f'Existing workflow instructions to improve or preserve where useful:\n{existing_instructions}'
        )

    return [
        {
            'role': 'system',
            'content': (
                'You write production-ready SimpleChat workflow instructions. '
                'Return only the finished instructions in Markdown. '
                'Be specific about the recurring task goal, inputs to inspect, output format, constraints, '
                'failure handling, and any document or URL review expectations. '
                'Do not include code fences, preambles, or commentary about how the instructions were created.'
            ),
        },
        {
            'role': 'user',
            'content': (
                '\n\n'.join(user_sections)
                + '\n\nDraft concise but complete workflow instructions that the user can edit before saving the workflow.'
            ),
        },
    ]


def _assert_personal_workflow_draft_access(settings):
    user_roles = (session.get('user') or {}).get('roles', [])
    if is_user_workflows_enabled_for_user(settings, user_roles=user_roles):
        return
    if not settings.get('allow_user_workflows', False):
        raise PublicValueError('Personal workflows are disabled.')
    raise PublicPermissionError('Personal workflows require the WorkflowUser app role.')


def _get_current_user_info_with_roles():
    user_info = get_current_user_info() or {}
    session_user = session.get('user') if isinstance(session.get('user'), dict) else {}
    if session_user.get('roles') and not user_info.get('roles'):
        user_info = dict(user_info)
        user_info['roles'] = session_user.get('roles')
    return user_info


def _assert_group_workflow_feature_enabled(group_id, settings=None):
    settings = settings or get_settings()
    if not settings.get('allow_group_workflows', False):
        raise PublicValueError('Group workflows are disabled.')
    if not is_group_workflows_enabled_for_group(settings, group_id):
        raise PublicPermissionError('This group is not assigned to use workflows.')
    return settings


def _resolve_active_group_for_workflows(user_id, allowed_roles=GROUP_WORKFLOW_MEMBER_ROLES):
    # A run's results are written from the group's documents, so reading them needs its agreement.
    group_id = _normalize_identifier(request.args.get('group_id') or request.args.get('groupId'))
    if group_id:
        assert_group_role(user_id, group_id, allowed_roles=allowed_roles, agreement='open')
    else:
        group_id = require_active_group(user_id, allowed_roles=allowed_roles, agreement='open')
    settings = _assert_group_workflow_feature_enabled(group_id)
    return group_id, settings


def _resolve_group_workflow_request_group(user_id, allowed_roles=GROUP_WORKFLOW_MEMBER_ROLES):
    return _resolve_active_group_for_workflows(user_id, allowed_roles=allowed_roles)


def _resolve_active_group_for_workflow_management(user_id):
    settings = get_settings()
    allowed_roles = get_group_workflow_management_roles(settings)
    group_id, _ = _resolve_group_workflow_request_group(user_id, allowed_roles=allowed_roles)
    _assert_group_workflow_feature_enabled(group_id, settings=settings)
    return group_id, settings


def _serialize_workflow_file_sync_source(scope_type, scope_id, source):
    sanitized_source = sanitize_file_sync_source(source)
    source_name = str(sanitized_source.get('name') or sanitized_source.get('id') or '').strip()
    scope_label = {
        FILE_SYNC_SCOPE_PERSONAL: 'Personal',
        FILE_SYNC_SCOPE_GROUP: 'Group',
        FILE_SYNC_SCOPE_PUBLIC: 'Public',
    }.get(scope_type, scope_type.title())
    return {
        'scope_type': scope_type,
        'scope_id': scope_id,
        'source_id': str(sanitized_source.get('id') or '').strip(),
        'name': source_name,
        'source_type': str(sanitized_source.get('source_type') or '').strip(),
        'enabled': sanitized_source.get('enabled') is not False,
        'label': f'{source_name} ({scope_label})' if source_name else scope_label,
    }


def _collect_workflow_file_sync_sources(user_id):
    """Return ``(personal_file_sync_enabled, sources)``: the File Sync sources a personal workflow can use."""
    return collect_personal_workflow_file_sync_sources(
        user_id,
        get_settings(),
        _get_current_user_info_with_roles(),
        serialize=_serialize_workflow_file_sync_source,
    )


def _group_workflow_file_sync_enabled(group_id, settings=None):
    """Return whether the caller may use File Sync in this group, by the same check a group workflow save makes."""
    return is_file_sync_enabled_for_group(
        settings or get_settings(),
        group_id,
        user_info=_get_current_user_info_with_roles(),
    )


def _collect_group_workflow_file_sync_sources(user_id, group_id, settings=None):
    """Return the caller's File Sync state for the group and, when it is on, the group's sources."""
    if not _group_workflow_file_sync_enabled(group_id, settings):
        return False, []

    return True, [
        _serialize_workflow_file_sync_source(FILE_SYNC_SCOPE_GROUP, group_id, source)
        for source in list_file_sync_sources(FILE_SYNC_SCOPE_GROUP, group_id)
        if source.get('id')
    ]


def _force_group_document_action_scope(action_config, group_id):
    """Keep a resumed group workflow document action inside the owning group workspace."""
    action_config = dict(action_config) if isinstance(action_config, dict) else {'type': DOCUMENT_ACTION_TYPE_NONE}
    if action_config.get('type') == DOCUMENT_ACTION_TYPE_NONE:
        return action_config

    action_config['doc_scope'] = 'group'
    action_config['active_group_ids'] = [group_id]
    action_config['active_public_workspace_id'] = []
    return action_config


def _narrow_analyze_action_to_documents(action_config, document_ids, group_ids, public_workspace_ids):
    """Point an analyze action at a specific document set, or disable it when empty."""
    action_config = action_config if isinstance(action_config, dict) else {}
    if action_config.get('type') != DOCUMENT_ACTION_TYPE_ANALYZE:
        return None
    if not document_ids:
        return {'type': DOCUMENT_ACTION_TYPE_NONE}

    narrowed_action = dict(action_config)
    narrowed_action.update({
        'document_ids': list(document_ids),
        'doc_scope': 'all',
        'active_group_ids': group_ids or list(action_config.get('active_group_ids') or []),
        'active_public_workspace_id': public_workspace_ids or list(action_config.get('active_public_workspace_id') or []),
    })
    return narrowed_action


def _build_resume_failed_workflow(workflow, failed_items):
    action_config = workflow.get('document_action') if isinstance(workflow.get('document_action'), dict) else {}
    tasks = workflow.get('tasks') if isinstance(workflow.get('tasks'), list) else []
    task_analyze_ids = {
        _normalize_identifier(task.get('id'))
        for task in tasks
        if isinstance(task, dict)
        and isinstance(task.get('document_action'), dict)
        and task['document_action'].get('type') == DOCUMENT_ACTION_TYPE_ANALYZE
    }
    if action_config.get('type') != DOCUMENT_ACTION_TYPE_ANALYZE and not task_analyze_ids:
        raise PublicValueError('Resume failed items currently supports Analyze workflows.')

    document_ids = []
    document_ids_by_task = {}
    group_ids = []
    public_workspace_ids = []
    for item in failed_items:
        document_id = _normalize_identifier(item.get('document_id'))
        if document_id and document_id not in document_ids:
            document_ids.append(document_id)
        task_id = _normalize_identifier(item.get('task_id'))
        if document_id and task_id:
            task_documents = document_ids_by_task.setdefault(task_id, [])
            if document_id not in task_documents:
                task_documents.append(document_id)
        # The workspace File Sync read the document from: its own fields from 1.0.207, and
        # ``scope_type`` / ``scope_id`` on items saved before.
        saved_before = 'file_sync_scope_type' not in item
        scope_type = _normalize_identifier(
            item.get('scope_type' if saved_before else 'file_sync_scope_type'),
        ).lower()
        scope_id = _normalize_identifier(item.get('scope_id' if saved_before else 'file_sync_scope_id'))
        if scope_type == FILE_SYNC_SCOPE_GROUP and scope_id and scope_id not in group_ids:
            group_ids.append(scope_id)
        elif scope_type == FILE_SYNC_SCOPE_PUBLIC and scope_id and scope_id not in public_workspace_ids:
            public_workspace_ids.append(scope_id)

    if not document_ids:
        raise PublicValueError('No failed document items are available to resume.')

    resume_workflow = dict(workflow)
    resume_action = _narrow_analyze_action_to_documents(
        action_config,
        document_ids,
        group_ids,
        public_workspace_ids,
    ) or dict(action_config)
    resume_workflow['document_action'] = resume_action
    resume_workflow['analyze'] = build_analyze_config(resume_action)

    if tasks:
        # Task document actions take precedence at run time, so narrow them too or the
        # resume would re-run every document the task originally targeted.
        resume_tasks = []
        for task in tasks:
            resume_task = dict(task) if isinstance(task, dict) else {}
            task_id = _normalize_identifier(resume_task.get('id'))
            narrowed_task_action = _narrow_analyze_action_to_documents(
                resume_task.get('document_action'),
                document_ids_by_task.get(task_id, [] if document_ids_by_task else document_ids),
                group_ids,
                public_workspace_ids,
            )
            if narrowed_task_action is not None:
                resume_task['document_action'] = narrowed_task_action
            resume_tasks.append(resume_task)
        resume_workflow['tasks'] = resume_tasks

    resume_workflow['file_sync'] = {
        'enabled': False,
        'wait_mode': 'complete',
        'continue_mode': 'always',
        'use_changed_documents': False,
        'sources': [],
    }
    resume_workflow['task_prompt'] = (
        f"{workflow.get('task_prompt', '')}\n\n"
        f"Resume only the {len(document_ids)} document(s) that failed in the previous workflow run."
    ).strip()
    return resume_workflow


def _prepare_workflow_url_access_payload(payload, user_id):
    payload = payload if isinstance(payload, dict) else {}
    settings = get_settings()
    current_user_roles = (session.get('user') or {}).get('roles', [])
    tasks = payload.get('tasks') if isinstance(payload.get('tasks'), list) else []
    configurations = [payload.get('chat_execution'), *[
        task.get('chat_execution') for task in tasks if isinstance(task, dict)
    ]]
    automatic = any(isinstance(item, dict) and item.get('mode') == 'orchestration' for item in configurations) or (
        not payload.get('id') and 'chat_execution' not in payload
        and settings.get('enable_chat_orchestration') is True
    )
    selected = {
        identity for item in configurations if isinstance(item, dict) and item.get('mode') == 'selected'
        for identity in (item.get('required_capabilities') if isinstance(item.get('required_capabilities'), list) else [])
        if isinstance(identity, str)
    }
    # Grants are captured from the signed-in user's claims, never browser or assistant fields.
    for prefix, capable, has_role in (
        ('url_access', is_url_access_enabled_for_user(settings, user_roles=current_user_roles),
         has_url_access_app_role(current_user_roles)),
        ('deep_research', is_source_review_enabled_for_user(
            settings, user_id, user_roles=current_user_roles,
         ), has_deep_research_app_role(current_user_roles)),
    ):
        capability = 'url_fetch' if prefix == 'url_access' else 'deep_research'
        requested = automatic or capability in selected or (
            prefix == 'url_access' and _normalize_bool(payload.get('url_access_enabled'))
        )
        authorized = bool(requested and capable and has_role)
        payload[f'{prefix}_authorized'] = authorized
        payload[f'{prefix}_authorized_by'] = user_id if authorized else ''
        payload[f'{prefix}_authorized_at'] = datetime.now(timezone.utc).isoformat() if authorized else ''
        if capability in selected and not capable:
            raise PublicPermissionError('A selected chat capability is not available to this user.')
    url_access_requested = _normalize_bool(payload.get('url_access_enabled'))
    if not url_access_requested:
        return payload

    if not is_url_access_enabled_for_user(settings, user_roles=current_user_roles):
        if is_url_access_enabled(settings):
            raise PublicPermissionError('URL Access requires the UrlAccessUser app role.')
        raise PublicPermissionError('URL Access is disabled by an administrator.')

    validation_result = validate_url_access_request(
        payload.get('task_prompt', ''),
        settings,
        URL_ACCESS_CONTEXT_WORKFLOW,
        user_roles=current_user_roles,
    )
    if not validation_result.get('allowed'):
        limit = validation_result.get('limit') or get_url_access_max_urls(URL_ACCESS_CONTEXT_WORKFLOW, settings)
        if validation_result.get('reason') == 'url_count_exceeded':
            raise PublicValueError(f'URL Access workflows support up to {limit} URL(s) per run.')
        if validation_result.get('reason') == 'url_access_role_required':
            raise PublicPermissionError('URL Access requires the UrlAccessUser app role.')
        raise PublicPermissionError('URL Access is disabled by an administrator.')

    payload['url_access_authorized'] = has_url_access_app_role(current_user_roles)
    payload['url_access_authorized_by'] = user_id if payload['url_access_authorized'] else ''
    payload['url_access_authorized_at'] = datetime.now(timezone.utc).isoformat() if payload['url_access_authorized'] else ''
    return payload


def _load_workflow_conversation(user_id, conversation_id):
    if not conversation_id:
        return None

    try:
        conversation = config.cosmos_conversations_container.read_item(
            item=conversation_id,
            partition_key=conversation_id,
        )
    except CosmosResourceNotFoundError as exc:
        raise PublicValueError('Workflow conversation not found.') from exc

    if conversation.get('user_id') != user_id:
        raise PublicPermissionError('Forbidden')
    if conversation.get('chat_type') != 'workflow':
        raise PublicValueError('Workflow activity is only available for workflow conversations.')
    return {key: value for key, value in conversation.items() if not str(key).startswith('_')}


def _load_group_workflow_conversation(group_id, conversation_id):
    if not conversation_id:
        return None

    try:
        conversation = config.cosmos_conversations_container.read_item(
            item=conversation_id,
            partition_key=conversation_id,
        )
    except CosmosResourceNotFoundError as exc:
        raise PublicValueError('Workflow conversation not found.') from exc

    if conversation.get('chat_type') != 'workflow':
        raise PublicValueError('Workflow activity is only available for workflow conversations.')
    if _normalize_identifier(conversation.get('group_id')) != _normalize_identifier(group_id):
        raise PublicPermissionError('Forbidden')
    return {key: value for key, value in conversation.items() if not str(key).startswith('_')}


def _resolve_workflow_activity_context(user_id, conversation_id='', workflow_id='', run_id=''):
    workflow_id = _normalize_identifier(workflow_id)
    conversation_id = _normalize_identifier(conversation_id)
    run_id = _normalize_identifier(run_id)

    if not any([conversation_id, workflow_id, run_id]):
        raise PublicValueError('A workflow activity request needs a conversation, workflow, or run identifier.')

    workflow = get_personal_workflow(user_id, workflow_id) if workflow_id else None
    run_record = get_personal_workflow_run(user_id, run_id) if run_id else None

    if run_id and not run_record:
        raise PublicValueError('Workflow run not found.')

    if run_record and workflow_id and _normalize_identifier(run_record.get('workflow_id')) != workflow_id:
        raise PublicValueError('The requested run does not belong to this workflow.')

    if run_record and not workflow:
        workflow = get_personal_workflow(user_id, run_record.get('workflow_id'))

    if not conversation_id:
        conversation_id = _normalize_identifier((run_record or {}).get('conversation_id') or (workflow or {}).get('conversation_id'))

    conversation = _load_workflow_conversation(user_id, conversation_id) if conversation_id else None

    if conversation and workflow_id and _normalize_identifier(conversation.get('workflow_id')) not in {'', workflow_id}:
        raise PublicValueError('The requested conversation does not belong to this workflow.')

    if not workflow and conversation:
        workflow = get_personal_workflow(user_id, conversation.get('workflow_id'))

    if not run_record and conversation_id:
        run_record = get_latest_personal_workflow_run_for_conversation(
            user_id,
            conversation_id,
            workflow_id=_normalize_identifier((workflow or {}).get('id')) or workflow_id,
        )

    if run_record and conversation_id and _normalize_identifier(run_record.get('conversation_id')) not in {'', conversation_id}:
        raise PublicValueError('The requested run does not belong to this workflow conversation.')

    thoughts = []
    if run_record and conversation_id and _normalize_identifier(run_record.get('assistant_message_id')):
        thoughts = get_thoughts_for_message(
            conversation_id,
            run_record.get('assistant_message_id'),
            user_id,
        )

    pending_actions = []
    if run_record or conversation_id or workflow_id:
        raw_pending_actions = list_msgraph_pending_actions(
            user_id,
            conversation_id=conversation_id or _normalize_identifier((run_record or {}).get('conversation_id')),
            workflow_id=workflow_id or _normalize_identifier((workflow or {}).get('id')),
            run_id=_normalize_identifier((run_record or {}).get('id')),
            limit=100,
        )
        pending_actions = [
            sanitize_msgraph_pending_action_for_client(action, viewer_user_id=user_id)
            for action in raw_pending_actions
        ]

    run_record, _, analysis_access_available = sanitize_workflow_analysis_history(workflow, run_record, user_id)
    if not analysis_access_available:
        thoughts = []
        pending_actions = []
    return build_workflow_activity_snapshot(
        run_record=run_record,
        workflow=workflow,
        conversation=conversation,
        thoughts=thoughts,
        pending_actions=pending_actions,
    )


def _resolve_group_workflow_activity_context(user_id, group_id, conversation_id='', workflow_id='', run_id=''):
    assert_group_role(user_id, group_id, allowed_roles=GROUP_WORKFLOW_MEMBER_ROLES, agreement='open')
    _assert_group_workflow_feature_enabled(group_id)

    workflow_id = _normalize_identifier(workflow_id)
    conversation_id = _normalize_identifier(conversation_id)
    run_id = _normalize_identifier(run_id)

    if not any([conversation_id, workflow_id, run_id]):
        raise PublicValueError('A workflow activity request needs a conversation, workflow, or run identifier.')

    workflow = get_group_workflow(group_id, workflow_id) if workflow_id else None
    run_record = get_group_workflow_run(group_id, run_id) if run_id else None

    if run_id and not run_record:
        raise PublicValueError('Workflow run not found.')

    if run_record and workflow_id and _normalize_identifier(run_record.get('workflow_id')) != workflow_id:
        raise PublicValueError('The requested run does not belong to this workflow.')

    if run_record and not workflow:
        workflow = get_group_workflow(group_id, run_record.get('workflow_id'))

    if not conversation_id:
        conversation_id = _normalize_identifier((run_record or {}).get('conversation_id') or (workflow or {}).get('conversation_id'))

    conversation = _load_group_workflow_conversation(group_id, conversation_id) if conversation_id else None

    if conversation and workflow_id and _normalize_identifier(conversation.get('workflow_id')) not in {'', workflow_id}:
        raise PublicValueError('The requested conversation does not belong to this workflow.')

    if not workflow and conversation:
        workflow = get_group_workflow(group_id, conversation.get('workflow_id'))

    if not run_record and conversation_id:
        run_record = get_latest_group_workflow_run_for_conversation(
            group_id,
            conversation_id,
            workflow_id=_normalize_identifier((workflow or {}).get('id')) or workflow_id,
        )

    if run_record and conversation_id and _normalize_identifier(run_record.get('conversation_id')) not in {'', conversation_id}:
        raise PublicValueError('The requested run does not belong to this workflow conversation.')

    run_owner_user_id = _normalize_identifier(
        (run_record or {}).get('user_id')
        or (workflow or {}).get('user_id')
        or user_id
    )

    thoughts = []
    if run_record and conversation_id and _normalize_identifier(run_record.get('assistant_message_id')):
        thoughts = get_thoughts_for_message(
            conversation_id,
            run_record.get('assistant_message_id'),
            run_owner_user_id,
        )

    pending_actions = []
    if run_record or conversation_id or workflow_id:
        raw_pending_actions = list_msgraph_pending_actions(
            _normalize_identifier(
                (run_record or {}).get('m365_run_as_user_id')
                or (workflow or {}).get('m365_run_as_user_id')
                or run_owner_user_id
            ),
            conversation_id=conversation_id or _normalize_identifier((run_record or {}).get('conversation_id')),
            workflow_id=workflow_id or _normalize_identifier((workflow or {}).get('id')),
            run_id=_normalize_identifier((run_record or {}).get('id')),
            limit=100,
        )
        pending_actions = [
            sanitize_msgraph_pending_action_for_client(action, viewer_user_id=user_id)
            for action in raw_pending_actions
        ]

    run_record, _, analysis_access_available = sanitize_workflow_analysis_history(workflow, run_record, user_id)
    if not analysis_access_available:
        thoughts = []
        pending_actions = []
    return build_workflow_activity_snapshot(
        run_record=run_record,
        workflow=workflow,
        conversation=conversation,
        thoughts=thoughts,
        pending_actions=pending_actions,
    )


def _stream_workflow_activity(user_id, conversation_id='', workflow_id='', run_id=''):
    last_payload = None
    terminal_snapshots_seen = 0

    yield 'retry: 750\n\n'

    for _ in range(300):
        try:
            snapshot = _resolve_workflow_activity_context(
                user_id, conversation_id=conversation_id, workflow_id=workflow_id, run_id=run_id,
            )
        except AnalysisResultUnavailable:
            # A saved record that fails its lineage check; source documents are never re-checked here.
            yield 'event: error\ndata: {"error":"Workflow activity is no longer available.","code":"activity_unavailable"}\n\n'
            return
        payload = json.dumps(snapshot, default=str, sort_keys=True)

        if payload != last_payload:
            last_payload = payload
            yield f'data: {payload}\n\n'
        else:
            yield ': keep-alive\n\n'

        run_status = str(((snapshot.get('run') or {}).get('status') or '')).strip().lower()
        if run_status and run_status not in ({'running', 'cancelling'} | M365_ACTIVE_STATES) and not snapshot.get('live'):
            terminal_snapshots_seen += 1
            if terminal_snapshots_seen >= 2:
                break
        else:
            terminal_snapshots_seen = 0

        time.sleep(0.5)


def _stream_group_workflow_activity(user_id, group_id, conversation_id='', workflow_id='', run_id=''):
    last_payload = None
    terminal_snapshots_seen = 0

    yield 'retry: 750\n\n'

    for _ in range(300):
        try:
            snapshot = _resolve_group_workflow_activity_context(
                user_id, group_id, conversation_id=conversation_id, workflow_id=workflow_id, run_id=run_id,
            )
        except AnalysisResultUnavailable:
            # A saved record that fails its lineage check; source documents are never re-checked here.
            yield 'event: error\ndata: {"error":"Workflow activity is no longer available.","code":"activity_unavailable"}\n\n'
            return
        payload = json.dumps(snapshot, default=str, sort_keys=True)

        if payload != last_payload:
            last_payload = payload
            yield f'data: {payload}\n\n'
        else:
            yield ': keep-alive\n\n'

        run_status = str(((snapshot.get('run') or {}).get('status') or '')).strip().lower()
        if run_status and run_status not in ({'running', 'cancelling'} | M365_ACTIVE_STATES) and not snapshot.get('live'):
            terminal_snapshots_seen += 1
            if terminal_snapshots_seen >= 2:
                break
        else:
            terminal_snapshots_seen = 0

        time.sleep(0.5)


def _workflow_assist_client(settings):
    """The draft-instructions deployment's client and model name, for the AI workflow assistant."""
    return _resolve_agent_instruction_client(settings)


def _read_workflow_assist_body():
    """The assist request body as strict JSON. A body that declares too many bytes is refused unread."""
    if not request.is_json:
        raise WorkflowAssistError('invalid_request', 'The request body must be a JSON object.')
    declared = request.content_length
    if declared is not None and declared > ASSIST_MAX_BODY_BYTES:
        raise WorkflowAssistError('request_too_large')
    try:
        raw = (
            request.get_data(cache=False)
            if declared is not None
            else request.stream.read(ASSIST_MAX_BODY_BYTES + 1)
        )
    except RequestEntityTooLarge:
        raise WorkflowAssistError('request_too_large') from None
    except BadRequest:
        raise WorkflowAssistError('invalid_request', 'The request body must be a JSON object.') from None
    return parse_assist_body(raw)


def _workflow_assist_response(payload, status, *, retry_after=None, user_id=None):
    """The assist answer as strict JSON, uncached.

    ``jsonify`` would write a non-finite number as ``NaN``, which the browser's ``response.json()``
    cannot read, so such a payload is answered with the content-free ``assistant_failed`` instead.
    """
    try:
        body = json.dumps(payload, allow_nan=False, sort_keys=True)
    except (TypeError, ValueError, RecursionError) as exc:
        log_event(
            '[WORKFLOW_ASSIST] Assist response could not be serialized',
            extra={'status': status, 'error_type': type(exc).__name__, 'failure_code': 'assistant_failed'},
            level=logging.ERROR,
        )
        failure = WorkflowAssistError('assistant_failed')
        body = json.dumps(failure.payload(), allow_nan=False, sort_keys=True)
        status, retry_after = failure.status, None
    response = current_app.response_class(f'{body}\n', status=status, mimetype='application/json')
    # The body carries the caller's draft, so no cache keeps it.
    response.headers['Cache-Control'] = 'no-store, private'
    if retry_after is not None:
        response.headers['Retry-After'] = str(retry_after)
    return response


def register_route_backend_workflows(bp):
    bp.after_request(_workflow_inspection_cache_response)

    @bp.route('/api/workflows/m365-run-as-users', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def m365_workflow_run_as_users():
        actor_id = get_current_user_id()
        scope = request.args.get('scope', 'personal')
        if scope not in {'personal', 'group'}:
            return jsonify({'error': 'Unsupported workflow scope.'}), 400
        user_info = get_current_user_info() or {}
        users = {
            actor_id: {
                'id': actor_id,
                'display_name': user_info.get('displayName')
                or user_info.get('name') or user_info.get('email') or actor_id,
            }
        }
        if scope == 'group':
            group_id = str(request.args.get('group_id') or '').strip()
            if not group_id:
                return jsonify({'error': 'Select a group for this workflow.'}), 400
            try:
                assert_group_role(
                    actor_id, group_id,
                    allowed_roles=get_group_workflow_management_roles(get_settings()),
                )
                group = find_group_by_id(group_id)
                if not group:
                    return jsonify({'error': 'Group not found.'}), 404
                members = [
                    group.get('owner') or {},
                    *(group.get('admins') or []),
                    *(group.get('documentManagers') or []),
                    *(group.get('users') or []),
                ]
                for member in members:
                    member_id = str(member.get('userId') or member.get('id') or '').strip()
                    if member_id:
                        users[member_id] = {
                            'id': member_id,
                            'display_name': member.get('displayName')
                            or member.get('email') or member_id,
                        }
            except PermissionError:
                return jsonify({'error': 'You cannot configure this group workflow.'}), 403
            except LookupError:
                return jsonify({'error': 'Group not found.'}), 404
        return jsonify({'users': list(users.values())})

    @bp.route('/api/user/workflows/<workflow_id>/flow', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def get_user_workflow_flow(workflow_id):
        return _workflow_flow_response(workflow_id)

    @bp.route('/api/group/workflows/<workflow_id>/flow', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def get_group_workflow_flow(workflow_id):
        return _workflow_flow_response(workflow_id, group=True)

    @bp.route('/api/user/workflows/<workflow_id>/runs/<run_id>/flow', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def get_user_workflow_run_flow(workflow_id, run_id):
        return _workflow_flow_response(workflow_id, run_id)

    @bp.route('/api/group/workflows/<workflow_id>/runs/<run_id>/flow', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def get_group_workflow_run_flow(workflow_id, run_id):
        return _workflow_flow_response(workflow_id, run_id, group=True)

    @bp.route('/api/user/workflows/flow-preview', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def preview_user_workflow_flow():
        return _workflow_flow_response(preview=True)

    @bp.route('/api/group/workflows/flow-preview', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def preview_group_workflow_flow():
        return _workflow_flow_response(group=True, preview=True)

    @bp.route('/api/user/workflows/<workflow_id>/runs/<run_id>/executions/<execution_id>/iterations', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def get_user_workflow_repeat_iterations(workflow_id, run_id, execution_id):
        return _workflow_execution_history_response(workflow_id, run_id, execution_id=execution_id, kind='iterations')

    @bp.route('/api/group/workflows/<workflow_id>/runs/<run_id>/executions/<execution_id>/iterations', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def get_group_workflow_repeat_iterations(workflow_id, run_id, execution_id):
        return _workflow_execution_history_response(
            workflow_id, run_id, group=True, execution_id=execution_id, kind='iterations',
        )

    @bp.route('/api/user/workflows/<workflow_id>/runs/<run_id>/executions/<execution_id>/iterations/<int:iteration>/state', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def get_user_workflow_repeat_state(workflow_id, run_id, execution_id, iteration):
        return _workflow_execution_history_response(
            workflow_id, run_id, execution_id=execution_id, iteration=iteration, kind='states',
        )

    @bp.route('/api/group/workflows/<workflow_id>/runs/<run_id>/executions/<execution_id>/iterations/<int:iteration>/state', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def get_group_workflow_repeat_state(workflow_id, run_id, execution_id, iteration):
        return _workflow_execution_history_response(
            workflow_id, run_id, group=True, execution_id=execution_id, iteration=iteration, kind='states',
        )

    @bp.route('/api/user/workflows/loop-inputs/preview', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def preview_user_workflow_loop_inputs():
        return _workflow_loop_preview_response()

    @bp.route('/api/group/workflows/loop-inputs/preview', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def preview_group_workflow_loop_inputs():
        return _workflow_loop_preview_response(group=True)

    @bp.route('/api/user/workflows/document-selection/preview', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def preview_user_workflow_document_selection():
        return _workflow_document_selection_preview_response()

    @bp.route('/api/group/workflows/document-selection/preview', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def preview_group_workflow_document_selection():
        return _workflow_document_selection_preview_response(group=True)

    @bp.route('/api/user/workflow-tag-creation', methods=['GET', 'PATCH'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def user_workflow_tag_creation():
        return _workflow_tag_creation_response()

    @bp.route('/api/groups/<group_id>/workflow-tag-creation', methods=['GET', 'PATCH'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def group_workflow_tag_creation(group_id):
        return _workflow_tag_creation_response(group_id)

    @bp.route('/api/user/workflows/document-tagging/try', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def try_user_workflow_tagging():
        return _workflow_tagging_try_response()

    @bp.route('/api/group/workflows/document-tagging/try', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def try_group_workflow_tagging():
        return _workflow_tagging_try_response(group=True)

    @bp.route('/api/user/workflows/<workflow_id>/runs/<run_id>/executions/<execution_id>/items', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def get_user_workflow_loop_items(workflow_id, run_id, execution_id):
        return _workflow_execution_history_response(workflow_id, run_id, execution_id=execution_id, kind='items')

    @bp.route('/api/group/workflows/<workflow_id>/runs/<run_id>/executions/<execution_id>/items', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def get_group_workflow_loop_items(workflow_id, run_id, execution_id):
        return _workflow_execution_history_response(workflow_id, run_id, group=True, execution_id=execution_id, kind='items')

    @bp.route('/api/user/workflows/<workflow_id>/runs/<run_id>/executions/<execution_id>/attempts/<int:attempt>/records', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def get_user_workflow_execution_records(workflow_id, run_id, execution_id, attempt):
        return _workflow_execution_history_response(
            workflow_id, run_id, execution_id=execution_id, attempt=attempt, representation='records',
        )

    @bp.route('/api/group/workflows/<workflow_id>/runs/<run_id>/executions/<execution_id>/attempts/<int:attempt>/records', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def get_group_workflow_execution_records(workflow_id, run_id, execution_id, attempt):
        return _workflow_execution_history_response(
            workflow_id, run_id, group=True, execution_id=execution_id, attempt=attempt, representation='records',
        )

    @bp.route('/api/user/workflows/<workflow_id>/runs/<run_id>/executions/<execution_id>/attempts/<int:attempt>/provenance', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def get_user_workflow_execution_provenance(workflow_id, run_id, execution_id, attempt):
        return _workflow_execution_history_response(
            workflow_id, run_id, execution_id=execution_id, attempt=attempt, representation='provenance',
        )

    @bp.route('/api/group/workflows/<workflow_id>/runs/<run_id>/executions/<execution_id>/attempts/<int:attempt>/provenance', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def get_group_workflow_execution_provenance(workflow_id, run_id, execution_id, attempt):
        return _workflow_execution_history_response(
            workflow_id, run_id, group=True, execution_id=execution_id, attempt=attempt, representation='provenance',
        )

    @bp.route('/api/user/workflows/<workflow_id>/runs/<run_id>/steps', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def get_user_workflow_run_steps(workflow_id, run_id):
        return _workflow_run_steps_response(workflow_id, run_id)

    @bp.route('/api/group/workflows/<workflow_id>/runs/<run_id>/steps', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def get_group_workflow_run_steps(workflow_id, run_id):
        return _workflow_run_steps_response(workflow_id, run_id, group=True)

    @bp.route('/api/user/workflows/<workflow_id>/runs/<run_id>/executions', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def get_user_workflow_executions(workflow_id, run_id):
        return _workflow_execution_history_response(workflow_id, run_id)

    @bp.route('/api/group/workflows/<workflow_id>/runs/<run_id>/executions', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def get_group_workflow_executions(workflow_id, run_id):
        return _workflow_execution_history_response(workflow_id, run_id, group=True)

    @bp.route('/api/user/workflows/<workflow_id>/runs/<run_id>/executions/<execution_id>/attempts', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def get_user_workflow_execution_attempts(workflow_id, run_id, execution_id):
        return _workflow_execution_history_response(workflow_id, run_id, execution_id=execution_id, kind='attempt')

    @bp.route('/api/group/workflows/<workflow_id>/runs/<run_id>/executions/<execution_id>/attempts', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def get_group_workflow_execution_attempts(workflow_id, run_id, execution_id):
        return _workflow_execution_history_response(workflow_id, run_id, group=True, execution_id=execution_id, kind='attempt')

    @bp.route('/api/user/workflows/<workflow_id>/runs/<run_id>/executions/<execution_id>/attempts/<int:attempt>/result', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def get_user_workflow_execution_result(workflow_id, run_id, execution_id, attempt):
        return _workflow_execution_history_response(workflow_id, run_id, execution_id=execution_id, attempt=attempt)

    @bp.route('/api/group/workflows/<workflow_id>/runs/<run_id>/executions/<execution_id>/attempts/<int:attempt>/result', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def get_group_workflow_execution_result(workflow_id, run_id, execution_id, attempt):
        return _workflow_execution_history_response(workflow_id, run_id, group=True, execution_id=execution_id, attempt=attempt)

    @bp.route('/api/user/workflows/<workflow_id>/runs/<run_id>/runtime/decisions', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def get_user_workflow_decisions(workflow_id, run_id):
        return _workflow_execution_history_response(workflow_id, run_id, kind='decision')

    @bp.route('/api/group/workflows/<workflow_id>/runs/<run_id>/runtime/decisions', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def get_group_workflow_decisions(workflow_id, run_id):
        return _workflow_execution_history_response(workflow_id, run_id, group=True, kind='decision')

    @bp.route('/api/user/workflows/<workflow_id>/runs/<run_id>/runtime', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def get_user_workflow_runtime(workflow_id, run_id):
        return _workflow_runtime_response(workflow_id, run_id)

    @bp.route('/api/user/workflows/<workflow_id>/runs/<run_id>/runtime/decision', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def decide_user_workflow_runtime(workflow_id, run_id):
        return _workflow_runtime_response(workflow_id, run_id, action='decision')

    @bp.route('/api/user/workflows/<workflow_id>/runs/<run_id>/runtime/resume', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def resume_user_workflow_runtime(workflow_id, run_id):
        return _workflow_runtime_response(workflow_id, run_id, action='resume')

    @bp.route('/api/group/workflows/<workflow_id>/runs/<run_id>/runtime', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def get_group_workflow_runtime(workflow_id, run_id):
        return _workflow_runtime_response(workflow_id, run_id, group=True)

    @bp.route('/api/group/workflows/<workflow_id>/runs/<run_id>/runtime/decision', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def decide_group_workflow_runtime(workflow_id, run_id):
        return _workflow_runtime_response(workflow_id, run_id, group=True, action='decision')

    @bp.route('/api/group/workflows/<workflow_id>/runs/<run_id>/runtime/resume', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def resume_group_workflow_runtime(workflow_id, run_id):
        return _workflow_runtime_response(workflow_id, run_id, group=True, action='resume')

    @bp.route('/api/workflows/draft-instructions', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def draft_workflow_instructions():
        settings = get_settings()
        request_data = request.get_json(silent=True) or {}
        user_id = get_current_user_id()
        workflow_scope = str(request_data.get('workflow_scope') or 'personal').strip().lower()

        try:
            if workflow_scope == 'group':
                _resolve_active_group_for_workflow_management(user_id)
            elif workflow_scope == 'personal':
                _assert_personal_workflow_draft_access(settings)
                # Runs after the personal access check so its 400 and role 403 keep precedence;
                # the assistant helper also returns False when personal workflows are unavailable.
                if not is_workflow_assistant_enabled_for_user(
                    settings,
                    user_roles=(session.get('user') or {}).get('roles', []),
                ):
                    return jsonify({
                        'error': 'The AI workflow assistant is not available.',
                        'code': 'workflow_assistant_disabled',
                    }), 403
            else:
                return jsonify({'error': 'Invalid workflow scope.'}), 400
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400
        except (LookupError, PermissionError) as exc:
            return jsonify({'error': str(exc)}), 403

        name = request_data.get('name')
        description = request_data.get('description')
        brief = request_data.get('brief')
        existing_instructions = request_data.get('existing_instructions')
        if not any(str(value or '').strip() for value in (name, description, brief, existing_instructions)):
            return jsonify({'error': 'Provide a task brief, workflow name, description, or existing instructions.'}), 400

        try:
            client, model_name = _resolve_agent_instruction_client(settings)
            messages = _build_workflow_instruction_messages(
                name,
                description,
                brief,
                existing_instructions,
            )
            response = client.chat.completions.create(
                **_build_agent_instruction_api_params(model_name, messages)
            )
            instructions = ''
            if getattr(response, 'choices', None):
                instructions = str(response.choices[0].message.content or '').strip()
            if not instructions:
                return jsonify({'error': 'The model did not return workflow instructions.'}), 502

            log_event(
                '[WORKFLOW_INSTRUCTIONS] Workflow instructions drafted.',
                extra={
                    'user_id': str(user_id),
                    'workflow_scope': workflow_scope,
                    'model_name': model_name,
                },
                debug_only=True,
            )
            return jsonify({'success': True, 'instructions': instructions})
        except Exception as exc:
            log_event(
                f'[WORKFLOW_INSTRUCTIONS] Error drafting workflow instructions: {exc}',
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to draft workflow instructions.'}), 500

    @bp.route('/api/user/workflows', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def get_user_workflows():
        user_id = get_current_user_id()
        return jsonify({'workflows': [
            _workflow_definition_response(workflow)
            for workflow in get_personal_workflows(user_id)
        ]})


    @bp.route('/api/user/workflows/editor-options', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def get_user_workflow_editor_options():
        user_id = get_current_user_id()
        try:
            return jsonify(get_workflow_editor_options(user_id, get_settings()))
        except AzureError as exc:
            log_event(
                '[WORKFLOW_ROUTES] Workflow editor choices unavailable',
                extra={'user_id': user_id, 'error_type': type(exc).__name__}, level=logging.ERROR,
            )
            return jsonify({'error': 'Workflow editor choices are temporarily unavailable.'}), 503


    @bp.route('/api/user/workflows/assist', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    @workflow_assistant_required
    def assist_user_workflow():
        """Turn one instruction into a validated candidate draft for the personal workflow editor.

        Writes no workflow, run or document; the caller's rate-limit document is the only write.
        """
        settings = get_settings()
        user_id = get_current_user_id()
        try:
            body = _read_workflow_assist_body()
        except WorkflowAssistError as exc:
            log_event(
                '[WORKFLOW_ASSIST] Assist request refused',
                extra={'status': exc.status, 'failure_code': exc.code, 'execution_code': 'body'},
                level=logging.INFO,
            )
            return _workflow_assist_response(exc.payload(settings), exc.status)
        try:
            services = build_workflow_assist_services(
                settings, client_factory=lambda: _workflow_assist_client(settings),
                instruction=body.get('instruction') if isinstance(body, dict) else '',
            )
        except Exception as exc:
            log_event(
                '[WORKFLOW_ASSIST] Assist services could not start',
                extra={'error_type': type(exc).__name__, 'failure_code': 'assistant_failed'}, level=logging.ERROR,
            )
            failure = WorkflowAssistError('assistant_failed')
            return _workflow_assist_response(failure.payload(settings), failure.status)
        try:
            result = run_workflow_assist(body, user_id=user_id, services=services)
        except WorkflowAssistError as exc:
            return _workflow_assist_response(exc.payload(settings), exc.status, retry_after=exc.retry_after)
        return _workflow_assist_response(result, 200, user_id=user_id)

    @bp.route('/api/groups/<group_id>/workflows/assist', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def assist_group_workflow(group_id):
        """Author a draft within the route's current authorized group, without publishing."""
        user_id = get_current_user_id()
        settings = get_settings()
        try:
            assert_group_role(user_id, group_id, allowed_roles=get_group_workflow_management_roles(settings))
            _assert_group_workflow_feature_enabled(group_id, settings)
        except PermissionError:
            return _workflow_assist_response({'error': 'Not authorized to manage this group workflow.'}, 403)
        except ValueError:
            return _workflow_assist_response({'error': 'Group workflows are disabled.'}, 400)
        roles = (session.get('user') or {}).get('roles', [])
        if not workflow_assist_available(settings, user_roles=roles, group_id=group_id):
            return _workflow_assist_response({
                'error': 'The AI workflow assistant is not available.', 'code': 'workflow_assistant_disabled',
            }, 403)
        try:
            body = _read_workflow_assist_body()
            services = build_workflow_assist_services(
                settings, client_factory=lambda: _workflow_assist_client(settings), group_id=group_id,
                user_info=_get_current_user_info_with_roles(),
                instruction=body.get('instruction') if isinstance(body, dict) else '',
            )
            result = run_workflow_assist(body, user_id=user_id, services=services)
        except WorkflowAssistError as exc:
            return _workflow_assist_response(exc.payload(settings), exc.status, retry_after=exc.retry_after)
        except PermissionError:
            return _workflow_assist_response({'error': 'Not authorized to manage this group workflow.'}, 403)
        except Exception as exc:
            log_event('[WORKFLOW_ASSIST] Assist services could not start',
                      extra={'error_type': type(exc).__name__, 'failure_code': 'assistant_failed'},
                      level=logging.ERROR)
            failure = WorkflowAssistError('assistant_failed')
            return _workflow_assist_response(failure.payload(settings), failure.status)
        return _workflow_assist_response(result, 200, user_id=user_id)


    @bp.route('/api/user/workflows/file-sync-sources', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def get_user_workflow_file_sync_sources():
        user_id = get_current_user_id()
        try:
            file_sync_enabled, sources = _collect_workflow_file_sync_sources(user_id)
            return jsonify({'sources': sources, 'file_sync_enabled': file_sync_enabled})
        except Exception as exc:
            log_event(
                f'[WORKFLOW_ROUTES] Failed to load workflow File Sync sources: {exc}',
                extra={'user_id': user_id},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Unable to load File Sync sources right now.'}), 500


    @bp.route('/api/user/workflows', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def save_user_workflow():
        user_id = get_current_user_id()
        payload = request.get_json(silent=True) or {}
        if not isinstance(payload, dict):
            return jsonify({'error': 'Workflow settings must be a JSON object.'}), 400
        is_create = not str(payload.get('id') or '').strip()

        try:
            payload = _prepare_workflow_url_access_payload(payload, user_id)
            workflow = save_personal_workflow(user_id, payload, actor_user_id=user_id)
        except WorkflowDefinitionConflict as exc:
            return jsonify({'error': exc.public_message, 'code': exc.code}), 409
        except WorkflowDefinitionError as exc:
            return jsonify({'error': exc.public_message, 'code': exc.code}), 400
        except WorkflowPublicValidationError as exc:
            return jsonify({'error': exc.public_message, 'code': exc.code}), 400
        except PermissionError as exc:
            return jsonify({'error': 'Workflow settings or sources are not allowed for this account.'}), 403
        except ValueError as exc:
            return jsonify({'error': 'Invalid workflow settings. Review the task, runner, trigger, and document inputs.'}), 400
        except Exception as exc:
            log_event(
                f'[WORKFLOW_ROUTES] Failed to save workflow: {exc}',
                extra={'user_id': user_id},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Unable to save workflow right now.'}), 500

        if is_create:
            log_workflow_creation(
                user_id=user_id,
                workflow_id=workflow.get('id', ''),
                workflow_name=workflow.get('name', ''),
                runner_type=workflow.get('runner_type'),
                trigger_type=workflow.get('trigger_type'),
            )
        else:
            log_workflow_update(
                user_id=user_id,
                workflow_id=workflow.get('id', ''),
                workflow_name=workflow.get('name', ''),
                runner_type=workflow.get('runner_type'),
                trigger_type=workflow.get('trigger_type'),
            )

        return jsonify({'success': True, 'workflow': _workflow_definition_response(workflow)}), 201 if is_create else 200


    @bp.route('/api/user/workflows/<workflow_id>', methods=['DELETE'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def delete_user_workflow(workflow_id):
        user_id = get_current_user_id()
        workflow = get_personal_workflow(user_id, workflow_id)
        if not workflow:
            return jsonify({'error': 'Workflow not found.'}), 404

        try:
            deleted = delete_personal_workflow(user_id, workflow_id)
        except WORKFLOW_DELETE_FAILURE_ERRORS as exc:
            return _workflow_delete_failure_response(exc, workflow_id, workspace_type='personal')
        if not deleted:
            return jsonify({'error': 'Workflow not found.'}), 404

        log_workflow_deletion(
            user_id=user_id,
            workflow_id=workflow_id,
            workflow_name=workflow.get('name', ''),
        )
        return jsonify({'success': True})


    @bp.route('/api/user/workflows/<workflow_id>/runs', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def get_user_workflow_runs(workflow_id):
        user_id = get_current_user_id()
        workflow = get_personal_workflow(user_id, workflow_id)
        if not workflow:
            return jsonify({'error': 'Workflow not found.'}), 404

        # Runs take their access from the workflow; one run's sources never hide the list.
        runs = list_personal_workflow_runs(user_id, workflow_id, limit=50)
        return jsonify({
            'workflow_id': workflow_id,
            'runs': [
                sanitize_workflow_analysis_history(workflow, run, user_id)[0]
                for run in runs
            ],
        })


    @bp.route('/api/user/workflows/<workflow_id>/cancel', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def cancel_active_user_workflow_run(workflow_id):
        user_id = get_current_user_id()
        workflow = get_personal_workflow(user_id, workflow_id)
        if not workflow:
            return jsonify({'error': 'Workflow not found.'}), 404

        try:
            updated_workflow, run_record = _request_workflow_run_cancellation(
                workflow,
                run_id='',
                requested_by=user_id,
                get_run=lambda requested_run_id: get_personal_workflow_run(user_id, requested_run_id),
                save_run=lambda requested_run: save_personal_workflow_run(user_id, requested_run),
                update_runtime_fields=lambda updates: update_personal_workflow_runtime_fields(user_id, workflow_id, updates),
            )
        except LookupError as exc:
            logging.exception("LookupError while cancelling active user workflow run.")
            return jsonify({'error': 'Workflow run not found.'}), 404
        except WorkflowCancellationConflictError as exc:
            logging.exception("Workflow cancellation conflict while cancelling active user workflow run.")
            return jsonify({'error': exc.public_message}), 409

        return jsonify({'success': True, 'workflow': updated_workflow, 'run': run_record}), 202


    @bp.route('/api/user/workflows/<workflow_id>/runs/<run_id>/cancel', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def cancel_user_workflow_run(workflow_id, run_id):
        user_id = get_current_user_id()
        workflow = get_personal_workflow(user_id, workflow_id)
        if not workflow:
            return jsonify({'error': 'Workflow not found.'}), 404

        try:
            updated_workflow, run_record = _request_workflow_run_cancellation(
                workflow,
                run_id=run_id,
                requested_by=user_id,
                get_run=lambda requested_run_id: get_personal_workflow_run(user_id, requested_run_id),
                save_run=lambda requested_run: save_personal_workflow_run(user_id, requested_run),
                update_runtime_fields=lambda updates: update_personal_workflow_runtime_fields(user_id, workflow_id, updates),
            )
        except LookupError:
            log_event("LookupError while cancelling personal workflow run.", extra={"workflow_id": workflow_id, "run_id": run_id, "user_id": user_id}, level=logging.ERROR, exceptionTraceback=True)
            return jsonify({'error': 'Workflow run not found.'}), 404
        except WorkflowCancellationConflictError as exc:
            log_event("WorkflowCancellationConflictError while cancelling personal workflow run.", extra={"workflow_id": workflow_id, "run_id": run_id, "user_id": user_id}, level=logging.ERROR, exceptionTraceback=True)
            return jsonify({'error': exc.public_message}), 409

        return jsonify({'success': True, 'workflow': updated_workflow, 'run': run_record}), 202


    @bp.route('/api/user/workflows/<workflow_id>/runs/<run_id>/items', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def get_user_workflow_run_items(workflow_id, run_id):
        user_id = get_current_user_id()
        workflow = get_personal_workflow(user_id, workflow_id)
        if not workflow:
            return jsonify({'error': 'Workflow not found.'}), 404

        run_record = get_personal_workflow_run(user_id, run_id)
        if not run_record or _normalize_identifier(run_record.get('workflow_id')) != _normalize_identifier(workflow_id):
            return jsonify({'error': 'Workflow run not found.'}), 404

        return jsonify({
            'workflow_id': workflow_id,
            'run_id': run_id,
            'items': [_workflow_run_item_response(item, run_record) for item in sanitize_workflow_analysis_history(
                workflow, run_record, user_id, items=list_personal_workflow_run_items(run_id, limit=RUN_ITEMS_SHOWN),
            )[1]],
        })


    @bp.route('/api/user/workflows/<workflow_id>/runs/<run_id>/tasks/<task_id>/tagging/retry', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def retry_user_workflow_tagging(workflow_id, run_id, task_id):
        return _workflow_tagging_retry_response(workflow_id, run_id, task_id)

    @bp.route('/api/group/workflows/<workflow_id>/runs/<run_id>/tasks/<task_id>/tagging/retry', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def retry_group_workflow_tagging(workflow_id, run_id, task_id):
        return _workflow_tagging_retry_response(workflow_id, run_id, task_id, group=True)

    @bp.route('/api/user/workflows/<workflow_id>/runs/<run_id>/tasks/<task_id>/result', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def get_user_workflow_task_result(workflow_id, run_id, task_id):
        user_id = get_current_user_id()
        workflow = get_personal_workflow(user_id, workflow_id)
        if not workflow:
            return jsonify({'error': 'Workflow not found.'}), 404
        run_record = get_personal_workflow_run(user_id, run_id)
        return _workflow_task_result_page_response(
            workflow, run_record, task_id, get_personal_workflow_run_item,
        )


    @bp.route('/api/user/workflows/<workflow_id>/runs/<run_id>/result-context', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    @workflow_results_required
    def get_user_workflow_run_result_context(workflow_id, run_id):
        """Describe a finished personal run's stored result for the chat chip.

        Authorizes the whole run as its owner and returns only the public descriptor;
        no result content or store reference is read into the response.
        """
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated.'}), 401
        try:
            result = read_workflow_result(user_id, workflow_id, run_id)
            payload, status = {'workflow_result': result['descriptor']}, 200
        except WorkflowResultUnavailable as exc:
            payload, status = workflow_result_error_payload(exc)
        response = jsonify(payload)
        response.status_code = status
        # Access is re-checked on every read, so no cache may answer for it.
        response.headers['Cache-Control'] = 'no-store, private'
        return response


    @bp.route('/api/user/workflows/<workflow_id>/runs/<run_id>/resume-failed', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def resume_failed_user_workflow_items(workflow_id, run_id):
        user_id = get_current_user_id()
        workflow = get_personal_workflow(user_id, workflow_id)
        if not workflow:
            return jsonify({'error': 'Workflow not found.'}), 404
        if workflow.get('durable_execution') is True:
            return jsonify({'error': 'Use the durable run resume controls to reuse checkpoints without restarting completed tasks.'}), 409

        source_run = get_personal_workflow_run(user_id, run_id)
        if not source_run or _normalize_identifier(source_run.get('workflow_id')) != _normalize_identifier(workflow_id):
            return jsonify({'error': 'Workflow run not found.'}), 404

        failed_items = [
            item for item in list_personal_workflow_run_items(run_id, limit=1000)
            if _normalize_identifier(item.get('status')).lower() == 'failed' and _normalize_identifier(item.get('document_id'))
        ]
        if not failed_items:
            return jsonify({'error': 'No failed workflow items are available to resume.'}), 400

        try:
            resume_workflow = _build_resume_failed_workflow(workflow, failed_items)
        except ValueError as exc:
            return jsonify({'error': public_error_message(exc, 'The failed items could not be resumed. Check the workflow and try again.', context='resume_failed_user_workflow_items')}), 400

        refusal = _m365_admission_refusal(workflow)
        if refusal:
            return refusal

        lock_document = acquire_distributed_task_lock(f'workflow_run_{workflow_id}', lease_seconds=900)
        if not lock_document:
            return jsonify({'error': 'This workflow is already running.'}), 409

        try:
            started_at = datetime.now(timezone.utc).isoformat()
            active_run_id = create_workflow_run_id()
            update_personal_workflow_runtime_fields(
                user_id,
                workflow_id,
                {
                    'status': 'running',
                    'active_run_id': active_run_id,
                    'cancellation_requested_at': None,
                    'cancellation_requested_by': '',
                    'last_run_started_at': started_at,
                    'last_run_trigger_source': 'resume_failed',
                    'last_run_error': '',
                },
            )

            result = run_personal_workflow(
                resume_workflow,
                trigger_source='resume_failed',
                user_roles=(session.get('user') or {}).get('roles', []),
                run_id=active_run_id,
            )
            update_fields = dict(result.get('workflow_updates') or {})
            update_fields['status'] = workflow_result_runtime_status(result)
            run_status = _normalize_identifier((result.get('run') or {}).get('status')).lower()
            if workflow.get('trigger_type') in {'interval', 'file_sync'} and workflow.get('is_enabled', False) and (
                not workflow.get('next_run_at') or run_status in {'cancelled', 'canceled'}
            ):
                update_fields['next_run_at'] = compute_next_run_at(workflow, from_time=datetime.now(timezone.utc))

            updated_workflow = update_personal_workflow_runtime_fields(user_id, workflow_id, update_fields)
            response_body = {
                'success': bool(result.get('success')),
                'workflow': updated_workflow,
                'run': result.get('run'),
                'resumed_item_count': len(failed_items),
            }
            if workflow_result_is_waiting(result):
                return jsonify(response_body), 202
            if result.get('success'):
                return jsonify(response_body)
            return jsonify(response_body), 500
        finally:
            release_distributed_task_lock(lock_document)


    @bp.route('/api/group/workflows', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def get_group_workflows_route():
        user_id = get_current_user_id()
        try:
            group_id, _ = _resolve_group_workflow_request_group(user_id)
            return jsonify({'workflows': [
                _group_workflow_response(workflow, user_id)
                for workflow in get_group_workflows(group_id)
            ]})
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400
        except LookupError as exc:
            return jsonify({'error': str(exc)}), 404
        except PermissionError as exc:
            return jsonify({'error': str(exc)}), 403


    @bp.route('/api/group/workflows/editor-options', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def get_group_workflow_editor_options_route():
        user_id = get_current_user_id()
        try:
            group_id, settings = _resolve_group_workflow_request_group(user_id)
            return jsonify(get_workflow_editor_options(user_id, settings, group_id=group_id))
        except (ValueError, LookupError, PermissionError):
            return jsonify({'error': 'The selected group is not available for workflow editing.'}), 403
        except AzureError as exc:
            log_event(
                '[WORKFLOW_ROUTES] Group workflow editor choices unavailable',
                extra={'user_id': user_id, 'error_type': type(exc).__name__}, level=logging.ERROR,
            )
            return jsonify({'error': 'Workflow editor choices are temporarily unavailable.'}), 503


    @bp.route('/api/group/workflows/file-sync-sources', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def get_group_workflow_file_sync_sources():
        user_id = get_current_user_id()
        try:
            group_id, settings = _resolve_active_group_for_workflows(user_id, allowed_roles=FILE_SYNC_MANAGER_ROLES)
            file_sync_enabled, sources = _collect_group_workflow_file_sync_sources(user_id, group_id, settings=settings)
            return jsonify({'sources': sources, 'file_sync_enabled': file_sync_enabled})
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400
        except LookupError as exc:
            return jsonify({'error': str(exc)}), 404
        except PermissionError as exc:
            return jsonify({'error': str(exc)}), 403
        except Exception as exc:
            log_event(
                f'[WORKFLOW_ROUTES] Failed to load group workflow File Sync sources: {exc}',
                extra={'user_id': user_id},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Unable to load File Sync sources right now.'}), 500


    @bp.route('/api/group/workflows/agents', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def get_group_workflow_agent_options_route():
        user_id = get_current_user_id()
        try:
            group_id, settings = _resolve_active_group_for_workflows(user_id)
            return jsonify({'agents': get_group_workflow_agent_options(user_id, group_id, settings=settings)})
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400
        except LookupError as exc:
            return jsonify({'error': str(exc)}), 404
        except PermissionError as exc:
            return jsonify({'error': str(exc)}), 403
        except Exception as exc:
            log_event(
                f'[WORKFLOW_ROUTES] Failed to load group workflow agents: {exc}',
                extra={'user_id': user_id},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Unable to load group workflow agents right now.'}), 500


    @bp.route('/api/group/workflows', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def save_group_workflow_route():
        user_id = get_current_user_id()
        payload = request.get_json(silent=True) or {}
        if not isinstance(payload, dict):
            return jsonify({'error': 'Workflow settings must be a JSON object.'}), 400
        is_create = not str(payload.get('id') or '').strip()

        try:
            group_id, _ = _resolve_active_group_for_workflow_management(user_id)
            # The list adds it for display. It is worked out from the record each time.
            payload.pop('tagging_run_as', None)
            payload = _prepare_workflow_url_access_payload(payload, user_id)
            workflow = save_group_workflow(
                group_id,
                payload,
                actor_user_id=user_id,
                user_info=_get_current_user_info_with_roles(),
            )
        except WorkflowDefinitionConflict as exc:
            return jsonify({'error': exc.public_message, 'code': exc.code}), 409
        except WorkflowDefinitionError as exc:
            return jsonify({'error': exc.public_message, 'code': exc.code}), 400
        except WorkflowPublicValidationError as exc:
            return jsonify({'error': exc.public_message, 'code': exc.code}), 400
        except ValueError as exc:
            return jsonify({'error': 'Invalid workflow settings. Review the task, runner, trigger, and document inputs.'}), 400
        except LookupError as exc:
            return jsonify({'error': 'The workflow or one of its sources is not available.'}), 404
        except PermissionError as exc:
            return jsonify({'error': 'The selected group or workflow sources are not allowed.'}), 403
        except Exception as exc:
            log_event(
                f'[WORKFLOW_ROUTES] Failed to save group workflow: {exc}',
                extra={'user_id': user_id},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Unable to save workflow right now.'}), 500

        if is_create:
            log_workflow_creation(
                user_id=user_id,
                workflow_id=workflow.get('id', ''),
                workflow_name=workflow.get('name', ''),
                runner_type=workflow.get('runner_type'),
                trigger_type=workflow.get('trigger_type'),
                workspace_type='group',
                group_id=group_id,
            )
        else:
            log_workflow_update(
                user_id=user_id,
                workflow_id=workflow.get('id', ''),
                workflow_name=workflow.get('name', ''),
                runner_type=workflow.get('runner_type'),
                trigger_type=workflow.get('trigger_type'),
                workspace_type='group',
                group_id=group_id,
            )

        return jsonify({'success': True, 'workflow': _group_workflow_response(workflow, user_id)}), 201 if is_create else 200

    @bp.route('/api/group/workflows/<workflow_id>/run-as-me', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def run_group_workflow_as_me_route(workflow_id):
        """Make a workflow that tags documents run as the person asking."""
        user_id = get_current_user_id()
        try:
            group_id, _ = _resolve_active_group_for_workflow_management(user_id)
            workflow = take_over_tagging_workflow(group_id, workflow_id, user_id)
        except WorkflowDefinitionConflict as exc:
            return jsonify({'error': exc.public_message, 'code': exc.code}), 409
        except WorkflowPublicValidationError as exc:
            return jsonify({'error': exc.public_message, 'code': exc.code}), 400
        except (LookupError, ValueError):
            return jsonify({'error': 'The workflow is not available.'}), 404
        except PermissionError:
            return jsonify({'error': 'You can\'t change this group\'s workflows.'}), 403
        log_workflow_update(
            user_id=user_id, workflow_id=workflow.get('id', ''), workflow_name=workflow.get('name', ''),
            runner_type=workflow.get('runner_type'), trigger_type=workflow.get('trigger_type'),
            workspace_type='group', group_id=group_id,
        )
        return jsonify({'success': True, 'workflow': _group_workflow_response(workflow, user_id)})


    @bp.route('/api/group/workflows/<workflow_id>', methods=['DELETE'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def delete_group_workflow_route(workflow_id):
        user_id = get_current_user_id()
        try:
            group_id, _ = _resolve_active_group_for_workflow_management(user_id)
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400
        except LookupError as exc:
            return jsonify({'error': str(exc)}), 404
        except PermissionError as exc:
            return jsonify({'error': str(exc)}), 403

        workflow = get_group_workflow(group_id, workflow_id)
        if not workflow:
            return jsonify({'error': 'Workflow not found.'}), 404
        if is_monitor_workflow(workflow):
            return jsonify({'error': MANAGED_WORKFLOW_MESSAGE, 'code': 'workflow_managed'}), 409

        try:
            deleted = delete_group_workflow(group_id, workflow_id)
        except WORKFLOW_DELETE_FAILURE_ERRORS as exc:
            return _workflow_delete_failure_response(exc, workflow_id, workspace_type='group', group_id=group_id)
        if not deleted:
            return jsonify({'error': 'Workflow not found.'}), 404

        log_workflow_deletion(
            user_id=user_id,
            workflow_id=workflow_id,
            workflow_name=workflow.get('name', ''),
            workspace_type='group',
            group_id=group_id,
        )
        return jsonify({'success': True})


    @bp.route('/api/group/workflows/<workflow_id>/runs', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def get_group_workflow_runs_route(workflow_id):
        user_id = get_current_user_id()
        try:
            group_id, _ = _resolve_group_workflow_request_group(user_id)
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400
        except LookupError as exc:
            return jsonify({'error': str(exc)}), 404
        except PermissionError as exc:
            return jsonify({'error': str(exc)}), 403

        workflow = get_group_workflow(group_id, workflow_id)
        if not workflow:
            return jsonify({'error': 'Workflow not found.'}), 404

        # Runs take their access from the workflow; one run's sources never hide the list.
        runs = list_group_workflow_runs(group_id, workflow_id, limit=50)
        return jsonify({
            'workflow_id': workflow_id,
            'runs': [
                sanitize_workflow_analysis_history(workflow, run, user_id)[0]
                for run in runs
            ],
        })


    @bp.route('/api/group/workflows/<workflow_id>/cancel', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def cancel_active_group_workflow_run(workflow_id):
        user_id = get_current_user_id()
        try:
            group_id, _ = _resolve_group_workflow_request_group(user_id)
        except ValueError as exc:
            log_event("Invalid group workflow request during cancellation.", extra={"user_id": user_id, "workflow_id": workflow_id}, level=logging.ERROR, exceptionTraceback=True)
            return jsonify({'error': 'Invalid group workflow request.'}), 400
        except LookupError as exc:
            log_event("Group workspace lookup failed during workflow cancellation.", extra={"user_id": user_id, "workflow_id": workflow_id}, level=logging.ERROR, exceptionTraceback=True)
            return jsonify({'error': 'Group workspace not found.'}), 404
        except PermissionError as exc:
            log_event("Unauthorized group workflow cancellation attempt.", extra={"user_id": user_id, "workflow_id": workflow_id}, level=logging.ERROR, exceptionTraceback=True)
            return jsonify({'error': 'Not authorized to access this group workspace.'}), 403

        workflow = get_group_workflow(group_id, workflow_id)
        if not workflow:
            return jsonify({'error': 'Workflow not found.'}), 404

        try:
            updated_workflow, run_record = _request_workflow_run_cancellation(
                workflow,
                run_id='',
                requested_by=user_id,
                get_run=lambda requested_run_id: get_group_workflow_run(group_id, requested_run_id),
                save_run=lambda requested_run: save_group_workflow_run(group_id, requested_run),
                update_runtime_fields=lambda updates: update_group_workflow_runtime_fields(group_id, workflow_id, updates),
            )
        except LookupError as exc:
            logging.exception('Group workflow run cancellation failed: run not found.', exc_info=exc)
            return jsonify({'error': 'Workflow run not found.'}), 404
        except WorkflowCancellationConflictError as exc:
            return jsonify({'error': exc.public_message}), 409

        return jsonify({'success': True, 'workflow': updated_workflow, 'run': run_record}), 202


    @bp.route('/api/group/workflows/<workflow_id>/runs/<run_id>/cancel', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def cancel_group_workflow_run(workflow_id, run_id):
        user_id = get_current_user_id()
        try:
            group_id, _ = _resolve_group_workflow_request_group(user_id)
        except ValueError:
            logging.exception('Invalid group workflow cancellation request.')
            return jsonify({'error': 'Invalid request.'}), 400
        except LookupError:
            logging.exception('Group not found while cancelling workflow run.')
            return jsonify({'error': 'Group not found.'}), 404
        except PermissionError:
            logging.exception('Permission denied while cancelling workflow run.')
            return jsonify({'error': 'Forbidden.'}), 403

        workflow = get_group_workflow(group_id, workflow_id)
        if not workflow:
            return jsonify({'error': 'Workflow not found.'}), 404

        try:
            updated_workflow, run_record = _request_workflow_run_cancellation(
                workflow,
                run_id=run_id,
                requested_by=user_id,
                get_run=lambda requested_run_id: get_group_workflow_run(group_id, requested_run_id),
                save_run=lambda requested_run: save_group_workflow_run(group_id, requested_run),
                update_runtime_fields=lambda updates: update_group_workflow_runtime_fields(group_id, workflow_id, updates),
            )
        except LookupError as exc:
            logging.exception('Group workflow run cancellation failed due to missing resource.')
            return jsonify({'error': 'Run not found.'}), 404
        except WorkflowCancellationConflictError as exc:
            logging.exception('Group workflow run cancellation conflict.')
            return jsonify({'error': exc.public_message}), 409

        return jsonify({'success': True, 'workflow': updated_workflow, 'run': run_record}), 202


    @bp.route('/api/group/workflows/<workflow_id>/runs/<run_id>/items', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def get_group_workflow_run_items_route(workflow_id, run_id):
        user_id = get_current_user_id()
        try:
            group_id, _ = _resolve_active_group_for_workflows(user_id)
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400
        except LookupError as exc:
            return jsonify({'error': str(exc)}), 404
        except PermissionError as exc:
            return jsonify({'error': str(exc)}), 403

        workflow = get_group_workflow(group_id, workflow_id)
        if not workflow:
            return jsonify({'error': 'Workflow not found.'}), 404

        run_record = get_group_workflow_run(group_id, run_id)
        if not run_record or _normalize_identifier(run_record.get('workflow_id')) != _normalize_identifier(workflow_id):
            return jsonify({'error': 'Workflow run not found.'}), 404

        return jsonify({
            'workflow_id': workflow_id,
            'run_id': run_id,
            'items': [_workflow_run_item_response(item, run_record) for item in sanitize_workflow_analysis_history(
                workflow, run_record, user_id, items=list_group_workflow_run_items(run_id, limit=RUN_ITEMS_SHOWN),
            )[1]],
        })


    @bp.route('/api/group/workflows/<workflow_id>/runs/<run_id>/tasks/<task_id>/result', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def get_group_workflow_task_result(workflow_id, run_id, task_id):
        user_id = get_current_user_id()
        try:
            group_id, _ = _resolve_group_workflow_request_group(user_id)
        except (ValueError, LookupError, PermissionError):
            return jsonify({'error': 'Group workflow access is not allowed.'}), 403
        workflow = get_group_workflow(group_id, workflow_id)
        if not workflow:
            return jsonify({'error': 'Workflow not found.'}), 404
        run_record = get_group_workflow_run(group_id, run_id)
        return _workflow_task_result_page_response(
            workflow, run_record, task_id, get_group_workflow_run_item,
        )


    @bp.route('/api/group/workflows/<workflow_id>/runs/<run_id>/resume-failed', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def resume_failed_group_workflow_items(workflow_id, run_id):
        user_id = get_current_user_id()
        try:
            group_id, _ = _resolve_active_group_for_workflows(user_id)
        except ValueError as exc:
            return jsonify({'error': public_error_message(exc, 'This request could not be completed. Check the details and try again.', context='resume_failed_group_workflow_items')}), 400
        except LookupError as exc:
            return jsonify({'error': public_error_message(exc, 'That item was not found.', context='resume_failed_group_workflow_items')}), 404
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='resume_failed_group_workflow_items')}), 403

        workflow = get_group_workflow(group_id, workflow_id)
        if not workflow:
            return jsonify({'error': 'Workflow not found.'}), 404
        if workflow.get('durable_execution') is True:
            return jsonify({'error': 'Use the durable run resume controls to reuse checkpoints without restarting completed tasks.'}), 409

        source_run = get_group_workflow_run(group_id, run_id)
        if not source_run or _normalize_identifier(source_run.get('workflow_id')) != _normalize_identifier(workflow_id):
            return jsonify({'error': 'Workflow run not found.'}), 404

        failed_items = [
            item for item in list_group_workflow_run_items(run_id, limit=1000)
            if _normalize_identifier(item.get('status')).lower() == 'failed' and _normalize_identifier(item.get('document_id'))
        ]
        if not failed_items:
            return jsonify({'error': 'No failed workflow items are available to resume.'}), 400

        try:
            resume_workflow = _build_resume_failed_workflow(workflow, failed_items)
            resume_action = resume_workflow.get('document_action') if isinstance(resume_workflow.get('document_action'), dict) else {}
            if resume_action:
                resume_workflow['document_action'] = _force_group_document_action_scope(resume_action, group_id)
                resume_workflow['analyze'] = build_analyze_config(resume_workflow['document_action'])
            if isinstance(resume_workflow.get('tasks'), list):
                resume_workflow['tasks'] = [
                    {
                        **task,
                        'document_action': _force_group_document_action_scope(task.get('document_action'), group_id),
                    }
                    if isinstance(task, dict) and isinstance(task.get('document_action'), dict)
                    else task
                    for task in resume_workflow['tasks']
                ]
        except ValueError as exc:
            return jsonify({'error': public_error_message(exc, 'The failed items could not be resumed. Check the workflow and try again.', context='resume_failed_group_workflow_items')}), 400

        refusal = _m365_admission_refusal(workflow)
        if refusal:
            return refusal

        lock_document = acquire_distributed_task_lock(f'group_workflow_run_{group_id}_{workflow_id}', lease_seconds=900)
        if not lock_document:
            return jsonify({'error': 'This workflow is already running.'}), 409

        try:
            started_at = datetime.now(timezone.utc).isoformat()
            active_run_id = create_workflow_run_id()
            update_group_workflow_runtime_fields(
                group_id,
                workflow_id,
                {
                    'status': 'running',
                    'active_run_id': active_run_id,
                    'cancellation_requested_at': None,
                    'cancellation_requested_by': '',
                    'last_run_started_at': started_at,
                    'last_run_trigger_source': 'resume_failed',
                    'last_run_error': '',
                },
            )

            result = run_group_workflow(
                resume_workflow,
                trigger_source='resume_failed',
                user_roles=(session.get('user') or {}).get('roles', []),
                actor_user_id=user_id,
                run_id=active_run_id,
            )
            update_fields = dict(result.get('workflow_updates') or {})
            update_fields['status'] = workflow_result_runtime_status(result)
            run_status = _normalize_identifier((result.get('run') or {}).get('status')).lower()
            if workflow.get('trigger_type') in {'interval', 'file_sync'} and workflow.get('is_enabled', False) and (
                not workflow.get('next_run_at') or run_status in {'cancelled', 'canceled'}
            ):
                update_fields['next_run_at'] = compute_next_run_at(workflow, from_time=datetime.now(timezone.utc))

            updated_workflow = update_group_workflow_runtime_fields(group_id, workflow_id, update_fields)
            response_body = {
                'success': bool(result.get('success')),
                'workflow': updated_workflow,
                'run': result.get('run'),
                'resumed_item_count': len(failed_items),
            }
            if workflow_result_is_waiting(result):
                return jsonify(response_body), 202
            if result.get('success'):
                return jsonify(response_body)
            return jsonify(response_body), 500
        finally:
            release_distributed_task_lock(lock_document)


    @bp.route('/api/group/workflows/activity', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def get_group_workflow_activity_snapshot():
        user_id = get_current_user_id()
        conversation_id = request.args.get('conversation_id', '')
        workflow_id = request.args.get('workflow_id', '')
        run_id = request.args.get('run_id', '')

        try:
            group_id, _ = _resolve_group_workflow_request_group(user_id)
            snapshot = _resolve_group_workflow_activity_context(
                user_id,
                group_id,
                conversation_id=conversation_id,
                workflow_id=workflow_id,
                run_id=run_id,
            )
            return jsonify(snapshot)
        except PermissionError as exc:
            return jsonify({'error': str(exc)}), 403
        except LookupError as exc:
            return jsonify({'error': str(exc)}), 404
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400
        except Exception as exc:
            log_event(
                f'[WORKFLOW_ROUTES] Failed to load group workflow activity snapshot: {exc}',
                extra={
                    'user_id': user_id,
                    'conversation_id': conversation_id,
                    'workflow_id': workflow_id,
                    'run_id': run_id,
                },
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Unable to load workflow activity right now.'}), 500


    @bp.route('/api/group/workflows/activity/stream', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def stream_group_workflow_activity():
        user_id = get_current_user_id()
        conversation_id = request.args.get('conversation_id', '')
        workflow_id = request.args.get('workflow_id', '')
        run_id = request.args.get('run_id', '')

        try:
            group_id, _ = _resolve_group_workflow_request_group(user_id)
            _resolve_group_workflow_activity_context(
                user_id,
                group_id,
                conversation_id=conversation_id,
                workflow_id=workflow_id,
                run_id=run_id,
            )
        except PermissionError as exc:
            return jsonify({'error': str(exc)}), 403
        except LookupError as exc:
            return jsonify({'error': str(exc)}), 404
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400
        except Exception as exc:
            log_event(
                f'[WORKFLOW_ROUTES] Failed to initialize group workflow activity stream: {exc}',
                extra={
                    'user_id': user_id,
                    'conversation_id': conversation_id,
                    'workflow_id': workflow_id,
                    'run_id': run_id,
                },
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Unable to open workflow activity stream right now.'}), 500

        return Response(
            stream_with_context(
                _stream_group_workflow_activity(
                    user_id,
                    group_id,
                    conversation_id=conversation_id,
                    workflow_id=workflow_id,
                    run_id=run_id,
                )
            ),
            mimetype='text/event-stream',
            headers={
                'Cache-Control': 'no-cache',
                'X-Accel-Buffering': 'no',
            },
        )


    @bp.route('/api/group/workflows/<workflow_id>/run', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('enable_group_workspaces')
    @enabled_required('allow_group_workflows')
    def run_group_workflow_route(workflow_id):
        user_id = get_current_user_id()
        try:
            group_id, _ = _resolve_active_group_for_workflows(user_id)
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400
        except LookupError as exc:
            return jsonify({'error': str(exc)}), 404
        except PermissionError as exc:
            return jsonify({'error': str(exc)}), 403

        workflow = get_group_workflow(group_id, workflow_id)
        if not workflow:
            return jsonify({'error': 'Workflow not found.'}), 404
        if workflow.get('status') in M365_ACTIVE_STATES:
            return jsonify({
                'error': 'This workflow is waiting for Microsoft 365 approval or sign-in.',
                'active_run_id': workflow.get('active_run_id'),
                'status': workflow.get('status'),
            }), 409
        refusal = _m365_admission_refusal(workflow)
        if refusal:
            return refusal
        if workflow.get('durable_execution') is True:
            return _queue_workflow_response(workflow, user_id)

        lock_document = acquire_distributed_task_lock(f'group_workflow_run_{group_id}_{workflow_id}', lease_seconds=900)
        if not lock_document:
            return jsonify({'error': 'This workflow is already running.'}), 409

        try:
            started_at = datetime.now(timezone.utc).isoformat()
            active_run_id = create_workflow_run_id()
            update_group_workflow_runtime_fields(
                group_id,
                workflow_id,
                {
                    'status': 'running',
                    'active_run_id': active_run_id,
                    'cancellation_requested_at': None,
                    'cancellation_requested_by': '',
                    'last_run_started_at': started_at,
                    'last_run_trigger_source': 'manual',
                    'last_run_error': '',
                },
            )

            result = run_group_workflow(
                workflow,
                trigger_source='manual',
                user_roles=(session.get('user') or {}).get('roles', []),
                actor_user_id=user_id,
                run_id=active_run_id,
            )
            update_fields = dict(result.get('workflow_updates') or {})
            update_fields['status'] = workflow_result_runtime_status(result)
            run_status = _normalize_identifier((result.get('run') or {}).get('status')).lower()
            if workflow.get('trigger_type') in {'interval', 'file_sync'} and workflow.get('is_enabled', False) and (
                not workflow.get('next_run_at') or run_status in {'cancelled', 'canceled'}
            ):
                update_fields['next_run_at'] = compute_next_run_at(workflow, from_time=datetime.now(timezone.utc))

            updated_workflow = update_group_workflow_runtime_fields(group_id, workflow_id, update_fields)
            response_body = {
                'success': bool(result.get('success')),
                'workflow': updated_workflow,
                'run': result.get('run'),
            }
            if workflow_result_is_waiting(result):
                return jsonify(response_body), 202
            if result.get('success'):
                return jsonify(response_body)
            return jsonify(response_body), 500
        finally:
            release_distributed_task_lock(lock_document)


    @bp.route('/api/user/workflows/activity', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def get_user_workflow_activity_snapshot():
        user_id = get_current_user_id()
        conversation_id = request.args.get('conversation_id', '')
        workflow_id = request.args.get('workflow_id', '')
        run_id = request.args.get('run_id', '')

        try:
            snapshot = _resolve_workflow_activity_context(
                user_id,
                conversation_id=conversation_id,
                workflow_id=workflow_id,
                run_id=run_id,
            )
            return jsonify(snapshot)
        except PermissionError as exc:
            return jsonify({'error': str(exc)}), 403
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400
        except Exception as exc:
            log_event(
                f'[WORKFLOW_ROUTES] Failed to load workflow activity snapshot: {exc}',
                extra={
                    'user_id': user_id,
                    'conversation_id': conversation_id,
                    'workflow_id': workflow_id,
                    'run_id': run_id,
                },
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Unable to load workflow activity right now.'}), 500


    @bp.route('/api/user/workflows/activity/stream', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def stream_user_workflow_activity():
        user_id = get_current_user_id()
        conversation_id = request.args.get('conversation_id', '')
        workflow_id = request.args.get('workflow_id', '')
        run_id = request.args.get('run_id', '')

        try:
            _resolve_workflow_activity_context(
                user_id,
                conversation_id=conversation_id,
                workflow_id=workflow_id,
                run_id=run_id,
            )
        except PermissionError as exc:
            return jsonify({'error': str(exc)}), 403
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400
        except Exception as exc:
            log_event(
                f'[WORKFLOW_ROUTES] Failed to initialize workflow activity stream: {exc}',
                extra={
                    'user_id': user_id,
                    'conversation_id': conversation_id,
                    'workflow_id': workflow_id,
                    'run_id': run_id,
                },
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Unable to open workflow activity stream right now.'}), 500

        return Response(
            stream_with_context(
                _stream_workflow_activity(
                    user_id,
                    conversation_id=conversation_id,
                    workflow_id=workflow_id,
                    run_id=run_id,
                )
            ),
            mimetype='text/event-stream',
            headers={
                'Cache-Control': 'no-cache',
                'X-Accel-Buffering': 'no',
            },
        )


    @bp.route('/api/user/workflows/<workflow_id>/run', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def run_user_workflow(workflow_id):
        user_id = get_current_user_id()
        workflow = get_personal_workflow(user_id, workflow_id)
        if not workflow:
            return jsonify({'error': 'Workflow not found.'}), 404
        if workflow.get('status') in M365_ACTIVE_STATES:
            return jsonify({
                'error': 'This workflow is waiting for Microsoft 365 approval or sign-in.',
                'active_run_id': workflow.get('active_run_id'),
                'status': workflow.get('status'),
            }), 409
        refusal = _m365_admission_refusal(workflow)
        if refusal:
            return refusal
        if workflow.get('durable_execution') is True:
            return _queue_workflow_response(workflow, user_id)

        lock_document = acquire_distributed_task_lock(f'workflow_run_{workflow_id}', lease_seconds=900)
        if not lock_document:
            return jsonify({'error': 'This workflow is already running.'}), 409

        try:
            started_at = datetime.now(timezone.utc).isoformat()
            active_run_id = create_workflow_run_id()
            update_personal_workflow_runtime_fields(
                user_id,
                workflow_id,
                {
                    'status': 'running',
                    'active_run_id': active_run_id,
                    'cancellation_requested_at': None,
                    'cancellation_requested_by': '',
                    'last_run_started_at': started_at,
                    'last_run_trigger_source': 'manual',
                    'last_run_error': '',
                },
            )

            result = run_personal_workflow(
                workflow,
                trigger_source='manual',
                user_roles=(session.get('user') or {}).get('roles', []),
                run_id=active_run_id,
            )
            update_fields = dict(result.get('workflow_updates') or {})
            update_fields['status'] = workflow_result_runtime_status(result)
            run_status = _normalize_identifier((result.get('run') or {}).get('status')).lower()
            if workflow.get('trigger_type') in {'interval', 'file_sync'} and workflow.get('is_enabled', False) and (
                not workflow.get('next_run_at') or run_status in {'cancelled', 'canceled'}
            ):
                update_fields['next_run_at'] = compute_next_run_at(workflow, from_time=datetime.now(timezone.utc))

            updated_workflow = update_personal_workflow_runtime_fields(user_id, workflow_id, update_fields)
            response_body = {
                'success': bool(result.get('success')),
                'workflow': updated_workflow,
                'run': result.get('run'),
            }
            if workflow_result_is_waiting(result):
                return jsonify(response_body), 202
            if result.get('success'):
                return jsonify(response_body)
            return jsonify(response_body), 500
        finally:
            release_distributed_task_lock(lock_document)
