# functions_workflow_readiness.py
"""Resume submitted native outputs through the shared authoritative reader."""

from copy import deepcopy
from datetime import datetime, timezone

from action_credential_deadline import execution_deadline
from functions_analysis_access import authorize_analysis_sources
from functions_native_analysis_results import adapt_native_analysis_result
from functions_orchestration_failures import FAILURE_MESSAGES
from functions_orchestration_field_requests import person_wait_open, run_needs
from functions_orchestration_waits import HOLDS_WORKFLOW_PRINCIPAL, NOT_READY, child_run_verdict
from functions_workflow_policy_errors import WorkflowStatedFailure


_ENDED_OUTPUT_STATES = frozenset({"completed", "failed", "cancelled", "canceled"})


OUTPUT_UNREADABLE_CODE = "background_output_unreadable"
OUTPUT_FAILED_CODE = "background_output_failed"


class WorkflowOutputUnavailable(WorkflowStatedFailure):
    """A child cannot supply the required final representation without new work.

    It states the task's failure by a closed code (from 1.0.376). ``detail`` is for the log.
    """

    def __init__(self, detail, *, code=OUTPUT_UNREADABLE_CODE):
        super().__init__(FAILURE_MESSAGES[code], code=code)
        self.args = (detail,)


def pending_workflow_output_references(result):
    if "_publication_reference" in result:
        return [validate_publication_reference(result["_publication_reference"])]
    analysis = result.get("analysis_result") or result.get("comparison_result") or {}
    outputs = (
        list(result.get("generated_tabular_outputs") or analysis.get("generated_tabular_outputs") or [])
        + list(analysis.get("native_result_references") or result.get("native_result_references") or [])
    )
    references = {}
    for output in outputs:
        run_id = output.get("export_run_id") or output.get("run_id")
        if run_id:
            references[str(run_id)] = {"kind": "tabular", "run_id": str(run_id)}
    return list(references.values())


def _child_status(workflow, reference):
    # The native engine owns its lifecycle; polling does not resume or resubmit it.
    from functions_tabular_generated_exports import get_tabular_generated_output_run_status

    if reference.get("kind") != "tabular":
        raise WorkflowOutputUnavailable("This background output needs its producer's final-result adapter.")
    status = get_tabular_generated_output_run_status(workflow["user_id"], reference["run_id"])
    if not status or status.get("run_id") != reference["run_id"]:
        raise WorkflowOutputUnavailable("The required background run is unavailable.")
    return status


def workflow_child_verdict(workflow, record, *, get_status=None, now=None):
    """What to do now about the chat run a task started, from that run as saved (from 1.0.376).

    Before, a chat run was taken as ready at every look, so a run waiting on a calculation
    restarted its workflow every few seconds until its own time limit.
    """
    read = get_status or _child_status

    def job_ended(job_id):
        try:
            status = read(workflow, {"kind": "tabular", "run_id": job_id})
        except WorkflowOutputUnavailable:
            # Gone: the step that waits on it says so with its own code.
            return True
        return status.get("status") in _ENDED_OUTPUT_STATES

    record = record or None
    return child_run_verdict(
        record, holder=HOLDS_WORKFLOW_PRINCIPAL,
        need=run_needs(record or {}), person_wait_open=person_wait_open(record or {}),
        deadline_at=execution_deadline(record) if record and record.get("execution_deadline_at") else None,
        job_ended=job_ended, now=now or datetime.now(timezone.utc),
    )


def _read_child_run(workflow, reference):
    # The run store needs the application's containers; it is read only for this kind of wait.
    from functions_orchestration_runs import get_orchestration_run

    return get_orchestration_run(
        reference["run_id"], workflow["user_id"], workflow["conversation_id"], strict=True,
    )


def workflow_outputs_ready(workflow, references, *, get_status=None, read_child=None, now=None):
    """Whether continuing the workflow now can move it: its awaited work ended, or needs its worker."""
    if not references:
        return False
    read = get_status or _child_status
    for reference in references:
        if reference.get("kind") == "workflow_orchestration":
            if (
                set(reference) != {"kind", "run_id", "workflow_run_id", "task_id"}
                or any(not isinstance(reference.get(key), str) or not reference[key]
                       for key in ("run_id", "workflow_run_id", "task_id"))
            ):
                raise WorkflowOutputUnavailable("The saved chat continuation is unsupported.")
            # Continuing is not evidence that the child has completed: the owning workflow
            # lease drives its next step, or closes it when it can go no further.
            child = (read_child or _read_child_run)(workflow, reference)
            if workflow_child_verdict(workflow, child, get_status=get_status, now=now).state == NOT_READY:
                return False
            continue
        if reference.get("kind") == "artifact_publication":
            validate_publication_reference(reference)
            # The existing worker polls under its lease and current initiating actor.
            # Requeueing an observer is not proof of publication completion.
            continue
        if read(workflow, reference).get("status") not in _ENDED_OUTPUT_STATES:
            return False
    return True


def validate_publication_reference(reference):
    if (
        not isinstance(reference, dict) or set(reference) != {
            "kind", "version", "execution_id", "attempt", "request_id", "receipt_id",
        }
        or reference.get("kind") != "artifact_publication" or type(reference.get("version")) is not int
        or reference["version"] != 1 or type(reference.get("attempt")) is not int or reference["attempt"] < 1
        or any(not isinstance(reference.get(key), str) or not reference[key] or len(reference[key]) > 512
               for key in ("execution_id", "request_id", "receipt_id"))
    ):
        raise WorkflowOutputUnavailable("The saved publication continuation is unsupported.")
    return deepcopy(reference)


