# functions_workflow_chat_execution.py
"""Workflow-owned planning and execution through the existing chat runtime.

Version: 1.0.414
The application factories are deliberately deferred until task dispatch. Importing
workflow definitions or the scheduler must not initialize provider clients.
"""

import hashlib
import json
import logging
import time
import uuid
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Callable

from agent_execution_context import capture_execution_identity, workflow_identity_scope
from functions_answer_delivery import absence_reports, final_answer_inputs
from functions_appinsights import log_event
from functions_orchestration_failures import FAILURE_MESSAGES
from functions_orchestration_result_contracts import ResultRef
from functions_orchestration_waits import (
    KIND_CHILD_RUN, PERSON_NEEDED_CODE, READY, STUCK, WAIT_LIMIT_CODE, WaitVerdict, child_run_wait, look_seconds,
    publication_pending,
)
from functions_workflow_alert_records import retained_record_sets
from functions_workflow_chat_cancellation import WorkflowChatExecutionError
from functions_workflow_execution import (
    WorkflowWaitEnded, current_workflow_execution, note_workflow_effect, workflow_start_reviewed,
)
from functions_workflow_readiness import workflow_child_verdict
from public_source_policy import current_public_source_policy


_ENDED = frozenset({"completed", "failed", "cancelled"})
# How long a workflow without saved checkpoints waits for a task's chat run.
UNSAVED_WAIT_SECONDS = 600


def child_execution_id(workflow_run_id, task_id, task_try=1):
    """The chat run of one try of a task. Its id is the same however often a worker resumes it."""
    name = f"workflow-chat:{workflow_run_id}:{task_id}" + (f":try:{task_try}" if task_try > 1 else "")
    return f"run_{uuid.uuid5(uuid.NAMESPACE_URL, name).hex}"


def workflow_capability_roles(workflow):
    """Restore only the existing server-authored, owner-bound capability grants."""
    user_id = workflow.get("user_id")
    if not isinstance(user_id, str) or not user_id:
        raise PermissionError("The workflow execution identity is unavailable.")
    roles = ["User"]
    for prefix, role in (("url_access", "UrlAccessUser"), ("deep_research", "DeepResearchUser")):
        if (
            workflow.get(f"{prefix}_authorized") is True
            and workflow.get(f"{prefix}_authorized_by") == user_id
            and isinstance(workflow.get(f"{prefix}_authorized_at"), str)
            and workflow[f"{prefix}_authorized_at"]
        ):
            roles.append(role)
    return tuple(roles)


@contextmanager
def workflow_chat_identity(workflow, conversation_id):
    principal = capture_execution_identity(workflow["user_id"], conversation_id)
    principal = replace(principal, roles=workflow_capability_roles(workflow))
    with workflow_identity_scope(principal):
        yield principal


