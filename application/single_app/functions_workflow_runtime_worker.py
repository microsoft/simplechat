# functions_workflow_runtime_worker.py
"""Background continuation of durable workflow runs, in bounded scheduler units."""

import logging
import os
import socket
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from azure.core.exceptions import AzureError

from functions_appinsights import log_event
from functions_m365_workflow_binding import M365_WAITING_STATES
from functions_workflow_definitions import workflow_definition_revision
from functions_workflow_execution import DurableWorkflowExecution, WorkflowSuspended, workflow_execution_scope
from functions_workflow_execution_access import _authorize_execution
from functions_workspace_agreement_policy import WorkspaceAgreementError
from functions_workflow_flow import compile_workflow_flow
from functions_workflow_identity import workflow_definition_scope
from functions_orchestration_waits import wait_ended
from functions_workflow_readiness import WorkflowOutputUnavailable, workflow_outputs_ready
from functions_workflow_result_store import (
    load_workflow_task_result, save_workflow_runtime_result, save_workflow_task_result,
)
from functions_workflow_runtime import (
    RUNTIME_TERMINAL_STATES, _project_runtime_run, _services, claim_output_look,
)
from functions_workflow_runtime_store import (
    WAITING_STATES, RuntimeUnavailable, WorkflowRuntimeConflict, WorkflowRuntimeLease, workflow_runtime_store,
)
from functions_workflow_structured_execution import StructuredWorkflowExecution
from public_source_policy import LEGACY_VISIBLE, public_source_policy_context


_workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="workflow-runtime")
_worker_lock = threading.Lock()
_active_workers = {}


def _report_running(services, workflow, run_id, store):
    """Show the run as running once it starts work. The next projection says it if this one fails."""
    try:
        _project_runtime_run(services, workflow, run_id, store.read())
    except (AzureError, WorkflowRuntimeConflict, RuntimeUnavailable) as exc:
        log_event(
            "[WORKFLOW_RUNTIME] A run that started work was not shown as running.",
            extra={"run_id": run_id, "error_type": type(exc).__name__}, level=logging.WARNING,
        )


def _output_ready(services, workflow, run_id, control, now):
    """Whether the work this run waits on ended, needs its worker, or has used up its time."""
    gate = control.get("gate") or {}
    if wait_ended(gate.get("wait"), now):
        return True
    run = services["runs"].read_item(item=run_id, partition_key=services["partition"])
    try:
        return workflow_outputs_ready(
            {**workflow, "conversation_id": run.get("conversation_id") or workflow.get("conversation_id")},
            gate.get("references") or [], now=now,
        )
    except WorkflowOutputUnavailable:
        # The task that waits on it states what is missing.
        return True


def continue_durable_workflow_run(workflow, run_id):
    """A bounded scheduler unit: wait states release ownership, never hold a web request."""
    from functions_workflow_runner import run_personal_workflow

    services = _services(workflow)
    store = workflow_runtime_store(workflow, run_id)
    store.read()
    control = store.expire_deadline()
    current = services["load_workflow"]()
    if not current or current.get("active_run_id") != run_id:
        return None
    settings = services["settings"]()
    if control["state"] in RUNTIME_TERMINAL_STATES:
        return _project_runtime_run(services, current, run_id, control)
    if (
        control["state"] in WAITING_STATES and current.get("status") == control["state"]
        and int(current.get("active_runtime_version") or 0) >= control["version"]
    ):
        # The wait is already shown. A look that finds it still on writes only when to look next.
        now = datetime.now(timezone.utc)
        if not claim_output_look(services, current, run_id, control, now):
            return None
        if control["state"] != "waiting_output" or not _output_ready(services, current, run_id, control, now):
            return None
        control = store.requeue_output(expected_version=control["version"], gate_id=control["gate"]["id"])
    if control["state"] in WAITING_STATES:
        return _project_runtime_run(services, current, run_id, control)
    owner_id = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex}"
    with WorkflowRuntimeLease(store, owner_id=owner_id) as lease:
        if not lease.token:
            return None
        control = lease.check()
        try:
            _authorize_execution(current, control["actor_user_id"], settings)
        except PermissionError as error:
            control = store.wait(lease.token, state="paused", gate={
                "id": uuid.uuid4().hex, "kind": "pause", "unit_id": "authorization",
                "input_digest": control["definition_revision"],
                "reason": (
                    f"The person this run counts as has to act first. {error.public_message}"
                    if isinstance(error, WorkspaceAgreementError) else
                    "The initiating user's current workflow access must be restored before this run can continue."
                ),
                "choices": ["resume", "cancel"],
            })
            return _project_runtime_run(services, current, run_id, control)
        snapshot = store.run_definition() if control.get("schema_version") == 2 else load_workflow_task_result(current, run_id, "runtime:definition", control["snapshot_ref"])
        if workflow_definition_revision(snapshot) != control["definition_revision"]:
            raise WorkflowRuntimeConflict("workflow_definition_changed")
        if snapshot.get("definition_version") == 3:
            compile_workflow_flow(snapshot)
        if not snapshot.get("tasks"):
            snapshot["tasks"] = [{
                "id": "legacy-task", "name": "Workflow task", "type": "instructions",
                "instructions": snapshot["task_prompt"], "runner": {"type": "inherit"},
            }]
        controller = StructuredWorkflowExecution if snapshot.get("definition_version") == 3 else DurableWorkflowExecution
        execution = controller(store, lease, snapshot, run_id, settings=settings)
        execution.on_running = lambda: _report_running(services, current, run_id, store)
        result = None
        run_record = services["runs"].read_item(item=run_id, partition_key=services["partition"])
        source_policy = run_record.get(
            "public_source_policy", snapshot.get("public_source_policy", LEGACY_VISIBLE),
        )
        with workflow_execution_scope(execution), workflow_definition_scope(snapshot), \
                public_source_policy_context(control["actor_user_id"], source_policy):
            try:
                result = run_personal_workflow(
                    snapshot,
                    trigger_source=run_record["trigger_source"],
                    actor_user_id=control["actor_user_id"], run_id=run_id,
                )
                execution.check()
                if (result.get("run") or {}).get("status") in M365_WAITING_STATES:
                    execution.wait_for_m365(result["run"]["status"])
                reference = (
                    save_workflow_runtime_result(snapshot, run_id, result, settings=settings)
                    if snapshot.get("definition_version") == 3 else
                    save_workflow_task_result(snapshot, run_id, "runtime:completion", result, settings=settings)
                )
                final_state = (result.get("run") or {}).get("status") or "failed"
                if final_state not in RUNTIME_TERMINAL_STATES:
                    final_state = "failed"
                store.transition(lease.token, state=final_state, completion_ref=reference)
            except WorkflowSuspended:
                pass  # A suspended workflow keeps its current state; it resumes later.
        return _project_runtime_run(services, current, run_id, store.read(), result=result)


