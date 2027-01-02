# background_tasks.py

"""Shared background task runners for web-process and dedicated scheduler use."""

import logging
import os
import socket
import threading
import time
import uuid
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone

from azure.core import MatchConditions
from model_catalog_runtime import catalog_scope

from config import cosmos_m365_execution_runs_container, cosmos_settings_container, exceptions
from content_screening.contracts import screening_active
from content_screening.document_scans import check_due_scan_jobs_once
from content_screening.release_cleanup import run_release_cleanup_once
from functions_appinsights import log_event
from functions_case_details import remind_due_dispositions_once
from functions_control_center import execute_control_center_refresh
from functions_control_center_schedule import (
    calculate_next_control_center_auto_refresh_run,
    get_control_center_auto_refresh_schedule,
    is_control_center_auto_refresh_due,
    parse_control_center_auto_refresh_datetime,
)
from functions_cosmos_throughput import (
    COSMOS_THROUGHPUT_AUTOSCALE_DEFAULT_INTERVAL_SECONDS,
    calculate_cosmos_throughput_autoscale_interval_seconds,
    evaluate_and_apply_cosmos_throughput_scaling,
)
from functions_app_maintenance import (
    APP_MAINTENANCE_LOCK_NAME,
    calculate_app_maintenance_sleep_seconds,
    get_app_maintenance_settings,
    run_app_maintenance_once,
)
from functions_debug import debug_print
from functions_data_management import check_due_data_management_jobs_once
from functions_documents import process_due_document_search_metadata_syncs
from functions_file_sync import check_due_file_sync_sources_once
from functions_logging_timers import LOGGING_TIMERS, is_logging_turnoff_due
from functions_keyvault_reminders import (
    KEY_VAULT_SECRET_REMINDER_LOCK_NAME,
    check_due_key_vault_secret_reminders_once,
)
from functions_tabular_generated_exports import check_due_tabular_generated_output_runs_once
from functions_support_exports import check_due_support_exports_once
from functions_personal_workflows import (
    compute_next_run_at,
    get_due_personal_workflows,
    get_personal_workflow,
    update_personal_workflow_runtime_fields,
)
from functions_group_workflows import (
    get_due_group_workflows,
    get_group_workflow,
    update_group_workflow_runtime_fields,
)
from functions_workflow_tagging_access import (
    blocked_reason_is_gone, report_blocked, tagging_refusal, workflow_tags_documents,
)
from functions_workflow_tagging_policy import BLOCKED_MESSAGES
from functions_workspace_monitoring import queue_due_monitor_run
from functions_workspace_monitoring_policy import is_monitor_workflow
from functions_settings import get_settings, is_group_workflows_enabled_for_group, update_settings
from functions_m365_workflow_binding import (
    M365_ACTIVE_STATES,
    workflow_result_is_waiting,
    workflow_result_runtime_status,
)
from functions_m365_approvals import M365PolicyError, get_m365_approval_service
from functions_m365_connections import configure_m365_connection_authorization, get_m365_connection_service
from functions_m365_continuations import M365ContinuationNotStarted, resume_pending_workflows
from functions_m365_execution import configure_m365_execution, validate_m365_workflow_context
from functions_m365_file_runtime import configure_m365_file_runtime
from functions_m365_runtime import (
    configure_m365_pending_delivery_runtime,
    resolve_m365_action_config,
    resolve_m365_action_selection,
    resolve_m365_workflow_binding,
    validate_m365_approval_decision,
    validate_m365_workflow_execution,
)
from functions_m365_workflow_access import load_current_workflow
from functions_case_records import run_case_record_pass_once
from functions_case_search_index import run_case_search_pass_once
from functions_own_chat_index import run_own_chat_search_pass_once
from functions_workspace_conversation_usage_backfill import run_usage_backfill_once
from functions_workflow_runner import _get_workflow_runner_app, create_workflow_run_id, run_group_workflow, run_personal_workflow
from functions_m365_pending_delivery import dispatch_due_m365_deliveries
from functions_workflow_runtime import queue_durable_workflow_run
from functions_workflow_runtime_worker import check_durable_workflows_once, resume_m365_durable_workflow_run


def _get_lock_holder_id():
    """Return a process-unique holder id for distributed background task locks."""
    return f"{socket.gethostname()}:{os.getpid()}:{threading.get_ident()}"


def _is_expired_timestamp(timestamp_value, current_time):
    """Return True when the stored lock expiration timestamp is missing or expired."""
    if not timestamp_value:
        return True

    try:
        expiration_time = datetime.fromisoformat(timestamp_value)
    except Exception:
        return True

    return expiration_time <= current_time


def acquire_distributed_task_lock(task_name, lease_seconds):
    """Acquire a Cosmos-backed lease for a background task across workers and instances."""
    current_time = datetime.now(timezone.utc)
    expires_at = current_time + timedelta(seconds=lease_seconds)
    lock_id = f"background_task_lock_{task_name}"
    lock_body = {
        'id': lock_id,
        'type': 'background_task_lock',
        'task_name': task_name,
        'holder_id': _get_lock_holder_id(),
        'acquired_at': current_time.isoformat(),
        'expires_at': expires_at.isoformat(),
        'lease_seconds': lease_seconds,
        'lock_token': str(uuid.uuid4())
    }

    try:
        cosmos_settings_container.create_item(body=lock_body)
        return lock_body
    except Exception as exc:
        if getattr(exc, 'status_code', None) != 409:
            log_event(
                'background_task_lock_create_error',
                {'task_name': task_name, 'error': str(exc)},
                level=logging.ERROR
            )
            return None

    try:
        existing_lock = cosmos_settings_container.read_item(item=lock_id, partition_key=lock_id)
    except Exception as exc:
        log_event(
            'background_task_lock_read_error',
            {'task_name': task_name, 'error': str(exc)},
            level=logging.ERROR
        )
        return None

    if not _is_expired_timestamp(existing_lock.get('expires_at'), current_time):
        return None

    replacement_lock = dict(existing_lock)
    replacement_lock.update(lock_body)

    try:
        cosmos_settings_container.replace_item(
            item=lock_id,
            body=replacement_lock,
            etag=existing_lock.get('_etag'),
            match_condition=MatchConditions.IfNotModified
        )
        return replacement_lock
    except Exception as exc:
        status_code = getattr(exc, 'status_code', None)
        if status_code not in (409, 412):
            log_event(
                'background_task_lock_replace_error',
                {'task_name': task_name, 'error': str(exc), 'status_code': status_code},
                level=logging.ERROR
            )
        return None