def build_workflow_chat_seeds(workflow, configuration):
    """Use composer identifiers and positive requirements, not a parallel tool set."""
    action = workflow.get("document_action") or {}
    selected = workflow.get("selected_agent") if workflow.get("runner_type") == "agent" else None
    group_id = workflow.get("group_id")
    scope = action.get("doc_scope") or ("group" if group_id else "personal")
    required = list(configuration.get("required_capabilities") or [])
    if action.get("type") == "search" and "document_search" not in required:
        required.append("document_search")
    binding_summary = workflow.get("model_binding_summary")
    binding_summary = binding_summary if isinstance(binding_summary, dict) else {}
    model_values = {
        target: workflow[source] for source, target in (
            ("model_endpoint_id", "model_endpoint_id"), ("model_id", "model_id"),
            ("model_provider", "model_provider"), ("model_scope_type", "model_scope_type"),
            ("model_scope_id", "model_scope_id"),
        ) if workflow.get(source)
    }
    uses_app_default = (
        binding_summary.get("mode") == "default_selection"
        and not workflow.get("model_endpoint_id")
        and not workflow.get("model_id")
    )
    if uses_app_default:
        model_values = {}
    elif binding_summary.get("mode") != "default_selection":
        model_values.setdefault("model_endpoint_id", binding_summary.get("endpoint_id") or "")
        model_values.setdefault("model_id", binding_summary.get("model_id") or "")
        model_values.setdefault("model_provider", binding_summary.get("provider") or "")
    if model_values.get("model_endpoint_id") or model_values.get("model_id"):
        model_values.setdefault(
            "model_scope_type",
            binding_summary.get("scope_type")
            or binding_summary.get("scope")
            or ("global" if binding_summary.get("mode") == "default_selection" else ""),
        )
        model_values.setdefault(
            "model_scope_id",
            binding_summary.get("scope_id")
            or (
                "global" if model_values.get("model_scope_type") == "global"
                else group_id if model_values.get("model_scope_type") == "group"
                else workflow.get("user_id") if model_values.get("model_scope_type") in {"user", "personal"}
                else ""
            ),
        )
    model = {key: value for key, value in model_values.items() if value}
    document_ids = list(action.get("document_ids") or [])
    document_labels = {}
    active_group_ids = list(action.get("active_group_ids") or ([group_id] if group_id and scope in {"all", "group"} else []))
    active_public_workspace_ids = list(action.get("active_public_workspace_id") or [])
    # Spreadsheet references the task reads in full (from 1.0.318): selected documents, as a person
    # picks files in the composer, each in its own authorized workspace.
    for spreadsheet in workflow.get("workflow_spreadsheet_documents") or []:
        document_id = spreadsheet["document_id"]
        if document_id not in document_ids:
            document_ids.append(document_id)
        if spreadsheet.get("file_name"):
            document_labels[document_id] = spreadsheet["file_name"]
        scope_type = spreadsheet["scope_type"]
        if scope_type == "group" and spreadsheet["scope_id"] not in active_group_ids:
            active_group_ids.append(spreadsheet["scope_id"])
        if scope_type == "public" and spreadsheet["scope_id"] not in active_public_workspace_ids:
            active_public_workspace_ids.append(spreadsheet["scope_id"])
        if scope_type != scope:
            scope = "all"
    return {
        "document_ids": document_ids,
        "document_labels": document_labels,
        "doc_scope": scope,
        "active_group_ids": active_group_ids,
        "active_public_workspace_ids": active_public_workspace_ids,
        "public_workspace_selection": None,
        "public_source_policy": workflow.get(
            "public_source_policy", current_public_source_policy(workflow.get("user_id")),
        ),
        "agent": deepcopy(selected),
        "model": model or None,
        "apply_model_persona": workflow.get("runner_type") != "agent",
        "prompt": None,
        "tags": list(action.get("tags") or []),
        "document_filter_mode": action.get("document_filter_mode") or "intersection",
        "required_capabilities": required,
        "image_generation": "generate_image" in required,
        "image_references": [],
        "image_reference_documents": [],
        "image_reference_messages": [],
    }


def validate_required_outputs(plan, configuration):
    enabled = [step for step in plan.get("steps") or [] if step.get("enabled", True)]
    used = {step.get("capability_id") for step in enabled}
    if set(configuration.get("required_capabilities") or []) - used:
        raise WorkflowChatExecutionError("The task plan omitted a required capability.")
    deliverables = plan.get("deliverables") or []
    for kind in configuration.get("visual_requirements") or []:
        if kind == "image_proposal":
            if not any(
                step.get("capability_id") == "compose"
                and "image_proposal" in (step.get("arguments") or {}).get("visuals", [])
                for step in enabled
            ):
                raise WorkflowChatExecutionError("The task plan omitted a required image proposal.")
            continue
        if not any(
            item.get("kind") == kind and item.get("status") == "planned"
            and item.get("requested") == "explicit"
            for item in deliverables
        ):
            raise WorkflowChatExecutionError("The task plan omitted a required visual output.")


@dataclass(frozen=True)
class WorkflowChatRuntime:
    authorize: Callable[[], object]
    plan: Callable[[str, dict], tuple[dict, dict]]
    read: Callable[[str], dict | None]
    create: Callable[[dict, dict, dict], dict]
    start: Callable[[dict], dict]
    advance: Callable[[dict], dict]
    read_message: Callable[[str | None], dict | None]
    # What to do now about the run as saved, and closing it with a code (from 1.0.381).
    verdict: Callable[[dict], WaitVerdict]
    stop: Callable[[dict, str], dict]
    # Following a run that ended failed with its next attempt, run to where it ends or waits, as
    # the server does for a chat turn (from 1.0.413). Returns whether it is left undecided, to be
    # asked about again.
    follow: Callable[[dict], bool | None] = lambda record: None


