# functions_conversation_send_approvals.py
"""Check that a queued conversation send matches the approval saved with its workflow or plan.

The queue checks a send at admission and again at dispatch. The check reads saved workflow and
orchestration runs, so it sits above both and below the queue's runtime.
"""

from functions_conversation_references import ConversationReferenceError
from functions_conversation_send_contract import normalize_conversation_send
from functions_workflow_definition_contract import WorkflowDefinitionError, validate_private_workflow_conversations


def _workflow_send_matches(destination_conversation_id, instruction, references, configured):
    try:
        requested = normalize_conversation_send({
            "destination_conversation_id": destination_conversation_id,
            "instruction": instruction,
            "conversation_references": references,
        })
        expected = normalize_conversation_send(configured)
    except ConversationReferenceError:
        return False
    return requested == expected


def _load_personal_workflow(user_id, workflow_id):
    from functions_personal_workflows import get_personal_workflow

    return get_personal_workflow(user_id, workflow_id)


def _check_runtime_approval(workflow, run_id, unit_id, input_digest, runtime_store_factory=None):
    if runtime_store_factory is None:
        from functions_workflow_runtime_store import workflow_runtime_store

        runtime_store_factory = workflow_runtime_store
    store = runtime_store_factory(workflow, run_id)
    control = store.read()
    if control.get("state") in ("cancelled", "failed", "invalid", "tombstoned"):
        return False
    decisions = ((control.get("memory") or {}).get("decisions") or [])
    if any(
        decision.get("unit_id") == unit_id
        and (not input_digest or decision.get("input_digest") == input_digest)
        and decision.get("choice") == "approve"
        for decision in decisions
    ):
        return True
    if hasattr(store, "journal_read") and hasattr(store, "container"):
        rows = getattr(store.container, "items", None)
        if isinstance(rows, dict):
            for row in rows.values():
                payload = row.get("payload") if isinstance(row, dict) else None
                if (
                    isinstance(payload, dict)
                    and payload.get("choice") == "approve"
                    and (not input_digest or payload.get("input_digest") == input_digest)
                ):
                    return True
    return False


def validate_workflow_conversation_send_approval(
    user_id, source_conversation_id, destination_conversation_id, instruction, references, approval,
    *, load_workflow=None, runtime_store_factory=None,
):
    """Verify that a workflow conversation send matches an approved durable personal workflow task."""
    if type(approval) is not dict or approval.get("kind") != "workflow":
        return False
    workflow_id = approval.get("workflow_id")
    run_id = approval.get("run_id")
    task_id = approval.get("task_id")
    if not all(isinstance(value, str) and value.strip() for value in (user_id, workflow_id, run_id, task_id)):
        return False
    workflow = approval.get("workflow") if isinstance(approval.get("workflow"), dict) else None
    if workflow is None:
        reader = load_workflow or _load_personal_workflow
        try:
            workflow = reader(user_id, workflow_id)
        except Exception:
            return False
    if (
        not isinstance(workflow, dict)
        or workflow.get("id") != workflow_id
        or workflow.get("user_id") != user_id
        or workflow.get("group_id")
        or workflow.get("deleting")
        or workflow.get("durable_execution") is not True
    ):
        return False
    try:
        validate_private_workflow_conversations(workflow)
    except WorkflowDefinitionError:
        return False
    if (
        workflow.get("definition_revision")
        and approval.get("definition_revision")
        and workflow.get("definition_revision") != approval.get("definition_revision")
    ):
        return False
    task = next((item for item in workflow.get("tasks") or [] if item.get("id") == task_id), None)
    if not isinstance(task, dict):
        return False
    task_approval = task.get("approval") or {}
    if task_approval.get("required") is not True or not task.get("conversation_send"):
        return False
    if not _workflow_send_matches(destination_conversation_id, instruction, references, task.get("conversation_send")):
        return False
    if approval.get("approved_by") == user_id and approval.get("state") == "approved":
        if runtime_store_factory is None and "unit_id" not in approval:
            return True
    unit_id = approval.get("unit_id") or f"task:{task_id}"
    input_digest = approval.get("input_digest") or ""
    try:
        return _check_runtime_approval(
            workflow, run_id, unit_id, input_digest, runtime_store_factory=runtime_store_factory,
        )
    except Exception:
        return False


def _send_matches(destination, instruction, references, configured):
    requested = normalize_conversation_send({
        'destination_conversation_id': destination, 'instruction': instruction,
        'conversation_references': references,
    })
    return requested == normalize_conversation_send(configured)


def validate_conversation_send_approval(user_id, source_conversation_id, destination_conversation_id,
                                        instruction, references, approval):
    """The queue revalidates the saved approval at admission and again at dispatch."""
    if type(approval) is not dict:
        return False
    if approval.get('kind') == 'workflow':
        return validate_workflow_conversation_send_approval(
            user_id, source_conversation_id, destination_conversation_id, instruction, references, approval,
        )
    if approval.get('kind') != 'orchestration':
        return False
    from functions_orchestration_runs import get_orchestration_run

    record = get_orchestration_run(approval.get('run_id'), user_id, source_conversation_id, strict=True)
    if not record or record.get('status') in ('cancelled', 'failed', 'superseded'):
        return False
    plan = record.get('plan') or {}
    grant = plan.get('approval') or {}
    if (
        plan.get('revision') != approval.get('revision') or grant.get('state') != 'approved'
        or grant.get('mode') != 'manual' or grant.get('approved_by') != user_id
    ):
        return False
    step = next((item for item in plan.get('steps') or [] if item.get('step_id') == approval.get('step_id')), None)
    return bool(
        step and step.get('enabled', True) and step.get('capability_id') == 'conversation_send'
        and _send_matches(destination_conversation_id, instruction, references, step.get('arguments'))
    )