def release_distributed_task_lock(lock_document):
    """Release a previously acquired distributed background task lock."""
    if not lock_document:
        return

    lock_id = lock_document.get('id')
    holder_id = lock_document.get('holder_id')
    if not lock_id or not holder_id:
        return

    try:
        current_lock = cosmos_settings_container.read_item(item=lock_id, partition_key=lock_id)
    except Exception:
        return

    if current_lock.get('holder_id') != holder_id:
        return

    try:
        cosmos_settings_container.delete_item(
            item=lock_id,
            partition_key=lock_id,
            etag=current_lock.get('_etag'),
            match_condition=MatchConditions.IfNotModified
        )
    except Exception:
        return


def _should_run_retention_policy(settings, current_time):
    """Return True when retention policy work should run for the current schedule state."""
    personal_enabled = settings.get('enable_retention_policy_personal', False)
    group_enabled = settings.get('enable_retention_policy_group', False)
    public_enabled = settings.get('enable_retention_policy_public', False)

    if not (personal_enabled or group_enabled or public_enabled):
        return False

    next_run = settings.get('retention_policy_next_run')
    if next_run:
        try:
            next_run_dt = datetime.fromisoformat(next_run)
            return current_time >= next_run_dt
        except Exception as parse_error:
            print(f"Error parsing next_run timestamp: {parse_error}")

    last_run = settings.get('retention_policy_last_run')
    if last_run:
        try:
            last_run_dt = datetime.fromisoformat(last_run)
            return (current_time - last_run_dt).total_seconds() > (23 * 3600)
        except Exception:
            return True

    return True


def check_logging_timers_once():
    """Disable temporary logging settings after their timer expires.

    Turnoff times are compared in UTC. Ones stored before timers were kept in UTC
    carry no offset and are read as server-local time, which is how they were
    written, so a timer set before an upgrade still ends when it was meant to.
    """
    settings = get_settings()
    settings_updates = {}

    for timer_keys in LOGGING_TIMERS.values():
        enabled_key = timer_keys['enabled_key']
        timer_key = timer_keys['timer_key']
        turnoff_key = timer_keys['turnoff_key']
        if not (settings.get(enabled_key, False) and settings.get(timer_key, False)):
            continue

        turnoff_time = settings.get(turnoff_key)
        if not is_logging_turnoff_due(turnoff_time):
            continue

        debug_print(f"[LOGGING_TIMERS] Timer for {enabled_key} expired at {turnoff_time}. Turning it off.")
        settings_updates[enabled_key] = False
        settings_updates[timer_key] = False
        settings_updates[turnoff_key] = None

    if settings_updates:
        return update_settings(settings_updates, expected_etag=settings.get('_etag'))
    return None


def check_expired_approvals_once():
    """Auto-deny expired approval requests and return the affected count."""
    from functions_approvals import auto_deny_expired_approvals
    from functions_simplechat_operations import auto_deny_expired_generated_file_approvals

    lock_document = acquire_distributed_task_lock('approval_expiry', lease_seconds=1800)
    if not lock_document:
        debug_print('Skipping approval expiration check because another worker holds the lease.')
        return None

    try:
        denied_count = auto_deny_expired_approvals()
        if denied_count > 0:
            print(f"Auto-denied {denied_count} expired approval request(s).")

        try:
            expired_file_count = auto_deny_expired_generated_file_approvals()
            if expired_file_count > 0:
                print(f"Auto-denied {expired_file_count} expired generated file approval(s).")
        except Exception as exc:
            # Staged file expiry must never take down the Control Center approval sweep.
            print(f"Error expiring staged generated file approvals: {exc}")
            log_event(
                f"Error expiring staged generated file approvals: {exc}",
                level=logging.ERROR,
            )
    finally:
        release_distributed_task_lock(lock_document)

    return denied_count


def check_retention_policy_once():
    """Run scheduled retention processing when the next execution window is due."""
    settings = get_settings()

    current_time = datetime.now(timezone.utc)

    if not _should_run_retention_policy(settings, current_time):
        return None

    lock_document = acquire_distributed_task_lock('retention_policy', lease_seconds=3600)
    if not lock_document:
        debug_print('Skipping retention policy check because another worker holds the lease.')
        return None

    settings = get_settings()
    current_time = datetime.now(timezone.utc)
    if not _should_run_retention_policy(settings, current_time):
        release_distributed_task_lock(lock_document)
        return None

    print(f"Executing scheduled retention policy at {current_time.isoformat()}")
    from functions_retention_policy import execute_retention_policy

    try:
        # Retention can run before the workflow scheduler initializes delivery.
        configure_m365_pending_delivery_runtime(_get_workflow_runner_app().test_request_context)
        results = execute_retention_policy(manual_execution=False)
        if results.get('success'):
            print(
                "Retention policy execution completed: "
                f"{results['personal']['conversations']} personal conversations, "
                f"{results['personal']['documents']} personal documents, "
                f"{results['group']['conversations']} group conversations, "
                f"{results['group']['documents']} group documents, "
                f"{results['public']['conversations']} public conversations, "
                f"{results['public']['documents']} public documents deleted."
            )
        else:
            print(f"Retention policy execution failed: {results.get('errors')}")
    finally:
        release_distributed_task_lock(lock_document)

    return results


