# functions_workflow_runtime.py
"""Submission and background continuation for durable workflow runs."""

import logging
import os
import socket
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timezone
from urllib.parse import urlencode

from azure.core import MatchConditions
from azure.core.exceptions import AzureError
from azure.cosmos.exceptions import CosmosHttpResponseError, CosmosResourceExistsError, CosmosResourceNotFoundError

from functions_appinsights import log_event
from functions_m365_workflow_binding import M365_WAITING_STATES
from functions_person_wait import workflow_person_wait
from functions_person_wait_alerts import alert_person_wait, close_person_wait_alerts
from functions_workflow_chat_delivery import (
    CHAT_DELIVERY_KEY, control_summary, delivery_log, finalize_chat_delivery_seed, reconcile_chat_delivery,
    signal_workflow_chat_delivery,
)
from functions_workflow_definitions import (
    WORKFLOW_DEFINITION_FIELDS, validate_workflow_publication_completion, workflow_definition_revision,
)
from functions_workflow_execution import DurableWorkflowExecution, WorkflowSuspended, workflow_execution_scope
from functions_workflow_identity import workflow_definition_scope
from functions_workflow_structured_execution import StructuredWorkflowExecution
from functions_workflow_flow import compile_workflow_flow
from functions_workflow_repeat_state import prepare_repeat_grant
from functions_workflow_readiness import WorkflowOutputUnavailable, workflow_outputs_ready
from functions_workflow_result_store import delete_workflow_run_results, load_workflow_task_result, save_workflow_task_result
from functions_workflow_result_store import load_workflow_runtime_result, save_workflow_runtime_result
from functions_workflow_runtime_store import (
    WorkflowRuntimeConflict,
    WorkflowRuntimeLease,
    RuntimeUnavailable,
    workflow_runtime_projection,
    workflow_runtime_store,
    validate_repeat_admission_policy,
    WAITING_STATES,
)
from public_source_policy import (
    LEGACY_VISIBLE, current_public_source_policy, public_source_policy_context,
)


RUNTIME_TERMINAL_STATES = frozenset({
    "completed", "completed_partial", "failed", "invalid", "incomplete", "cancelled", "skipped",
})
_workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="workflow-runtime")
_worker_lock = threading.Lock()
_active_workers = {}


def _services(workflow):
    # Runtime workers resolve fresh application clients/settings rather than
    # serializing Flask contexts or credentials in a checkpoint.
    import config
    from functions_group_workflows import get_group_workflow
    from functions_personal_workflows import get_personal_workflow
    from functions_settings import get_settings

    group_id = workflow.get("group_id")
    return {
        "definitions": config.cosmos_group_workflows_container if group_id else config.cosmos_personal_workflows_container,
        "runs": config.cosmos_group_workflow_runs_container if group_id else config.cosmos_personal_workflow_runs_container,
        "partition": group_id or workflow["user_id"],
        "load_workflow": lambda: (
            get_group_workflow(group_id, workflow["id"]) if group_id
            else get_personal_workflow(workflow["user_id"], workflow["id"])
        ),
        "settings": get_settings,
    }


def _now():
    return datetime.now(timezone.utc).isoformat()


def _authorize_execution(workflow, actor_user_id, settings):
    # Resolve current access helpers at worker admission, without import cycles.
    from functions_group import assert_group_role
    from functions_group_workflows import GROUP_WORKFLOW_MEMBER_ROLES
    from functions_settings import is_group_workflows_enabled_for_group

    validate_workflow_publication_completion(workflow)
    if workflow.get("deleting"):
        raise WorkflowRuntimeConflict("workflow_deleting", "This workflow is being deleted.")
    if workflow.get("group_id"):
        assert_group_role(actor_user_id, workflow["group_id"], allowed_roles=GROUP_WORKFLOW_MEMBER_ROLES)
        if not settings.get("enable_group_workspaces") or not is_group_workflows_enabled_for_group(settings, workflow["group_id"]):
            raise PermissionError("Group workflows are no longer available.")
    elif actor_user_id != workflow["user_id"] or not settings.get("allow_user_workflows"):
        raise PermissionError("Personal workflows are no longer available.")


