# functions_workflow_runtime.py
"""Submission, status, decisions and cancellation of durable workflow runs."""

import logging
import uuid
from copy import deepcopy
from datetime import datetime, timezone
from urllib.parse import urlencode

from azure.core import MatchConditions
from azure.cosmos.exceptions import CosmosHttpResponseError, CosmosResourceExistsError, CosmosResourceNotFoundError

from functions_appinsights import log_event
from functions_orchestration_waits import next_look_at, next_person_look_at
from functions_person_wait import workflow_person_wait
from functions_person_wait_alerts import alert_person_wait, close_person_wait_alerts
from functions_workflow_chat_delivery import (
    CHAT_DELIVERY_KEY, control_summary, delivery_log, finalize_chat_delivery_seed, reconcile_chat_delivery,
    signal_workflow_chat_delivery,
)
from functions_workflow_definitions import WORKFLOW_DEFINITION_FIELDS, workflow_definition_revision
from functions_workflow_document_selection import merge_selection_marks
from functions_workflow_execution_access import _authorize_execution, authorize_monitor_start
from functions_workflow_flow import compile_workflow_flow
from functions_workflow_repeat_state import prepare_repeat_grant
from functions_workflow_result_store import delete_workflow_run_results, load_workflow_task_result, save_workflow_task_result
from functions_workflow_result_store import load_workflow_runtime_result, save_workflow_runtime_result
from functions_workflow_runtime_store import (
    WorkflowRuntimeConflict,
    workflow_runtime_projection,
    workflow_runtime_store,
    validate_repeat_admission_policy,
    WAITING_STATES,
)
from functions_workspace_monitoring_policy import is_monitor_workflow
from public_source_policy import current_public_source_policy


RUNTIME_TERMINAL_STATES = frozenset({
    "completed", "completed_partial", "failed", "invalid", "incomplete", "cancelled", "skipped",
})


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


def _snapshot(workflow):
    return {
        **{field: deepcopy(workflow[field]) for field in WORKFLOW_DEFINITION_FIELDS if field in workflow},
        **{field: deepcopy(workflow[field]) for field in (
            "id", "user_id", "group_id", "conversation_id", "model_binding_summary",
            "url_access_authorized", "url_access_authorized_by", "url_access_authorized_at",
            "deep_research_authorized", "deep_research_authorized_by", "deep_research_authorized_at",
            # Where each since-last-run selection starts, fixed when the run is queued.
            "selection_watermarks",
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
                    cancellation_requested_by="", active_runtime_version=runtime_version, runtime_not_before=None, updated_at=_now())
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
    if is_monitor_workflow(current):
        authorize_monitor_start(current, actor_user_id, settings)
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
    approvals, output reviews, pauses, sign-ins and the decision after a failed task, and not a
    wait on the run's own work, which the person can do nothing about (from 1.0.381). Never raises.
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


def runtime_not_before(control, now):
    """When the worker next has something to do for this run, or None when it has now (from 1.0.381).

    A run waiting on its own work is due at its next look. One waiting on its person is looked at
    slowly, and at its deadline: the person's decision may be saved while this record of it was
    not, and the look puts that right. Until then the run takes no place in the worker's scan.
    """
    if control["state"] == "waiting_output":
        wait = (control.get("gate") or {}).get("wait") or {}
        return next_look_at(
            wait.get("opened_at") or control.get("updated_at"), now,
            ends_at=wait.get("ends_at") or control.get("deadline_at"),
        )
    if control["state"] in WAITING_STATES:
        return next_person_look_at(now, ends_at=control.get("deadline_at"))
    return None


def claim_output_look(services, workflow, run_id, control, now):
    """Whether this worker is the one to look at the awaited work now.

    The next look is written before this one is taken, so of the workers that saw the run due
    only one looks, and a look that finds nothing new writes nothing else.
    """
    current = services["definitions"].read_item(item=workflow["id"], partition_key=services["partition"])
    if current.get("active_run_id") != run_id or current.get("deleting"):
        return False
    due_at = current.get("runtime_not_before")
    if isinstance(due_at, str) and datetime.fromisoformat(due_at) > now:
        return False
    body = {key: value for key, value in current.items() if not key.startswith("_")}
    body["runtime_not_before"] = runtime_not_before(control, now)
    try:
        services["definitions"].replace_item(
            item=current["id"], body=body, etag=current["_etag"], match_condition=MatchConditions.IfNotModified,
        )
    except CosmosHttpResponseError as exc:
        if exc.status_code != 412:
            raise
        return False
    return True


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
            marks = ((result or {}).get("workflow_updates") or {}).get("selection_watermarks")
            if marks and control["state"] in ("completed", "completed_partial", "skipped"):
                updated["selection_watermarks"] = merge_selection_marks(current.get("selection_watermarks"), marks)
        else:
            updated.update(status=control["state"], last_run_status=control["state"])
        updated["updated_at"] = _now()
        updated["active_runtime_version"] = control["version"]
        updated["runtime_not_before"] = runtime_not_before(control, datetime.now(timezone.utc))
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
        from functions_workflow_chat_cancellation import cancel_workflow_chat_executions

        cancel_workflow_chat_executions(workflow, run_id, run["conversation_id"])
    current = services["load_workflow"]()
    if current is None:
        raise LookupError("Workflow not found.")
    return {"run": run, "workflow": current}