def _seed_control_center_auto_refresh_next_run(settings, current_time):
    """Persist the next Control Center auto-refresh run when schedule fields are missing."""
    schedule = get_control_center_auto_refresh_schedule(settings)
    next_run = calculate_next_control_center_auto_refresh_run(settings, current_time=current_time)
    if not update_settings({
        'control_center_auto_refresh_enabled': settings.get('control_center_auto_refresh_enabled', True),
        'control_center_auto_refresh_time': schedule['time'],
        'control_center_auto_refresh_hour': schedule['hour'],
        'control_center_auto_refresh_minute': schedule['minute'],
        'control_center_auto_refresh_timezone': schedule['timezone'],
        'control_center_auto_refresh_next_run': next_run.isoformat(),
    }, expected_etag=settings.get('_etag')):
        raise RuntimeError('Unable to save the next Control Center refresh time.')
    return next_run


def check_control_center_auto_refresh_once():
    """Run the scheduled Control Center refresh when its UTC timestamp is due."""
    settings = get_settings()
    if not settings.get('control_center_auto_refresh_enabled', True):
        return None

    current_time = datetime.now(timezone.utc)
    next_run = parse_control_center_auto_refresh_datetime(settings.get('control_center_auto_refresh_next_run'))
    if not next_run:
        _seed_control_center_auto_refresh_next_run(settings, current_time)
        return None

    if not is_control_center_auto_refresh_due(settings, current_time=current_time):
        return None

    lock_document = acquire_distributed_task_lock('control_center_auto_refresh', lease_seconds=7200)
    if not lock_document:
        log_event(
            '[CONTROL_CENTER_AUTO_REFRESH] Skipped scheduled refresh because another worker holds the lease.',
            debug_only=True,
        )
        return None

    try:
        settings = get_settings()
        if not settings.get('control_center_auto_refresh_enabled', True):
            return None

        current_time = datetime.now(timezone.utc)
        next_run = parse_control_center_auto_refresh_datetime(settings.get('control_center_auto_refresh_next_run'))
        if not next_run:
            _seed_control_center_auto_refresh_next_run(settings, current_time)
            return None
        if not is_control_center_auto_refresh_due(settings, current_time=current_time):
            return None

        schedule = get_control_center_auto_refresh_schedule(settings)
        log_event(
            '[CONTROL_CENTER_AUTO_REFRESH] Starting scheduled Control Center metrics refresh.',
            extra={
                'scheduled_run_utc': next_run.isoformat(),
                'schedule_time': schedule['time'],
                'schedule_timezone': schedule['timezone'],
            },
            level=logging.INFO,
        )
        result = execute_control_center_refresh(manual_execution=False)
        log_event(
            '[CONTROL_CENTER_AUTO_REFRESH] Scheduled Control Center metrics refresh completed.',
            extra={
                'success': bool(result and result.get('success')),
                'refreshed_users': result.get('refreshed_users', 0) if result else 0,
                'failed_users': result.get('failed_users', 0) if result else 0,
                'refreshed_groups': result.get('refreshed_groups', 0) if result else 0,
                'failed_groups': result.get('failed_groups', 0) if result else 0,
            },
            level=logging.INFO,
        )
        return result
    finally:
        release_distributed_task_lock(lock_document)


def run_logging_timer_loop():
    """Run the logging timer monitor forever."""
    while True:
        try:
            check_logging_timers_once()
        except Exception as exc:
            print(f"Error in logging timer check: {exc}")
            log_event(f"Error in logging timer check: {exc}", level=logging.ERROR)

        time.sleep(60)


def run_approval_expiration_loop():
    """Run approval expiration checks forever."""
    while True:
        try:
            check_expired_approvals_once()
        except Exception as exc:
            print(f"Error in approval expiration check: {exc}")
            log_event(f"Error in approval expiration check: {exc}", level=logging.ERROR)

        time.sleep(21600)


def run_retention_policy_loop():
    """Run retention policy scheduling checks forever."""
    while True:
        try:
            check_retention_policy_once()
        except Exception as exc:
            print(f"Error in retention policy check: {exc}")
            log_event(f"Error in retention policy check: {exc}", level=logging.ERROR)

        time.sleep(300)