def _request_digest(workflow, configuration):
    value = {
        "prompt": workflow.get("task_prompt"), "configuration": configuration,
        "seeds": build_workflow_chat_seeds(workflow, configuration),
    }
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _legacy_request_digest(workflow, configuration):
    """Match children admitted before model scope/persona identity entered the digest."""
    seeds = build_workflow_chat_seeds(workflow, configuration)
    seeds.pop("apply_model_persona", None)
    legacy_model = {
        target: workflow[source]
        for source, target in (
            ("model_endpoint_id", "model_endpoint_id"),
            ("model_id", "model_id"),
            ("model_provider", "model_provider"),
        )
        if workflow.get(source)
    }
    seeds["model"] = legacy_model or None
    value = {
        "prompt": workflow.get("task_prompt"),
        "configuration": configuration,
        "seeds": seeds,
    }
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _binding(workflow, run_id, task_id, digest, execution_id):
    return {
        "workflow_id": workflow["id"], "workflow_run_id": run_id, "task_id": task_id,
        "group_id": workflow.get("group_id") or "", "request_digest": digest, "execution_id": execution_id,
    }


def _chat_run_failure(record, **facts):
    """Why the task's chat run did not complete: the code and sentence it was closed with.

    An attempt that could not start keeps the sentence and gives the code it was refused with. One that
    was then given the answer its turn held has a failure of its own.
    """
    failure = record.get("failure") if isinstance(record.get("failure"), dict) else {}
    code = failure.get("code")
    if code not in FAILURE_MESSAGES:
        return WorkflowChatExecutionError("The required chat capability execution did not complete.", **facts)
    message = failure.get("message")
    return WorkflowChatExecutionError(
        message if isinstance(message, str) and message.strip() else FAILURE_MESSAGES[code],
        code=(None if record.get("started_at") else record.get("start_refusal_code")) or code, **facts,
    )


def _task_failure(record, attempts):
    """The failure of a task whose chat run ended without an outcome, and whether it may be tried again.

    A new try is a new plan, so it could repeat what this one did outside the conversation (from
    1.0.413). Where the saved steps of any attempt say that one acted or may have, the run records it
    before the task fails, and its recovery gate asks a person before another try. A run without
    saved checkpoints has no gate, so its task is not tried again. Neither is one that needs
    its person: no other try can supply one.
    """
    # Read here: importing a workflow definition must not load the orchestration modules.
    from functions_orchestration_progress import may_have_acted

    acted = any(may_have_acted(attempt) for attempt in attempts)
    if (record.get("failure") or {}).get("code") == PERSON_NEEDED_CODE:
        return _chat_run_failure(record, retryable=False, effect_certainty="possible" if acted else None)
    if not acted:
        return _chat_run_failure(record)
    if current_workflow_execution() is None:
        return _chat_run_failure(record, retryable=False, effect_certainty="possible")
    note_workflow_effect()
    return _chat_run_failure(record)


def _require_new_try_allowed(replaced):
    """Refuse a new plan for a task whose earlier tries, as saved, do not allow one (from 1.0.413).

    Asked where the new try would be planned, of every attempt it would replace, so it does not
    matter how an earlier try's failure left the task: a read, an authorization or a continuation
    that failed after the run did, a release that did not mark the unit, or a code of its own.
    """
    from functions_orchestration_progress import may_have_acted

    if not replaced:
        return
    last = replaced[-1]
    if (last.get("failure") or {}).get("code") == PERSON_NEEDED_CODE or (
        any(may_have_acted(attempt) for attempt in replaced) and not workflow_start_reviewed()
    ):
        raise _task_failure(last, replaced)


def _unsaved_outcome():
    return WorkflowChatExecutionError("The task outcome has not been saved.")