def reconcile_workflow_publication_output(workflow, result, *, execution, actor_user_id):
    # Publication imports the workflow stores; resolve it only for this typed continuation.
    from functions_artifact_publication import read_workflow_artifact_publication

    reference = validate_publication_reference(result.get("_publication_reference"))
    request = result.get("_publication_request")
    if not isinstance(request, dict) or not isinstance(request.get("source_receipt"), dict):
        raise WorkflowOutputUnavailable("The saved publication request is unavailable.")
    task = next((task for task in workflow["tasks"] if task["id"] == execution.node.get("task_id")), None)
    producer = request["source_receipt"].get("producer") or {}
    if not isinstance(producer, dict):
        raise WorkflowOutputUnavailable("The saved publication producer is unavailable.")
    if (
        not task or workflow.get("definition_version") != 3 or workflow.get("durable_execution") is not True
        or not isinstance(request, dict) or request.get("publication") != task.get("publication")
        or reference["execution_id"] != execution.execution_id()
        or reference["attempt"] != execution.unit(f"task:{task['id']}").get("attempt")
        or request.get("receipt_id") != reference["receipt_id"]
        or request.get("request_id") != reference["request_id"]
        or producer.get("workflow_id") != workflow["id"] or producer.get("run_id") != execution.run_id
        or request["request_id"] != (
            f"workflow-publication:v3:{execution.execution_id()}:{producer.get('execution_id')}:{producer.get('attempt')}"
        )
    ):
        raise WorkflowOutputUnavailable("The saved publication does not match this exact workflow execution.")
    execution.check()
    if result.get("execution_status") == "succeeded" and (result.get("publication") or {}).get("policy_satisfied") is True:
        read_workflow_artifact_publication(
            actor_user_id, request, authorization_only=True, execution_check=execution.check,
        )
        return deepcopy(result)
    observed = read_workflow_artifact_publication(
        actor_user_id, request, reconcile=True, execution_check=execution.check,
    )
    refreshed = deepcopy(result)
    refreshed.update(
        reply=observed["message"], publication=observed["publication"],
        authoritative_result={"kind": "json", "value": {"publication": observed["publication"]}},
        execution_status="succeeded" if observed["publication"]["policy_satisfied"] else "pending",
    )
    return refreshed


def reconcile_workflow_pending_output(workflow, result, *, conversation_id, actor_user_id,
                                     run_id=None, get_status=None, native_adapter=None, source_resolver=None):
    references = pending_workflow_output_references(result)
    if not references:
        raise WorkflowOutputUnavailable("The producer has not supplied a resumable background-result reference.")
    statuses = [(reference, (get_status or _child_status)(workflow, reference)) for reference in references]
    if any(status.get("status") not in _ENDED_OUTPUT_STATES for _, status in statuses):
        return None
    if any(status.get("status") != "completed" for _, status in statuses):
        raise WorkflowOutputUnavailable(
            "A required background output failed or was cancelled.", code=OUTPUT_FAILED_CODE,
        )
    analysis = result.get("analysis_result") or {}
    deferred = result.get("deferred_composition") or analysis.get("deferred_composition") or {}
    sources = analysis.get("analysis_sources") or analysis.get("mixed_source_manifest") or []
    if len(statuses) != 1 or len(sources) != 1 or deferred:
        raise WorkflowOutputUnavailable(
            "These outputs require their producer's final composition. "
            "They were not replaced with summaries or diagnostic Markdown."
        )
    status = statuses[0][1]
    if status.get("conversation_id") != conversation_id:
        raise PermissionError("The background output belongs to another workflow conversation.")
    source = sources[0]
    authorize_analysis_sources(actor_user_id, [source], require_snapshot=True, resolver=source_resolver)
    producer = workflow.get("_analysis_producer")
    if producer and (
        producer.get("kind") != "workflow" or producer.get("workflow_id") != workflow["id"]
        or producer.get("run_id") != run_id or not producer.get("task_id")
    ):
        raise WorkflowOutputUnavailable("The background output does not match this task's producer identity.")
    try:
        finalized = (native_adapter or adapt_native_analysis_result)(
            user_id=workflow["user_id"], conversation_id=conversation_id, source=source,
            generated_outputs=references, source_resolver=source_resolver, analysis_producer=producer,
            analysis_options=(analysis.get("analysis_request") or {}).get("analysis_options"),
        )
    except ValueError as exc:
        raise WorkflowOutputUnavailable("The native producer has not exposed a valid complete final output.") from exc
    if finalized.get("execution_status") == "pending":
        return None
    if finalized.get("execution_status") not in {"succeeded", "incomplete"}:
        raise WorkflowOutputUnavailable("The native producer could not finalize the saved output.")
    refreshed = deepcopy(result)
    refreshed.update(
        reply=finalized["reply"], analysis_result=finalized,
        authoritative_result=finalized["authoritative_result"],
        generated_tabular_outputs=finalized.get("generated_tabular_outputs") or [],
        analysis_coverage=finalized.get("coverage") or {},
        execution_status=finalized["execution_status"],
    )
    return refreshed