def run_control_center_auto_refresh_loop():
    """Run Control Center auto-refresh scheduling checks forever."""
    while True:
        try:
            check_control_center_auto_refresh_once()
        except Exception as exc:
            log_event(
                '[CONTROL_CENTER_AUTO_REFRESH] Error checking the scheduled Control Center refresh.',
                extra={'error': str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )

        time.sleep(300)


def check_cosmos_throughput_autoscale_once():
    """Run the Cosmos DB throughput autoscale check when enabled."""
    settings = get_settings()
    if not settings.get('cosmos_throughput_autoscale_enabled', False):
        return None

    lock_document = acquire_distributed_task_lock('cosmos_throughput_autoscale', lease_seconds=240)
    if not lock_document:
        debug_print('Skipping Cosmos throughput autoscale because another worker holds the lease.')
        return None

    try:
        settings = get_settings()
        if not settings.get('cosmos_throughput_autoscale_enabled', False):
            return None

        refresh_id = f"background-{uuid.uuid4()}"
        log_event(
            '[COSMOS_THROUGHPUT] Background autoscale check starting.',
            extra={'refresh_id': refresh_id},
        )
        result = evaluate_and_apply_cosmos_throughput_scaling(settings, refresh_id=refresh_id)
        settings_update = result.get('settings_update') or {}
        if settings_update:
            expected_etag = settings.get('_etag') if 'cosmos_throughput_container_policies' in settings_update else None
            if not update_settings(settings_update, expected_etag=expected_etag):
                result['success'] = False
                result['error'] = 'Unable to save Cosmos throughput runtime settings.'
                return result
        decision = result.get('decision') or {}
        scale_result = result.get('scale_result') or {}
        log_event(
            '[COSMOS_THROUGHPUT] Background autoscale check completed.',
            extra={
                'refresh_id': refresh_id,
                'decision_reason': decision.get('reason'),
                'should_scale': decision.get('should_scale', False),
                'scale_scope': scale_result.get('scope', ''),
                'container_name': scale_result.get('container_name', ''),
            },
        )
        return result
    finally:
        release_distributed_task_lock(lock_document)


def get_cosmos_throughput_autoscale_sleep_seconds():
    """Return the next Cosmos throughput autoscale sleep interval."""
    try:
        return calculate_cosmos_throughput_autoscale_interval_seconds(get_settings())
    except Exception as exc:
        log_event(
            '[COSMOS_THROUGHPUT] Failed to calculate autoscale check interval; using default.',
            extra={
                'error': str(exc),
                'sleep_seconds': COSMOS_THROUGHPUT_AUTOSCALE_DEFAULT_INTERVAL_SECONDS,
            },
            level=logging.WARNING,
        )
        return COSMOS_THROUGHPUT_AUTOSCALE_DEFAULT_INTERVAL_SECONDS


def run_cosmos_throughput_autoscale_loop():
    """Run Cosmos DB throughput autoscale checks forever."""
    while True:
        try:
            check_cosmos_throughput_autoscale_once()
        except Exception as exc:
            print(f"Error in Cosmos throughput autoscale check: {exc}")
            log_event(f"[COSMOS_THROUGHPUT] Error in autoscale check: {exc}", level=logging.ERROR)

        sleep_seconds = get_cosmos_throughput_autoscale_sleep_seconds()
        log_event(
            '[COSMOS_THROUGHPUT] Background autoscale check sleeping.',
            extra={
                'sleep_seconds': sleep_seconds,
                'metrics_window_minutes': int(sleep_seconds / 60),
            },
        )
        time.sleep(sleep_seconds)


def check_m365_workflow_continuations_once():
    approval_service = get_m365_approval_service()
    approval_service.decision_validator = validate_m365_approval_decision
    configure_m365_execution(
        workflow_validator=validate_m365_workflow_execution,
        action_config_resolver=resolve_m365_action_config,
        workflow_binding_resolver=resolve_m365_workflow_binding,
        action_selection_resolver=resolve_m365_action_selection,
    )
    configure_m365_connection_authorization(validate_m365_workflow_context)
    configure_m365_file_runtime()
    configure_m365_pending_delivery_runtime(_get_workflow_runner_app().test_request_context)
    dispatch_due_m365_deliveries()

    def can_resume(job, approval):
        workflow = load_current_workflow(job["workflow_ref"])
        return (
            workflow.get("active_run_id") == job.get("run_id")
            and workflow.get("status") in M365_ACTIVE_STATES
            and workflow.get("m365_run_as_user_id") == job.get("user_id")
            and (approval is None or approval.get("subject_user_id") == job.get("user_id"))
        )

    def connection_ready(job):
        from config import TENANT_ID
        connection = get_m365_connection_service().current_connection(job["user_id"], TENANT_ID)
        if not connection or connection.get("status") != "connected":
            return False
        granted = {scope.rsplit("/", 1)[-1].lower() for scope in connection.get("authorized_scopes") or []}
        return all(scope.rsplit("/", 1)[-1].lower() in granted for scope in job.get("required_scopes") or [])

    def execute(job):
        try:
            workflow = load_current_workflow(job["workflow_ref"])
        except M365PolicyError as error:
            if error.code != "m365_workflow_missing":
                raise
            # Only this initial read proves no workflow/Graph effects were entered.
            raise M365ContinuationNotStarted() from error
        settings = get_settings()
        group_id = workflow.get("group_id")
        if group_id:
            if not is_group_workflows_enabled_for_group(settings, group_id):
                raise PermissionError("Group workflows are no longer enabled for this group.")
            lock_name = f"group_workflow_run_{group_id}_{workflow['id']}"
        else:
            if not settings.get("allow_user_workflows", False):
                raise PermissionError("Personal workflows are no longer enabled.")
            lock_name = f"workflow_run_{workflow['id']}"
        lock = acquire_distributed_task_lock(lock_name, lease_seconds=900)
        if not lock:
            raise RuntimeError("The workflow is already executing.")
        try:
            if workflow.get("durable_execution") is True:
                return resume_m365_durable_workflow_run(workflow, job)
            runner = run_group_workflow if group_id else run_personal_workflow
            result = runner(
                workflow, trigger_source="m365_approval",
                actor_user_id=job.get("actor_user_id"), run_id=job["run_id"],
            )
            updates = dict(result.get("workflow_updates") or {})
            updates["status"] = workflow_result_runtime_status(result)
            if not workflow_result_is_waiting(result):
                updates["next_run_at"] = compute_next_run_at(
                    workflow, from_time=datetime.now(timezone.utc),
                )
            if group_id:
                update_group_workflow_runtime_fields(group_id, workflow["id"], updates)
            else:
                update_personal_workflow_runtime_fields(workflow["user_id"], workflow["id"], updates)
            return result
        finally:
            release_distributed_task_lock(lock)

    return resume_pending_workflows(
        cosmos_m365_execution_runs_container, approval_service,
        execute=execute, can_resume=can_resume, log_event=log_event,
        connection_ready=connection_ready,
    )


def check_due_workflows_once():
    """Execute scheduled personal and group workflows that are due."""
    settings = get_settings()
    results = check_m365_workflow_continuations_once()

    if settings.get('allow_user_workflows', False):
        due_workflows = get_due_personal_workflows(limit=20)
        for workflow in due_workflows:
            workflow_id = str(workflow.get('id') or '').strip()
            user_id = str(workflow.get('user_id') or '').strip()
            if not workflow_id or not user_id:
                continue

            lock_document = acquire_distributed_task_lock(f'workflow_run_{workflow_id}', lease_seconds=900)
            if not lock_document:
                continue

            refreshed_workflow = None
            try:
                refreshed_workflow = get_personal_workflow(user_id, workflow_id)
                if not refreshed_workflow:
                    continue
                if refreshed_workflow.get('status') in M365_ACTIVE_STATES:
                    continue
                trigger_type = str(refreshed_workflow.get('trigger_type') or '').strip().lower()
                if trigger_type not in {'interval', 'file_sync'} or not refreshed_workflow.get('is_enabled', False):
                    continue
                trigger_source = 'file_sync_monitor' if trigger_type == 'file_sync' else 'scheduled'

                next_run_at = refreshed_workflow.get('next_run_at')
                if next_run_at:
                    try:
                        if datetime.fromisoformat(next_run_at) > datetime.now(timezone.utc):
                            continue
                    except Exception:
                        pass  # Run the workflow when its next run time cannot be parsed.

                if refreshed_workflow.get('durable_execution') is True:
                    if not refreshed_workflow.get('active_run_id'):
                        queued = queue_durable_workflow_run(
                            refreshed_workflow, actor_user_id=user_id, trigger_source=trigger_source,
                        )
                        update_personal_workflow_runtime_fields(user_id, workflow_id, {
                            'next_run_at': compute_next_run_at(refreshed_workflow, from_time=datetime.now(timezone.utc)),
                        })
                        results.append({'scope': 'personal', 'workflow_id': workflow_id, 'success': queued['success']})
                    continue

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
                        'last_run_trigger_source': trigger_source,
                        'last_run_error': '',
                    },
                )

                result = run_personal_workflow(
                    refreshed_workflow,
                    trigger_source=trigger_source,
                    run_id=active_run_id,
                )
                update_fields = dict(result.get('workflow_updates') or {})
                update_fields['status'] = workflow_result_runtime_status(result)
                if not workflow_result_is_waiting(result):
                    update_fields['next_run_at'] = compute_next_run_at(refreshed_workflow, from_time=datetime.now(timezone.utc))
                update_personal_workflow_runtime_fields(user_id, workflow_id, update_fields)
                results.append({'scope': 'personal', 'workflow_id': workflow_id, 'success': bool(result.get('success'))})
            except Exception as exc:
                log_event(
                    "[WORKFLOW_SCHEDULER] Error executing workflow",
                    extra={"error": str(exc),
                        'workflow_id': workflow_id,
                        'user_id': user_id,
                    },
                    level=logging.ERROR,
                    exceptionTraceback=True,
                )
                if refreshed_workflow and refreshed_workflow.get('durable_execution') is not True:
                    update_personal_workflow_runtime_fields(
                        user_id,
                        workflow_id,
                        {
                            'status': 'idle',
                            'last_run_status': 'failed',
                            'last_run_error': str(exc),
                            'last_run_at': datetime.now(timezone.utc).isoformat(),
                            'last_run_trigger_source': 'file_sync_monitor' if refreshed_workflow.get('trigger_type') == 'file_sync' else 'scheduled',
                            'next_run_at': compute_next_run_at(refreshed_workflow, from_time=datetime.now(timezone.utc)),
                        },
                    )
            finally:
                release_distributed_task_lock(lock_document)

    if settings.get('allow_group_workflows', False):
        due_group_workflows = get_due_group_workflows(limit=20)
        for workflow in due_group_workflows:
            workflow_id = str(workflow.get('id') or '').strip()
            group_id = str(workflow.get('group_id') or '').strip()
            if not workflow_id or not group_id:
                continue
            # A monitor decides for itself whether it may run, and always moves its next run time on.
            if not is_monitor_workflow(workflow) and not is_group_workflows_enabled_for_group(settings, group_id):
                continue

            lock_document = acquire_distributed_task_lock(f'group_workflow_run_{group_id}_{workflow_id}', lease_seconds=900)
            if not lock_document:
                continue

            refreshed_workflow = None
            try:
                refreshed_workflow = get_group_workflow(group_id, workflow_id)
                if not refreshed_workflow:
                    continue
                if refreshed_workflow.get('status') in M365_ACTIVE_STATES:
                    continue
                trigger_type = str(refreshed_workflow.get('trigger_type') or '').strip().lower()
                if trigger_type not in {'interval', 'file_sync'} or not refreshed_workflow.get('is_enabled', False):
                    continue
                trigger_source = 'file_sync_monitor' if trigger_type == 'file_sync' else 'scheduled'

                next_run_at = refreshed_workflow.get('next_run_at')
                if next_run_at:
                    try:
                        if datetime.fromisoformat(next_run_at) > datetime.now(timezone.utc):
                            continue
                    except Exception:
                        pass  # Run the workflow when its next run time cannot be parsed.

                if is_monitor_workflow(refreshed_workflow):
                    started = queue_due_monitor_run(refreshed_workflow)
                    results.append({'scope': 'group', 'workflow_id': workflow_id, 'success': started})
                    continue

                if workflow_tags_documents(refreshed_workflow) and not refreshed_workflow.get('active_run_id'):
                    # The person it runs as may have left the group, and then no run could start to say so.
                    blocked = tagging_refusal(refreshed_workflow, settings=settings)
                    if blocked:
                        report_blocked(
                            refreshed_workflow, blocked, stored_code=refreshed_workflow.get('tagging_blocked'),
                            due_at=next_run_at,
                        )
                        update_group_workflow_runtime_fields(group_id, workflow_id, {
                            'tagging_blocked': blocked, 'last_run_status': 'failed',
                            'last_run_error': BLOCKED_MESSAGES[blocked],
                            'last_run_at': datetime.now(timezone.utc).isoformat(),
                            'last_run_trigger_source': trigger_source,
                            'next_run_at': compute_next_run_at(refreshed_workflow, from_time=datetime.now(timezone.utc)),
                        })
                        results.append({'scope': 'group', 'workflow_id': workflow_id, 'success': False})
                        continue
                    told = refreshed_workflow.get('tagging_blocked')
                    if told and blocked_reason_is_gone(refreshed_workflow, told):
                        update_group_workflow_runtime_fields(group_id, workflow_id, {'tagging_blocked': ''})

                if refreshed_workflow.get('durable_execution') is True:
                    if not refreshed_workflow.get('active_run_id'):
                        queued = queue_durable_workflow_run(
                            refreshed_workflow, actor_user_id=refreshed_workflow['user_id'], trigger_source=trigger_source,
                        )
                        update_group_workflow_runtime_fields(group_id, workflow_id, {
                            'next_run_at': compute_next_run_at(refreshed_workflow, from_time=datetime.now(timezone.utc)),
                        })
                        results.append({'scope': 'group', 'workflow_id': workflow_id, 'success': queued['success']})
                    continue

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
                        'last_run_trigger_source': trigger_source,
                        'last_run_error': '',
                    },
                )

                result = run_group_workflow(
                    refreshed_workflow,
                    trigger_source=trigger_source,
                    run_id=active_run_id,
                )
                update_fields = dict(result.get('workflow_updates') or {})
                update_fields['status'] = workflow_result_runtime_status(result)
                if not workflow_result_is_waiting(result):
                    update_fields['next_run_at'] = compute_next_run_at(refreshed_workflow, from_time=datetime.now(timezone.utc))
                update_group_workflow_runtime_fields(group_id, workflow_id, update_fields)
                results.append({'scope': 'group', 'group_id': group_id, 'workflow_id': workflow_id, 'success': bool(result.get('success'))})
            except Exception as exc:
                log_event(
                    "[WORKFLOW_SCHEDULER] Error executing group workflow",
                    extra={"error": str(exc),
                        'workflow_id': workflow_id,
                        'group_id': group_id,
                    },
                    level=logging.ERROR,
                    exceptionTraceback=True,
                )
                if refreshed_workflow and refreshed_workflow.get('durable_execution') is not True:
                    update_group_workflow_runtime_fields(
                        group_id,
                        workflow_id,
                        {
                            'status': 'idle',
                            'last_run_status': 'failed',
                            'last_run_error': str(exc),
                            'last_run_at': datetime.now(timezone.utc).isoformat(),
                            'last_run_trigger_source': 'file_sync_monitor' if refreshed_workflow.get('trigger_type') == 'file_sync' else 'scheduled',
                            'next_run_at': compute_next_run_at(refreshed_workflow, from_time=datetime.now(timezone.utc)),
                        },
                    )
            finally:
                release_distributed_task_lock(lock_document)

    return results