def _snapshot(workflow):
    return {
        **{field: deepcopy(workflow[field]) for field in WORKFLOW_DEFINITION_FIELDS if field in workflow},
        **{field: deepcopy(workflow[field]) for field in (
            "id", "user_id", "group_id", "conversation_id", "model_binding_summary",
            "url_access_authorized", "url_access_authorized_by", "url_access_authorized_at",
            "deep_research_authorized", "deep_research_authorized_by", "deep_research_authorized_at",
        ) if field in workflow},
        "definition_revision": workflow_definition_revision(workflow),
    }


def _bind_active_run(services, workflow, run_id, *, runtime_version=1):
    for _attempt in range(5):
        try:
            current = services["definitions"].read_item(item=workflow["id"], partition_key=services["partition"])
        except CosmosResourceNotFoundError as exc:
            raise WorkflowRuntimeConflict("workflow_deleted", "This workflow was deleted.") from exc
        if current.get("deleting"):
            raise WorkflowRuntimeConflict("workflow_deleting", "This workflow is being deleted.")
        if current.get("active_run_id") == run_id and int(current.get("active_runtime_version") or 0) >= runtime_version:
            return current
        if current.get("active_run_id") not in (None, "", run_id):
            raise WorkflowRuntimeConflict("workflow_already_running")
        if workflow_definition_revision(current) != workflow_definition_revision(workflow):
            raise WorkflowRuntimeConflict("workflow_definition_changed")
        body = {key: value for key, value in current.items() if not key.startswith("_")}
        body.update(active_run_id=run_id, status="queued", cancellation_requested_at=None,
                    cancellation_requested_by="", active_runtime_version=runtime_version, updated_at=_now())
        try:
            return services["definitions"].replace_item(
                item=current["id"], body=body, etag=current["_etag"],
                match_condition=MatchConditions.IfNotModified,
            )
        except CosmosHttpResponseError as exc:
            if exc.status_code != 412:
                raise
    raise WorkflowRuntimeConflict("workflow_definition_changed")


def _request_id(request_id):
    if request_id is not None and not isinstance(request_id, str):
        raise ValueError("A workflow request identifier must be a UUID string.")
    return str(uuid.UUID(request_id)) if request_id is not None else str(uuid.uuid4())


def _run_id(partition, workflow_id, request_id):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"workflow:{partition}:{workflow_id}:{request_id}"))


def workflow_run_id_for_request(workflow, request_id):
    """The run id ``queue_durable_workflow_run`` gives ``workflow`` for ``request_id``.

    The id is deterministic, so a caller that must never start a second run for one request can
    look its run up before queueing. ``workflow`` needs ``id`` and ``user_id``, or ``group_id``
    for a group workflow: the partition is chosen the way ``_services`` chooses it.
    """
    if not isinstance(request_id, str):
        raise ValueError("A workflow request identifier must be a UUID string.")
    return _run_id(workflow.get("group_id") or workflow["user_id"], workflow["id"], _request_id(request_id))