def workflow_chat_result(record, answer):
    if record.get("status") != "completed" or record.get("outcome") != "completed":
        raise _chat_run_failure(record)
    if record.get("message_saved") is not True or record.get("finalization_status") != "saved":
        raise _unsaved_outcome()
    if (
        not isinstance(answer, dict) or answer.get("conversation_id") != record["conversation_id"]
        or answer.get("id") != record.get("assistant_message_id")
        or answer.get("role") != "assistant"
    ):
        raise WorkflowChatExecutionError("The saved task outcome is unavailable.")
    # What the run's answer was to read and what each came to (from 1.0.414). Before, the task's
    # check never saw the run's searches (run 27, WF-09).
    answer_inputs = final_answer_inputs(record.get("plan"), record.get("execution_steps"))
    # The finding its reply leaves out for the task to state.
    absences = absence_reports([
        row.get("task_completeness") for row in record.get("execution_steps") or () if isinstance(row, dict)
    ])
    return {
        **({"answer_inputs": answer_inputs} if answer_inputs else {}),
        **({"absence_reports": absences} if absences else {}),
        "reply": answer.get("content") or "",
        "model_deployment_name": answer.get("model_deployment_name") or "",
        "provider": answer.get("model_provider") or "",
        "hybrid_citations": deepcopy(answer.get("hybrid_citations") or []),
        "web_search_citations": deepcopy(answer.get("web_search_citations") or []),
        "agent_citations": deepcopy(answer.get("agent_citations") or []),
        "generated_artifacts": deepcopy(answer.get("generated_artifacts") or []),
        "orchestration": deepcopy((answer.get("metadata") or {}).get("orchestration") or {}),
        "orchestration_run_id": record["id"],
        "orchestration_message_id": answer["id"],
        "token_usage": deepcopy(record.get("token_usage") or {}),
        # References to the records its calculations retained, for this run's alert rules (from 1.0.333).
        "retained_records": retained_record_sets(record),
        "execution_status": "succeeded",
        "chat_execution_enabled": True,
    }


def build_workflow_alert_records_reader(workflow, settings):
    """Return ``read(reference, field) -> values`` for a finished run's retained records.

    Opening a result authorizes its producer and every source it was made from now. The records
    are read whole: their count, digest and access are verified before any value is returned.
    """
    # Resolved only when a rule reads records, after application bootstrap.
    from functions_orchestration_bootstrap import build_orchestration_services

    owner_id = workflow['user_id']
    columns_read = {}

    def read(reference, field):
        if type(reference) is not ResultRef or reference.producer.user_id != owner_id:
            raise PermissionError('The records do not belong to this workflow.')
        key = (reference.manifest_sha256, reference.output_name, field)
        if key not in columns_read:
            conversation_id = reference.producer.conversation_id
            with workflow_chat_identity(workflow, conversation_id):
                results = build_orchestration_services(owner_id, conversation_id, settings=settings).results
                with results.read_operation():
                    reader = results.open_result(reference, require_current_sources=True)
                    values = [record[field] for record in reader.iter_records()]
            columns_read[key] = values
        return columns_read[key]

    return read