def run_workflow_scheduler_loop():
    """Run personal workflow scheduling checks forever."""
    while True:
        try:
            with catalog_scope():
                check_due_workflows_once()
                check_durable_workflows_once()
        except Exception as exc:
            print(f"Error in workflow scheduler check: {exc}")
            log_event(f"[WORKFLOW_SCHEDULER] Error in workflow scheduler check: {exc}", level=logging.ERROR)

        time.sleep(5)


def run_file_sync_scheduler_loop():
    """Run File Sync scheduling checks forever."""
    while True:
        lock_document = None
        try:
            lock_document = acquire_distributed_task_lock('file_sync_scheduler_scan', lease_seconds=300)
            if lock_document:
                with catalog_scope():
                    due_sources = check_due_file_sync_sources_once()
                debug_print(f"File Sync scheduler tick processed {len(due_sources or [])} source(s).")
            else:
                debug_print('Skipping File Sync scheduler tick because another worker holds the lease.')
        except Exception as exc:
            print(f"Error in File Sync scheduler check: {exc}")
            log_event(f"[FILE_SYNC] Error in scheduler check: {exc}", level=logging.ERROR)
        finally:
            if lock_document:
                release_distributed_task_lock(lock_document)

        time.sleep(60)


def run_tabular_generated_output_scheduler_loop():
    """Resume queued or stale tabular generated-output runs."""
    while True:
        lock_document = None
        try:
            lock_document = acquire_distributed_task_lock('tabular_generated_output_scheduler_scan', lease_seconds=120)
            if lock_document:
                with catalog_scope():
                    processed_run_ids = check_due_tabular_generated_output_runs_once()
                debug_print(
                    f"Tabular generated-output scheduler tick processed {len(processed_run_ids or [])} run(s)."
                )
            else:
                debug_print(
                    'Skipping tabular generated-output scheduler tick because another worker holds the lease.'
                )
        except Exception as exc:
            print(f"Error in tabular generated-output scheduler check: {exc}")
            log_event(f"[TABULAR_GENERATED_OUTPUT] Error in scheduler check: {exc}", level=logging.ERROR)
        finally:
            if lock_document:
                release_distributed_task_lock(lock_document)

        time.sleep(30)