def resume_m365_durable_workflow_run(workflow, job):
    """Hand an authorized M365 continuation back to the original leased run."""
    run_id = job["run_id"]
    services = _services(workflow)
    current = services["load_workflow"]()
    store = workflow_runtime_store(workflow, run_id)
    control = store.read()
    if (
        not current or current.get("active_run_id") != run_id
        or job.get("id") != run_id or job.get("workflow_id") != current["id"]
        or job.get("user_id") != current.get("m365_run_as_user_id")
        or job.get("actor_user_id") != control["actor_user_id"]
        or workflow_definition_revision(current) != control["definition_revision"]
    ):
        raise WorkflowRuntimeConflict("workflow_definition_changed", "The Microsoft 365 workflow continuation changed.")
    _authorize_execution(current, control["actor_user_id"], services["settings"]())
    control = store.requeue_m365(expected_version=control["version"], gate_id=(control.get("gate") or {}).get("id"))
    _project_runtime_run(services, current, run_id, control)
    run = continue_durable_workflow_run(current, run_id)
    if run is None:
        # Another scheduler may already own the same run; never invoke the legacy runner.
        run = services["runs"].read_item(item=run_id, partition_key=services["partition"])
    control = store.read()
    pending = control["state"] not in RUNTIME_TERMINAL_STATES
    return {
        "success": not pending and run.get("success") is True,
        "pending": pending, "durable_execution": True,
        "run": {**run, "status": control["state"]},
    }


_SCAN = (
    "SELECT TOP @limit * FROM c WHERE c.durable_execution = true "
    "AND IS_DEFINED(c.active_run_id) AND c.active_run_id != '' "
)
_SCAN_WAITING = (
    "(c.status = 'waiting_output' OR (c.definition_version = 3 "
    "AND c.status IN ('waiting_approval','waiting_recovery')))"
)
# Runs with work to do come before runs that wait, so waiting runs never hold one back, however many
# there are (from 1.0.381). A waiting run without a next look, from before 1.0.381, gets one from
# the first pass. The others are taken in the order they are due: a look only moves that time.
_SCANS = (
    f"{_SCAN}AND (c.status IN ('queued','running','cancelling') "
    f"OR ({_SCAN_WAITING} AND NOT IS_STRING(c.runtime_not_before))) ORDER BY c.updated_at ASC",
    f"{_SCAN}AND {_SCAN_WAITING} AND IS_STRING(c.runtime_not_before) "
    "AND c.runtime_not_before <= @now ORDER BY c.runtime_not_before ASC",
)


def check_durable_workflows_once(limit=20):
    """Discover active checkpoints, including manual runs orphaned by worker restart."""
    import config

    processed = []
    with _worker_lock:
        for run_id, future in list(_active_workers.items()):
            if future.done():
                del _active_workers[run_id]
                try:
                    future.result()
                except (AzureError, WorkflowRuntimeConflict, RuntimeUnavailable, PermissionError, LookupError, ValueError) as exc:
                    log_event(
                        "[WORKFLOW_SCHEDULER] Durable worker stopped",
                        extra={"run_id": run_id, "error_type": type(exc).__name__}, level=logging.ERROR,
                    )
    containers = (config.cosmos_personal_workflows_container, config.cosmos_group_workflows_container)
    for query, container in ((query, container) for query in _SCANS for container in containers):
        candidates = container.query_items(
            query=query,
            parameters=[
                {"name": "@limit", "value": limit},
                {"name": "@now", "value": datetime.now(timezone.utc).isoformat()},
            ],
            enable_cross_partition_query=True,
        )
        for workflow in candidates:
            run_id = workflow["active_run_id"]
            with _worker_lock:
                if run_id in _active_workers or len(_active_workers) >= 2:
                    continue
                _active_workers[run_id] = _workers.submit(continue_durable_workflow_run, workflow, run_id)
            processed.append(run_id)
    return processed
