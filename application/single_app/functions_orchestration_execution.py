# functions_orchestration_execution.py
"""Headless preparation and guarded publication for saved orchestration attempts.

Version: 1.0.189
Implemented in: 0.261.127
What an answer's check waited for is settled against the files the run produced in: 1.0.147
Shared conversation answers mirrored into the shared thread in: 0.261.270
Charts gather steps drew are shown, and chart and diagram delivery is checked, in: 0.261.293
Saved reply verification tolerates lossless Cosmos numeric round trips in: 0.261.380
Prepared program completion gating added in: 0.261.446
An attempt carries the round of the gap loop it runs in: 1.0.145

Every saved attempt uses the Gather / Reason / Render contract; a run from the removed
legacy contract is refused before any preparation. The ``Harness*`` names below are the
historical names of this runtime and are kept for compatibility with its callers.

Web and scheduler callers claim the attempt first and pass its real ExecutionLease
to ``prepare_harness_execution``. Preparation starts an unstarted lease; ``execute``
owns resource cleanup and publishes the durable message independently of a browser.
Its optional callback receives only progress SSE strings; returned final SSE strings
are never sent to that callback. Call ``close`` if prepared execution is not started.
An accepted lease's definitive preparation failure is finalized before raising
``HarnessExecutionError``. Its ``final_frames`` contain the final SSE strings and
``durable_status`` is the confirmed terminal status, or None if ownership/storage
prevented confirmation. Rejected or foreign leases are never finalized.
After a renderer-only tick and guarded runtime reconciliation, use
``refresh_harness_delivery`` to publish the saved outcome without preparing models,
recalling memory, polling native computation, or executing any producer.
Delivery reconstructs document citations from the selected final result's exact
authorized lineage, never from ambient tasks or a stale saved citation list.
``finalize_harness_failure`` records a verified deadline, cancellation or access
failure without execution. Delivery infrastructure failures raise a safe exception
with ``retryable`` set when appropriate; they never masquerade as source denial.
Directory, external-configuration and screening service failures propagate with
that classification from preparation and normal finalization too, without
publishing uncertain content or replacing validated service retryability.
Typed checkpoint-read and output-storage outages remain retryable through
known application wrappers; missing or invalid proof is not reclassified.
An optional server ``checkpoint_factory(record, context, settings, lease)`` binds
an explicit continuation owner at execution time. It is never persisted; omitting
it keeps the existing ExecutionCheckpoints owner. An invalid or failed supplied
factory never falls back to another owner.
With a same-attempt or injected continuation owner, uncertain checkpoint/storage
I/O propagates without terminalizing retained work, including lease-start failures.
Initial and resumed execution bind the shared result store to the actual owning
lease through ``WorkflowResultStore.bind_orchestration_execution`` before capability or
retained-result access. Its canonical binding keeps native producer tokens
unchanged while fencing generic result access with the current parent claim;
older store views are never rebound. Model-free delivery does not claim results.
Preparation and execution each own a strict source-authority scope on the
calling worker. Nested source failures remain fenced even when caught; answer
and research calls check that fence before and after provider invocation. The
scope is released with the operation, never retained on a lease or shared between
independent runs. Uncertain authority cannot publish a terminal aggregate outcome.
Recognized output-read configuration failures preserve retained work during both
initial finalization and model-free refresh, including nonretryable wrapped errors.
An opaque permission fault escaping current-file observation also blocks publication;
the output facade still owns verified source-denial and hold projections.
Capability discovery uses the initialized services' shared request bindings;
``external_source_preflight``, ``external_source_admission``,
``external_source_authorizer`` and ``capture_external_source_configuration`` stay
runtime-only and must all be present before their saved capabilities can be
prepared. Preflight is the real synchronous invocation guard; configuration capture
separately validates current/actual acquisition support. The authorizer comes from
``services.results.access``. Discovery neither invokes these callbacks nor applies
a new-plan readiness check to saved work.
Runtime preflight/capture/admission callbacks check their original claim before
and after each invocation, including failure. The captured actor/run/token/claim
identity cannot be replaced by retagging the lease. Their closures reject a stopped
worker; shared service callbacks and model-free history readers remain unmodified.
Active discovery and revalidation use the services' current admitted export
catalog through the shared canonical resolver. Empty selections stay empty;
format/profile narrowing lives only on the runtime context, not saved permission
snapshots. Model-free delivery does not require admission for new Render work.
Typed invocation cancellation remains cancellation, including through known
application wrappers; ordinary owner interruptions are not inferred to be stops.
Headless lifecycle failures opt in to typed invocation control. Capture may
reconstruct their safe code, but never their diagnostics or publication state.
Every published reply, including model-free delivery, passes chat's configured
output checkpoint first. A removed reply publishes only the safe notice, without
citations or file cards; an administrator's later retraction is never overwritten.
Check-before-display runs keep files private until that checked reply is saved.
Saved history rejects content-check removals through the shared normalizer. An Auto plan's
per-step model bindings are reauthorized before model setup; a missing or stale binding fails
closed.

Application-owner imports are deliberately deferred until preparation. Importing
this module neither imports a route nor discovers configuration or Azure clients.
"""

import json
import logging
import re
import threading
import time
from copy import deepcopy
from datetime import datetime, timezone
from functools import wraps

from azure.core import MatchConditions
from azure.core.exceptions import AzureError
from azure.cosmos.exceptions import CosmosAccessConditionFailedError, CosmosResourceNotFoundError
from openai import OpenAIError

from agent_execution_context import ExecutionIdentity, capture_execution_identity
from content_screening.access import (
    assert_current_request_sources_available, guard_model_callable, strict_source_authority,
)
from content_screening.contracts import DocumentHeldError, ScreeningError
from functions_answer_delivery import answer_check_notes, answer_coverage_note, without_absence_notes
from functions_appinsights import (
    exception_log_fields, log_chat_execution_outcome, log_event, workflow_log_context,
)
from functions_orchestration_source_manifest import resolve_context_source_manifest
from functions_case_answer_policy import CASE_CITATIONS
from functions_orchestration_conversation_searches import mark_answer, repeats_what_others_said
from functions_own_chat_answer_policy import OWN_CHAT_CITATIONS
from functions_orchestration_checkpoints import (
    orchestration_answer_message_id, publication_documents_match,
)
from functions_orchestration_checkpoint_errors import CheckpointError
from functions_orchestration_completed_results import (
    completed_result_counts, completed_results_note, list_completed_results, unfinished_step_titles,
)
from functions_orchestration_context import (
    HISTORY_MAX_MESSAGES,
    CatalogResolutionError,
    ConversationContextError,
    ElicitationContextError,
    authorize_conversation_source_access,
    build_capability_request_context,
    conversation_search_options,
    build_elicitation_user_request,
    conversation_context_log_fields,
    conversation_user_urls,
    history_message_limit,
    normalize_history_message,
    resolve_action_catalog,
    resolve_agent_catalog,
    resolve_conversation_source_messages,
    resolve_elicitation_references,
    validate_clarification_answers,
    validate_conversation_snapshot,
)
from functions_orchestration_deliverables import (
    UNREAD_GATHER_MESSAGE, VISUAL_REASONS_OF_A_FINISHED_ANSWER, delivery_notes, gathered_charts, held_answer_note,
    generated_image_assets, project_generated_images, records_enumeration_note, show_gathered_charts,
    unread_gather_steps, visual_delivery,
)
from functions_orchestration_events import (
    build_content_event,
    build_error_event,
    build_model_reasoning_metadata,
    build_planning_thought,
    build_reasoning_adjustment_event,
    build_run_done_event,
    build_step_event,
    merge_reasoning_adjustments,
    serialize_sse,
)
from functions_orchestration_executor import RunContext, execute_plan
from functions_orchestration_invocation_capture import (
    OrchestrationInvocationCancelledError, OrchestrationInvocationControlError,
)
from functions_orchestration_model_failures import (
    ModelProviderUnavailableError, log_model_provider_failure, model_provider_failure,
)
from functions_orchestration_memory import (
    OrchestrationMemoryError,
    load_orchestration_memory,
    validate_memory_audience,
    validate_memory_context,
)
from functions_model_capabilities import resolve_model_token_budget
from functions_model_catalog import ModelCatalogError
from functions_orchestration_approval import approval_run_id
from functions_orchestration_approval_items import approval_delivery, approval_functions, held_by_step
from functions_orchestration_correction import larger_reply_budget
from functions_orchestration_planning import settle_planning_attempt
from functions_orchestration_field_requests import (
    FieldRequests, close_run_forms, scheduler_not_before, session_needed_after_forms,
)
from functions_orchestration_person_fields import (
    left_out_note, not_made_note, not_made_text, states_person_fields, unchecked_note,
)
from functions_orchestration_turn_ledger import COMPLETED_RESULTS_LISTED, ledger_scope, open_turn_ledger
from functions_orchestration_source_names import source_coverage_note
from functions_orchestration_model_routing import (
    STEP_TASKS, answer_selection, step_model_context, validate_auto_bindings,
)
from functions_orchestration_models import (
    REASONING_COMPLETION_BUDGET,
    OrchestrationModelError,
    has_planner_model_override,
    resolve_orchestration_model,
)
from functions_orchestration_registry import (
    resolve_admitted_export_catalog,
    resolve_available_capability_ids,
)
from functions_orchestration_capability_allowlist import (
    CAPABILITY_WORKFLOW_HANDOFF,
    CAPABILITY_WORKFLOW_PROPOSE,
    CAPABILITY_WORKFLOW_RESULTS,
    CapabilityResolutionError,
)
from functions_orchestration_result_contracts import (
    InputBinding, ResultContractError, ResultRef, TaskResult,
)
from functions_orchestration_result_runtime import (
    qualified_calculation_answer_ready, read_complete_input, read_result_document_citations,
    read_result_evidence_status,
)
from functions_orchestration_results import ResultUnavailableError
from functions_orchestration_usage import (
    ANSWER_COMPOSE_STAGE, log_plan_token_usage, observe_model_request, reply_context_fill,
    public_usage_by_model, summarize_plan_usage_by_model,
)
from functions_orchestration_progress import is_hold_delivery
from functions_rate_limit import LIMIT_CODES, TOKEN_QUOTA_CODE, build_rate_limit_message
from functions_orchestration_schema import (
    LEGACY_PLAN_CODE,
    TURN_SERVER_CONTINUES,
    build_failure,
    failure_explanation,
    is_legacy_plan,
    plan_contract_version,
    PlanValidationError,
    safe_failure,
    summarize_plan,
    turn_disposition,
)
from functions_orchestration_waits import (
    KIND_CREDENTIALS, KIND_QUESTION, RUN_PERSON_WAIT_KINDS, WAIT_END_CODES, awaited_calculations,
)
from functions_orchestration_workflow_context import (
    resolve_turn_time_zone,
    workflow_planning_configured,
    workflow_planning_option,
    workflow_run_options,
    workflow_time_zone_configured,
)
from functions_workflow_context import (
    WorkflowContextBudgetError,
    calculate_workflow_context_budget,
)
from functions_task_completeness import (
    SETTLED_MADE, SETTLED_NOT_MADE, settle_awaited,
)
from functions_turn_follow_through import (
    FILE_BEING_PREPARED, FILE_NOT_MADE, FILE_READY, FILE_UNAVAILABLE,
    OPEN_ACTION_FORM, OPEN_ACTION_M365_APPROVAL, OPEN_ACTION_SIGN_IN,
    OPEN_ACTION_WORKFLOW_CHANGE, OPEN_ACTION_WORKFLOW_HANDOFF, OPEN_ACTION_WORKFLOW_PROPOSAL,
)
from model_endpoint_clients import (
    ModelEndpointBehavior, create_completion_with_response_format,
    extract_chat_completion_response_text,
)


ANSWER_MAX_TOKENS = 4000
ANSWER_TEMPERATURE = 0.3
_USAGE_FIELDS = ("prompt_tokens", "completion_tokens", "total_tokens")
_WAITING_OUTPUT_STATES = frozenset({"waiting", "rendering", "retry_scheduled"})
_MODEL_METADATA_FIELDS = (
    "model_deployment_name", "model_provider", "model_endpoint_id", "model_id",
    "model_scope_type", "model_scope_id",
)
_REASONING_METADATA_FIELDS = ("reasoning_effort", "requested_reasoning_effort", "reasoning_mode")
_DELIVERY_FAILURE_CODES = frozenset({"run_timeout", "user_cancelled", "context_unavailable"}) | WAIT_END_CODES


class HarnessExecutionError(OrchestrationInvocationControlError):
    """Application-owned failure text, never a provider diagnostic."""

    def __init__(
        self, code="execution_interrupted", *, final_frames=(), durable_status=None, retryable=False,
        rule=None, stage=None, producer_capability_id=None,
    ):
        self.failure = build_failure(code)
        self.code = self.failure["code"]
        self.message = self.failure["message"]
        self.final_frames = list(final_frames)
        self.durable_status = durable_status
        self.retryable = retryable
        self.validation_rule = rule
        self.stage = stage
        self.producer_capability_id = producer_capability_id
        super().__init__(self.message)


def _now_iso():
    return datetime.now(timezone.utc).isoformat()


def _usage(*values):
    return {
        field: sum(
            value.get(field, 0) for value in values
            if isinstance(value, dict) and type(value.get(field, 0)) is int
            and value.get(field, 0) >= 0
        )
        for field in _USAGE_FIELDS
    }


def _known_failure_chain(error):
    """Follow causes only through known application-owned wrappers."""
    seen = set()
    current = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        if not isinstance(current, (CheckpointError, HarnessExecutionError, PermissionError)):
            return
        current = current.__cause__


def _is_invocation_cancellation(error):
    """Recognize a server cancellation, not arbitrary owner errors or code text."""
    return any(
        isinstance(failure, OrchestrationInvocationCancelledError)
        for failure in _known_failure_chain(error)
    )


def _failure(error):
    if _is_invocation_cancellation(error):
        return build_failure("user_cancelled")
    if isinstance(error, (CheckpointError, HarnessExecutionError, ModelProviderUnavailableError)):
        return safe_failure(error.failure)
    if isinstance(error, (
        ConversationContextError, OrchestrationMemoryError, PermissionError,
        DocumentHeldError, ResultUnavailableError, CatalogResolutionError,
        CapabilityResolutionError, ElicitationContextError, OrchestrationModelError,
        PlanValidationError,
    )):
        return build_failure("context_unavailable")
    if isinstance(error, ResultContractError):
        return build_failure("result_invalid")
    return build_failure("execution_interrupted")


# Where an error raised after a run was closed came from (from 1.0.9, item 34). It is logged
# with its type and this stage, and the client is still told the outcome the record holds.
_AFTER_CLOSE_OUTCOME_LOG = "outcome_log"
_AFTER_CLOSE_QUESTION_SETTLE = "question_settle"
_AFTER_CLOSE_RETRY_STATE = "retry_attempt_state"
# Where an error raised after a run's answer was published and its record saved, and before
# the run was closed, came from (from 1.0.28). The answer is published and the record says
# saved, so the error is logged with its type and this stage, the next step still runs and
# the client is told the saved outcome.
_AFTER_PUBLISH_CONVERSATION_TOUCH = "conversation_touch"
_AFTER_PUBLISH_SHARED_THREAD_MIRROR = "shared_thread_mirror"
_AFTER_PUBLISH_USAGE_REPORT = "usage_report"
_AFTER_PUBLISH_CASE_RECORD = "case_record"


def _log_failure(message, record, error, *, stage="execution"):
    response_type = type(record).__name__
    record = record if isinstance(record, dict) else {}
    diagnostic = next((
        item for item in _known_failure_chain(error)
        if getattr(item, "validation_rule", None)
        or getattr(item, "producer_capability_id", None)
    ), error)
    log_event(
        f"[ORCHESTRATION_RUNS] {message}",
        level=logging.WARNING,
        extra={
            **workflow_log_context(
                run_id=record.get("id"), conversation_id=record.get("conversation_id"),
                turn_id=record.get("turn_id"),
            ),
            "stage": getattr(diagnostic, "stage", None) or stage, "response_type": response_type,
            # Class and application code location only, so a failure with no rule can be found.
            **exception_log_fields(error), "execution_code": _failure(error)["code"],
            **conversation_context_log_fields(error),
            "validation_rule": getattr(diagnostic, "validation_rule", None),
            "producer_capability_id": getattr(diagnostic, "producer_capability_id", None),
            "authority_reason": (
                error.code if isinstance(error, (ResultUnavailableError, ResultContractError)) else None
            ),
        },
    )


def _log_answer_not_confirmed(
    record, *, read_kind, read_outcome, error=None, publication=None, published_at=None, finalize_attempt=None,
):
    """Why a read of the message store did not confirm a run's answer (from 1.0.9, item 29).

    Which read, how it ended and the store's status codes, the time since the run published
    the answer, how that publication ended (which try saved it, whether the store
    acknowledged it and whether its reply held the message) and which attempt this was.
    Codes, counts and durations only.
    """
    record = record if isinstance(record, dict) else {}
    publication = publication if isinstance(publication, dict) else {}
    status, sub_status = getattr(error, "status_code", None), getattr(error, "sub_status", None)
    log_event(
        "[ORCHESTRATION_RUNS] A read of the message store did not confirm the run's answer.",
        level=logging.WARNING,
        extra={
            **workflow_log_context(
                run_id=record.get("id"), conversation_id=record.get("conversation_id"),
                turn_id=record.get("turn_id"),
            ),
            "stage": "answer_confirmation", "read_kind": read_kind, "read_outcome": read_outcome,
            "status_code": status if type(status) is int else None,
            "sub_status_code": sub_status if type(sub_status) is int else None,
            "ms_since_publish": (
                int(max(0.0, time.monotonic() - published_at) * 1000) if published_at is not None else None
            ),
            "publish_attempt": publication.get("attempt"),
            "publish_operation": publication.get("operation"),
            "publish_acknowledged": publication.get("acknowledged"),
            "publish_returned_record": publication.get("returned_record"),
            "publish_status_code": publication.get("status_code"),
            "finalize_attempt": finalize_attempt,
            "attempt_index": record.get("attempt_index"),
            **(exception_log_fields(error) if error is not None else {}),
        },
    )