def run_orchestration_scheduler_loop(app=None):
    """Continue approved harness work independently of browser connections."""
    # These application owners require the initialized web/scheduler resources.
    from functions_orchestration_bootstrap import initialize_orchestration_artifact_access
    from functions_orchestration_scheduler import check_due_orchestration_runs_once

    initialize_orchestration_artifact_access()
    while True:
        lock_document = None
        try:
            lock_document = acquire_distributed_task_lock(
                'orchestration_harness_scheduler_scan', lease_seconds=120,
            )
            if lock_document:
                with catalog_scope(), app.app_context() if app is not None else nullcontext():
                    check_due_orchestration_runs_once(max_runs=4, max_outputs=8)
                log_event(
                    '[ORCHESTRATION_RUNS] Scheduler slice completed.',
                    debug_only=True,
                )
        except Exception as exc:
            log_event(
                '[ORCHESTRATION_RUNS] Scheduler slice could not complete.',
                level=logging.ERROR, extra={'error_type': type(exc).__name__},
            )
        finally:
            if lock_document:
                release_distributed_task_lock(lock_document)
        time.sleep(30)


def run_workflow_chat_delivery_loop(app=None):
    """Post chat-started workflow outcomes back into the chats that asked for them.

    A hint from the runtime projection wakes the loop at once. The cross-user sweep runs at most
    once per sweep interval, and the worker runs it only while it holds the distributed lock.
    """
    # Deferred like the orchestration loop: the worker binds application storage on first use.
    import functions_workflow_chat_delivery as delivery_contract
    import functions_workflow_chat_delivery_worker as delivery_worker

    interval = delivery_contract.SWEEP_INTERVAL_SECONDS
    services = None
    next_sweep_at = 0.0
    while True:
        started = time.monotonic()
        sweep_due = started >= next_sweep_at
        if sweep_due:
            next_sweep_at = started + interval
        try:
            if services is None:
                services = delivery_worker.default_workflow_chat_delivery_services(
                    acquire_lock=acquire_distributed_task_lock,
                    release_lock=release_distributed_task_lock,
                )
            with catalog_scope(), app.app_context() if app is not None else nullcontext():
                delivery_worker.process_workflow_chat_delivery_hints(services)
                if sweep_due:
                    delivery_worker.run_workflow_chat_delivery_sweep(services)
        except Exception as exc:
            log_event(
                '[WORKFLOW_CHAT_DELIVERY] Delivery slice could not complete.',
                level=logging.ERROR, extra={'error_type': type(exc).__name__},
            )
            # A failure can leave hints queued, so wait without them to avoid a busy loop.
            time.sleep(interval)
            continue
        delivery_contract.wait_for_workflow_chat_delivery_hint(max(1.0, next_sweep_at - time.monotonic()))