def queue_durable_workflow_run(
    workflow, *, actor_user_id, trigger_source="manual", request_id=None, invocation_metadata=None,
    chat_invocation=None, chat_delivery=None,
):
    services = _services(workflow)
    settings = services["settings"]()
    current = services["load_workflow"]()
    if not current:
        raise LookupError("Workflow not found.")
    if current.get("durable_execution") is not True:
        raise ValueError("Durable execution is not enabled for this workflow.")
    _authorize_execution(current, actor_user_id, settings)
    if type(current.get("definition_version", 1)) is not int or current.get("definition_version", 1) not in {1, 2, 3}:
        raise ValueError("This workflow definition requires a newer execution engine.")
    compiled = None
    if current.get("definition_version") == 3:
        compiled = compile_workflow_flow(current)
        from functions_workflow_loop_runners import validate_workflow_loop_runners

        validate_workflow_loop_runners(current, actor_user_id=actor_user_id, settings=settings)
    request_id = _request_id(request_id)
    run_id = _run_id(services["partition"], current["id"], request_id)
    if current.get("active_run_id") not in (None, "", run_id):
        raise WorkflowRuntimeConflict("workflow_already_running")
    snapshot = _snapshot(current)
    store = workflow_runtime_store(current, run_id)
    try:
        existing_control = store.read(allow_deleted=True)
    except WorkflowRuntimeConflict as exc:
        if exc.code != "not_found":
            raise
        existing_control = None
    if existing_control is not None:
        if existing_control.get("deleted"):
            raise WorkflowRuntimeConflict("tombstoned", "This workflow run was deleted.")
        snapshot_ref = existing_control["snapshot_ref"]
        snapshot = store.run_definition() if existing_control.get("schema_version") == 2 else load_workflow_task_result(current, run_id, "runtime:definition", snapshot_ref)
    loop_policy, repeat_policy = None, None
    if snapshot.get("definition_version") == 3:
        from functions_workflow_limits import get_workflow_loop_item_limit, get_workflow_max_repeat_iterations

        loop_policy = existing_control.get("loop_policy") if existing_control is not None else {"max_items": get_workflow_loop_item_limit(settings)}
        repeat_policy = (
            existing_control.get("repeat_policy") if existing_control is not None
            else {"max_iterations": get_workflow_max_repeat_iterations(settings)}
            if any(entry["node"]["kind"] == "repeat_until" for entry in compiled["nodes"].values())
            else None
        )
        if existing_control is None:
            repeat_policy = validate_repeat_admission_policy(compiled, repeat_policy)
    if existing_control is None:
        snapshot_ref = (
            save_workflow_runtime_result(snapshot, run_id, snapshot, settings=settings)
            if snapshot.get("definition_version") == 3 else
            save_workflow_task_result(current, run_id, "runtime:definition", snapshot, settings=settings)
        )
    control = store.initialize(
        snapshot_ref=snapshot_ref, definition_revision=snapshot["definition_revision"],
        actor_user_id=actor_user_id, request_id=request_id,
        **({"loop_policy": loop_policy} if loop_policy is not None else {}),
        **({"repeat_policy": repeat_policy} if repeat_policy is not None else {}),
    )
    if control["state"] in RUNTIME_TERMINAL_STATES:
        run = services["runs"].read_item(item=run_id, partition_key=services["partition"])
        return {"success": True, "run": run, "workflow": current, "runtime": workflow_runtime_projection(control)}
    run = {
        "id": run_id, "workflow_id": current["id"], "workflow_name": current.get("name"),
        "user_id": current["user_id"], "group_id": current.get("group_id"),
        "workspace_type": "group" if current.get("group_id") else "personal",
        "trigger_source": trigger_source, "triggered_by": actor_user_id,
        "durable_execution": True, "status": control["state"], "success": False,
        "definition_version": snapshot.get("definition_version", 1),
        "started_at": control.get("created_at") or _now(), "completed_at": None,
        "definition_revision": snapshot["definition_revision"],
        "public_source_policy": current.get(
            "public_source_policy", current_public_source_policy(actor_user_id),
        ),
    }
    if invocation_metadata is not None:
        run["mcp_invocation"] = deepcopy(invocation_metadata)
    if chat_invocation is not None:
        # Which chat orchestration step started this run, for the requester's own run history.
        run["chat_invocation"] = deepcopy(chat_invocation)
        if chat_delivery is not None:
            # The record that has this run's result posted back to that chat when the run finishes.
            run[CHAT_DELIVERY_KEY] = finalize_chat_delivery_seed(chat_delivery, control)
    try:
        saved = services["runs"].read_item(item=run_id, partition_key=services["partition"])
    except CosmosResourceNotFoundError:
        try:
            saved = services["runs"].create_item(body=run)
        except CosmosResourceExistsError:
            saved = services["runs"].read_item(item=run_id, partition_key=services["partition"])
    try:
        bound = _bind_active_run(services, current, run_id, runtime_version=control["version"])
    except WorkflowRuntimeConflict:
        store.tombstone()
        delete_workflow_run_results(current, run_id)
        try:
            services["runs"].delete_item(item=run_id, partition_key=services["partition"])
        except CosmosResourceNotFoundError:
            pass  # The run record was already deleted.
        raise
    return {"success": True, "run": saved, "workflow": bound, "runtime": workflow_runtime_projection(control)}


def _reconcile_chat_delivery(body, control, run_id):
    """Move a chat-started run's delivery record along with its runtime. Never raises.

    Returns True when the record is ready for its result to be posted back to the chat. A failure
    keeps the stored record as it was, and the delivery sweep catches it up later.
    """
    record = body.get(CHAT_DELIVERY_KEY)
    if not isinstance(record, dict):
        return False
    try:
        reconciled, changed, ready = reconcile_chat_delivery(record, control_summary(control))
    except Exception as exc:
        delivery_log(
            'A chat delivery record was not reconciled with its run.', level=logging.WARNING,
            run_id=run_id, error_type=type(exc).__name__,
        )
        return False
    if changed:
        body[CHAT_DELIVERY_KEY] = reconciled
    return bool(ready)