def _execution_bound_external_callback(callback, lease):
    """Fence runtime effects without rebinding shared services to a mutable owner."""
    if callback is None:
        return None
    if not callable(callback):
        raise ResultContractError("result_external_reader_required")
    read_execution, is_stopped = lease.read, lease.stopped.is_set
    original_owner = (
        lease.run_id, lease.user_id, lease.conversation_id, lease.token, lease.claim_id,
    )

    def check_execution():
        if is_stopped():
            raise CheckpointError("ownership_lost")
        record = read_execution()
        claim = record.get("execution_lease") or {}
        current_owner = (
            record.get("id"), record.get("user_id"), record.get("conversation_id"),
            claim.get("token"), claim.get("claim_id"),
        )
        if is_stopped() or current_owner != original_owner:
            raise CheckpointError("ownership_lost")

    @wraps(callback)
    def guarded(*args, **kwargs):
        check_execution()
        try:
            return callback(*args, **kwargs)
        finally:
            check_execution()

    return guarded


def _create_answer_completion(
    model, messages, *, json_output, stage, response_format=None, before_adjustment=None,
    max_tokens=None,
):
    """Preserve the review schema, with bounded endpoint-format compatibility."""
    options = {
        "messages": messages, "temperature": ANSWER_TEMPERATURE,
        "max_tokens": max_tokens or ANSWER_MAX_TOKENS, "use_model_response_length": True,
    }
    def adjusted(details):
        if callable(before_adjustment):
            before_adjustment()
        log_event(
            "[ORCHESTRATION] Retrying the answer model with a compatible response format.",
            level=logging.INFO,
            extra={"stage": stage, "reason": "json_format_retry", **details},
        )

    return create_completion_with_response_format(
        model.create_completion, options,
        response_format=response_format or ({"type": "json_object"} if json_output else None),
        on_adjustment=adjusted,
    )


def _request_limit(invoke_prompt):
    """How large a request the bound model accepts, resolved once per binding, or None."""
    if not hasattr(invoke_prompt, "request_limit"):
        try:
            from functions_context_usage import resolve_context_limits

            invoke_prompt.request_limit = resolve_context_limits(
                invoke_prompt.model_metadata, provider=invoke_prompt.provider,
                response_length=invoke_prompt.output_tokens,
            ).get("input_ceiling")
        except Exception:
            invoke_prompt.request_limit = None
    return invoke_prompt.request_limit


def build_harness_invoke_prompt(model, *, token_usage, revalidate, observations=None):
    """Bind the authorized model once, preserving exact composition budget metadata.

    ``metadata={"json_output": True}`` asks the endpoint for a JSON object; an endpoint that
    refuses the option is asked again without it.

    ``metadata={"output_tokens": n}`` gives one call a larger output budget than the binding's
    own, for a caller answering a reply that was cut. ``larger_output_tokens(used)`` says what
    that budget may be. A response length configured on the model is its owner's limit and is
    never exceeded, so for such a model the budget does not grow.
    """
    behavior_name = model.behavior_name or model.deployment
    output_tokens = model.response_length
    if output_tokens is None:
        output_tokens = (
            max(ANSWER_MAX_TOKENS, REASONING_COMPLETION_BUDGET)
            if ModelEndpointBehavior(model.provider, behavior_name).is_openai_reasoning_model
            else ANSWER_MAX_TOKENS
        )

    def larger_output_tokens(used):
        """The output budget for the call after a reply was cut at ``used`` tokens.

        Doubled, within the model's declared output limit. ``used`` itself when the model has
        a configured response length or its output limit is not known.
        """
        if model.response_length is not None:
            return used
        if not hasattr(invoke_prompt, "output_limit"):
            try:
                invoke_prompt.output_limit = resolve_model_token_budget(
                    invoke_prompt.model_metadata, provider=invoke_prompt.provider,
                ).output_limit
            except Exception:
                invoke_prompt.output_limit = None
        return larger_reply_budget(used, invoke_prompt.output_limit)

    @strict_source_authority()
    def invoke_prompt(prompt_text, stage="window_analysis", metadata=None):
        messages = (
            prompt_text if isinstance(prompt_text, list)
            else [{"role": "user", "content": str(prompt_text or "")}]
        )
        requested_tokens = (metadata or {}).get("output_tokens")
        reply_tokens = (
            requested_tokens if type(requested_tokens) is int and requested_tokens > output_tokens
            and model.response_length is None else output_tokens
        )
        revalidate()
        assert_current_request_sources_available()
        if (metadata or {}).get("complete_saved_analysis_input"):
            audit = calculate_workflow_context_budget(
                messages, invoke_prompt.model_metadata,
                provider=invoke_prompt.provider, output_tokens=reply_tokens,
            )
            invoke_prompt.context_budget = audit
            if audit["decision"] != "full_input":
                raise WorkflowContextBudgetError(audit)
        # A reply cut at its output budget is the server's finding, not its author's: the server
        # set the budget. It is asked for again with a larger one, here, for every caller, and
        # that is not a call of the caller's own. When the budget cannot grow, the cut reply is
        # handled by the caller as before.
        while True:
            try:
                response = _create_answer_completion(
                    model, messages, json_output=(metadata or {}).get("json_output") is True, stage=stage,
                    response_format=(metadata or {}).get("response_format"),
                    before_adjustment=(metadata or {}).get("before_response_format_retry"),
                    max_tokens=reply_tokens,
                )
            except Exception as exc:
                # A rate limit, an outage, a timeout or a lost connection passes: the step that
                # made this request settles as failed with its typed code and is retried after
                # the provider's wait (from 1.0.89). Before, it ended the turn as model_failed
                # and left the step running (run 18: FDA-11). The answer check's calls are model
                # calls like any other: until 1.0.201 the check made on the whole answer turned
                # such a failure into its own code.
                provider = model_provider_failure(exc)
                if provider is not None or isinstance(exc, (OpenAIError, AzureError)):
                    log_event(
                        "[ORCHESTRATION] The answer model request failed.",
                        level=logging.WARNING,
                        extra={"stage": stage, "error_type": type(exc).__name__},
                    )
                    if provider is not None:
                        log_model_provider_failure(provider, stage=stage)
                        raise ModelProviderUnavailableError.from_failure(provider, stage=stage) from exc
                    raise HarnessExecutionError("model_failed", rule="request_failed", stage=stage) from exc
                raise
            usage = getattr(response, "usage", None)
            for field in _USAGE_FIELDS:
                value = getattr(usage, field, None)
                if type(value) is int and value >= 0:
                    token_usage[field] = token_usage.get(field, 0) + value
            # Which model this request ran on and how much of its window it filled. A compose
            # request wrote the answer that is saved, and the reply's context ring reads its
            # size. It is noted in the run's observations, which every model binding of the run
            # shares: a step bound to its own model is given its own invoke_prompt, and a size
            # kept on that function was lost with it (before 1.0.334).
            observe_model_request(
                observations, model.deployment, usage, limit=_request_limit(invoke_prompt),
                answer_request=stage == ANSWER_COMPOSE_STAGE,
            )
            revalidate()
            assert_current_request_sources_available()
            if not response or not response.choices:
                raise HarnessExecutionError("model_failed", rule="reply_empty", stage=stage)
            choice = response.choices[0]
            finish_reason = getattr(choice, "finish_reason", None)
            if finish_reason == "content_filter" or getattr(choice.message, "refusal", None):
                # Which of the two it was, and for a filter which categories: codes only.
                filtered = getattr(choice, "content_filter_results", None)
                log_event(
                    "[ORCHESTRATION] The model refused a reply.",
                    level=logging.WARNING,
                    extra={
                        "stage": stage,
                        "refusal_kind": "content_filter" if finish_reason == "content_filter" else "model_refusal",
                        "filtered_categories": ",".join(sorted(
                            str(name)[:40] for name, verdict in filtered.items()
                            if isinstance(verdict, dict) and verdict.get("filtered") is True
                        ))[:300] if isinstance(filtered, dict) else None,
                    },
                )
                raise HarnessExecutionError("model_failed", rule="reply_refused", stage=stage)
            if finish_reason == "length":
                larger = larger_output_tokens(reply_tokens)
                grows = type(larger) is int and larger > reply_tokens
                if grows and (metadata or {}).get("complete_saved_analysis_input"):
                    grows = calculate_workflow_context_budget(
                        messages, invoke_prompt.model_metadata,
                        provider=invoke_prompt.provider, output_tokens=larger,
                    )["decision"] == "full_input"
                if grows:
                    log_event(
                        "[ORCHESTRATION] A reply cut at its output budget was asked for again with a larger one.",
                        extra={"stage": stage, "reply_budget": reply_tokens, "next_reply_budget": larger},
                    )
                    reply_tokens = larger
                    continue
            break
        if (metadata or {}).get("require_complete_generation") is True and finish_reason != "stop":
            raise HarnessExecutionError(
                "model_failed", rule="generation_incomplete", stage=stage,
            )
        if finish_reason not in (None, "stop"):
            raise HarnessExecutionError(
                "model_failed", rule="incomplete_completion", stage=stage,
            )
        text = extract_chat_completion_response_text(response)
        if not text.strip():
            raise HarnessExecutionError("model_failed", rule="reply_empty", stage=stage)
        return text

    invoke_prompt.model_metadata = model.model_metadata or behavior_name
    invoke_prompt.provider = model.provider
    invoke_prompt.output_tokens = output_tokens
    invoke_prompt.larger_output_tokens = larger_output_tokens
    invoke_prompt.enforces_complete_generation = True
    return invoke_prompt