def run_data_management_scheduler_loop(app=None):
    """Queue due backup and recoverable migration jobs across scaled-out workers."""
    while True:
        lock_document = None
        try:
            lock_document = acquire_distributed_task_lock('data_management_scheduler_scan', lease_seconds=300)
            if lock_document:
                due_jobs = check_due_data_management_jobs_once(app=app)
                debug_print(f"Data Management scheduler tick processed {len(due_jobs or [])} job(s).")
            else:
                debug_print('Skipping Data Management scheduler tick because another worker holds the lease.')
        except Exception as exc:
            print(f"Error in Data Management scheduler check: {exc}")
            log_event(f"[DATA_MANAGEMENT] Error in scheduler check: {exc}", level=logging.ERROR)
        finally:
            if lock_document:
                release_distributed_task_lock(lock_document)

        time.sleep(60)


def run_support_export_scheduler_loop(app=None):
    """Run durable, fenced exports in web workers or the dedicated scheduler."""
    while True:
        try:
            with app.app_context() if app is not None else nullcontext():
                check_due_support_exports_once()
        except Exception as exc:
            log_event(
                "[SUPPORT_EXPORT] Scheduler slice failed.",
                extra={"error_type": type(exc).__name__}, level=logging.ERROR,
            )
        time.sleep(15)