def _one_time_status_value(workflow, run, state, run_id, completed_at):
    origin = workflow.get("origin")
    if not isinstance(origin, dict) or origin.get("one_time") is not True:
        return None
    invocation = run.get("chat_invocation")
    handoff_id = invocation.get("handoff_id") if isinstance(invocation, dict) else None
    if not isinstance(handoff_id, str) or not handoff_id or origin.get("proposal_id") != handoff_id:
        return None
    return {"state": state, "run_id": run_id, "completed_at": completed_at}


def _one_time_status(workflow, run, state, run_id, completed_at):
    """How the run a one-time workflow was handed off for ended, or None. Never raises.

    Only the hand-off's own run records it: the stored run carries the hand-off id the workflow
    was created for. The value is runtime progress, outside the definition revision and the
    execution fingerprint, and a failure here never stops the run from being finalized.
    """
    try:
        return _one_time_status_value(workflow, run, state, run_id, completed_at)
    except Exception as exc:
        log_event(
            "[WORKFLOW_RUNTIME] A one-time workflow status was not recorded.",
            extra={"error_type": type(exc).__name__}, level=logging.WARNING,
        )
        return None


def _sync_person_wait_alert(workflow, run_id, existing, body, control):
    """One alert when a run starts waiting on the person; removed when that wait ends (from 1.0.194).

    Keyed by the run and its gate, so projecting the same wait again raises nothing new. Covers
    approvals, output reviews, pauses, sign-ins and the decision after a failed task. Never raises.
    """
    try:
        user_id = body.get("user_id")
        waiting = workflow_person_wait(control["state"], run_id=run_id, gate=control.get("gate"))
        prior_gate = ((existing.get("runtime") or {}).get("gate") or {}) if isinstance(existing.get("runtime"), dict) else {}
        prior_waiting = existing.get("status") in WAITING_STATES
        prior_gate_id = prior_gate.get("id") if prior_waiting else None
        current_gate_id = waiting.get("request_id") if waiting else None
        if prior_gate_id and prior_gate_id != current_gate_id:
            close_person_wait_alerts(subject_type="workflow_run", subject_id=run_id, request_id=prior_gate_id)
        elif prior_waiting and waiting is None:
            close_person_wait_alerts(subject_type="workflow_run", subject_id=run_id)
        if waiting is not None and current_gate_id and current_gate_id != prior_gate_id and user_id:
            # The run on the Workflow activity page, as the other workflow notices link it.
            query = {"workflowId": workflow.get("id") or "", "runId": run_id,
                     "scope": "group" if workflow.get("group_id") else "personal"}
            if workflow.get("group_id"):
                query["groupId"] = workflow["group_id"]
            alert_person_wait(
                user_id, waiting, subject_name=workflow.get("name") or "",
                link_url=f"/workflow-activity?{urlencode(query)}",
            )
    except Exception as exc:
        log_event(
            "[WORKFLOW_RUNTIME] The waiting alert was not updated.",
            extra={"error_type": type(exc).__name__}, level=logging.WARNING,
        )