def execute_workflow_chat_task(
    workflow, settings, *, conversation_id, run_id, configuration, check_cancelled,
    runtime=None, execution=None, clock=time.monotonic, sleep=time.sleep,
):
    """Run one try of a task as a chat run, and return its saved outcome.

    A pass that resumes the task resumes the same run. From 1.0.413 a run that fails is followed by
    its next attempt here, by the decision and the round limit of a chat turn, and the task has the
    last attempt's outcome. When that is a failure too and the runner tries the task again
    (``retry_count``), the new try is a new run with a new plan (``_task_failure``).
    """
    if not settings.get("enable_chat_orchestration"):
        raise WorkflowChatExecutionError("Chat orchestration is not available for this task.")
    producer = workflow.get("_analysis_producer") or {}
    task_id = str((workflow.get("active_task") or {}).get("id") or "legacy-task")
    execution_id = str(producer.get("execution_id") or task_id)
    digest = _request_digest(workflow, configuration)
    binding = _binding(workflow, run_id, task_id, digest, execution_id)
    legacy_binding = _binding(
        workflow,
        run_id,
        task_id,
        _legacy_request_digest(workflow, configuration),
        execution_id,
    )
    runtime = runtime or _application_runtime(
        {**workflow, "chat_execution": configuration}, settings, conversation_id, run_id, check_cancelled,
    )
    runtime.authorize()

    def attempts_of(first):
        """The attempts of this try's run that the workflow owns, up to the latest."""
        current, seen, line = first, {first.get("id")}, []
        while True:
            if (
                current.get("user_id") != workflow["user_id"]
                or current.get("conversation_id") != conversation_id
                or current.get("workflow_execution") not in (binding, legacy_binding)
            ):
                raise WorkflowChatExecutionError("The saved chat execution does not match this task.")
            line.append(current)
            next_id = current.get("latest_attempt_run_id")
            following = runtime.read(next_id) if next_id and next_id not in seen else None
            if following is None or (
                # Handed back when the server could not start it. A task has nobody to start it.
                not following.get("started_at") and following.get("status") not in _ENDED
                and following.get("server_continuation") is not True
            ):
                return line
            seen.add(next_id)
            current = following

    def last_attempt(first):
        return attempts_of(first)[-1]

    with workflow_chat_identity(workflow, conversation_id):
        # The runner asks for another try after any failure of the task. Only a run that ended without
        # its outcome is replaced: one the worker lost sight of is taken up again.
        replaced = []
        for task_try in range(1, int(workflow.get("_task_try") or 1) + 1):
            child_id = child_execution_id(run_id, execution_id, task_try)
            record = runtime.read(child_id)
            line = attempts_of(record) if record is not None else []
            if not line or not _ended_without_outcome(line[-1]):
                break
            replaced.extend(line)
        if record is None:
            _require_new_try_allowed(replaced)
            check_cancelled()
            plan, turn = runtime.plan(child_id, configuration)
            validate_required_outputs(plan, configuration)
            check_cancelled()
            record = runtime.create(plan, turn, binding)
        if record.get("id") != child_id:
            raise WorkflowChatExecutionError("The saved chat execution does not match this task.")
        record = last_attempt(record)
        started, opened, waiting_for = clock(), None, None
        asked, unpublished = set(), set()
        while True:
            runtime.authorize()
            check_cancelled()
            asking = record.get("status") == "failed" and record["id"] not in asked
            # A worker that was lost still holds the failed run: it can be asked about once that ends.
            if asking and runtime.verdict(record).state == READY:
                # Whether anything follows it, and whether that was decided before this worker, is
                # read from the attempt. What follows is followed there too, until one completes or waits.
                failed_id = record["id"]
                undecided = runtime.follow(record)
                record = last_attempt(runtime.read(failed_id) or record)
                # One left undecided is asked about again: a worker held it again meanwhile, or what
                # follows could not be saved. The follower says so, whatever its lease is by now. The
                # next ask is after a look's wait, and the asks end with the wait's own limit.
                if record["id"] != failed_id or not undecided:
                    asked.add(failed_id)
                    continue
            # A run can end before its reply is written: the publication failed, or its worker was lost.
            # The scheduler makes that publication for a chat run, and here the task's own pass does.
            publishing = asking or (publication_pending(record) and record["id"] not in unpublished)
            if publishing and not asking and runtime.verdict(record).state == READY:
                try:
                    record = last_attempt(runtime.advance(record))
                except Exception as exc:
                    if record.get("status") != "failed":
                        raise
                    # The failure is what the task has to say, with or without its reply.
                    unpublished.add(record["id"])
                    log_event(
                        "[WORKFLOW_CHAT_EXECUTION] The reply of a task's failed run could not be written.",
                        level=logging.WARNING, extra={"error_type": type(exc).__name__},
                    )
                    continue
                if not publication_pending(record):
                    continue
            if not publishing and _ended_without_outcome(record):
                raise _task_failure(record, attempts_of(runtime.read(child_id) or record))
            if not publishing and record.get("status") in _ENDED:
                return workflow_chat_result(record, runtime.read_message(record.get("assistant_message_id")))
            if not publishing:
                if not record.get("started_at"):
                    record = last_attempt(runtime.start(record))
                elif runtime.verdict(record).state == READY:
                    record = runtime.advance(record)
                if record.get("status") in _ENDED:
                    continue
                verdict = runtime.verdict(record)
                if verdict.state == STUCK:
                    record = _stop_chat_run(runtime, record, verdict.code)
                    continue
            waits_on, awaited = child_run_wait(record)
            if execution is not None:
                try:
                    execution.wait_for_output(f"task:{task_id}", [{
                        "kind": "workflow_orchestration", "run_id": record["id"],
                        "workflow_run_id": run_id, "task_id": task_id,
                    }], kind=KIND_CHILD_RUN, waits_on=waits_on, awaited=awaited)
                except WorkflowWaitEnded:
                    if publishing:
                        raise _unsaved_outcome() from None
                    record = _stop_chat_run(runtime, record, WAIT_LIMIT_CODE)
                    continue
            # A run without saved checkpoints holds its worker while it waits, so it waits less long.
            moment = clock()
            if moment - started >= UNSAVED_WAIT_SECONDS:
                if publishing:
                    raise _unsaved_outcome()
                record = _stop_chat_run(runtime, record, WAIT_LIMIT_CODE)
                continue
            if awaited != waiting_for:
                # The looks start when the run starts to wait, not when it starts to work.
                opened, waiting_for = moment, awaited
            now = datetime.now(timezone.utc)
            sleep(look_seconds(now - timedelta(seconds=moment - opened), now))
            record = runtime.read(record["id"]) or record