def run_document_search_metadata_sync_loop():
    """Retry search chunk metadata syncs that failed or never ran in their original process."""
    while True:
        lock_document = None
        try:
            lock_document = acquire_distributed_task_lock('document_search_metadata_sync_scan', lease_seconds=600)
            if lock_document:
                summary = process_due_document_search_metadata_syncs()
                if summary.get('due'):
                    log_event(
                        '[DOCUMENT_SEARCH_SYNC] Reconciled due search metadata syncs.',
                        extra=summary,
                        level=logging.INFO,
                    )
            else:
                debug_print('Skipping search metadata sync reconciliation because another worker holds the lease.')
        except Exception as exc:
            log_event(
                '[DOCUMENT_SEARCH_SYNC] Search metadata sync reconciliation failed.',
                extra={'error_type': type(exc).__name__},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
        finally:
            if lock_document:
                release_distributed_task_lock(lock_document)

        time.sleep(60)


def run_content_screening_release_cleanup_loop(app=None, *, sleep=time.sleep):
    """Run the one-time release cleanup until the settings record it, then stop.

    Content Screening is withheld from 1.0. After the cleanup no screening job,
    container or storage is read again by this process.
    """
    while True:
        try:
            with catalog_scope(), app.app_context() if app is not None else nullcontext():
                result = run_release_cleanup_once(
                    acquire_lock=acquire_distributed_task_lock,
                    release_lock=release_distributed_task_lock,
                )
            if result.get('status') in {'complete', 'not_due'}:
                return result
        except Exception as exc:
            log_event(
                '[CONTENT_SCREENING_RELEASE] The release cleanup could not complete; it will retry.',
                extra={'error_type': type(exc).__name__},
                level=logging.ERROR,
            )
        sleep(300)


def run_content_screening_scheduler_loop(app=None):
    """Recover completion work even when enrollment of new scans is disabled."""
    if not screening_active():
        # Withheld: no scan job is ever read; only the one-time release cleanup runs.
        return run_content_screening_release_cleanup_loop(app=app)
    while True:
        lock_document = None
        try:
            lock_document = acquire_distributed_task_lock(
                'content_screening_scheduler_scan', lease_seconds=300,
            )
            if lock_document:
                with catalog_scope(), app.app_context() if app is not None else nullcontext():
                    processed = check_due_scan_jobs_once(max_jobs=2)
                log_event(
                    '[CONTENT_SCREENING] Scheduler slice completed.',
                    extra={'job_count': len(processed)},
                    debug_only=True,
                )
        except Exception as exc:
            log_event(
                '[CONTENT_SCREENING] Scheduler slice could not complete.',
                extra={'error_type': type(exc).__name__},
                level=logging.ERROR,
            )
        finally:
            if lock_document:
                release_distributed_task_lock(lock_document)
        time.sleep(30)


def run_app_maintenance_loop():
    """Run idempotent app maintenance tasks under a distributed lock."""
    while True:
        lock_document = None
        sleep_seconds = 3600
        try:
            settings = get_settings()
            maintenance_settings = get_app_maintenance_settings(settings)
            sleep_seconds = maintenance_settings.get('check_interval_seconds', 3600)
            if maintenance_settings.get('enabled') and maintenance_settings.get('run_on_startup'):
                lock_document = acquire_distributed_task_lock(
                    APP_MAINTENANCE_LOCK_NAME,
                    lease_seconds=maintenance_settings.get('lease_seconds', 300),
                )
                if lock_document:
                    maintenance_result = run_app_maintenance_once(triggered_by='background', settings=settings)
                    sleep_seconds = calculate_app_maintenance_sleep_seconds(
                        maintenance_result,
                        maintenance_settings,
                    )
        except Exception as exc:
            log_event(
                '[APP_MAINTENANCE] Error in maintenance scheduler loop.',
                extra={'error': str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
        finally:
            if lock_document:
                release_distributed_task_lock(lock_document)

        time.sleep(max(int(sleep_seconds or 3600), 15))


def run_key_vault_secret_reminder_loop():
    """Run due Key Vault secret expiration reminder checks under a distributed lock."""
    while True:
        lock_document = None
        sleep_seconds = 21600
        try:
            settings = get_settings()
            sleep_seconds = int(settings.get('key_vault_secret_expiration_scan_interval_seconds') or 21600)
            if settings.get('enable_key_vault_secret_expiration_reminders'):
                lock_document = acquire_distributed_task_lock(
                    KEY_VAULT_SECRET_REMINDER_LOCK_NAME,
                    lease_seconds=600,
                )
                if lock_document:
                    check_due_key_vault_secret_reminders_once(settings=settings)
        except Exception as exc:
            log_event(
                '[KEY_VAULT_REMINDERS] Error in reminder scheduler loop.',
                extra={'error': str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
        finally:
            if lock_document:
                release_distributed_task_lock(lock_document)

        time.sleep(max(int(sleep_seconds or 21600), 900))


def run_case_disposition_reminder_loop():
    """Remind people of cases whose disposition date has arrived. Nothing is deleted."""
    while True:
        lock_document = None
        try:
            lock_document = acquire_distributed_task_lock('case_disposition_reminders', lease_seconds=900)
            if lock_document:
                remind_due_dispositions_once()
        except Exception as exc:
            log_event(
                '[CASE_DETAILS] Error in the disposition reminder loop.',
                extra={'error_type': type(exc).__name__},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
        finally:
            if lock_document:
                release_distributed_task_lock(lock_document)

        time.sleep(21600)


def run_conversation_usage_backfill_loop():
    """Add past conversations to the workspace conversation usage index, then keep it accurate."""
    while True:
        lock_document = None
        sleep_seconds = 300
        try:
            lock_document = acquire_distributed_task_lock('conversation_usage_backfill', lease_seconds=900)
            if lock_document and run_usage_backfill_once():
                # Leaves room for other work between batches.
                sleep_seconds = 15
        except Exception as exc:
            log_event(
                '[WORKSPACE_CONVERSATION_USAGE] Error in the backfill loop.',
                extra={'error_type': type(exc).__name__},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
        finally:
            if lock_document:
                release_distributed_task_lock(lock_document)

        time.sleep(sleep_seconds)


def run_case_search_loop():
    """Bring the search index of legal workspaces' conversations up to date."""
    while True:
        lock_document = None
        sleep_seconds = 300
        try:
            lock_document = acquire_distributed_task_lock('case_search_pass', lease_seconds=900)
            if lock_document and run_case_search_pass_once():
                # Leaves room for other work between batches.
                sleep_seconds = 15
        except Exception as exc:
            log_event(
                '[CASE_SEARCH] Error in the background pass.',
                extra={'error_type': type(exc).__name__},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
        finally:
            if lock_document:
                release_distributed_task_lock(lock_document)

        time.sleep(sleep_seconds)


def run_own_chat_search_loop():
    """Bring the search index of people's own chats up to date."""
    while True:
        lock_document = None
        sleep_seconds = 300
        try:
            lock_document = acquire_distributed_task_lock('own_chat_search_pass', lease_seconds=900)
            if lock_document and run_own_chat_search_pass_once():
                # Leaves room for other work between batches.
                sleep_seconds = 15
        except Exception as exc:
            log_event(
                '[OWN_CHAT_SEARCH] Error in the background pass.',
                extra={'error_type': type(exc).__name__},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
        finally:
            if lock_document:
                release_distributed_task_lock(lock_document)

        time.sleep(sleep_seconds)


def run_case_record_loop():
    """Copy to the case records of legal workspaces what the end of a turn missed."""
    while True:
        lock_document = None
        sleep_seconds = 300
        try:
            lock_document = acquire_distributed_task_lock('case_record_pass', lease_seconds=900)
            if lock_document and run_case_record_pass_once():
                # Leaves room for other work between batches.
                sleep_seconds = 15
        except Exception as exc:
            log_event(
                '[CASE_RECORD] Error in the background pass.',
                extra={'error_type': type(exc).__name__},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
        finally:
            if lock_document:
                release_distributed_task_lock(lock_document)

        time.sleep(sleep_seconds)


def start_background_task_threads(app=None):
    """Start all background task loops for the current process."""
    task_specs = [
        ('Logging timer background task started.', run_logging_timer_loop),
        ('Approval expiration background task started.', run_approval_expiration_loop),
        ('Retention policy background task started.', run_retention_policy_loop),
        ('Control Center auto-refresh background task started.', run_control_center_auto_refresh_loop),
        ('Cosmos throughput autoscale background task started.', run_cosmos_throughput_autoscale_loop),
        ('Workflow scheduler background task started.', run_workflow_scheduler_loop),
        ('File Sync scheduler background task started.', run_file_sync_scheduler_loop),
        ('Tabular generated-output scheduler background task started.', run_tabular_generated_output_scheduler_loop),
        ('Orchestration scheduler background task started.', lambda: run_orchestration_scheduler_loop(app=app)),
        ('Workflow chat delivery background task started.', lambda: run_workflow_chat_delivery_loop(app=app)),
        ('Data Management scheduler background task started.', lambda: run_data_management_scheduler_loop(app=app)),
        ('Support export scheduler background task started.', lambda: run_support_export_scheduler_loop(app=app)),
        ('Document search metadata sync background task started.', run_document_search_metadata_sync_loop),
        ('Content screening scheduler background task started.', lambda: run_content_screening_scheduler_loop(app=app)),
        ('App maintenance background task started.', run_app_maintenance_loop),
        ('Key Vault secret reminder background task started.', run_key_vault_secret_reminder_loop),
        ('Case disposition reminder background task started.', run_case_disposition_reminder_loop),
        ('Conversation usage backfill background task started.', run_conversation_usage_backfill_loop),
        ('Case record background task started.', run_case_record_loop),
        ('Case search background task started.', run_case_search_loop),
        ('Own conversation search background task started.', run_own_chat_search_loop),
    ]

    started_threads = []
    for startup_message, task_target in task_specs:
        worker_thread = threading.Thread(target=task_target, daemon=True)
        worker_thread.start()
        print(startup_message)
        started_threads.append(worker_thread)

    return started_threads


def run_scheduler_forever():
    """Start all scheduler loops and keep the process alive."""
    start_background_task_threads()
    print('SimpleChat scheduler is running.')

    while True:
        time.sleep(3600)