def _project_runtime_run(services, workflow, run_id, control, *, result=None, attempt=0):
    latest = workflow_runtime_store(workflow, run_id).read()
    if latest["version"] > control["version"]:
        control, result = latest, None
    if result is None and control.get("completion_ref"):
        result = (
            load_workflow_runtime_result(workflow, run_id, control, control["completion_ref"])
            if control.get("schema_version") == 2 else
            load_workflow_task_result(workflow, run_id, "runtime:completion", control["completion_ref"])
        )
    existing = services["runs"].read_item(item=run_id, partition_key=services["partition"])
    body = {key: value for key, value in existing.items() if not key.startswith("_")}
    if result:
        body.update(result.get("run") or {})
    # The stored chat delivery record wins over any copy a result or checkpoint carried.
    if CHAT_DELIVERY_KEY in existing:
        body[CHAT_DELIVERY_KEY] = deepcopy(existing[CHAT_DELIVERY_KEY])
    else:
        body.pop(CHAT_DELIVERY_KEY, None)
    body.update(
        durable_execution=True, status=control["state"],
        runtime=workflow_runtime_projection(control),
    )
    if control["state"] not in RUNTIME_TERMINAL_STATES:
        body.update(success=False, completed_at=None)
    elif control["state"] == "cancelled":
        body.update(success=False, completed_at=_now())
    if int(existing.get("runtime_version") or 0) > control["version"]:
        return existing
    body["runtime_version"] = control["version"]
    delivery_ready = _reconcile_chat_delivery(body, control, run_id)
    try:
        services["runs"].replace_item(
            item=run_id, body=body, etag=existing["_etag"], match_condition=MatchConditions.IfNotModified,
        )
    except CosmosHttpResponseError as exc:
        if exc.status_code == 412:
            if attempt >= 3:
                raise WorkflowRuntimeConflict("workflow_projection_changed") from exc
            return _project_runtime_run(
                services, workflow, run_id, workflow_runtime_store(workflow, run_id).read(),
                attempt=attempt + 1,
            )
        raise
    if delivery_ready:
        signal_workflow_chat_delivery(body.get("user_id"), run_id)
    _sync_person_wait_alert(workflow, run_id, existing, body, control)
    for _attempt in range(5):
        current = services["definitions"].read_item(item=workflow["id"], partition_key=services["partition"])
        if current.get("deleting"):
            return body
        if current.get("active_run_id") != run_id:
            return body
        if int(current.get("active_runtime_version") or 0) > control["version"]:
            return body
        updated = {key: value for key, value in current.items() if not key.startswith("_")}
        if control["state"] in RUNTIME_TERMINAL_STATES:
            updated.update(
                active_run_id="", status="idle", last_run_id=run_id,
                last_run_at=body.get("completed_at") or _now(), last_run_status=control["state"],
                last_run_response_preview=body.get("response_preview") or "", last_run_error=body.get("error") or "",
                cancellation_requested_at=None, cancellation_requested_by="",
            )
            if current.get("last_run_id") != run_id:
                updated["run_count"] = int(current.get("run_count") or 0) + 1
            one_time_status = _one_time_status(current, existing, control["state"], run_id, updated["last_run_at"])
            if one_time_status is not None:
                updated["one_time_status"] = one_time_status
        else:
            updated.update(status=control["state"], last_run_status=control["state"])
        updated["updated_at"] = _now()
        updated["active_runtime_version"] = control["version"]
        updated["last_run_started_at"] = body.get("started_at")
        updated["last_run_trigger_source"] = body.get("trigger_source")
        if body.get("conversation_id"):
            updated["conversation_id"] = body["conversation_id"]
        try:
            services["definitions"].replace_item(
                item=current["id"], body=updated, etag=current["_etag"],
                match_condition=MatchConditions.IfNotModified,
            )
            return body
        except CosmosHttpResponseError as exc:
            if exc.status_code != 412:
                raise
    raise WorkflowRuntimeConflict("workflow_projection_changed")


def workflow_runtime_status(workflow, run_id, *, reader_user_id):
    services = _services(workflow)
    run = services["runs"].read_item(item=run_id, partition_key=services["partition"])
    if run.get("workflow_id") != workflow["id"] or run.get("durable_execution") is not True:
        raise LookupError("Durable workflow run not found.")
    # The run takes its access from the workflow the caller already read; its sources are not re-checked.
    store = workflow_runtime_store(workflow, run_id)
    control = store.read()
    gate = control.get("gate") or {}
    if gate.get("publication"):
        # Polling UI has the same lineage and destination boundary as exact result inspection.
        from functions_artifact_publication_access import authorize_publication_status_read
        from functions_workflow_execution_history import authorize_execution_payload

        snapshot = store.run_definition()
        row = store.journal_read("execution", gate.get("execution_id"))
        if row is None:
            raise LookupError("Publication execution not found.")
        authorize_execution_payload(snapshot, run_id, row["payload"], reader_user_id=reader_user_id)
        authorize_publication_status_read(
            reader_user_id, gate["publication"], actor_user_id=control["actor_user_id"],
        )
    return workflow_runtime_projection(control)