def _ended_without_outcome(record):
    """Whether a task's chat run is over and has no outcome to return: a new try may replace it."""
    return record.get("status") == "failed" or (
        record.get("status") == "completed" and record.get("outcome") != "completed"
    )


def _stop_chat_run(runtime, record, code):
    """Close the task's chat run with why its wait ended, so nothing of it is left waiting."""
    stopped = runtime.stop(record, code)
    if stopped.get("status") not in _ENDED:
        # Another worker still holds it. The task ends with the same cause.
        raise WorkflowChatExecutionError(FAILURE_MESSAGES[code], code=code, retryable=code != PERSON_NEEDED_CODE)
    return stopped


def _application_runtime(workflow, settings, conversation_id, run_id, check_cancelled):
    # This composition root is entered only after the workflow owner initialized config.
    import config
    from azure.cosmos.exceptions import CosmosResourceExistsError, CosmosResourceNotFoundError
    from cosmos_document_utils import normalize_cosmos_document
    from functions_orchestration_attempt_follow import (
        _follow_attempt, follow_ended_attempt, start_prepared_attempt, workflow_driver,
    )
    from functions_orchestration_attempt_inputs import AttemptRefused
    from functions_orchestration_bootstrap import (
        build_orchestration_cleanup_service, build_orchestration_services, current_execution_identity,
        read_owned_conversation,
    )
    from functions_orchestration_context import (
        build_capability_request_context, build_conversation_signals, build_conversation_snapshot,
        build_planner_context, enrich_planner_candidates, normalize_history_message,
        resolve_action_catalog, resolve_agent_catalog, resolve_candidate_documents,
        resolve_image_reference_candidates,
    )
    from functions_orchestration_execution import prepare_harness_execution
    from functions_orchestration_memory import load_orchestration_memory
    from functions_orchestration_models import resolve_orchestration_model
    from functions_orchestration_plan_revisions import claim_plan_run, read_revision_run
    from functions_orchestration_planner import plan_request
    from functions_orchestration_progress import reactive_loop_enabled
    from functions_orchestration_recovery import ExecutionLease
    from functions_orchestration_registry import resolve_admitted_export_catalog
    from functions_orchestration_runs import create_orchestration_run, get_orchestration_run
    from functions_orchestration_scheduler import (
        OrchestrationSchedulerResources, continue_workflow_orchestration_once,
    )
    from functions_orchestration_services import composition_profiles
    from functions_appinsights import log_event
    from functions_workflow_execution_access import _authorize_execution
    from functions_workflow_configuration import WORKFLOW_CAPABILITY_IDS

    user_id = workflow["user_id"]
    actor_id = workflow.get("_workflow_actor_user_id") or user_id
    allowed = settings.get("chat_orchestration_enabled_capabilities")
    completed_capability = workflow.get("_workflow_completed_document_capability")
    settings = {
        **settings,
        "chat_orchestration_enabled_capabilities": [
            capability for capability in WORKFLOW_CAPABILITY_IDS
            if (allowed is None or capability in allowed) and capability != completed_capability
        ],
    }

    def authorize():
        check_cancelled()
        _authorize_execution(workflow, actor_id, settings)
        conversation = read_owned_conversation(user_id, conversation_id)
        if conversation.get("workflow_id") != workflow["id"]:
            raise PermissionError("The workflow conversation is unavailable.")
        return conversation

    def check_plan(plan):
        """The next plan of the task's run keeps what the task requires, as its first one had to."""
        try:
            validate_required_outputs(plan, workflow["chat_execution"])
        except WorkflowChatExecutionError as exc:
            raise AttemptRefused({"error": str(exc), "code": "task_requirement_missing"}, 409) from exc

    def driver():
        return workflow_driver(user_id, conversation_id, settings, authorize, check_plan)

    def read(child_id):
        authorize()
        return get_orchestration_run(child_id, user_id, conversation_id, strict=True)

    def plan(child_id, configuration):
        conversation = authorize()
        seeds = build_workflow_chat_seeds(workflow, configuration)
        request = workflow.get("task_prompt") or ""
        visuals = configuration.get("visual_requirements") or []
        if visuals:
            request += "\n\n[Required outputs]\nInclude " + ", ".join(visuals) + " in the final answer."
        turn_id = f"turn_{uuid.uuid5(uuid.NAMESPACE_URL, child_id).hex}"
        message_id = f"{conversation_id}_workflow_task_{child_id}"
        message = {
            "id": message_id, "conversation_id": conversation_id, "role": "user", "content": request,
            "metadata": {"workflow_id": workflow["id"], "workflow_run_id": run_id},
        }
        try:
            config.cosmos_messages_container.create_item(body=message)
        except CosmosResourceExistsError:
            previous = config.cosmos_messages_container.read_item(item=message_id, partition_key=conversation_id)
            if any(previous.get(key) != message.get(key) for key in ("conversation_id", "role", "content", "metadata")):
                raise WorkflowChatExecutionError("The saved task request changed.") from None
        normalized = normalize_history_message(message)
        identity = current_execution_identity(user_id, conversation_id, seeded_agent=seeds.get("agent"))
        services = build_orchestration_services(user_id, conversation_id, settings=settings)
        agents = resolve_agent_catalog(user_id, seeds=seeds, settings=settings, user_groups=seeds["active_group_ids"])
        actions = resolve_action_catalog(
            user_id, seeds=seeds, settings=settings, user_groups=seeds["active_group_ids"],
            user_roles=identity["user_roles"],
        )
        candidates, _ = resolve_candidate_documents(request, user_id, seeds, conversation_id, settings)
        candidates = enrich_planner_candidates(candidates, user_id, conversation_id=conversation_id, seeds=seeds)
        seeds = resolve_image_reference_candidates(
            seeds, user_id, conversation_id, candidates=candidates, settings=settings,
        )
        memory = load_orchestration_memory(user_id, conversation, request, settings=settings, seeds=seeds)
        context = build_planner_context(
            request, candidates=candidates, seeds=seeds, agents=agents, actions=actions,
            signals=build_conversation_signals([], request), memory_context=memory,
            # The schedule's zone, the one this run's turn records below.
            time_zone=(workflow.get("schedule") or {}).get("timezone"),
        )
        # What the person saved for this task. The request above also carries the server's own lines and
        # an earlier task's output, which are not the person's words (from 1.0.268).
        context["person_words"] = {
            "request": str(workflow.get("task_search_query") or workflow.get("task_prompt") or ""),
        }
        if services.document_transform_candidate_reader is not None:
            references = services.document_transform_candidate_reader([item["document_id"] for item in candidates])
            context["document_transform_references"] = seeds["document_transform_references"] = references
        catalog = resolve_admitted_export_catalog(services.export_catalog())
        request_context = build_capability_request_context(
            user_id, identity, request, agents, actions, **services.capability_request_bindings(),
        )
        model = resolve_orchestration_model(settings, user_id=user_id, seeds=seeds, identity_context=identity, planner=True)
        try:
            kind, planned = plan_request(
                request, context, conversation_id, user_id, settings=settings,
                approval_mode="auto", authorized_document_ids={item["document_id"] for item in candidates},
                allow_elicitation=False, turn_id=turn_id, seeds=seeds,
                document_labels={item["document_id"]: item.get("file_name") or "" for item in candidates},
                request_context=request_context, planner_model=model, contract_version=2,
                export_catalog=catalog, composition_profiles=composition_profiles(),
            )
        finally:
            model.close()
        if kind != "plan":
            raise WorkflowChatExecutionError("The task needs more information before it can execute.")
        planned.update(run_id=child_id, plan_id=f"plan_{uuid.uuid5(uuid.NAMESPACE_URL, child_id).hex}", turn_id=turn_id)
        return planned, {
            "user_message": request, "resolved_message": request, "user_message_id": message_id,
            # The task's own instructions, without the earlier task's output, file sync context
            # or run time appended to the request. A web search sends this when conversation
            # context in searches is off (from 1.0.93).
            "web_search_request": str(workflow.get("task_search_query") or "").strip() or request,
            "user_message_fingerprint": normalized["fingerprint"], "turn_id": turn_id, "seeds": seeds,
            "conversation_context": build_conversation_snapshot([], None, turn_id=turn_id),
            "memory_audience": memory["audience"], "memory_scope": memory["scope"],
            "planning_token_usage": planned.get("token_usage") or {},
            "time_zone": (workflow.get("schedule") or {}).get("timezone") or "UTC",
        }

    def create(planned, turn, binding):
        return create_orchestration_run(
            planned, user_id, conversation_id, idempotent=True, turn_context=turn,
            initial_updates={"workflow_execution": binding},
        )

    def start(record):
        authorize()
        if record.get("retry_of_run_id"):
            # Prepared to follow a failed attempt by a worker that is gone.
            start_prepared_attempt(record, conversation_id, user_id, driver())
            return read(record["id"])
        services = build_orchestration_services(user_id, conversation_id, settings=settings)
        claimed = claim_plan_run(
            record["id"], user_id, conversation_id, plan_id=record["plan"]["plan_id"],
            conversation_context=record["conversation_context"], settings=settings,
            export_catalog=resolve_admitted_export_catalog(services.export_catalog()),
            composition_profiles=composition_profiles(),
        )
        lease = ExecutionLease(claimed, authorize, message_container=config.cosmos_messages_container)
        execution = prepare_harness_execution(claimed, settings=settings, lease=lease)
        _follow_attempt(
            execution, run_id=record["id"], conversation_id=conversation_id, user_id=user_id,
            settings=settings, followed=reactive_loop_enabled(settings), driver=driver(),
        )
        execution.execute()
        return read(record["id"])

    resources = OrchestrationSchedulerResources(
        runs_container=config.cosmos_orchestration_runs_container,
        messages_container=config.cosmos_messages_container, settings=settings,
        read_conversation=lambda uid, cid: authorize() if (uid, cid) == (user_id, conversation_id) else None,
        read_run=read_revision_run, build_services=build_orchestration_services,
        build_cleanup_service=build_orchestration_cleanup_service, log=log_event,
    )

    def read_message(message_id):
        if not message_id:
            return None
        authorize()
        try:
            return normalize_cosmos_document(config.cosmos_messages_container.read_item(
                item=message_id, partition_key=conversation_id,
            ))
        except CosmosResourceNotFoundError:
            raise WorkflowChatExecutionError("The saved task outcome is unavailable.") from None

    return WorkflowChatRuntime(
        authorize, plan, read, create, start,
        lambda record: continue_workflow_orchestration_once(
            record, resources=resources, authorize=authorize, driver=driver(),
        ),
        read_message,
        lambda record: workflow_child_verdict(workflow, record),
        lambda record, code: continue_workflow_orchestration_once(
            record, resources=resources, authorize=authorize, stop_code=code,
        ),
        lambda record: follow_ended_attempt(record["id"], conversation_id, user_id, driver()),
    )