def _conversation_context(record, message_container, read_conversation, *, full_message_ids=None):
    """Rebuild the exact saved snapshot and turn, never the latest browser history."""
    conversation = read_conversation()
    # The owned backing alone does not prove continued membership in a shared chat.
    authorize_conversation_source_access(conversation, record["user_id"])
    user_id, conversation_id = record["user_id"], record["conversation_id"]
    snapshot = record.get("conversation_context")
    entries = snapshot.get("messages") if type(snapshot) is dict else None
    if (
        type(entries) is not list or len(entries) > HISTORY_MAX_MESSAGES
        or not record.get("user_message_id") or not record.get("user_message_fingerprint")
    ):
        raise ConversationContextError("This request needs a new plan.")
    ids = [entry.get("id") for entry in entries if type(entry) is dict]
    if (
        len(ids) != len(entries) or any(type(value) is not str or not value for value in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ConversationContextError("This request needs a new plan.")
    try:
        turn = message_container.read_item(
            item=record["user_message_id"], partition_key=conversation_id,
        )
        messages = [
            message_container.read_item(item=message_id, partition_key=conversation_id)
            for message_id in ids
        ]
    except CosmosResourceNotFoundError as exc:
        raise ConversationContextError("This request needs a new plan.") from exc
    normalized = normalize_history_message(turn)
    if (
        not normalized or normalized["role"] != "user"
        or turn.get("conversation_id") != conversation_id
        or normalized["fingerprint"] != record["user_message_fingerprint"]
        or any(message.get("conversation_id") != conversation_id for message in messages)
    ):
        raise ConversationContextError("This request needs a new plan.")
    contexts = deepcopy(snapshot.get("analysis_result_contexts") or [])
    for context in record.get("analysis_result_contexts") or []:
        if context not in contexts:
            contexts.append(deepcopy(context))
    if messages or contexts:
        # Checked-history and saved-analysis readers need initialized storage;
        # early imports must not pull their provider dependency chain into the runtime.
        from functions_chat_content_review import checked_history_messages
        from functions_saved_analysis import (
            analysis_result_contexts, load_saved_analysis, sanitize_saved_analysis_messages,
        )

        messages = checked_history_messages(messages, for_model=True)
        messages = sanitize_saved_analysis_messages(messages, user_id)
        for message in messages:
            for context in analysis_result_contexts(message):
                if context not in contexts:
                    contexts.append(context)
        for context in contexts:
            load_saved_analysis(user_id, context)
    validated = validate_conversation_snapshot(
        {key: value for key, value in snapshot.items() if key != "analysis_result_contexts"},
        messages,
    )
    if contexts:
        validated["analysis_result_contexts"] = contexts
    if full_message_ids is not None:
        # Full text is resolved only after the same ownership, visibility and revision
        # checks used for execution/retry. It is never persisted in the discovery snapshot.
        return resolve_conversation_source_messages(validated, messages, full_message_ids)
    return validated


def _partition_citations(citations):
    documents, web, tools = [], [], []
    for citation in citations or []:
        if not isinstance(citation, dict):
            continue
        if citation.get("document_id"):
            documents.append(deepcopy(citation))
        elif citation.get("tool_name") or citation.get("function_name") or citation.get("plugin_name"):
            tools.append(deepcopy(citation))
        else:
            web.append(deepcopy(citation))
    return documents, web, tools


# Formats whose content is a list of records; the modern file card applies the same rule
# (RECORD_FORMATS in orchestrationOutputs.ts).
_RECORD_FORMATS = frozenset({"csv", "json", "xlsx", "xml", "yaml", "yml"})


def _readable_size(size_bytes):
    """Bytes as a person reads them, matching the file card: 0 B, 1006 B, 40.3 KB, 2 MB."""
    size, units = float(size_bytes), ["B", "KB", "MB", "GB", "TB"]
    while size >= 1024 and len(units) > 1:
        size /= 1024
        units.pop(0)
    if units[0] == "B" or size >= 100:
        return f"{round(size)} {units[0]}"
    return f"{size:.1f}".rstrip("0").rstrip(".") + f" {units[0]}"


def _output_format(output):
    """A file's format, else the ending of its name; empty when the name has none."""
    stem, _, ending = str(output.get("file_name") or "").rpartition(".")
    return str(output.get("output_format") or (ending if stem else ""))


def _output_file_state(output, delivered_output_ids):
    """What the reply can say of one file: the rule behind its line and the step after the answer.

    A file is ready only when it is completed, delivered with this answer, and the person's access
    to it was confirmed.
    """
    state = output.get("state")
    if output.get("available") is False or (
        state == "completed" and output.get("output_id") not in delivered_output_ids
    ):
        return FILE_UNAVAILABLE
    if state == "completed":
        return FILE_READY
    return FILE_BEING_PREPARED if state in _WAITING_OUTPUT_STATES else FILE_NOT_MADE


def settle_answer_checks(execution_steps, outputs, delivered_output_ids):
    """The run's step records with each answer check settled against the files the run produced.

    An answer's check is made when its step runs, and some of what it judges is a later step's:
    a requested item a render step's file provides, and a statement about the run's own work
    that rests on such a step (``awaits``; functions_task_completeness.settle_awaited). Once the
    run's steps have run, a step made its file when the output service holds it completed,
    available and committed (``outputs`` and ``delivered_output_ids``, as the reply's file list
    reads them), and a step that makes no file did its work when its record says it completed.
    Returns ``(steps, reports, counts)``: ``steps`` is None when no check waited
    for anything, else the records with their settled reports; ``reports`` are every step's
    report, settled; ``counts`` is how many awaited judgments each outcome settled.

    Deterministic and model-free (from 1.0.147). In run 21 the note after an answer said part
    of the request may not be covered while the next step made the file (ARMY-08), and stated
    as a difference that the run's record showed a file's step had not run (FAA-10).
    """
    made = {
        output.get("step_id") for output in outputs or ()
        if isinstance(output, dict) and _output_file_state(output, delivered_output_ids) == FILE_READY
    }
    completed = {
        row.get("step_id") for row in execution_steps or ()
        if isinstance(row, dict) and row.get("status") == "completed"
    }
    steps, reports, changed = [], [], False
    counts = {SETTLED_MADE: 0, SETTLED_NOT_MADE: 0}
    for row in execution_steps or ():
        if not isinstance(row, dict):
            steps.append(row)
            continue
        report, settled = settle_awaited(row.get("task_completeness"), made, completed)
        reports.append(report)
        if sum(settled.values()):
            changed = True
            row = {**row, "task_completeness": report}
            for outcome, count in settled.items():
                counts[outcome] += count
        steps.append(row)
    return (steps if changed else None), reports, counts


def _delivery_summary(outputs, artifacts):
    """Describe only durable, public file facts; artifact cards provide the links."""
    delivered = {artifact["output_id"] for artifact in artifacts}
    lines = []
    for output in outputs:
        name = re.sub(r"([\\`*{}\[\]()#+.!_<>|~-])", r"\\\1", output["file_name"])
        state, shown = output["state"], _output_file_state(output, delivered)
        if shown == FILE_UNAVAILABLE:
            detail = "unavailable; current access could not be verified"
        elif shown == FILE_READY:
            # The facts a person reads off a file: rows where the file is a list of records, and
            # its size. A document reports zero records, and nobody counts characters or bytes.
            facts = []
            rows, size = output.get("row_count"), output.get("size_bytes")
            if type(rows) is int and rows >= 0 and _output_format(output).strip(". ").lower() in _RECORD_FORMATS:
                facts.append(f"{rows:,} {'row' if rows == 1 else 'rows'}")
            if type(size) is int and size >= 0:
                facts.append(_readable_size(size))
            detail = "ready" + (f" ({', '.join(facts)})" if facts else "")
        elif state == "retry_scheduled":
            detail = "waiting for an automatic file retry"
        elif shown == FILE_BEING_PREPARED:
            detail = "waiting for file preparation"
        elif state == "cancelled":
            detail = "cancelled"
        else:
            detail = "could not be created"
            if output.get("can_retry"):
                detail += "; a file-only retry is available"
        lines.append(f"- {name}: {detail}.")
    return "Files:\n" + "\n".join(lines) if lines else ""


class HarnessExecution:
    """One already-claimed attempt, safe to execute without Flask request state."""

    def __init__(self, record, lease):
        self.record = deepcopy(record)
        self.lease = lease
        # Which model each request ran on and how large it was, kept apart from the usage totals.
        self.model_observations = {}
        self.checkpoint_factory = None
        self.context = None
        self.services = None
        self.answer_model = None
        self.research_model = None
        self.settings = None
        self.prompt_token_usage = _usage(
            record.get("harness_prompt_token_usage", record.get("planning_token_usage")),
        )
        self._emit = None
        self._frames = None
        self._final_record = None
        self._bootstrap = None
        self._closed = False
        self._released = False
        # The turn's ledger while this attempt executes, and whether its end is in it yet.
        self._turn_ledger = None
        self._attempt_end_recorded = False
        self._required_capabilities = None
        self._capability_context = None
        self._delivery_only = False
        self._delivery_context_denied = False
        self._saved_model_metadata = {}
        self._saved_reasoning = {}
        self._saved_memory_citations = []
        self._execution_lock = threading.Lock()
        self._preparation_stage = "claim_validation"
        # The server's decision on following this attempt if it fails, as the request that
        # follows it applies it (``_follow_attempt``; from 1.0.190). Absent: nothing follows.
        self.continuation_decider = None

    @property
    def service(self):
        return self.services

    def _read_conversation(self):
        self.lease.confirmed()
        return self._bootstrap.read_owned_conversation(
            self.record["user_id"], self.record["conversation_id"],
        )

    def _bind_public_chat_scope(self, context, conversation_id):
        from functions_public_workspaces import resolve_public_chat_workspace_ids

        def read_conversation(requested_conversation_id):
            if requested_conversation_id != conversation_id:
                raise PermissionError("That conversation is not available.")
            return self._read_conversation()

        context.resolve_public_chat_workspace_ids = resolve_public_chat_workspace_ids
        context.read_conversation_for_public_chat = read_conversation

    def _validate_memory(self):
        conversation = self._read_conversation()
        validate_memory_context(
            conversation, self.record["user_id"],
            self.record.get("memory_audience"), self.record.get("memory_scope"),
        )
        if self.context is not None:
            memory = self.context.memory_context
            validate_memory_context(
                conversation, self.record["user_id"], memory["audience"], memory["scope"],
            )
        return conversation

    def _revalidate_context(self):
        if (
            history_message_limit(self._bootstrap.get_settings()) == 0
            and (self.record.get("conversation_context") or {}).get("messages")
        ):
            raise ConversationContextError("Conversation history is disabled. Create a new request.")
        if not self._delivery_only:
            assert_current_request_sources_available(self.record["user_id"])
        snapshot = _conversation_context(
            self.record, self.lease.message_container, self._read_conversation,
        )
        resolve_elicitation_references(
            self.record.get("seeds", {}).get("elicitation_references") or [],
            self.record["user_id"], self.record["conversation_id"],
            settings=self._bootstrap.get_settings(),
        )
        self._validate_memory()
        self._validate_capabilities()
        if not self._delivery_only:
            assert_current_request_sources_available(self.record["user_id"])
        return snapshot

    def _validate_capabilities(self):
        if self._required_capabilities is None:
            return
        current = self._bootstrap.get_settings()
        export_catalog = None
        if not self._delivery_only:
            export_catalog = resolve_admitted_export_catalog(self.services.export_catalog())
            if self.context is not None:
                self.context.export_catalog = export_catalog
        available = resolve_available_capability_ids(
            current, allowed_ids=current.get("chat_orchestration_enabled_capabilities"),
            candidate_ids=self._required_capabilities,
            request_context=self._capability_context, contract_version=2, export_catalog=export_catalog,
        )
        if not current.get("enable_chat_orchestration") or self._required_capabilities - set(available):
            raise HarnessExecutionError("context_unavailable")

    def _reload_memory(self):
        memory = load_orchestration_memory(
            self.record["user_id"], self._validate_memory(),
            self.context.user_request, settings=self._bootstrap.get_settings(),
            seeds=self.record.get("seeds") or {},
            expected_audience=self.context.memory_context["audience"],
            conversation_context=getattr(self.context, "conversation_context", None),
        )
        self.context.memory_context = memory
        for notice in memory["notices"]:
            self._send(build_planning_thought(notice))
        return memory

    def _initialize(self, settings, identity_context, execution_identity):
        # Bootstrap and recovery import config as the initialized application owner.
        # They must never run merely because a scheduler imports this module.
        self._preparation_stage = "bootstrap"
        import functions_orchestration_bootstrap as bootstrap
        from functions_document_analysis_checkpoints import analysis_checkpoints_for_orchestration

        self._bootstrap = bootstrap
        self._preparation_stage = "settings"
        self.settings = deepcopy(bootstrap.get_settings() if settings is None else settings)
        if type(self.settings) is not dict or not self.settings.get("enable_chat_orchestration"):
            raise HarnessExecutionError("context_unavailable")
        plan = self.record["plan"]
        auto_routing = plan.get("model_routing") == "auto"
        if auto_routing and any(
            step.get("enabled", True) and step.get("capability_id") in STEP_TASKS and not step.get("model_binding")
            for step in plan.get("steps") or []
        ):
            # An Auto plan without its approved bindings is never run on a substituted model.
            raise HarnessExecutionError("model_routing_changed")
        user_id, conversation_id = self.record["user_id"], self.record["conversation_id"]
        seeds = self.record.get("seeds") or {}
        self._preparation_stage = "context"
        snapshot = self._revalidate_context()
        answers = self.record.get("answered_questions") or []
        validate_clarification_answers(answers)
        self._preparation_stage = "identity"
        current_identity = capture_execution_identity(user_id, conversation_id)
        principal = execution_identity or current_identity
        if (
            type(principal) is not ExecutionIdentity
            or principal.user_id != user_id or principal.conversation_id != conversation_id
            or principal.roles != current_identity.roles or principal.email != current_identity.email
        ):
            raise HarnessExecutionError("context_unavailable")
        identity = bootstrap.current_execution_identity(
            user_id, conversation_id, seeded_agent=seeds.get("agent"),
        )
        if identity_context is not None:
            if (
                type(identity_context) is not dict
                or not isinstance(identity_context.get("user_roles", []), (list, tuple))
                or set(identity_context.get("user_roles") or []) - set(identity.get("user_roles") or [])
            ):
                raise HarnessExecutionError("context_unavailable")
            identity["user_roles"] = list(identity_context.get("user_roles") or [])
            identity["user_enable_agents"] = (
                identity.get("user_enable_agents", True)
                and identity_context.get("user_enable_agents", True) is True
            )
        if (
            type(identity) is not dict
            or not isinstance(identity.get("user_roles", []), (list, tuple))
            or set(identity.get("user_roles") or []) - set(principal.roles)
        ):
            raise HarnessExecutionError("context_unavailable")
        identity["user_roles"] = list(identity.get("user_roles") or [])
        identity["user_email"] = current_identity.email
        self._preparation_stage = "catalogs"
        agents = resolve_agent_catalog(
            user_id, seeds=seeds, settings=self.settings,
            user_groups=seeds.get("active_group_ids") or None,
        ) if identity.get("user_enable_agents", True) else []
        actions = resolve_action_catalog(
            user_id, seeds=seeds, settings=self.settings,
            user_groups=seeds.get("active_group_ids") or None,
            user_roles=identity["user_roles"],
        )
        user_message = self.record.get("user_message") or ""
        allowed_urls = list(dict.fromkeys([
            *(self.record.get("edit_user_urls") or []),
            *conversation_user_urls(
                user_message, snapshot, (self.record.get("request_resolution") or {}).get("message_ids"),
                answers,
            ),
        ]))[:8]
        self._preparation_stage = "services"
        self.services = bootstrap.build_orchestration_services(
            user_id, conversation_id, settings=self.settings,
        )
        self._preparation_stage = "result_binding"
        try:
            current = self.lease.read()
            if any(
                current.get(key) != self.record.get(key)
                for key in ("id", "user_id", "conversation_id", "attempt_index")
            ):
                raise CheckpointError("ownership_lost")
            self.services.results.store = self.services.results.store.bind_orchestration_execution(
                user_id, conversation_id, self.record["id"],
                guard_token=self.lease.token, check_execution=self.lease.read,
            )
        except Exception as exc:
            self._raise_delivery_infrastructure_failure(exc, storage_required=True)
            raise
        self._preparation_stage = "capabilities"
        workflow_planning = (
            self.record.get("workflow_planning") if workflow_planning_configured(self.settings) else None
        )
        request_context = build_capability_request_context(
            user_id, identity, user_message, agents, actions, allowed_user_urls=allowed_urls,
            **workflow_planning_option(workflow_planning),
            **conversation_search_options(self.record.get("seeds")),
            **self.services.capability_request_bindings(),
        )
        export_catalog = resolve_admitted_export_catalog(self.services.export_catalog())
        required = {
            step["capability_id"] for step in self.record["plan"]["steps"] if step.get("enabled", True)
        }
        available = resolve_available_capability_ids(
            self.settings, allowed_ids=self.settings.get("chat_orchestration_enabled_capabilities"),
            candidate_ids=required, request_context=request_context, contract_version=2,
            export_catalog=export_catalog,
        )
        if required - set(available):
            raise HarnessExecutionError("context_unavailable")
        self._required_capabilities = required
        self._capability_context = request_context
        self._preparation_stage = "memory"
        memory = load_orchestration_memory(
            user_id, self._validate_memory(),
            build_elicitation_user_request(self.record.get("resolved_message") or user_message, answers),
            settings=self.settings, seeds=seeds, expected_audience=self.record.get("memory_audience"),
            conversation_context=snapshot,
        )
        assert_current_request_sources_available(user_id)

        def resolve_step_model(step_seeds, current_settings):
            return resolve_orchestration_model(
                current_settings, user_id=user_id, seeds=step_seeds, identity_context=identity,
            )

        self._preparation_stage = "model_binding"
        try:
            if auto_routing:
                # Reauthorize every approved binding before any step, never rerouting one.
                validate_auto_bindings(plan, seeds, self.settings, resolve_step_model)
            answer_seeds = answer_selection(plan, seeds)
        except ModelCatalogError as exc:
            raise HarnessExecutionError("model_routing_changed") from exc
        self.answer_model = resolve_orchestration_model(
            self.settings, user_id=user_id, seeds=answer_seeds, identity_context=identity,
        )
        self.research_model = (
            resolve_orchestration_model(
                self.settings, user_id=user_id, seeds=seeds, planner=True, identity_context=identity,
            ) if has_planner_model_override(self.settings) else self.answer_model
        )
        invoke_prompt = build_harness_invoke_prompt(
            self.answer_model, token_usage=self.prompt_token_usage, revalidate=self._revalidate_context,
            observations=self.model_observations,
        )
        planner_client = self.research_model.as_planner_client()
        # Guard this run's private interface without replacing its attested client.
        planner_client.chat.completions.create = strict_source_authority()(
            guard_model_callable(planner_client.chat.completions.create, (), user_id),
        )
        self._preparation_stage = "context_binding"
        self.context = RunContext(
            run_id=self.record["id"], plan_id=self.record["plan"].get("plan_id"),
            conversation_id=conversation_id, user_id=user_id,
            turn_index=self.record.get("turn_index") or 0, attempt_index=self.record.get("attempt_index") or 1,
            invoke_prompt=invoke_prompt, planner_client=planner_client,
            planner_deployment=self.research_model.deployment, user_message=user_message,
            user_message_id=self.record["user_message_id"], answered_questions=answers,
            elicitation_references=seeds.get("elicitation_references") or [],
            selected_document_ids=seeds.get("document_ids") or [],
            seeds=seeds,
            original_seeds=self.record.get("original_seeds") or {},
            resolved_message=self.record.get("resolved_message") or user_message,
            web_search_request=self.record.get("web_search_request"),
            request_resolution=self.record.get("request_resolution"),
            conversation_context=snapshot, analysis_result_contexts=self.record.get("analysis_result_contexts"),
            context_message_ids=(self.record.get("request_resolution") or {}).get("message_ids"),
            allowed_user_urls=allowed_urls, revalidate_conversation_context=self._revalidate_context,
            memory_context=memory, reload_memory_context=self._reload_memory,
            doc_scope=seeds.get("doc_scope") or "all", tags=seeds.get("tags") or None,
            document_filter_mode=seeds.get("document_filter_mode") or None,
            active_group_ids=seeds.get("active_group_ids") or None,
            active_group_id=(seeds.get("active_group_ids") or [None])[0],
            active_public_workspace_id=(seeds.get("active_public_workspace_ids") or [None])[0],
            active_public_workspace_ids=seeds.get("active_public_workspace_ids") or None,
            agent_catalog=agents, action_catalog=actions,
            user_roles=identity["user_roles"], user_email=identity["user_email"],
            user_enable_agents=identity.get("user_enable_agents", True),
            gpt_model=self.answer_model.deployment,
            model_context={
                "model_id": self.answer_model.model_id, "endpoint_id": self.answer_model.endpoint_id,
                "provider": self.answer_model.provider, "model_deployment": self.answer_model.deployment,
                "scope_type": self.answer_model.model_scope_type,
                "scope_id": self.answer_model.model_scope_id,
                "apply_model_persona": self.answer_model.apply_model_persona,
                "user_id": user_id, "active_group_ids": seeds.get("active_group_ids") or [],
            },
            agent_execution_identity=principal, plan_contract_version=2,
            attempt_root_run_id=self.record.get("attempt_root_run_id") or self.record["id"],
            signed_in_session=getattr(principal, "bridge", None) is not None,
            # The turn's zone on every turn: Microsoft 365 times are shown and bounded in it (from
            # 1.0.6; before, only while a workflow proposal or results feature was on).
            **workflow_run_options(workflow_planning, self.record.get("time_zone")),
            # The person and when the turn began, which the answer check is given as the turn's
            # own context (from 1.0.132).
            user_display_name=self.record.get("user_display_name"),
            turn_started_at=self.record.get("turn_started_at"),
        )
        self._bind_public_chat_scope(self.context, conversation_id)
        # The round of the gap loop this attempt runs, as its plan's acceptance saved it (from
        # 1.0.145; functions_gap_loop): the executor reads it to decide another round.
        self.context.gap_round = deepcopy(self.record.get("gap_round")) if isinstance(
            self.record.get("gap_round"), dict,
        ) else None
        # Whether this attempt delivers an answer an earlier attempt held (from 1.0.223): it
        # holds nothing again, and its reply says the search for what was missing did not finish.
        self.context.hold_delivery = is_hold_delivery(self.record)
        self.context.read_conversation_messages = lambda: _conversation_context(
            self.record, self.lease.message_container, self._read_conversation,
            full_message_ids=self.context.context_message_ids or [],
        )
        self.context.prompt_token_usage = self.prompt_token_usage
        self.context.model_observations = self.model_observations
        # The answer request sizes of the steps this attempt reuses from an earlier one.
        self.context.inherited_answer_context_fills = deepcopy(
            self.record.get("answer_context_fills"),
        ) if isinstance(self.record.get("answer_context_fills"), dict) else {}
        if auto_routing:
            def guarded_planner_client(model):
                client = model.as_planner_client()
                client.chat.completions.create = strict_source_authority()(
                    guard_model_callable(client.chat.completions.create, (), user_id),
                )
                return client

            def step_scope(step, target=None):
                return step_model_context(
                    step, target if target is not None else self.context,
                    settings=self._bootstrap.get_settings(), seeds=seeds,
                    resolve_model=resolve_step_model,
                    invoke_factory=lambda model: build_harness_invoke_prompt(
                        model, token_usage=self.prompt_token_usage, revalidate=self._revalidate_context,
                        observations=self.model_observations,
                    ),
                    planner_client_factory=guarded_planner_client,
                )

            self.context.step_model_scope = step_scope

        def checkpoint_factory(step_id):
            return analysis_checkpoints_for_orchestration(
                user_id, conversation_id, self.record["id"], step_id,
                authorize=lambda: not self.lease.cancel_requested(),
                attempt_token=self.lease.token, store=self.services.results.store,
                resume_run_id=self.record.get("retry_of_run_id"), settings=self.settings,
            )

        self.services.bind_context(
            self.context, self.record, checkpoint_factory=checkpoint_factory,
            guard_token=self.lease.token, execution_check=self.lease.read,
        )
        self.context.export_catalog = resolve_admitted_export_catalog(self.context.export_catalog)
        self.context.external_source_preflight = _execution_bound_external_callback(
            self.context.external_source_preflight, self.lease,
        )
        self.context.external_source_admission = _execution_bound_external_callback(
            self.context.external_source_admission, self.lease,
        )
        self.context.capture_external_source_configuration = _execution_bound_external_callback(
            self.context.capture_external_source_configuration, self.lease,
        )
        assert_current_request_sources_available(user_id)
        self._preparation_stage = "prepared"

    def _initialize_delivery_resources(self, settings, services):
        # Publication uses initialized owners without model or checkpoint setup.
        import functions_orchestration_bootstrap as bootstrap
        from functions_orchestration_services import OrchestrationServices

        self._bootstrap = bootstrap
        self._delivery_only = True
        self.settings = deepcopy(bootstrap.get_settings() if settings is None else settings)
        if type(self.settings) is not dict:
            raise HarnessExecutionError("context_unavailable")
        user_id, conversation_id = self.record["user_id"], self.record["conversation_id"]
        self.services = services if services is not None else bootstrap.build_orchestration_services(
            user_id, conversation_id, settings=self.settings,
        )
        if (
            not isinstance(self.services, OrchestrationServices)
            or self.services.user_id != user_id or self.services.conversation_id != conversation_id
        ):
            raise HarnessExecutionError("context_unavailable")
        principal = capture_execution_identity(user_id, conversation_id)
        identity = bootstrap.current_execution_identity(user_id, conversation_id)
        if set(identity.get("user_roles") or []) - set(principal.roles):
            raise HarnessExecutionError("context_unavailable")
        self._required_capabilities = set()
        self._capability_context = build_capability_request_context(
            user_id, identity, self.record.get("user_message") or "", [], [],
            rendering_service=self.services.rendering,
        )
        return principal, identity

    def _read_delivery_metadata(self):
        self.lease.read()
        conversation_id = self.record["conversation_id"]
        message_id = orchestration_answer_message_id(self.record["id"])
        try:
            previous = self.lease.message_container.read_item(
                item=message_id, partition_key=conversation_id,
            )
        except CosmosResourceNotFoundError:
            previous = None
        if previous is not None:
            if (
                previous.get("role") != "assistant" or previous.get("conversation_id") != conversation_id
                or ((previous.get("metadata") or {}).get("orchestration") or {}).get("run_id") != self.record["id"]
            ):
                _log_answer_not_confirmed(self.record, read_kind="answer_before_delivery", read_outcome="different")
                raise HarnessExecutionError("message_not_saved")
            self._saved_model_metadata = {
                key: previous[key] for key in _MODEL_METADATA_FIELDS
                if type(previous.get(key)) is str
            }
            self._saved_reasoning = {
                key: previous[key] for key in _REASONING_METADATA_FIELDS
                if key in previous and (previous[key] is None or type(previous[key]) is str)
            }
            self._saved_reasoning["reasoning_adjustments"] = merge_reasoning_adjustments(
                previous.get("reasoning_adjustments"), self.record.get("reasoning_adjustments"),
            )
            # A saved answer keeps compact tool citations and their full records apart (from
            # 1.0.78); the memory citations it carries forward are read back whole. Imported
            # here: importing this module discovers no configuration.
            from functions_message_artifacts import hydrate_stored_message_agent_citations

            self._saved_memory_citations = [
                deepcopy(citation)
                for citation in hydrate_stored_message_agent_citations(self.lease.message_container, previous)
                if isinstance(citation, dict) and citation.get("plugin_name") == "fact_memory"
                and not citation.get("document_id")
            ]

    def _raise_delivery_infrastructure_failure(self, error, *, storage_required=False):
        if isinstance(error, HarnessExecutionError) and error.retryable:
            raise error
        if _is_invocation_cancellation(error):
            return
        # Rendering owns the shared cause-chain distinction between a missing or
        # denied source and unavailable storage, screening, or configuration.
        from functions_orchestration_external_configuration_contracts import ExternalConfigurationServiceError
        from functions_orchestration_external_identity_errors import ExternalIdentityServiceError
        from functions_orchestration_output_store import OutputError, OutputStorageError
        from functions_orchestration_rendering import (
            output_failure, raise_output_read_infrastructure_failure,
        )

        for failure in _known_failure_chain(error):
            if isinstance(failure, OutputStorageError) or (
                isinstance(failure, CheckpointError) and failure.code == "checkpoint_storage_unavailable"
            ):
                raise HarnessExecutionError("message_not_saved", retryable=True) from failure
        external_service_errors = (ExternalIdentityServiceError, ExternalConfigurationServiceError)
        if isinstance(error, external_service_errors):
            raise HarnessExecutionError("message_not_saved", retryable=error.retryable) from error
        try:
            raise_output_read_infrastructure_failure(error)
        except Exception as infrastructure_error:
            continuing = bool(
                self.lease.claim_id
                and (self.record.get("continuation_submission") or {}).get("claim_id") == self.lease.claim_id
            )
            # Preserve normal model/step failure handling, but never label
            # uncertain authority (including wrapped source reads) as denial.
            if (
                not self._delivery_only
                and self.checkpoint_factory is None
                and not continuing and not storage_required
                and not isinstance(infrastructure_error, (
                    *external_service_errors, ScreeningError, ResultUnavailableError, OutputError,
                ))
                and not isinstance(error, PermissionError)
            ):
                return
            if isinstance(infrastructure_error, external_service_errors):
                retryable = infrastructure_error.retryable
            else:
                _, retryable = output_failure(infrastructure_error)
            raise HarnessExecutionError("message_not_saved", retryable=retryable) from infrastructure_error

    def _initialize_delivery(self, settings, services):
        if self.record.get("status") not in {"waiting", "completed", "failed", "cancelled"}:
            raise HarnessExecutionError("result_not_ready")
        if (
            not self.record.get("started_at") or not self.record.get("execution_deadline_at")
            or not self.record.get("execution_binding")
        ):
            raise HarnessExecutionError("checkpoint_unavailable")
        from action_credential_deadline import execution_deadline

        deadline = execution_deadline(self.record)
        if deadline.tzinfo is None:
            raise HarnessExecutionError("checkpoint_invalid")
        if self.record["status"] == "completed":
            states = {
                step["step_id"]: step["status"] for step in self.record.get("execution_steps") or []
            }
            required = [
                step for step in self.record["plan"]["steps"]
                if step.get("enabled", True) and not step.get("optional", False)
            ] or [step for step in self.record["plan"]["steps"] if step.get("enabled", True)]
            if self.record.get("pending_results") or any(
                states.get(step["step_id"]) != "completed" for step in required
            ):
                raise HarnessExecutionError("result_not_ready")
        principal, identity = self._initialize_delivery_resources(settings, services)
        self._read_delivery_metadata()
        try:
            snapshot = self._revalidate_context()
        except Exception as exc:
            self._raise_delivery_infrastructure_failure(exc)
            self._delivery_context_denied = _failure(exc)["code"] == "context_unavailable"
            raise
        conversation = self._read_conversation()
        user_id, conversation_id = self.record["user_id"], self.record["conversation_id"]
        seeds = self.record.get("seeds") or {}
        tasks = self.record.get("task_results") or {}
        pending = self.record.get("pending_results") or {}
        if type(tasks) is not dict or type(pending) is not dict:
            raise HarnessExecutionError("checkpoint_invalid")
        self.context = RunContext(
            run_id=self.record["id"], plan_id=self.record["plan"].get("plan_id"),
            conversation_id=conversation_id, user_id=user_id,
            attempt_index=self.record.get("attempt_index") or 1,
            turn_index=self.record.get("turn_index") or 0,
            user_message=self.record.get("user_message") or "",
            user_message_id=self.record.get("user_message_id"),
            resolved_message=self.record.get("resolved_message") or self.record.get("user_message"),
            web_search_request=self.record.get("web_search_request"),
            request_resolution=self.record.get("request_resolution"),
            answered_questions=self.record.get("answered_questions") or [],
            conversation_context=snapshot, original_seeds=self.record.get("original_seeds") or {},
            elicitation_references=seeds.get("elicitation_references") or [],
            selected_document_ids=seeds.get("document_ids") or [],
            doc_scope=seeds.get("doc_scope") or "all", tags=seeds.get("tags") or None,
            document_filter_mode=seeds.get("document_filter_mode") or None,
            active_group_ids=seeds.get("active_group_ids") or None,
            active_group_id=(seeds.get("active_group_ids") or [None])[0],
            active_public_workspace_ids=seeds.get("active_public_workspace_ids") or None,
            active_public_workspace_id=(seeds.get("active_public_workspace_ids") or [None])[0],
            memory_context={
                "audience": validate_memory_audience(
                    conversation, user_id, self.record.get("memory_audience"),
                ),
                "scope": deepcopy(self.record.get("memory_scope")),
            },
            user_roles=identity.get("user_roles") or [], user_email=principal.email,
            user_enable_agents=False, agent_execution_identity=principal,
            attempt_root_run_id=self.record.get("attempt_root_run_id") or self.record["id"],
            signed_in_session=getattr(principal, "bridge", None) is not None,
            plan_contract_version=2, result_service=self.services.results,
            task_results={name: TaskResult.from_dict(value) for name, value in tasks.items()},
            execution_deadline_at=self.record["execution_deadline_at"],
            user_display_name=self.record.get("user_display_name"),
            turn_started_at=self.record.get("turn_started_at"),
        )
        self._bind_public_chat_scope(self.context, conversation_id)
        self.context.pending_results = deepcopy(pending)
        response = None
        response_producer_capability_id = None
        if self.record["plan"].get("final_response"):
            binding = InputBinding.from_dict(self.record["plan"]["final_response"])
            if binding.existing_result is not None:
                response = ResultRef.from_dict(
                    (self.record.get("result_aliases") or {})[binding.existing_result],
                )
            else:
                task = self.context.task_results.get(binding.step_id)
                if task is not None and task.status in {"complete", "partial"}:
                    response = task.output(binding.output_name)
            if response is not None:
                response_producer_capability_id = response.producer.capability_id
        if self.record.get("final_response") and (
            response is None or response.to_dict() != self.record["final_response"]
        ):
            raise HarnessExecutionError(
                "recovery_changed", rule="final_response_reference_changed",
                stage="final_response_binding",
                producer_capability_id=response_producer_capability_id,
            )
        return {
            **deepcopy(self.record),
            "final_response": response.to_dict() if response is not None else None,
        }

    def _finalize_delivery_failure(self, failure_code):
        current = self.lease.read()
        if failure_code not in _DELIVERY_FAILURE_CODES:
            raise HarnessExecutionError("result_invalid")
        if failure_code == "user_cancelled" and not (
            current.get("cancellation_requested_at") or current.get("status") == "cancelled"
        ):
            raise HarnessExecutionError("result_not_ready")
        if failure_code == "run_timeout":
            if not current.get("started_at") or not current.get("execution_deadline_at"):
                raise HarnessExecutionError("checkpoint_unavailable")
            try:
                from action_credential_deadline import execution_deadline

                deadline = execution_deadline(current)
            except (ValueError, TypeError) as exc:
                raise HarnessExecutionError("checkpoint_invalid") from exc
            if deadline.tzinfo is None:
                raise HarnessExecutionError("checkpoint_invalid")
            states = {
                step["step_id"]: step["status"] for step in current.get("execution_steps") or []
            }
            enabled = [step for step in current["plan"]["steps"] if step.get("enabled", True)]
            required = [step for step in enabled if not step.get("optional", False)] or enabled
            if deadline > datetime.now(timezone.utc) or all(
                states.get(step["step_id"]) == "completed" for step in required
            ):
                raise HarnessExecutionError("result_not_ready")
        self.context = None
        # Its end goes into the turn's ledger like any other attempt's (from 1.0.381). Before, a
        # run closed at its time limit left "ended waiting" as the last thing the ledger said.
        self._turn_ledger = self._open_turn_ledger()
        if failure_code == "run_timeout" or failure_code in WAIT_END_CODES:
            # The server ended it, so nothing follows it, whoever asks (from 1.0.413).
            self.lease.update({"closed_for": failure_code})
        return self._finish(
            {"capabilities_used": current.get("capabilities_used") or []},
            HarnessExecutionError(failure_code),
        )

    def _send(self, frame):
        if callable(self._emit):
            try:
                self._emit(frame)
            except (Exception, GeneratorExit) as exc:
                # A transport loss cannot cancel publication by the owning worker.
                self._emit = None
                _log_failure("Execution progress delivery stopped.", self.record, exc)

    def _progress(self, event):
        if type(event) is dict and event.get("type") in {"action_credentials_required", "user_input_required"}:
            from functions_orchestration_events import serialize_sse
            from functions_person_wait import interaction_person_wait
            from functions_person_wait_alerts import alert_person_wait

            # The frame carries the run's typed wait, so the content check lets it through, and
            # the person is told once, under the reply-complete notice's rule (from 1.0.194).
            waiting = interaction_person_wait(event, subject_type="orchestration_run", subject_id=self.record["id"])
            request = event.get("input_request") or event.get("credential_request") or {}
            if request.get("conversation_kind", "personal") == "personal":
                alert_person_wait(
                    self.record["user_id"], waiting,
                    link_url=f"/chats?conversationId={request.get('conversation_id') or self.record['conversation_id']}",
                )
            self._send(serialize_sse({**event, "waiting": waiting}))
            return
        if type(event) is dict and event.get("type") == "m365_pending_action_reference":
            self._pending_action_created(event)
            return
        if type(event) is not dict or event.get("type") != "step":
            return
        extra = {
            key: event[key] for key in (
                "failure", "reused", "reused_from_run_id", "checkpoint_available", "role", "model_binding",
                "task_completeness",
            ) if key in event
        }
        if event.get("role") == "render":
            extra["outputs"] = [
                output for output in self.services.rendering.list_public_outputs(self.record["id"])
                if output["step_id"] == event.get("step_id")
            ]
        self._send(build_step_event(
            event.get("step_id"), event.get("phase"), event.get("summary") or "",
            event.get("step_index"), event.get("capability_id"), **extra,
        ))

    def _pending_action_created(self, event):
        # The producer runs inside a separate request. Only its exact step-owned
        # reference crosses the bridge; tool/model snapshots are never published.
        from functions_orchestration_m365 import step_request_id

        reference = event.get("reference")
        step_id = event.get("step_id")
        root = self.record.get("attempt_root_run_id") or self.record["id"]
        if (
            type(reference) is not dict
            or event.get("run_id") != self.record["id"]
            or reference.get("user_id") != self.record["user_id"]
            or reference.get("conversation_id") != self.record["conversation_id"]
            or not any(
                step.get("step_id") == step_id for step in self.record["plan"]["steps"]
            )
            or reference.get("request_id") != step_request_id(f"{root}\x00{step_id}")
            or not isinstance(reference.get("id"), str) or not reference["id"]
        ):
            return
        with self.lease.lock:
            current = self.lease.read()
            action_ids = list(dict.fromkeys([
                *(current.get("m365_pending_action_ids") or []), reference["id"],
            ]))
            self.lease.update({"m365_pending_action_ids": action_ids})
        try:
            from functions_msgraph_pending_actions import get_chat_pending_action_cards

            cards = get_chat_pending_action_cards(
                self.record["user_id"], self.record["conversation_id"],
                request_id=reference["request_id"], action_ids=[reference["id"]],
            )
            for card in cards:
                self._send(serialize_sse({
                    "type": "m365_pending_action", "pending_action": card,
                    "conversation_id": self.record["conversation_id"],
                    "run_id": self.record["id"], "step_id": step_id,
                    "user_message_id": self.record.get("user_message_id"),
                    "request_id": reference["request_id"],
                }))
        except Exception as error:
            _log_failure("A saved outgoing action could not be displayed live.", self.record, error)

    def _pending_action_payload(self, record=None):
        try:
            record = record or self._final_record or self.lease.read()
            action_ids = record.get("m365_pending_action_ids") or []
            if not action_ids:
                return {}
            from functions_msgraph_pending_actions import get_chat_pending_action_cards

            cards = []
            for offset in range(0, len(action_ids), 100):
                cards.extend(get_chat_pending_action_cards(
                    self.record["user_id"], self.record["conversation_id"],
                    action_ids=action_ids[offset:offset + 100],
                ))
            return {"m365_pending_actions": cards}
        except Exception as error:
            _log_failure("Saved outgoing actions could not be refreshed.", self.record, error)
            return {"m365_pending_actions_error": {
                "error": "m365_pending_actions_unavailable",
                "message": "Outgoing actions could not be refreshed. Reload them; do not repeat the request.",
            }}

    def _persist(self, record_type, payload):
        if record_type == "run":
            try:
                assert_current_request_sources_available(self.record["user_id"])
            except (ScreeningError, LookupError, PermissionError) as error:
                # A caught service outage is not a durable failed/empty-source run.
                # Classify through the initialized renderer without hiding the
                # original cause behind another wrapper at the checkpoint boundary.
                from functions_orchestration_rendering import raise_output_read_infrastructure_failure

                raise_output_read_infrastructure_failure(error)
            updates = {
                **{key: value for key, value in payload.items() if key != "run_id"},
                "harness_prompt_token_usage": _usage(self.prompt_token_usage),
            }
            if "started_at" in updates and self.record.get("started_at"):
                updates["started_at"] = self.record["started_at"]
            if "token_usage" in payload:
                updates["harness_step_token_usage"] = _usage(payload["token_usage"])
            self.lease.update(updates)

    def _reasoning(self):
        if self._delivery_only:
            return {
                **deepcopy(self._saved_reasoning),
                "reasoning_adjustments": merge_reasoning_adjustments(
                    self._saved_reasoning.get("reasoning_adjustments"),
                    self.record.get("reasoning_adjustments"),
                ),
            }
        reasoning = build_model_reasoning_metadata(self.answer_model)
        reasoning["reasoning_adjustments"] = merge_reasoning_adjustments(
            self.record["plan"].get("reasoning_adjustments"), reasoning.get("reasoning_adjustments"),
            build_model_reasoning_metadata(self.research_model, "planner").get("reasoning_adjustments")
            if self.research_model is not self.answer_model else [],
        )
        return reasoning

    def _regeneration_thread(self):
        if not self.record.get("regeneration_of_run_id"):
            return None
        question = self.lease.message_container.read_item(
            item=self.record.get("user_message_id"), partition_key=self.record["conversation_id"],
        )
        thread = (question.get("metadata") or {}).get("thread_info") or {}
        if question.get("role") != "user" or not thread.get("thread_id"):
            raise HarnessExecutionError("context_unavailable")
        return deepcopy(thread)

    def _file_state(self):
        if self.services is None or not any(
            step.get("enabled", True) and step["capability_id"] == "render_file"
            for step in self.record["plan"]["steps"]
        ):
            return [], []
        try:
            return (
                self.services.rendering.list_public_outputs(self.record["id"]),
                self.services.rendering.committed_artifacts(self.record["id"]),
            )
        except PermissionError as exc:
            if type(exc) is not PermissionError or exc.__cause__ is not None:
                raise
            # A failed observation is not the facade's verified unavailable-file projection.
            raise HarnessExecutionError("message_not_saved", retryable=True) from exc

    def _read_image_asset(self, reference):
        """A generated image's retained descriptor, reauthorized for the current owner."""
        reader = self.services.results.open_result(reference, require_current_sources=True)
        value = read_complete_input(reader)
        reader.recheck()
        return value

    def _read_gathered_value(self, reference):
        """A gather step's retained value, reauthorized for the current owner, to show its charts."""
        reader = self.services.results.open_result(reference, allow_partial=True, require_current_sources=True)
        value = read_complete_input(reader)
        reader.recheck()
        return value

    def _read_conversation_search(self, reference):
        """Where a search of conversations found something, or nothing when that can't be read."""
        try:
            with self.services.results.read_operation():
                return self._read_gathered_value(reference)
        except Exception as exc:
            self._raise_delivery_infrastructure_failure(exc)
            _log_failure("Conversation citations could not be read for the answer.", self.record, exc)
            return {"use": {}, "citations": []}

    def _cards_of_an_ended_run(self):
        """The approval cards its finished steps made, or None where that cannot be read.

        Their state is said only where it is known: the run ends the same way without it.
        """
        if self.context is None or not approval_functions(self.record["plan"]):
            return None
        try:
            with self.services.results.read_operation():
                self._revalidate_context()
                return held_by_step(self.record["plan"], self.context.task_results, self._read_gathered_value)
        except Exception as exc:
            _log_failure("The approval cards of an ended run could not be read.", self.record, exc)
            return None

    def _gathered_m365_records(self):
        """The Microsoft 365 emails, events and files the run's action and agent steps read.

        Citations are a presentation of sources the answer already used, so a step whose
        retained value cannot be read leaves them out rather than failing the answer.
        """
        # Like the citation tracker, the citation helpers load only once a run is finishing.
        from functions_m365_citations import collect_gathered_m365_records

        try:
            return collect_gathered_m365_records(self.context.task_results, self._read_gathered_value)
        except Exception as exc:
            self._raise_delivery_infrastructure_failure(exc)
            _log_failure("Microsoft 365 citations could not be read for the answer.", self.record, exc)
            return []

    def _gathered_external_citations(self, *, include_memory=False):
        """Web, tool and saved-memory citations from the run's gather steps and memory context."""
        collected = []
        try:
            for step in (self.record.get("plan") or {}).get("steps") or ():
                if not step.get("enabled", True):
                    continue
                capability_id = step.get("capability_id")
                if capability_id not in {
                    "web_search", "url_fetch", "deep_research", "agent_invoke", "action_invoke",
                }:
                    continue
                task = (self.context.task_results if self.context is not None else {}).get(step.get("step_id"))
                if task is None or getattr(task, "status", None) not in ("complete", "partial"):
                    continue
                for reference in getattr(task, "outputs", ()) or ():
                    completeness = getattr(reference, "completeness", None)
                    if (
                        getattr(reference, "output_name", None) != "prepared"
                        or getattr(completeness, "status", None) not in ("complete", "partial")
                    ):
                        continue
                    value = self._read_gathered_value(reference)
                    step_citations = value.get("citations") if isinstance(value, dict) else None
                    if isinstance(step_citations, list):
                        collected.extend(
                            deepcopy(citation) for citation in step_citations
                            if isinstance(citation, dict) and not citation.get("document_id")
                        )
        except Exception as exc:
            self._raise_delivery_infrastructure_failure(exc)
            _log_failure("External gather citations could not be read for the answer.", self.record, exc)
        if include_memory:
            if self._delivery_only:
                if (
                    self.settings and self.settings.get("enable_fact_memory_plugin")
                    and self.record.get("memory_scope")
                ):
                    collected.extend(deepcopy(self._saved_memory_citations))
            elif self.context is not None:
                memory_citations = (self.context.memory_context or {}).get("citations")
                if isinstance(memory_citations, list):
                    collected.extend(
                        deepcopy(citation) for citation in memory_citations
                        if isinstance(citation, dict) and not citation.get("document_id")
                    )
        return collected

    def _validate_citations(self, citations, *, enrich_display=False):
        document_ids = sorted({
            citation["document_id"] for citation in citations
            if isinstance(citation, dict) and citation.get("document_id")
        })
        if not document_ids:
            return citations
        manifest = resolve_context_source_manifest(
            self.context, document_ids, settings=self._bootstrap.get_settings(),
            user_id=self.record["user_id"],
        )
        if set(document_ids) - {
            source.get("document_id") for source in manifest
            if source.get("authorization_status") == "authorized"
        }:
            raise HarnessExecutionError("context_unavailable")
        if not enrich_display:
            return citations
        sources = {
            source["document_id"]: source for source in manifest
            if source.get("authorization_status") == "authorized"
        }
        enriched = deepcopy(citations)
        for citation in enriched:
            if not isinstance(citation, dict) or not citation.get("document_id"):
                continue
            source = sources[citation["document_id"]]
            # Lineage-only Analyze/Compare references have identity, but no display metadata.
            # Keep strict retained-result descriptors unchanged; name only the published copy.
            for field, source_field in (("title", "display_name"), ("file_name", "file_name")):
                value = source.get(source_field)
                if isinstance(value, str) and value.strip():
                    citation[field] = value.strip()
            extension = source.get("extension")
            if isinstance(extension, str) and extension.strip():
                citation["file_type"] = extension.strip().lstrip(".").lower()
            if source.get("source_kind") == "tabular" and not citation.get("citation_id"):
                citation["citation_id"] = f"{citation['document_id']}_1"
                citation.setdefault("page_number", 1)
                citation.setdefault("location_label", "Page")
                citation.setdefault("location_value", "1")
        return enriched

    def _touch_conversation(self, documents, message=None):
        """Refresh the conversation's cited documents and its last update after the publish.

        Cache/citation integrations belong after application initialization and never
        determine whether the authoritative assistant message committed. An error here,
        including one from its imports, is raised to ``_finalize``, which logs it with the
        stage ``conversation_touch`` (from 1.0.28).
        """
        from functions_citation_tracking import merge_cited_documents_into_conversation
        from functions_conversation_cache import invalidate_conversation_cache_for_item
        from functions_m365_citations import merge_m365_items_into_conversation

        for _ in range(3):
            conversation = self._read_conversation()
            if documents:
                merge_cited_documents_into_conversation(conversation, documents)
            if message is not None:
                # The answer's cited or read Microsoft 365 items join the Documents list.
                merge_m365_items_into_conversation(conversation, message)
            conversation["last_updated"] = _now_iso()
            try:
                saved = self._bootstrap.config.cosmos_conversations_container.replace_item(
                    item=conversation["id"], body=conversation, etag=conversation["_etag"],
                    match_condition=MatchConditions.IfNotModified,
                )
            except CosmosAccessConditionFailedError:
                continue
            invalidate_conversation_cache_for_item(saved, reason="orchestration_completed")
            break

    def _mirror_to_shared_thread(self, answer):
        """Show a shared conversation's answer to every participant, replying to its question.

        Collaboration storage loads only for a shared conversation's backing conversation. A
        mirror failure never changes the run's own published answer: an error here, including
        one from its import, is raised to ``_finalize``, which logs it with the stage
        ``shared_thread_mirror`` (from 1.0.28).
        """
        from functions_orchestration_collaboration import (
            is_orchestration_backing, mirror_orchestration_answer,
        )

        conversation = self._read_conversation()
        if is_orchestration_backing(conversation):
            mirror_orchestration_answer(
                conversation, answer, user_message_id=self.record.get("user_message_id"),
                owner_user_id=self.record["user_id"],
            )

    def _reads_workflow_results(self):
        return any(
            step.get("enabled", True) and step.get("capability_id") == CAPABILITY_WORKFLOW_RESULTS
            for step in self.record["plan"].get("steps") or []
        )

    def _waits_on_workflow_runs(self):
        # Only a plan made with the 6c wait setting on carries this marker.
        return bool(self.record["plan"].get("workflow_run_waits"))

    def _mentions_workflow_handoff(self):
        plan = self.record["plan"]
        return bool(plan.get("workflow_handoff_notes")) or any(
            step.get("capability_id") == CAPABILITY_WORKFLOW_HANDOFF for step in plan.get("steps") or []
        )

    def _workflow_result_lineage(self, record_state):
        """The workflow result contexts the answer read, re-authorized now; [] when it read none."""
        if not self._reads_workflow_results() and not self._waits_on_workflow_runs():
            return []
        # Imported here, like every caller of the results step's module.
        from functions_orchestration_workflow_results import (
            WorkflowResultsComposeError, workflow_results_lineage,
        )

        try:
            return workflow_results_lineage(
                self.record["user_id"], self.record["plan"], record_state.get("execution_steps") or [],
            )
        except WorkflowResultsComposeError as exc:
            # Without a cause this stays a plain failure, so the failure reply replaces the answer
            # saved on the run instead of being reported as a storage failure that keeps it.
            raise HarnessExecutionError(exc.code) from None

    def _withdraw_waited_run_files(self):
        """Remove the files written from a waited run's result with the answer that used it.

        The answer is replaced because that result changed or is gone, and so are its files. Every
        read of such a file asks for the result again and already refuses it, so a file that could
        not be removed now stays unreadable.
        """
        from functions_orchestration_workflow_run_wait import waited_run_file_sources

        plan = self.record["plan"]
        step_ids = {step["step_id"] for step in plan["steps"] if waited_run_file_sources(plan, step)}
        if not step_ids or self.services is None:
            return
        try:
            withdrawn = self.services.rendering.withdraw(self.record["id"], step_ids)
        except Exception as exc:
            _log_failure("A file of a changed workflow result could not be removed.", self.record, exc)
            return
        if withdrawn:
            log_event("[ORCHESTRATION_EXECUTOR] Files of a changed workflow result were removed.", extra={
                **workflow_log_context(
                    run_id=self.record["id"], conversation_id=self.record.get("conversation_id"),
                    turn_id=self.record.get("turn_id"),
                ),
                "stage": "workflow_result_lineage", "file_output_count": withdrawn,
            })

    def _workflow_results_time_zone(self):
        planning = getattr(self.context, "workflow_planning", None) or (
            self.record.get("workflow_planning") if workflow_planning_configured(self.settings) else None
        )
        return resolve_turn_time_zone(
            planning.get("time_zone") if isinstance(planning, dict) else None,
            getattr(self.context, "time_zone", None)
            or (self.record.get("time_zone") if workflow_time_zone_configured(self.settings) else None),
        )

    def _continuation_requires_session(self, current, has_execution_state):
        """Whether the results this paused run holds can only be read with a signed-in session.

        Every retained result is authorized again before the next step reads it and again before
        the answer is published. One that names an external source is authorized against the
        user's session, so the rest of this run cannot be done by work that has none. Without
        restored results the saved answer stands. A result whose lineage cannot be read is
        treated as needing a session: a signed-in continuation can do everything the scheduler
        can, and the reverse is not true.
        """
        if not has_execution_state:
            return current.get("continuation_requires_session") is True
        references = [
            reference for task in self.context.task_results.values()
            if task.status in {"complete", "partial"} for reference in task.outputs
        ]
        references.extend(
            reference for reference in (getattr(self.context, "result_aliases", None) or {}).values()
            if type(reference) is ResultRef
        )
        try:
            return self.services.results.lineage_names_external_source(references)
        except (ResultContractError, ResultUnavailableError, PermissionError):
            return True

    def _cancel_awaited_calculations(self, job_ids):
        """Stop the calculations a run still waited on when it ended (from 1.0.381).

        A calculation belongs to its attempt, so once the attempt has ended nothing reads it: a
        later attempt runs its own. One that finished meanwhile is left as it is. A stop that
        fails is logged, and the run's outcome stands.
        """
        if not job_ids:
            return
        # The export runs' owner reaches the document stores; it is needed only here.
        from functions_tabular_generated_exports import CANCELED_BY_RUN_END, cancel_tabular_generated_output_run

        for job_id in job_ids:
            try:
                cancel_tabular_generated_output_run(self.record["user_id"], job_id, canceled_by=CANCELED_BY_RUN_END)
            except Exception as exc:
                _log_failure("A calculation of a finished run could not be stopped.", self.record, exc)

    def _settle_question(self, status):
        """Say on the person's question how this attempt of its turn ended.

        Every attempt ends here, whoever started it and whether or not anything is reading
        its frames, so the question's saved status follows its turn (from 0.261.552). A
        status that cannot be saved is logged and changes nothing else.
        """
        try:
            settle_planning_attempt(
                self.lease.message_container, self.record["conversation_id"],
                self.record.get("user_message_id"), self.record.get("turn_id"), status,
            )
        except Exception as exc:
            _log_failure(
                "A question's planning status could not be settled.", self.record, exc,
                stage=_AFTER_CLOSE_QUESTION_SETTLE,
            )

    def _turn_disposition(self, current, closed_fields):
        """Who acts next after this failed attempt, and the recovery its closing is written from.

        Decided on the record as this close saves it, released, by the decision the server that
        follows the attempt acts on once it is released (``continuation_decider``). The request
        corrects the saved fact if the server then does otherwise (from 1.0.190). A decision that
        cannot be made here is no decision.
        """
        from functions_orchestration_recovery import recovery_projection

        closed = {
            **current, **closed_fields, "execution_lease": None,
            "finalization_status": "saved", "message_saved": True,
        }
        recovery = recovery_projection(closed)
        decision = None
        if self.continuation_decider is not None:
            try:
                decision = self.continuation_decider(closed, recovery)
            except Exception as exc:
                _log_failure(
                    "The server's decision on following a failed attempt could not be read at its close.",
                    self.record, exc, stage="turn_disposition",
                )
        return turn_disposition(decision, recovery, closed_fields.get("failures")), recovery

    def _bind_field_requests(self):
        """Let the run raise the server's form before a step, if its plan states its person fields.

        Whether a person can answer is decided when the run first executes and kept on it: a run a
        workflow started has nobody, and a later continuation without a session still has its person.
        """
        if not states_person_fields(self.record["plan"]):
            return
        principal = self.context.agent_execution_identity
        can_ask = self.lease.read().get("field_requests_allowed")
        if type(can_ask) is not bool:
            can_ask = (
                getattr(principal, "supports_user_input", False) is True
                and not self.record.get("workflow_execution") and not self.record.get("workflow_replay")
            )
            self.lease.update({"field_requests_allowed": can_ask})
        self.context.field_requests = FieldRequests(
            read=self.lease.read, update=self.lease.update, user_id=self.record["user_id"],
            conversation_id=self.record["conversation_id"], run_id=self.record["id"], can_ask=can_ask,
            drafts=self._step_drafts, bridge=getattr(principal, "bridge", None),
        )

    def _step_drafts(self, step_ids):
        """The finished results a form concerns, as a reply with no answer would list them."""
        plan = self.record["plan"]
        return self._completed_results({}, {"steps": [step for step in plan["steps"] if step["step_id"] in step_ids]})

    def _completed_results(self, current, plan=None):
        """The finished steps a reply with no answer lists, each opened and checked (from 1.0.255)."""
        from functions_chat_content_checks import DisplayTextDecision, check_display_text

        def read(reference):
            # One read boundary for each result: one that cannot be read never hides the others.
            with self.services.results.read_operation():
                return self._read_gathered_value(reference)

        def check(text):
            try:
                return check_display_text(
                    "step_result", {"text": text}, user_id=self.record["user_id"], settings=self.settings,
                )
            except ScreeningError as exc:
                _log_failure("A completed result could not be checked.", self.record, exc, stage="completed_results")
                return DisplayTextDecision("withheld", "not_checked")

        def failed(exc):
            self._raise_delivery_infrastructure_failure(exc)
            _log_failure("A completed result could not be read.", self.record, exc, stage="completed_results")

        return list_completed_results(
            plan or self.record["plan"], self.context.task_results, read=read, check=check, failed=failed,
            saved=current.get("completed_results") or (),
        )

    def _record_completed_results(self, entries):
        """What a failed attempt's reply listed: counts by state, in the log and the turn's ledger."""
        counts = completed_result_counts(entries)
        if not counts:
            return
        log_event(
            "[ORCHESTRATION_EXECUTOR] Completed results were listed under a reply with no answer.",
            extra={
                **workflow_log_context(
                    run_id=self.record.get("id"), conversation_id=self.record.get("conversation_id"),
                    turn_id=self.record.get("turn_id"),
                ),
                "stage": "completed_results",
                **{f"results_{state}_count": count for state, count in counts.items()},
            },
        )
        if self._turn_ledger is not None:
            for state, count in counts.items():
                self._turn_ledger.append(
                    "attempt", "server", "observation", run_id=self.record.get("id"),
                    code=COMPLETED_RESULTS_LISTED, outcome=state, count=count,
                )

    def _open_actions(self, current, pending_results):
        """The kinds of card on this answer that have their own buttons, for the pass after it.

        Each card's own module says whether it has one now: a card that expired, or that the
        person already decided, has none.
        """
        kinds = set()
        capabilities = {step.get("capability_id") for step in current["plan"].get("steps") or []}
        requester = {
            "identity": {"user_id": self.record["user_id"], "roles": self.context.user_roles or []},
            "settings": self.settings,
        }
        # The three imports below stay inside the function: only a delivered answer whose plan made
        # such a card needs these modules, and they load the workflow and Microsoft 365 storage.
        if CAPABILITY_WORKFLOW_PROPOSE in capabilities:
            from functions_orchestration_workflow_proposals import KIND_REVISION, open_proposal_kinds

            kinds.update(
                OPEN_ACTION_WORKFLOW_CHANGE if kind == KIND_REVISION else OPEN_ACTION_WORKFLOW_PROPOSAL
                for kind in open_proposal_kinds(current, self._read_conversation(), **requester)
            )
        if CAPABILITY_WORKFLOW_HANDOFF in capabilities:
            from functions_orchestration_workflow_handoff_decisions import handoff_card_open

            if handoff_card_open(current, self._read_conversation(), **requester):
                kinds.add(OPEN_ACTION_WORKFLOW_HANDOFF)
        if current.get("m365_pending_action_ids"):
            from functions_msgraph_pending_actions import open_pending_action_ids

            if open_pending_action_ids(
                self.record["user_id"], self.record["conversation_id"], current["m365_pending_action_ids"],
            ):
                kinds.add(OPEN_ACTION_M365_APPROVAL)
        waits = {wait.get("kind") for wait in (pending_results or {}).values() if isinstance(wait, dict)}
        if KIND_QUESTION in waits:
            kinds.add(OPEN_ACTION_FORM)
        if KIND_CREDENTIALS in waits:
            kinds.add(OPEN_ACTION_SIGN_IN)
        return kinds

    def _follow_through(self, prepared, current, *, outputs, delivered, pending_results):
        """Follow-up questions and offered memory changes for an answer, made once per run.

        The same pass as normal chat (functions_turn_follow_through), given the work the plan
        did as well. It runs when the answer's text is first published, which is before the
        files of a run that still waits on them. The run's record is marked before the pass and
        keeps its result, so a later close of the same run asks no model again; publishing
        carries forward what the person decided since.

        A run a workflow started has no person's message and nobody reading it to decide: its
        request is the saved task with earlier tasks' output.
        """
        if self.record.get("workflow_execution") or self.record.get("workflow_replay"):
            return None
        if "follow_through" in current:
            return deepcopy(current["follow_through"])
        memory = getattr(self.context, "memory_context", None) if self.context is not None else None
        if self.answer_model is None or not isinstance(memory, dict) or not prepared:
            return None
        # Imported here, like the run step's modules: only a delivered answer needs them.
        from functions_settings import get_user_settings
        from functions_turn_follow_through import resolve_follow_through_options, run_turn_follow_through

        scope = memory.get("scope") if memory.get("status") not in {"disabled", "unavailable"} else None
        user_id = self.record["user_id"]
        try:
            user_settings = (get_user_settings(user_id) or {}).get("settings") or {}
        except Exception:
            user_settings = {}
        options = resolve_follow_through_options(
            self.settings, user_settings,
            private_conversation=(memory.get("audience") or {}).get("kind") == "personal",
            # A memory would carry what other people said into other chats.
            memory_scope_available=(
                isinstance(scope, dict) and bool(scope.get("id")) and not repeats_what_others_said(
                    self.record["conversation_id"], self.record["plan"], self.record.get("seeds"), self.context,
                    self._read_conversation_search,
                )
            ),
        )
        if not options.any:
            return None
        self.lease.update({"follow_through": None})
        plan = self.record.get("plan") or {}
        statuses = {
            step.get("step_id"): step.get("status")
            for step in current.get("execution_steps") or [] if isinstance(step, dict)
        }
        work = [f"Plan: {(plan.get('intent') or {}).get('summary') or ''}"]
        work.extend(
            f"- {step.get('title') or step.get('capability_id')}: {statuses.get(step.get('step_id')) or 'not run'}"
            for step in plan.get("steps") or [] if isinstance(step, dict) and step.get("enabled", True)
        )
        snapshot = getattr(self.context, "conversation_context", None)
        history = snapshot.get("messages") if isinstance(snapshot, dict) else snapshot
        files = [
            {
                "name": output["file_name"], "format": _output_format(output),
                "state": _output_file_state(output, delivered),
            }
            for output in outputs
        ]
        metadata, usage = run_turn_follow_through(
            self.answer_model.create_completion, self.answer_model.deployment,
            options=options, user_message=self.record.get("user_message") or "", answer=prepared,
            conversation_id=self.record["conversation_id"],
            scope_type=(scope or {}).get("type"), scope_id=(scope or {}).get("id"),
            recent_user_messages=[
                message.get("content") for message in history or []
                if isinstance(message, dict) and message.get("role") == "user"
                and isinstance(message.get("content"), str)
            ],
            work_summary="\n".join(work), files=files,
            open_actions=lambda: self._open_actions(current, pending_results),
            log_context={"execution_path": "orchestration", "run_id": self.record["id"]},
        )
        # Counted with the run's other calls outside its steps, under the answer model.
        self.prompt_token_usage = _usage(self.prompt_token_usage, usage)
        return metadata

    def _finalize(self, result, error, *, refreshes=0):
        # Recovery is an application-owned store dependency, not an import-time dependency.
        from functions_orchestration_recovery import public_execution_fields

        if refreshes > 2:
            raise HarnessExecutionError("message_not_saved")
        current = self.lease.read()
        if error is not None:
            self._raise_delivery_infrastructure_failure(error)
        result = result if type(result) is dict else {}
        failures = [safe_failure(value) for value in result.get("failures") or []]
        status = result.get("status", "failed")
        if status not in {"completed", "waiting", "failed", "cancelled"}:
            error = error or HarnessExecutionError("result_invalid")
        prepared, citations, reader = "", [], None
        evidence_status = None
        assets, charts, held, workflow_result_contexts = {}, {}, None, []
        m365_records, external_citations = [], []
        if error is None:
            try:
                with self.services.results.read_operation():
                    self._revalidate_context()
                    if result.get("final_response") and not current.get("cancellation_requested_at"):
                        reference = ResultRef.from_dict(result["final_response"])
                        reader = self.services.results.open_result(
                            reference, allow_partial=True, require_current_sources=True,
                        )
                        prepared = read_complete_input(reader)
                        if type(prepared) is not str:
                            raise HarnessExecutionError("result_invalid")
                        reader.recheck()
                        if self._delivery_only:
                            evidence_outcome = {}
                            citations = read_result_document_citations(self.context, reference, evidence_status_out=evidence_outcome)
                            evidence_status = evidence_outcome.get("value")
                        elif self.context is not None:
                            evidence_status = read_result_evidence_status(self.context, reference)
                    if not self._delivery_only:
                        citations = result.get("citations") or []
                    citations = self._validate_citations(citations, enrich_display=True)
                    if prepared:
                        # The answer is published only while every result it read is still the user's.
                        workflow_result_contexts = self._workflow_result_lineage(current)
                    if self.context is not None and not current.get("cancellation_requested_at"):
                        assets = generated_image_assets(self.context.task_results, self._read_image_asset)
                        charts = gathered_charts(self.record["plan"], self.context.task_results, self._read_gathered_value)
                        held = held_by_step(self.record["plan"], self.context.task_results, self._read_gathered_value)
                        m365_records = self._gathered_m365_records()
                        external_citations = self._gathered_external_citations(include_memory=bool(prepared))
            except Exception as exc:
                self._raise_delivery_infrastructure_failure(exc)
                _log_failure("Execution context could not be reauthorized.", self.record, exc)
                error, prepared, citations, assets, charts, workflow_result_contexts = exc, "", [], {}, {}, []
                m365_records, external_citations = [], []
                evidence_status = None
        if error is not None:
            failure = _failure(error)
            status = "cancelled" if failure["code"] == "user_cancelled" else "failed"
            # A delivery that is refreshed again states the same failure once (from
            # 0.261.546): one run's record held 99 copies of one failure.
            if failure not in failures:
                failures.append(failure)
            if failure["code"] == "workflow_result_changed" and self._waits_on_workflow_runs():
                self._withdraw_waited_run_files()
        if held is None and status != "waiting":
            # A run that was stopped or ended with an error may have made cards before it did.
            held = self._cards_of_an_ended_run()
        if status == "cancelled" or current.get("cancellation_requested_at") or current.get("status") == "cancelled":
            status, prepared, citations, assets, charts = "cancelled", "", [], {}, {}
            m365_records, external_citations = [], []
            if not any(value["code"] == "user_cancelled" for value in failures):
                failures.append(build_failure("user_cancelled"))
        # Generated images appear in the answer where its content placed them.
        prepared = project_generated_images(prepared, assets)
        # A chart a gather step drew from its exact rows appears even when no answer step placed it.
        prepared = show_gathered_charts(prepared, charts)

        outputs, artifacts = self._file_state()
        delivered = {artifact["output_id"] for artifact in artifacts}
        ready = bool(delivered)
        required_steps = {
            step["step_id"] for step in self.record["plan"]["steps"]
            if step.get("enabled", True) and not step.get("optional", False)
        }
        if not required_steps:
            required_steps = {
                step["step_id"] for step in self.record["plan"]["steps"] if step.get("enabled", True)
            }
        if status == "completed" and any(
            output["step_id"] in required_steps
            and _output_file_state(output, delivered) != FILE_READY
            for output in outputs
        ):
            status = "failed"
            failures.append(build_failure("result_unavailable"))
        statuses = {step.get("step_id"): step.get("status") for step in current.get("execution_steps") or []}
        # Deterministic, model-free: whether the answer shows each chart and diagram the user asked for.
        visual_states, redraw = (
            visual_delivery(
                self.record["plan"], statuses, prepared, charts,
                without_values={
                    step.get("step_id") for step in current.get("execution_steps") or []
                    if isinstance(step, dict) and step.get("charts_left_out")
                },
            )
            if error is None and status not in {"waiting", "cancelled"} else ([], [])
        )
        missing_visuals = [state for state in visual_states if state["state"] == "not_delivered"]
        if status == "completed" and any(
            state.get("reason") not in VISUAL_REASONS_OF_A_FINISHED_ANSWER for state in missing_visuals
        ):
            status = "failed"
            failures.append(build_failure("visual_not_delivered"))
        elif status == "completed" and missing_visuals:
            # The answer step finished and was told in place what it owed; the answer is
            # delivered with the app's note of what it does not show, and nothing runs again
            # (from 1.0.189). Before, the attempt failed and the same plan ran until the round
            # limit (run 23, NASA-09 t3: four attempts, 930 seconds).
            self._record_visuals_delivered_with_note(missing_visuals)
        # Deterministic, model-free: whether each email and invite the plan was to prepare for approval
        # is on a card (from 1.0.270). One that is not is said in a note; it never fails the turn.
        approval_states = (
            approval_delivery(
                self.record["plan"], statuses, held,
                {
                    step.get("step_id"): [
                        (entry["function"], entry["item"], not_made_text(entry))
                        for entry in step["person_fields_not_made"]
                    ]
                    for step in current.get("execution_steps") or []
                    if isinstance(step, dict) and step.get("person_fields_not_made")
                },
            )
            if held is not None and status != "waiting" else []
        )
        # The reason decides the outcome here; the saved and published states keep their shape.
        visual_states = [
            {name: value for name, value in state.items() if name != "reason"} for state in visual_states
        ]
        outcome = status if status in {"waiting", "cancelled", "completed"} else (
            "partial" if ready or prepared or result.get("outcome") == "partial" else "failed"
        )
        if status == "failed" and not failures:
            failures.append(build_failure("execution_interrupted"))
        content = [prepared] if prepared else []
        settled_steps = None
        files = _delivery_summary(outputs, artifacts)
        if files:
            content.append(files)
        if status not in {"waiting", "cancelled"}:
            # Deterministic, model-free: what the user asked for and did not receive.
            notes = delivery_notes(
                self.record["plan"], statuses,
                file_steps_with_outputs={output["step_id"] for output in outputs},
                visual_states=[*visual_states, *approval_states],
                file_outputs=outputs,
            )
            if notes:
                content.append(notes)
            # Deterministic, model-free: an answer held to gather again, delivered because the
            # attempts that gathered again ended without one (from 1.0.223).
            held_note = held_answer_note(self.record, prepared)
            if held_note:
                content.append(held_note)
            # Deterministic, model-free: records whose rows differ from what their plan declares
            # they enumerate, delivered as written (from 1.0.232).
            record_notes = records_enumeration_note(current.get("execution_steps"))
            if record_notes:
                content.append(record_notes)
            # Deterministic, model-free: each email or invite not sent or created for want of what
            # only a person gives, and why (from 1.0.268).
            not_made = not_made_note(current.get("execution_steps"))
            if not_made:
                content.append(not_made)
            # And each person one went without, because nobody gave the address.
            left_out = left_out_note(self.record["plan"], current.get("execution_steps"))
            if left_out:
                content.append(left_out)
            # And each remote agent step, whose effects nothing here could see (from 1.0.325).
            unchecked = unchecked_note(current.get("execution_steps"))
            if unchecked:
                content.append(unchecked)
            # Deterministic, model-free: the selected sources no step of the plan read. Said
            # only with an answer, which is what did not use them.
            unused_sources = source_coverage_note(self.record["plan"]) if prepared else ""
            if unused_sources:
                content.append(unused_sources)
            # Deterministic, model-free: what the answer's own check left unmet in an answer
            # that was delivered anyway.
            reports = [
                step.get("task_completeness") for step in current.get("execution_steps") or []
                if isinstance(step, dict)
            ]
            if prepared:
                # What a check waited for is a later step's, settled now that the steps have run
                # (from 1.0.147): the notes below are built from the settled reports. Only a
                # reply that carries the answer settles them, so an answer held to gather again
                # keeps its check as it was made.
                settled_steps, reports, settled_counts = settle_answer_checks(
                    current.get("execution_steps"), outputs, delivered,
                )
                if settled_steps is not None:
                    log_event(
                        "[ORCHESTRATION_EXECUTOR] Answer check settled against the files the run produced.",
                        level=logging.WARNING if settled_counts[SETTLED_NOT_MADE] else logging.INFO,
                        extra={
                            **workflow_log_context(
                                run_id=self.record["id"], conversation_id=self.record.get("conversation_id"),
                                turn_id=self.record.get("turn_id"),
                            ),
                            "stage": "task_completeness",
                            "awaited_made_count": settled_counts[SETTLED_MADE],
                            "awaited_not_made_count": settled_counts[SETTLED_NOT_MADE],
                            "file_output_count": len(outputs),
                        },
                    )
            # What the check could not confirm, that it did not finish, and what only the person can
            # give: the notes a saved workflow's reply has too (functions_answer_delivery). No form
            # follows a run, so the last of them is how the person is asked.
            if prepared:
                content.extend(answer_check_notes(
                    without_absence_notes(reports) if self.record.get("workflow_execution") else reports
                ))
                # Deterministic, model-free: what was searched and found nothing, what was not
                # checked and why, and the dates the sources state (from 1.0.414). A saved
                # workflow's task gives them with its own notes, never in its output.
                coverage_lines = "" if self.record.get("workflow_execution") else answer_coverage_note(
                    self.record["plan"], current.get("execution_steps"),
                )
                if coverage_lines:
                    content.append(coverage_lines)
        # Only a reply that carries the composed answer names the results it read; any other reply
        # keeps just the fixed lines about results that were not read. The same flag tells a waited
        # run step's note whether its result reached this answer, so "used in this answer" is never
        # said when the reply itself was not written from the plan's steps.
        workflow_result_reads = error is None and bool(prepared)
        # Imported here, like every caller of the run step's module. Deterministic, model-free:
        # the saved workflows the plan started, even when it stopped, failed or waits afterwards.
        from functions_orchestration_workflow_runs import ended_workflow_runs, workflow_run_note

        workflow_runs = workflow_run_note(
            self.record["plan"], current.get("execution_steps") or [], stopped=status == "cancelled",
            composed=workflow_result_reads,
            ended=ended_workflow_runs(self.record["user_id"], current.get("execution_steps") or []),
        )
        if workflow_runs:
            content.append(workflow_runs)
        if self._mentions_workflow_handoff():
            # Imported here, like the run step's module. Deterministic, model-free: the hand-off the
            # plan prepared or left out, at every status, as its card says. Its note also keeps a
            # hand-off-only plan from the "content is prepared" fallback.
            from functions_orchestration_workflow_handoffs import workflow_handoff_note

            workflow_handoff = workflow_handoff_note(self.record["plan"], current.get("execution_steps") or [])
            if workflow_handoff:
                content.append(workflow_handoff)
        answer_qualified = (
            outcome == "partial" and bool(prepared)
            and reader is not None
            and all(
                output.get("state") == "completed" and output.get("available") is not False
                for output in outputs
            )
            and qualified_calculation_answer_ready(
                self.record["plan"], reader.reference, current.get("execution_steps") or [],
            )
        )
        if (
            (self._reads_workflow_results() or self.record["plan"].get("workflow_results_notes"))
            and (status not in {"waiting", "cancelled"} or workflow_result_reads)
        ):
            from functions_orchestration_workflow_results import workflow_results_note

            workflow_results = workflow_results_note(
                self.record["plan"], current.get("execution_steps") or [],
                time_zone=self._workflow_results_time_zone(), reads=workflow_result_reads,
            )
            if workflow_results:
                content.append(workflow_results)
        # Validation may fail before checkpoint restoration populates this context.
        has_execution_state = self.context is not None and "task_results" in result
        # The fields this close saves that say how the attempt ended. Who acts next after a
        # failed attempt is decided on the record as they leave it (from 1.0.190).
        closed_fields = {
            "status": status, "outcome": outcome,
            "failure": failures[0] if failures else None, "failures": failures,
            "error": failures[0]["message"] if failures else None,
            "completed_at": None if status == "waiting" else _now_iso(),
            "execution_deadline_at": current.get("execution_deadline_at"),
            "pending_results": deepcopy(
                self.context.pending_results if has_execution_state else current.get("pending_results") or {},
            ),
            "task_results": (
                {name: task.to_dict() for name, task in self.context.task_results.items()}
                if has_execution_state else deepcopy(current.get("task_results") or {})
            ),
            "outputs": outputs, "artifacts": artifacts,
            # Whether the answer shows each chart and diagram the user asked for, and whether each
            # email and invite for approval is on a card; and the steps a retry runs again to make a
            # chart or diagram it does not show.
            "deliverable_states": [
                *visual_states,
                *({name: value for name, value in state.items() if name != "noted"} for state in approval_states),
            ],
            "redraw_step_ids": redraw,
            "answer_qualified": answer_qualified,
            # The steps' records keep each answer check as it stands once the steps have run.
            **({"execution_steps": settled_steps} if settled_steps is not None else {}),
        }
        # Only a reply that states why its attempt failed carries a closing, so only such a
        # reply carries the fact it is written from.
        disposition, closing_recovery = (
            self._turn_disposition(current, closed_fields) if status == "failed" and not answer_qualified
            else (None, None)
        )
        # What finished, when the turn ends here with no answer (from 1.0.255). An attempt the
        # server follows lists nothing: the next one may still answer.
        completed_results = (
            self._completed_results(current)
            if disposition and disposition != TURN_SERVER_CONTINUES and reader is None
            and error is None and has_execution_state else []
        )
        completed_note = completed_results_note(
            completed_results, unfinished_step_titles(self.record["plan"], current.get("execution_steps")),
        )
        if status == "waiting":
            content.append(build_failure("result_not_ready")["message"])
        elif status in {"failed", "cancelled"} and not answer_qualified:
            # A model limit that ended the turn: the administrator's message is part of the reply,
            # as it is in chat (from 1.0.291). An attempt the server continues may still answer.
            limit_message = build_rate_limit_message(self.settings) if (
                status == "failed" and disposition != TURN_SERVER_CONTINUES
                and any(failure.get("code") in LIMIT_CODES for failure in failures)
            ) else None
            explanation = failure_explanation(
                failures, partial=outcome == "partial", cancelled=status == "cancelled", answered=bool(prepared),
                disposition=disposition, recovery=closing_recovery,
            )
            if prepared or status == "cancelled":
                # A stopped run says so after what it had already done, as before.
                if completed_note:
                    content.append(completed_note)
                content.append(explanation)
                if limit_message:
                    content.append(limit_message)
            else:
                # A failed reply with no answer opens by saying so, then states what was not
                # delivered, then why (from 0.261.549). It used to open with the delivery
                # notes and state the outcome below them.
                heading, _, causes = explanation.partition("\n\n")
                content.insert(0, heading)
                if completed_note:
                    content.insert(1, completed_note)
                if limit_message:
                    content.append(limit_message)
                if causes:
                    content.append(causes)
        elif not content:
            # A plan saved before every gather step needed a reader can gather without answering.
            content.append(
                UNREAD_GATHER_MESSAGE if unread_gather_steps(self.record["plan"])
                else "The requested content is prepared. No downloadable files were created."
            )
        answer = "\n\n".join(content)
        # Durable orchestration replies use chat's output checkpoint before persistence.
        from functions_chat_content_checks import (
            CHECK_METADATA, attach_chat_check, check_chat_content, retract_message_content,
            strip_private_chat_checks,
        )
        from functions_m365_citations import finalize_m365_citations

        output_check = check_chat_content(
            answer, "chat_output", user_id=self.record["user_id"], settings=self.settings,
        )
        if output_check.blocked:
            answer, citations, m365_records, external_citations = output_check.notice, [], [], []
            completed_results = []
        # An attempt the server follows is not the turn's answer yet, so the attempt that answers
        # makes these. Before the usage below, which counts the pass.
        follow_through = (
            self._follow_through(
                prepared, current, outputs=outputs, delivered=delivered,
                pending_results=closed_fields["pending_results"],
            )
            if error is None and prepared and status != "cancelled" and not output_check.blocked
            and disposition != TURN_SERVER_CONTINUES
            else None
        )
        # Every Microsoft 365 item the steps read, marked with whether the published answer cites it.
        m365_citations = finalize_m365_citations(m365_records, answer, data_user_id=self.record["user_id"])
        if self._delivery_only:
            if "harness_step_token_usage" in self.record:
                combined_usage = _usage(self.prompt_token_usage, self.record["harness_step_token_usage"])
            elif not self.record.get("execution_binding"):
                combined_usage = _usage(self.prompt_token_usage)
            else:
                combined_usage = _usage(self.record.get("token_usage"))
        else:
            combined_usage = _usage(
                self.prompt_token_usage,
                result.get("token_usage", self.context.token_usage if self.context is not None else {}),
            )
        reasoning = self._reasoning()
        model_metadata = (
            self.answer_model.metadata() if self.answer_model is not None
            else deepcopy(self._saved_model_metadata)
        )
        message_id = orchestration_answer_message_id(self.record["id"])
        timestamp = current.get("assistant_message_created_at") or _now_iso()
        updates = {
            **closed_fields, "message": answer, "citations": deepcopy(citations),
            "token_usage": combined_usage,
            "harness_prompt_token_usage": _usage(self.prompt_token_usage),
            "reasoning_adjustments": reasoning["reasoning_adjustments"],
            "assistant_message_created_at": timestamp,
            "message_saved": False, "finalization_status": "pending",
            # Kept with the run, so publishing this answer again never makes them again.
            **({"follow_through": deepcopy(follow_through)} if follow_through else {}),
            # Who acts next after a failed attempt; the reply's closing is written from it.
            **({"turn_disposition": disposition} if disposition else {}),
            # A later close of the same run replaces what an earlier one listed.
            **(
                {"completed_results": completed_results}
                if completed_results or current.get("completed_results") else {}
            ),
        }
        if status == "waiting" and any(
            wait.get("kind") in RUN_PERSON_WAIT_KINDS for wait in updates["pending_results"].values()
        ):
            updates["credential_wait_started_at"] = current.get("credential_wait_started_at") or _now_iso()
        if not self._delivery_only:
            updates["harness_step_token_usage"] = _usage(
                result.get("token_usage", self.context.token_usage if self.context is not None else {}),
            )
        if status == "waiting":
            # Read by the scheduler, which has no session and leaves such a run to a signed-in
            # continuation, and by the request that continues it.
            paused = {**current, **closed_fields}
            updates["continuation_requires_session"] = self._continuation_requires_session(
                current, has_execution_state,
            ) or session_needed_after_forms(paused)
            # When the scheduler can next do something for it: the form's end (from 1.0.268), or, for
            # a run only the person or its session can move, its deadline (from 1.0.324). Written at
            # every pause, so a moment from an earlier pause never outlives it.
            not_before = scheduler_not_before(
                {**paused, "credential_wait_started_at": updates.get("credential_wait_started_at")},
                updates["continuation_requires_session"],
            )
            if not_before is not None or current.get("scheduler_not_before") is not None:
                updates["scheduler_not_before"] = not_before
        if output_check.blocked:
            # The executor's provisional summary cannot retain text the checkpoint removed.
            updates["summary"] = answer
        waited = awaited_calculations({
            "pending_results": {**(current.get("pending_results") or {}), **updates["pending_results"]},
        })
        current = self.lease.update(updates)
        if status != "waiting":
            close_run_forms(current)
            self._cancel_awaited_calculations(waited)
        public = public_execution_fields({
            **current, "execution_lease": None, "finalization_status": "saved",
            "assistant_message_id": message_id, "message_saved": True,
        })
        summary = summarize_plan(self.record["plan"])
        summary.update(status=status, capabilities_used=list(result.get("capabilities_used") or []))
        # The answer owns the list of image messages it shows. Images are never re-linked:
        # a retry lists the images it reused from an earlier attempt, and that attempt's
        # answer keeps showing them too.
        generated_images = [
            {"visual_id": asset_id, "message_id": asset["message_id"]}
            for asset_id, asset in assets.items()
        ]
        metadata = {
            "orchestration": {
                "run_id": self.record["id"], "turn_id": self.record.get("turn_id"),
                "plan_summary": summary, **public, "status": status, "outputs": outputs,
                # A held answer's attempt follows one that may have no reply. Its reply names the one
                # a reader still has, which it takes the place of (from 1.0.413).
                **({"retry_of_run_id": current["replaces_run_id"]} if current.get("replaces_run_id") else {}),
                **({"generated_images": generated_images} if generated_images else {}),
                **({"turn_disposition": disposition} if disposition else {}),
            },
            "token_usage": combined_usage, **reasoning,
            # Follow-up questions and memory changes (functions_turn_follow_through).
            **({"follow_through": follow_through} if follow_through else {}),
            **({"evidence_status": evidence_status} if evidence_status and prepared and not output_check.blocked else {}),
            # The lineage the answer's stored workflow results need, so every later read masks it.
            **(
                {"workflow_result_contexts": deepcopy(workflow_result_contexts)}
                if workflow_result_reads and workflow_result_contexts else {}
            ),
        }
        if error is None and not output_check.blocked and any(
            step.get("saved_analyses") for step in current.get("execution_steps") or []
        ):
            # Native storage/readers are resolved only after retained execution state exists.
            from functions_saved_analysis import orchestration_analysis_descriptors

            metadata["saved_analyses"] = orchestration_analysis_descriptors(
                current, user_id=self.record["user_id"], message_id=message_id,
                load_result=self.services.results.store.load_orchestration,
            )
        if current.get("m365_pending_action_ids"):
            metadata["m365_pending_action_ids"] = list(current["m365_pending_action_ids"])
        thread = self._regeneration_thread()
        if thread:
            metadata["thread_info"] = thread
        # Steps can run on different models, so the run's total is also kept per model.
        usage_rows = summarize_plan_usage_by_model(
            self.record.get("plan"), current.get("execution_steps") or [], combined_usage, model_metadata,
        )
        if usage_rows:
            metadata["usage_by_model"] = public_usage_by_model(usage_rows)
        # A plan's token counts are summed over many requests, so the context ring reads the
        # size of the one request that wrote the answer instead. The answer step's record keeps
        # it, so it is there when the step ran under its own model binding and when this
        # attempt used the step's saved result (from 1.0.334).
        context_fill = reply_context_fill(
            self.record.get("plan"), current.get("execution_steps") or [],
            self.record.get("answer_context_fills"),
        )
        if context_fill:
            metadata["context_fill"] = context_fill
        documents, web, tools = _partition_citations([*citations, *external_citations])
        document = {
            "id": message_id, "conversation_id": self.record["conversation_id"],
            "role": "assistant", "content": answer, "timestamp": timestamp,
            "metadata": metadata, **model_metadata, **reasoning,
            "hybrid_citations": documents, "web_search_citations": web, "agent_citations": tools,
            "generated_artifacts": artifacts,
            "augmented": bool(documents or web or tools or m365_citations),
            **({"m365_citations": m365_citations} if m365_citations else {}),
        }
        if prepared:
            document = mark_answer(
                document, self.record["plan"], self.record.get("seeds"), self.context, self._read_conversation_search,
            )
        if output_check.status != "not_required":
            document = (
                retract_message_content(document, output_check) if output_check.blocked
                else attach_chat_check(document, output_check)
            )
        latest = self.lease.read()
        if latest.get("cancellation_requested_at") and status != "cancelled":
            return self._finalize(result, error, refreshes=refreshes + 1)
        try:
            # The lease reauthorizes ownership even when bootstrap failed before
            # initialization. Such failures publish no prepared content or sources.
            if self._bootstrap is not None:
                self._read_conversation()
            if error is None:
                self._revalidate_context()
                if reader is not None:
                    reader.recheck()
                self._validate_citations(citations)
                if workflow_result_reads and self._workflow_result_lineage(latest) != workflow_result_contexts:
                    raise HarnessExecutionError("workflow_result_changed")
            latest_outputs, latest_artifacts = self._file_state()
        except Exception as exc:
            self._raise_delivery_infrastructure_failure(exc)
            if error is not None:
                raise
            return self._finalize(result, exc, refreshes=refreshes + 1)
        if latest_outputs != outputs or latest_artifacts != artifacts:
            return self._finalize(result, error, refreshes=refreshes + 1)
        publication = self.lease.publish_message(document)
        published_at = time.monotonic()
        confirmation = {
            "read_kind": "answer_after_publish", "publication": publication, "published_at": published_at,
            "finalize_attempt": refreshes + 1,
        }
        try:
            saved = self.lease.message_container.read_item(
                item=message_id, partition_key=self.record["conversation_id"],
            )
        except Exception as exc:
            _log_answer_not_confirmed(
                self.record, **confirmation, error=exc,
                read_outcome="not_found" if isinstance(exc, CosmosResourceNotFoundError) else "failed",
            )
            raise
        if not publication_documents_match(
            document, {key: value for key, value in saved.items() if not key.startswith("_")},
        ):
            _log_answer_not_confirmed(self.record, **confirmation, read_outcome="different")
            raise HarnessExecutionError("message_not_saved")
        # Publication preserves an administrator's earlier retraction of this reply.
        blocked = document.get("role") == "safety"
        if blocked:
            answer, documents, web, tools = document["content"], [], [], []
            m365_citations = []
        checked = CHECK_METADATA in (document.get("metadata") or {})
        saved_record = self.lease.update({
            "assistant_message_id": message_id, "message_saved": True, "finalization_status": "saved",
            "chat_content_checked_output": checked, "chat_content_output_pending": False,
        })
        if checked:
            try:
                from functions_chat_content_review import record_chat_content_incident

                record_chat_content_incident(document, self.record["user_id"])
            except Exception as exc:
                _log_failure("A chat content incident could not be recorded.", self.record, exc)
        if self._bootstrap is not None:
            # The answer is published and the record says saved (from 1.0.28). An error in one
            # of these steps is logged with its type and stage, the next step still runs, and
            # what the client is told stays the saved outcome. Before, an error that escaped a
            # step reached _finish, which saved the run as failed and told the client its
            # message was not saved.
            try:
                self._touch_conversation(documents, document)
            except Exception as exc:
                _log_failure(
                    "The saved conversation index could not be refreshed.", self.record, exc,
                    stage=_AFTER_PUBLISH_CONVERSATION_TOUCH,
                )
            try:
                self._mirror_to_shared_thread(saved)
            except Exception as exc:
                _log_failure(
                    "A published answer could not be mirrored to its shared conversation.",
                    self.record, exc, stage=_AFTER_PUBLISH_SHARED_THREAD_MIRROR,
                )
            try:
                # The run's document use was recorded when its plan ended, before this answer existed.
                from functions_case_records import keep_turn

                keep_turn(self.record["conversation_id"], used_workspace=True)
            except Exception as exc:
                _log_failure(
                    "A published answer could not be kept for its case.", self.record, exc,
                    stage=_AFTER_PUBLISH_CASE_RECORD,
                )
            try:
                # Usage reporting counts plans like any other reply, once per run and model.
                log_plan_token_usage(self.record, usage_rows, status=status, message_id=message_id)
            except Exception as exc:
                _log_failure(
                    "A saved run's token usage could not be reported.", self.record, exc,
                    stage=_AFTER_PUBLISH_USAGE_REPORT,
                )
        # What the client is told is built from the record as the close saves it, before the
        # close (from 1.0.9, item 34). Once the run is closed, nothing changes it: an error
        # after the close is logged with its type and stage. On 0.261.490 an error after the
        # close told the client that runs their saved records called completed had failed.
        public = public_execution_fields({**saved_record, "execution_lease": None})
        frame = build_run_done_event(
            self.record["conversation_id"], message_id=message_id, run_id=self.record["id"],
            turn_id=self.record.get("turn_id"), full_content=answer, citations=documents,
            web_citations=web, agent_citations=tools, artifacts=[] if blocked else artifacts,
            outputs=[] if blocked else outputs,
            plan_summary=summary, status=status, outcome=outcome,
            attempt_index=public["attempt_index"], retry_of_run_id=public["retry_of_run_id"],
            failure=updates["failure"], failures=failures, recovery=public["recovery"],
            message_saved=True, finalization_status=public.get("finalization_status"),
            generated_images=[] if blocked else generated_images,
            m365_citations=m365_citations,
            **model_metadata, **reasoning,
        )
        payload = json.loads(frame.partition("data:")[2].strip())
        payload.update({
            "metadata": document.get("metadata") or {}, "role": document["role"],
            "replace_content": True, "blocked": blocked,
            **{name: document[name] for name in (CASE_CITATIONS, OWN_CHAT_CITATIONS) if document.get(name)},
            # The saved record holds the run's outgoing actions as the close keeps them.
            **self._pending_action_payload(saved_record),
            # For the page's token allowance display (from 1.0.291). When it resets is not kept
            # with a step's failure.
            **({"token_quota": {
                "retry_after_seconds": None, "message": build_rate_limit_message(self.settings),
            }} if status == "failed" and any(
                failure.get("code") == TOKEN_QUOTA_CODE for failure in failures
            ) else {}),
        })
        frames = [build_content_event(answer), serialize_sse(strip_private_chat_checks(payload))]
        # The attempt's end goes into the turn's ledger before its lease is released, so whoever
        # sees the run released also sees how it ended there (from 1.0.167).
        self._record_completed_results([] if blocked else saved_record.get("completed_results") or [])
        self._record_attempt_ended(result, saved_record)
        finalized = self.lease.close(release=True)
        self._released = True
        self._final_record = finalized
        root_failure = next(
            (failure for failure in failures if failure.get("code") != "dependency_unavailable"),
            failures[0] if failures else None,
        )
        try:
            log_chat_execution_outcome(
                execution_path="orchestration", status=status, outcome=outcome,
                conversation_id=self.record["conversation_id"], run_id=self.record["id"],
                turn_id=self.record.get("turn_id"), failure=root_failure,
                application_version=getattr(getattr(self._bootstrap, "config", None), "VERSION", None),
                attempt_index=finalized.get("attempt_index"), message_saved=True,
            )
        except Exception as exc:
            _log_failure(
                "A closed run's outcome could not be logged.", self.record, exc, stage=_AFTER_CLOSE_OUTCOME_LOG,
            )
        self._settle_question(status)
        return frames

    def _finish(self, result, error):
        try:
            self._frames = self._finalize(result, error)
        except Exception as exc:
            self._raise_delivery_infrastructure_failure(exc)
            _log_failure("Headless message publication was not confirmed.", self.record, exc)
            failure = build_failure("message_not_saved")
            self._final_record = None
            try:
                self._final_record = self.lease.update({
                    "status": "failed", "outcome": "failed", "failure": failure,
                    "failures": [failure], "error": failure["message"],
                    "completed_at": _now_iso(), "message_saved": False,
                    "finalization_status": "failed", "recovery_blocked_code": "message_not_saved",
                })
            except Exception as persistence_error:
                _log_failure("Publication failure could not be recorded.", self.record, persistence_error)
            if self._final_record is not None:
                log_chat_execution_outcome(
                    execution_path="orchestration", status="failed", outcome="failed",
                    conversation_id=self.record["conversation_id"], run_id=self.record["id"],
                    turn_id=self.record.get("turn_id"), failure=failure,
                    application_version=getattr(getattr(self._bootstrap, "config", None), "VERSION", None),
                    attempt_index=self.record.get("attempt_index"), message_saved=False,
                )
                self._settle_question("failed")
            self._frames = [
                build_error_event(failure["message"], self.record["conversation_id"]),
                build_run_done_event(
                    self.record["conversation_id"], run_id=self.record["id"],
                    turn_id=self.record.get("turn_id"), status="failed", outcome="failed",
                    attempt_index=self.record.get("attempt_index") or 1,
                    retry_of_run_id=self.record.get("retry_of_run_id"),
                    failure=failure, failures=[failure], message_saved=False,
                    finalization_status="failed", outputs=[],
                ),
            ]
            terminal = json.loads(self._frames[-1].partition("data:")[2].strip())
            terminal.update(self._pending_action_payload())
            self._frames[-1] = serialize_sse(terminal)
        if self.record.get("requires_fresh_review"):
            status = (self._final_record or {}).get("status") or "failed"
            state = {"completed": "completed", "failed": "failed", "cancelled": "interrupted"}.get(status)
            if state:
                # The attempt store is application-owned and must remain deferred until execution.
                from functions_chat_retry import set_retry_attempt_state

                try:
                    set_retry_attempt_state(
                        self.lease.message_container, self.record["conversation_id"],
                        self.record.get("user_message_id"), state,
                        error=(self._final_record or {}).get("error") if state != "completed" else None,
                        run_id=self.record["id"],
                    )
                except Exception as exc:
                    # The run is closed and its frames are built: what the client is told
                    # stays the saved outcome (from 1.0.9, item 34).
                    _log_failure(
                        "A retried question's attempt state could not be saved.", self.record, exc,
                        stage=_AFTER_CLOSE_RETRY_STATE,
                    )
        return list(self._frames)

    def credential_continuation_status(self, item):
        """Project the selected step from our acknowledged durable finalization."""
        record = self._final_record
        continuation = item.get("continuation") or {}
        if record is None or (
            record.get("id") != continuation.get("run_id")
            or record.get("id") != self.record["id"]
            or record.get("user_id") != item.get("user_id")
            or record.get("conversation_id") != item.get("conversation_id")
        ):
            raise HarnessExecutionError("result_not_ready")
        step = next(
            (row for row in record.get("execution_steps") or []
             if row["step_id"] == continuation.get("step_id")),
            None,
        )
        if step is not None:
            if step["status"] in {"completed", "partial"}:
                return "completed"
            if step["status"] in {"failed", "cancelled"}:
                return "failed"
            wait = step.get("wait") or {}
            if step["status"] == "waiting" and wait.get("kind") in RUN_PERSON_WAIT_KINDS and (
                wait.get("request_id") and wait["request_id"] != item["id"]
            ):
                return "superseded"
        if record.get("status") in {"failed", "cancelled"}:
            return "failed"
        raise HarnessExecutionError("result_not_ready")

    def _preparation_error(self, error):
        _log_failure(
            "Headless execution preparation failed.", self.record, error,
            stage=self._preparation_stage,
        )
        try:
            # A partially bound context has not restored durable producer state.
            self.context = None
            frames = self._finish(
                {"token_usage": self.record.get("harness_step_token_usage") or {}}, error,
            )
            return HarnessExecutionError(
                _failure(error)["code"], final_frames=frames,
                durable_status=(self._final_record or {}).get("status"),
                rule=getattr(error, "validation_rule", None),
                stage=getattr(error, "stage", None),
                producer_capability_id=getattr(error, "producer_capability_id", None),
            )
        finally:
            self.close()

    @strict_source_authority()
    def execute(self, emit=None):
        """Emit progress only, returning final frames once publication is resolved."""
        if not self._execution_lock.acquire(blocking=False):
            raise HarnessExecutionError("ownership_lost")
        try:
            if self._frames is not None:
                return list(self._frames)
            if self._closed or self.context is None:
                raise HarnessExecutionError("ownership_lost")
            self._emit = emit
            checkpoint_factory = self.checkpoint_factory
            if checkpoint_factory is None:
                # Recovery requires the initialized application containers.
                from functions_orchestration_recovery import ExecutionCheckpoints

                checkpoint_factory = ExecutionCheckpoints

            def create_checkpoints(context):
                checkpoints = checkpoint_factory(self.record, context, self.settings, self.lease)
                if checkpoints is None:
                    raise HarnessExecutionError("checkpoint_unavailable")
                return checkpoints

            result, error = None, None
            # This attempt in the turn's ledger: its start, every step, and how it ended.
            turn_ledger = self._open_turn_ledger()
            self.context.turn_ledger = turn_ledger
            self._turn_ledger = turn_ledger
            # Which approval it runs under: its own, or for an attempt the server started
            # itself, the one a person gave an earlier attempt (from 1.0.50).
            turn_ledger.append(
                "attempt", "server", "started", run_id=self.record["id"],
                attempt=self.record.get("attempt_index") or 1,
                follows_run_id=self.record.get("retry_of_run_id"),
                approval_mode=(self.record.get("approval") or {}).get("mode"),
                approval_run_id=approval_run_id(self.record),
            )
            try:
                with ledger_scope(turn_ledger, run_id=self.record["id"]):
                    self._validate_capabilities()
                    if self.record.get("execution_binding"):
                        # Before the plan is validated against what is offered now: a removed
                        # agent or action ends the run by that name (from 1.0.423). Imported here
                        # because recovery needs the initialized application containers.
                        from functions_orchestration_recovery import checked_run_binding

                        checked_run_binding(
                            self.record, self.context, self.record["plan"], self.settings,
                            stage="execution_binding",
                        )
                    self._mark_output_check_pending()
                    self._bind_field_requests()
                    adjustments = self._reasoning()["reasoning_adjustments"]
                    if adjustments:
                        self._send(build_reasoning_adjustment_event(adjustments))
                    result = execute_plan(
                        self.record["plan"], self.context, settings=self.settings,
                        user_id=self.record["user_id"], emit=self._progress,
                        cancel_requested=self.lease.cancel_requested, persist=self._persist,
                        checkpoints=create_checkpoints,
                    )
                    assert_current_request_sources_available(self.record["user_id"])
            except Exception as exc:
                error = exc
                _log_failure("Headless execution did not complete.", self.record, exc)
            try:
                return self._finish(result, error)
            finally:
                # Recorded already if the close released the lease; otherwise the lease is
                # released after this, by close().
                self._record_attempt_ended(result)
        finally:
            self.close()
            self._execution_lock.release()

    def _record_visuals_delivered_with_note(self, states):
        """A chart or diagram a finished answer step did not show, delivered with the note (1.0.189).

        One WARNING record and one turn-ledger observation per attempt, with the deliverable
        count and the closed reasons; the note itself is the reply's ``delivery_notes``.
        """
        reasons = sorted({state.get("reason") for state in states if isinstance(state.get("reason"), str)})
        log_event(
            "[ORCHESTRATION_EXECUTOR] A requested visual was delivered as a note.",
            level=logging.WARNING,
            extra={
                **workflow_log_context(
                    run_id=self.record.get("id"), conversation_id=self.record.get("conversation_id"),
                    turn_id=self.record.get("turn_id"),
                ),
                "stage": "visual_delivery", "visual_count": len(states), "visual_reasons": ",".join(reasons),
            },
        )
        if self._turn_ledger is not None:
            self._turn_ledger.append(
                "attempt", "server", "observation", run_id=self.record.get("id"),
                code="visual_not_delivered", outcome="delivered_with_note", count=len(states),
            )

    def _open_turn_ledger(self):
        """The ledger of the turn this attempt belongs to. It is saved only while its setting is on."""
        return open_turn_ledger(
            self.settings,
            getattr(getattr(self._bootstrap, "config", None), "cosmos_orchestration_runs_container", None),
            self.record.get("conversation_id"), self.record.get("user_id"), self.record.get("turn_id"),
        )

    def _record_attempt_ended(self, result, saved=None):
        """How this attempt ended, as saved: its status and the failure it closed with.

        Recorded once, before the attempt's lease is released (from 1.0.167). Until then the
        close released the lease first, and a reader who saw the run finished could read the
        turn's ledger without this attempt's end. ``saved`` is the run as the close saved it;
        otherwise the record ``_finish`` saved.
        """
        turn_ledger = self._turn_ledger
        if turn_ledger is None or self._attempt_end_recorded:
            return
        self._attempt_end_recorded = True
        if type(saved) is not dict:
            saved = self._final_record if type(self._final_record) is dict else {}
        outcome = saved if saved.get("status") else result if type(result) is dict else {}
        failure = outcome.get("failure") if type(outcome.get("failure")) is dict else {}
        turn_ledger.append(
            "attempt", "server", "ended", run_id=self.record["id"],
            attempt=self.record.get("attempt_index") or 1,
            outcome=outcome.get("status") or "failed", code=failure.get("code"),
            rule=failure.get("calculation_cause"), step_id=failure.get("step_id"),
            capability_id=failure.get("capability_id"),
        )

    def _mark_output_check_pending(self):
        """Keep run files private until a check-before-display reply is published."""
        from functions_chat_content_checks import enabled_chat_scanners

        if (
            self.settings.get("chat_content_output_mode") == "check_before_display"
            and enabled_chat_scanners(self.settings, "chat_output")
        ):
            self.lease.update({"chat_content_output_pending": True})

    def close(self):
        """Idempotently close model clients and stop/release only our own heartbeat."""
        if self._closed:
            return
        self._closed = True
        seen = set()
        for model in (self.research_model, self.answer_model):
            if model is not None and id(model) not in seen:
                seen.add(id(model))
                try:
                    model.close()
                except Exception as exc:
                    _log_failure("An execution model could not be closed.", self.record, exc)
        try:
            self.lease.close(release=not self._released)
            self._released = True
        except Exception as exc:
            _log_failure("An execution lease could not be released.", self.record, exc)


def _claimed_harness_execution(record, lease, *, delivery_only=False, checkpoint_factory=None):
    if type(record) is not dict or is_legacy_plan(record.get("plan")):
        # A plan from the removed legacy contract is never executed or published.
        error = HarnessExecutionError(LEGACY_PLAN_CODE if type(record) is dict else "context_unavailable")
        _log_failure("Execution claim could not be admitted.", record, error, stage="claim_validation")
        raise error
    try:
        plan_contract_version(record["plan"])
    except PlanValidationError as exc:
        raise HarnessExecutionError("context_unavailable") from exc
    if lease is None:
        raise HarnessExecutionError("ownership_lost")
    # The concrete lease imports the application-owned run store. It is not a
    # duck-typed token source, and no replacement guard may be minted here.
    from functions_orchestration_recovery import ExecutionLease

    if (
        not isinstance(lease, ExecutionLease)
        or any(
            getattr(lease, lease_key) != record.get(record_key)
            for lease_key, record_key in (
                ("run_id", "id"), ("user_id", "user_id"), ("conversation_id", "conversation_id"),
            )
        )
    ):
        raise HarnessExecutionError("ownership_lost")
    execution = HarnessExecution(record, lease)
    execution._delivery_only = delivery_only
    execution.checkpoint_factory = checkpoint_factory
    accepted = False
    try:
        current = lease.read()
        if (
            any(current.get(key) != record.get(key) for key in ("id", "user_id", "conversation_id", "plan"))
            or current.get("attempt_index", 1) != record.get("attempt_index", 1)
            or lease.stopped.is_set() or lease.message_container is None
            or current.get("status") in {"deleted", "superseded"}
            or current.get("superseded_by_run_id") or current.get("outputs_deleted")
        ):
            raise HarnessExecutionError("ownership_lost")
        execution.record = deepcopy(current)
        execution.prompt_token_usage = _usage(
            current.get("harness_prompt_token_usage", current.get("planning_token_usage")),
        )
        accepted = True
        if lease.thread is None:
            execution._preparation_stage = "lease_start"
            lease.start()
        return execution
    except Exception as exc:
        if accepted and not delivery_only:
            raise execution._preparation_error(exc) from exc
        _log_failure("Execution claim could not be read.", record, exc, stage="claim_read")
        execution.close()
        execution._raise_delivery_infrastructure_failure(exc)
        raise HarnessExecutionError(_failure(exc)["code"]) from exc
    except BaseException:
        execution.close()
        raise


@strict_source_authority()
def prepare_harness_execution(
    record, *, settings=None, identity_context=None, execution_identity=None, lease=None,
    checkpoint_factory=None,
):
    """Prepare a saved attempt, finalizing definite failures but propagating uncertain authority."""
    execution = _claimed_harness_execution(record, lease, checkpoint_factory=checkpoint_factory)
    try:
        if checkpoint_factory is not None and not callable(checkpoint_factory):
            raise HarnessExecutionError("checkpoint_unavailable")
        execution._initialize(settings, identity_context, execution_identity)
        return execution
    except Exception as exc:
        raise execution._preparation_error(exc) from exc
    except BaseException:
        execution.close()
        raise


def refresh_harness_delivery(record, *, services=None, settings=None, lease=None):
    """Publish a renderer-only tick after guarded runtime reconciliation.

    The caller renders due outputs and reconciles execution/checkpoint state first.
    The authoritative leased run must already have status waiting, completed,
    failed or cancelled, with its original deadline, task_results, pending_results
    and execution_steps. A merely running claim is not a reconciled outcome.

    No model is resolved or called, no memory is recalled, and no producer, native
    poll, renderer or execute_plan is invoked. This updates only delivery facts and
    the stable assistant message, then closes/releases the supplied owning lease.
    Definite context denial produces a safe failed message without prepared text.
    Infrastructure failures raise a safe error (retryable for transient faults)
    and do not turn the authoritative outcome into a source-denial failure.
    """
    execution = _claimed_harness_execution(record, lease, delivery_only=True)
    try:
        result = execution._initialize_delivery(settings, services)
        return execution._finish(result, None)
    except Exception as exc:
        _log_failure("Delivery refresh could not be prepared.", execution.record, exc)
        execution._raise_delivery_infrastructure_failure(exc)
        if execution._delivery_context_denied:
            try:
                return execution._finalize_delivery_failure("context_unavailable")
            except Exception as publication_error:
                execution._raise_delivery_infrastructure_failure(publication_error)
                raise HarnessExecutionError(_failure(publication_error)["code"]) from publication_error
        raise HarnessExecutionError(_failure(exc)["code"]) from exc
    finally:
        execution.close()


def finalize_harness_failure(record, *, failure_code, services=None, settings=None, lease=None):
    """Finalize a known terminal condition without restoring or executing the DAG.

    The caller supplies a real CAS-claimed same-attempt lease and one of
    run_timeout, user_cancelled, context_unavailable, or a code a wait ended with
    (functions_orchestration_waits). Timeout and cancellation
    are verified against current durable state; timeout requires unfinished required
    work. context_unavailable is only for a positively established authorization or
    context denial, never a backend outage.
    Deleted/superseded/unowned runs cannot publish. Transient infrastructure errors
    raise HarnessExecutionError(retryable=True) rather than inventing an outcome.

    Existing task/pending refs, producer identities, deadline and usage survive.
    The returned final SSE frames describe the same stable assistant message.
    Models, memory recall, producers, native polling and rendering are not invoked.
    """
    if type(failure_code) is not str or failure_code not in _DELIVERY_FAILURE_CODES:
        raise HarnessExecutionError("result_invalid")
    execution = _claimed_harness_execution(record, lease, delivery_only=True)
    try:
        execution._initialize_delivery_resources(settings, services)
        execution._read_delivery_metadata()
        return execution._finalize_delivery_failure(failure_code)
    except Exception as exc:
        _log_failure("Known delivery failure could not be finalized.", execution.record, exc)
        execution._raise_delivery_infrastructure_failure(exc)
        raise HarnessExecutionError(_failure(exc)["code"]) from exc
    finally:
        execution.close()