def decide_workflow_runtime(workflow, run_id, data, *, actor_user_id, resume=False):
    services = _services(workflow)
    workflow_runtime_status(workflow, run_id, reader_user_id=actor_user_id)
    store = workflow_runtime_store(workflow, run_id)
    control = store.read()
    snapshot = store.run_definition() if control.get("schema_version") == 2 else load_workflow_task_result(workflow, run_id, "runtime:definition", control["snapshot_ref"])
    if snapshot.get("definition_version") == 3:
        compile_workflow_flow(snapshot)
    current = services["load_workflow"]()
    if not current or workflow_definition_revision(current) != control["definition_revision"]:
        raise WorkflowRuntimeConflict("workflow_definition_changed")
    _authorize_execution(current, control["actor_user_id"], services["settings"]())
    if current.get("active_run_id") not in (None, "", run_id):
        raise WorkflowRuntimeConflict("workflow_already_running")
    request_id = str(uuid.UUID(data.get("request_id", "")))
    if resume:
        control = store.resume(
            expected_version=data.get("expected_version"), actor_user_id=actor_user_id, request_id=request_id,
        )
    else:
        control = store.decide(
            expected_version=data.get("expected_version"), gate_id=data.get("gate_id"),
            choice=data.get("choice"), actor_user_id=actor_user_id, request_id=request_id,
            prepare_repeat_grant=prepare_repeat_grant,
        )
    if control["state"] == "queued":
        _bind_active_run(services, snapshot, run_id, runtime_version=control["version"])
    elif control["state"] == "cancelled":
        _cancel_m365_workflow_run(current, run_id)
    _project_runtime_run(services, current, run_id, control)
    return workflow_runtime_projection(control)


def _cancel_m365_workflow_run(workflow, run_id):
    if workflow.get("m365_run_as_user_id"):
        # Resolve the configured M365 services only at an authorized cancellation.
        from functions_m365_runtime import cancel_m365_workflow_requests

        cancel_m365_workflow_requests(workflow["id"], run_id)


def cancel_durable_workflow_run(workflow, run_id, *, actor_user_id):
    services = _services(workflow)
    store = workflow_runtime_store(workflow, run_id)
    control = store.request_cancel(actor_user_id=actor_user_id, request_id=str(uuid.uuid4()))
    _cancel_m365_workflow_run(workflow, run_id)
    run = _project_runtime_run(services, workflow, run_id, control)
    if run.get("conversation_id") and (
        workflow.get("chat_execution") or any(task.get("chat_execution") for task in workflow.get("tasks") or [])
    ):
        from functions_workflow_chat_execution import cancel_workflow_chat_executions

        cancel_workflow_chat_executions(workflow, run_id, run["conversation_id"])
    current = services["load_workflow"]()
    if current is None:
        raise LookupError("Workflow not found.")
    return {"run": run, "workflow": current}


def continue_durable_workflow_run(workflow, run_id):
    """A bounded scheduler unit: wait states release ownership, never hold a web request."""
    from functions_workflow_runner import run_personal_workflow

    services = _services(workflow)
    store = workflow_runtime_store(workflow, run_id)
    control = store.read()
    control = store.expire_deadline()
    current = services["load_workflow"]()
    if not current or current.get("active_run_id") != run_id:
        return None
    settings = services["settings"]()
    if control["state"] in RUNTIME_TERMINAL_STATES:
        return _project_runtime_run(services, current, run_id, control)
    if control["state"] == "waiting_output":
        try:
            ready = workflow_outputs_ready(current, (control.get("gate") or {}).get("references") or [])
        except WorkflowOutputUnavailable:
            ready = True
        if ready:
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
        except PermissionError:
            control = store.wait(lease.token, state="paused", gate={
                "id": uuid.uuid4().hex, "kind": "pause", "unit_id": "authorization",
                "input_digest": control["definition_revision"],
                "reason": "The initiating user's current workflow access must be restored before this run can continue.",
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
    for container in (config.cosmos_personal_workflows_container, config.cosmos_group_workflows_container):
        candidates = container.query_items(
            query=(
                "SELECT TOP @limit * FROM c WHERE c.durable_execution = true "
                "AND IS_DEFINED(c.active_run_id) AND c.active_run_id != '' "
                "AND (c.status IN ('queued','running','cancelling','waiting_output') "
                "OR (c.definition_version = 3 AND c.status IN ('waiting_approval','waiting_recovery'))) ORDER BY c.updated_at ASC"
            ),
            parameters=[{"name": "@limit", "value": limit}],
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
