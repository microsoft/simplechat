# functions_orchestration_executor.py

"""
The deterministic step engine: it runs a validated plan, and it is the only thing that does.

The planner writes a plan and never touches it again; this module walks that plan's
Gather, Reason and Render steps in their compiled dependency order, calls one adapter per
step, and retains each step's typed results so later steps read them only through their
named inputs. Nothing here chooses *what* to do -- that was the planner's job and the
schema already validated the result -- so the executor's whole responsibility is to run the
plan faithfully and to fail safely when the world has changed underneath it.

Properties worth stating, because they are the reason this is an engine and not a loop:

**Required work fails closed.** A step whose required input did not complete is not run,
and a required step that fails fails the run. A producer that feeds only optional inputs
can fail without failing the plan; the consumer discloses what could not be gathered.

**Access is re-checked when work runs, not trusted from plan time.** Every step resolves
its authorized sources again and compares them with the snapshot captured when execution
began, so a document whose access was revoked, or which changed, stops the work that
depended on it instead of reaching an answer the user is no longer allowed to see.

**Progress is durable.** Each step boundary can be checkpointed, so a retried attempt
reuses committed results instead of repeating work, and read-only gathering retries once
after a transient provider failure.

Re-planning is *surfaced, not performed*. A step can hand back a ``replan_hint``; the executor
collects those and returns them, bounded by the replan budget, but it never calls the planner
itself.

A plan from the removed legacy contract is refused before anything runs.

Version: 1.0.189
Refusals for a missing signed-in session reported as their own failure in: 0.261.209
"""

import logging
from contextlib import nullcontext
from agent_execution_context import DelegationBudget
import re
import time
from copy import copy, deepcopy
from dataclasses import replace
from datetime import datetime, timezone
from werkzeug.utils import secure_filename
from action_credential_deadline import execution_deadline

from content_screening.access import assert_current_request_sources_available
from content_screening.contracts import ScreeningError
from functions_appinsights import is_debug_enabled, log_event, workflow_log_context
from public_chat_scope import public_chat_execution_scope
from functions_mixed_source_orchestration import (
    AUTHORIZATION_STATUS_AUTHORIZED,
    MixedSourceCancellationError,
)
from functions_orchestration_adapters import (
    RESEARCH_SEARCH_FAILED,
    get_adapter as _default_get_adapter,
)
from functions_orchestration_context import (
    ElicitationContextError,
    build_elicitation_user_request,
    resolve_elicitation_references,
)
from functions_orchestration_deliverables import explicit_image_shortfalls
from functions_orchestration_model_failures import ModelProviderUnavailableError
from functions_orchestration_source_manifest import resolve_context_source_manifest
from functions_orchestration_invocation_capture import OrchestrationInvocationServiceError
from functions_provider_conditions import (
    TRANSIENT_RETRY_WAIT_SECONDS, ProviderWaitBudget, provider_run_condition_of,
)
from functions_orchestration_output_wait import (
    STAGE_WAIT_STARTED, log_output_wait, read_output_wait_facts,
)
from functions_orchestration_final_attempt import attempt_is_final
from functions_gap_loop import gathered_evidence
from functions_orchestration_approval_items import approval_functions
from functions_published_files import PUBLISHED_FILES_KEY
from functions_orchestration_person_fields import REMOTE_UNCHECKED, asked_points, execution_order, states_person_fields
from functions_orchestration_progress import (
    ProgressLedger, gather_again_decision,
)
from functions_call_outcomes import (
    CALL_FAILED, CALL_NOT_ASKED, REQUEST_LABELS, request_coverage, request_record,
)
from functions_orchestration_turn_ledger import bind_ledger_scope, ledger_of
from functions_orchestration_shown_outputs import step_shown_outputs
from functions_orchestration_registry import (
    CAPABILITY_DOCUMENT_MERGE,
    CAPABILITY_TABULAR_ANALYZE,
    CAPABILITY_TABULAR_INSPECT,
    CAPABILITY_TABULAR_MERGE,
    DEPENDENCY_PLAN_CONTRACT_VERSION,
    admitted_export_pairs,
    approval_floor_capability_ids,
    external_effect_capability_ids,
    get_capability,
    resolve_available_capability_ids,
)
from functions_orchestration_capability_allowlist import (
    CAPABILITY_WORKFLOW_HANDOFF,
    CAPABILITY_WORKFLOW_PROPOSE,
    CAPABILITY_WORKFLOW_RESULTS,
    CAPABILITY_WORKFLOW_RUN,
)
from functions_orchestration_result_contracts import (
    InputBinding, PartialInputNotAcceptedError, ProducerIdentity, ResultContractError, ResultRef, TaskResult, digest,
    narrative_result_ready, uses_available_information,
)
from functions_orchestration_result_runtime import (
    CALCULATION_INPUTS_LEFT_OUT, CALCULATION_INPUTS_NOT_SINGLE, decode_step_result, raise_source_service_failure, read_complete_input, read_result_document_citations,
    qualified_calculation_answer_ready, require_result_service, resolve_step_inputs,
    retain_gather_result, validate_task_diagnostics, validate_task_outputs,
)
from functions_orchestration_results import ResultUnavailableError
from functions_workflow_collections import CollectionSizeError
from functions_workflow_result_store import WorkflowResultIntegrityError, WorkflowResultStorageUnavailableError
from functions_task_completeness import context_only_review_step_ids
from functions_orchestration_failures import (
    ACTION_CALL_OUTCOMES, ANSWER_PREPARATION_REFUSED, AUTHOR_STATEMENT_STANDS, ENGINE_FAULT, RECORDS_COLUMNS_NOT_FILLED,
    RECORDS_ENUMERATION_DIFFERS,
    REQUEST_NAMES_NOT_FOUND,
)
from functions_orchestration_schema import (
    PLAN_STATUS_CANCELLED,
    PLAN_STATUS_COMPLETED,
    PLAN_STATUS_FAILED,
    PLAN_STATUS_RUNNING,
    PLAN_STATUS_WAITING,
    STEP_STATUS_CANCELLED,
    STEP_STATUS_COMPLETED,
    STEP_STATUS_FAILED,
    STEP_STATUS_PENDING,
    STEP_STATUS_RUNNING,
    STEP_STATUS_WAITING,
    STEP_STATUS_PARTIAL,
    STEP_STATUS_SKIPPED,
    access_failure,
    build_step_result,
    build_failure,
    safe_failure,
    failure_from_exception,
    failure_explanation,
    failure_is_transient,
    optional_input_producers,
    step_input_specs,
    plan_contract_version,
    validate_plan,
)
from functions_orchestration_checkpoints import (
    restore_context, step_input_fingerprint,
)
from functions_orchestration_checkpoint_errors import CheckpointError
from functions_orchestration_usage import (
    begin_step_observations, carried_answer_context_fill, end_step_observations,
    step_answer_context_fill, step_context_fill,
)
from functions_orchestration_timing import (
    OrchestrationExecutionControl, OrchestrationExecutionStopped,
    initial_execution_deadline, step_timeout_seconds,
)
from functions_orchestration_workflow_run_outcomes import WORKFLOW_RUN_RESULT_IN_THIS_ANSWER
from functions_orchestration_workflow_run_wait import (
    SAVED_WORKFLOW_RUN_WAIT_KIND, plan_runs_headless, waited_run_file_sources,
)
from functions_orchestration_workflow_step_preparers import build_workflow_step_preparers

_LOG_PREFIX = '[ORCHESTRATION_EXECUTOR]'

# One retry of a read-only step after a transient provider failure, after this pause. The
# pause is interruptible and never extends past the step or run deadline.
_TRANSIENT_RETRY_DELAY_SECONDS = TRANSIENT_RETRY_WAIT_SECONDS
_TRANSIENT_RETRY_SUMMARY = 'Retrying after a temporary service error.'
# A step result's mark that the step failed on its own model request, on a provider condition
# that passes (from 1.0.89). Read only by the retry in place; never saved with the step.
MODEL_REQUEST_FAILED = 'model_request_failed'
# A step result's mark that the step could not confirm a source a result it reads came from,
# because the service that confirms it did not answer (from 1.0.223). Read only by the retry in
# place; never saved with the step.
SOURCE_READ_FAILED = 'source_read_failed'


def _reads_only(step):
    """Whether the server may run this step again by itself: it acts on nothing outside the
    conversation and needs nobody to start it."""
    return step.get('capability_id') not in external_effect_capability_ids() | approval_floor_capability_ids()


def source_verification_failure(error):
    """The typed failure of a source check whose service did not answer, or None (from 1.0.223).

    Before a step reads a retained result, the server confirms that the source it came from is
    still set up as it was, and still the person's (``ExternalConfigurationServiceError``,
    ``ExternalIdentityServiceError``). That read changes nothing. When its service does not
    answer, on a condition that passes (the error is ``retryable``), the step fails with
    ``source_verification_unavailable`` and the service's own code as its ``execution_code``.
    A refusal that would come back the same way is not one, and is raised as before.

    Before 1.0.223 the error left the step as an exception: the attempt was recorded as
    interrupted with its answer step still running, and nothing retried it (run 24, OWEB-08).
    """
    seen = set()
    current = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, OrchestrationInvocationServiceError):
            code = getattr(current, 'code', None)
            if getattr(current, 'retryable', False) is True and isinstance(code, str):
                return build_failure('source_verification_unavailable', execution_code=code)
            return None
        current = current.__cause__
    return None


def _checked_reuse(checkpoints, step, cancel_probe):
    """``checkpoints.before_step`` for a step whose saved result is reused, and its failure.

    A source check of the saved result whose service did not answer is asked again under the
    wait policy every outside call shares (``ProviderWaitBudget``), as the retry in place asks a
    step again (from 1.0.223). When the waits are spent the step fails with that typed failure,
    so the attempt ends as a failed attempt with a saved reply. A step that acts outside the
    conversation is never failed this way: its error is raised as before.
    """
    waits = ProviderWaitBudget()
    while True:
        try:
            return checkpoints.before_step(step), None
        except Exception as exc:
            failure = source_verification_failure(exc) if _reads_only(step) else None
            if failure is None:
                raise
            delay = waits.next_wait(failure)
            if delay is None or not _pause_before_retry(cancel_probe, delay=delay):
                return None, failure


def _model_request_retry_admitted(step, result):
    """Whether a step whose model request met a provider condition that passes may make it again.

    The request was the step's own and the provider never judged it, so the step runs again
    after the provider's wait (from 1.0.89), as a read-only step does. A step that acts outside
    the conversation, or needs the person to start it, is not run again by the server.
    """
    return (
        isinstance(result, dict) and result.get(MODEL_REQUEST_FAILED) is True
        and step.get('capability_id') not in external_effect_capability_ids() | approval_floor_capability_ids()
    )


def _should_retry_transient(step, result, step_cancel):
    """Whether a failed step may be retried in place after a transient failure.

    A read-only step (``retry_on_transient``) may for any transient failure. Any other step
    may when the failure was its own model request's (``_model_request_retry_admitted``). How
    often is ``ProviderWaitBudget``'s to say.
    """
    capability = get_capability(step.get('capability_id'))
    if not capability or not (
        capability.get('retry_on_transient') or _model_request_retry_admitted(step, result)
        # A source check that did not answer is a read with no effect (from 1.0.223).
        or (isinstance(result, dict) and result.get(SOURCE_READ_FAILED) is True and _reads_only(step))
    ):
        return False
    if not isinstance(result, dict) or result.get('status') != STEP_STATUS_FAILED:
        return False
    if not failure_is_transient(result.get('failure')):
        return False
    return not step_cancel()


def _pause_before_retry(step_cancel, delay=None):
    """Wait for the retry delay, returning False when the step was stopped meanwhile."""
    delay = _TRANSIENT_RETRY_DELAY_SECONDS if delay is None else delay
    deadline = time.monotonic() + delay
    while time.monotonic() < deadline:
        if step_cancel():
            return False
        time.sleep(min(0.25, max(0.0, deadline - time.monotonic())))
    return not step_cancel()


def _step_log_context(context, step):
    """Hashed run/step correlation plus the capability, safe for the diagnostic allowlist."""
    return {
        **workflow_log_context(
            run_id=getattr(context, 'run_id', None), conversation_id=getattr(context, 'conversation_id', None),
            step_id=(step or {}).get('step_id'),
        ),
        'capability_id': (step or {}).get('capability_id'),
    }


def _error_code(error):
    code = getattr(error, 'code', None)
    return code if isinstance(code, str) else None


def _authority_reason(error):
    """The stable reason an access refusal carries, for diagnostics only."""
    reason = getattr(error, 'authority_reason', None)
    if isinstance(reason, str):
        return reason
    return _error_code(error) if isinstance(error, ResultUnavailableError) else None


def _partial_input_log_fields(error):
    """Which producer returned the partial result a complete-only input refused, as codes and counts."""
    if not isinstance(error, PartialInputNotAcceptedError):
        return {}
    fields = {
        'producer_capability_id': error.producer_capability_id,
        'producer_step_id_hash': workflow_log_context(step_id=error.producer_step_id).get('step_id_hash'),
    }
    for name in ('expected_count', 'actual_count', 'coverage_expected', 'coverage_completed', 'limitation_count'):
        value = getattr(error, name, None)
        if isinstance(value, int) and not isinstance(value, bool):
            fields[f'producer_{name}'] = value
    return fields


def _log_transient_retry(context, step, result, *, delay, waits):
    failure = (result or {}).get('failure') or {}
    log_event(
        f'{_LOG_PREFIX} Retrying a read-only step after a transient failure.',
        extra={
            **_step_log_context(context, step),
            'failure_code': failure.get('code'),
            'provider_status': failure.get('provider_status'),
            # Whether the step's own model request failed, and the wait before the retry
            # (from 1.0.89): the provider's, a minute for a limit, or the short default.
            'model_request_failed': (result or {}).get(MODEL_REQUEST_FAILED) is True,
            'retry_after_seconds': failure.get('retry_after_seconds'),
            'wait_seconds': delay,
            # Which wait of the step's budget this is (from 1.0.128).
            'wait_number': waits.waits, 'wait_spent_seconds': waits.spent,
            'wait_budget_seconds': waits.seconds,
        },
        level=logging.WARNING,
    )


def _log_step_over_budget(context, step, reason, elapsed_seconds, step_timeout):
    log_event(
        f'{_LOG_PREFIX} A step finished after its time budget; its finished result was kept.',
        extra={
            **_step_log_context(context, step),
            'failure_code': reason,
            'elapsed_ms': int(elapsed_seconds * 1000),
            'step_timeout_seconds': step_timeout,
        },
        level=logging.WARNING,
    )


def _content_producer_capability(context, step):
    """The capability of the plan step whose output a file step renders, or None.

    A file step reads one output, its ``source``. Content a compose step writes for a Word or
    PDF file is held to the file's rules when it is written (from 1.0.9). A report written by
    a document analysis or comparison is not: neither has a correction that can return a
    refusal to the report's author. So a failed file step names which wrote its content
    (from 1.0.18), and a run's log tells the two kinds of refused content apart.
    """
    inputs = step.get('inputs')
    source = inputs.get('source') if isinstance(inputs, dict) else None
    binding = source.get('binding') if isinstance(source, dict) else None
    producer_id = binding.get('step_id') if isinstance(binding, dict) else None
    if not isinstance(producer_id, str):
        return None
    return next((
        candidate.get('capability_id') for candidate in getattr(context, 'plan_steps', None) or ()
        if isinstance(candidate, dict) and candidate.get('step_id') == producer_id
        and isinstance(candidate.get('capability_id'), str)
    ), None)


def _log_render_step_failure(context, step, result, diagnostic, *, resumed, refusal_fields=None):
    """Why a file step did not produce its file: closed codes, never a message or a name.

    A step that fails before its render attempt reports no attempt, so without this record its
    outcome carried a failure code and nothing about the cause. A file refused for its content
    also names the rule, where it is and the measurements here (from 1.0.9, item 46), and the
    capability of the step that wrote the content (from 1.0.18).
    """
    error = result.get('output_error') if type(result.get('output_error')) is dict else {}
    outputs = result.get('outputs') if type(result.get('outputs')) is list else []
    output = outputs[0] if outputs and type(outputs[0]) is dict else {}
    failure = result.get('failure') if type(result.get('failure')) is dict else {}
    diagnostic = diagnostic if type(diagnostic) is dict else {}
    producer_capability = _content_producer_capability(context, step)
    log_event(
        f'{_LOG_PREFIX} A file step did not produce its file.',
        level=logging.WARNING,
        extra={
            **_step_log_context(context, step), 'stage': 'render_file',
            'status': result.get('status'), 'failure_code': failure.get('code'),
            'output_code': error.get('code') or output.get('error_code'),
            'output_retryable': error.get('retryable'), 'output_state': output.get('state'),
            'output_format': step['arguments'].get('output_format'),
            'render_attempted': diagnostic.get('attempted'), 'render_resumed': resumed,
            'error_type': diagnostic.get('error_type'), 'execution_code': diagnostic.get('error_code'),
            **({'producer_capability_id': producer_capability} if producer_capability else {}),
            **(refusal_fields or {}),
        },
    )


def _log_render_attempt(context, step, facts):
    """Phase timings and check counts of one claimed file render, without identifiers."""
    log_event(
        f'{_LOG_PREFIX} A file render attempt finished.',
        extra={**_step_log_context(context, step), **(facts or {})},
        level=logging.INFO if (facts or {}).get('status') == 'completed' else logging.WARNING,
    )

# Budget fallbacks for when a setting is absent or unparseable. Chosen to match the shipped
# defaults in functions_settings so a missing settings dict behaves like the default config
# rather than like an unbounded run.
_DEFAULT_MAX_REPLANS = 2
# Stops that bound time rather than express intent; a step that already finished keeps its result.
_BUDGET_STOP_REASONS = frozenset({'step_timeout', 'run_timeout'})
# Capabilities whose steps may act outside the plan. One that is interrupted, fails or is stopped
# may already have acted, so its step is effects_uncertain. The registry owns the list.
_EFFECT_CAPABILITIES = external_effect_capability_ids()


def _now_iso():
    return datetime.now(timezone.utc).isoformat()


def _replan_hint_limit(settings):
    """Read the bounded summary-hint cap without treating zero as absent."""
    raw = (settings or {}).get('chat_orchestration_max_replans')
    if isinstance(raw, bool):
        return _DEFAULT_MAX_REPLANS
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return _DEFAULT_MAX_REPLANS
    return value if 0 <= value <= 5 else _DEFAULT_MAX_REPLANS


def _text(value, limit=None):
    if value is None:
        return ''
    text = str(value).strip()
    if limit is not None and len(text) > limit:
        text = text[:limit].rstrip()
    return text


def _string_list(value):
    if value is None:
        return []
    if isinstance(value, (str, bytes)):
        value = [value]
    if not isinstance(value, (list, tuple, set)):
        return []
    out = []
    seen = set()
    for item in value:
        text = _text(item)
        if text and text not in seen:
            seen.add(text)
            out.append(text)
    return out


def _emit(emit, event):
    if not callable(emit):
        return
    try:
        emit(event)
    except Exception:
        # Progress is advisory; a failed emit must never break a run.
        pass


def _make_cancel_probe(cancel_requested):
    """The run's stop check for its steps. Every call asks the run.

    A step that asks inside a loop over rows paces its own questions
    (``paced_stop_check`` in ``functions_tabular_relational.py``, from 0.261.553). This one is
    not paced: the executor and a step ask it between pieces of work, where a stop has to be
    seen at once. ``asked`` counts the questions, for the step's log.
    """
    if not callable(cancel_requested):
        return lambda: False

    def _probe():
        _probe.asked += 1
        try:
            return bool(cancel_requested())
        except Exception as exc:
            raise CheckpointError('ownership_lost') from exc

    _probe.asked = 0
    return _probe


# --------------------------------------------------------------------------------------
# Run context
# --------------------------------------------------------------------------------------

class RunContext:
    """The retained results and ambient state one run carries as its steps execute.

    Adapters read this by duck typing -- they never import this class -- so the attribute
    names here are the actual contract with the adapters, not the constructor signature.
    ``task_results`` holds each step's typed, retained results; the per-step accumulators
    (``evidence``, ``citations``, ``artifacts``, ``notes``) are scoped to one step and become
    that step's retained result rather than being shared between steps.

    It also carries the request-scoped identity and catalog an adapter needs but cannot look
    up itself: this object is built on the request thread and then read from the executor's
    worker thread, where Flask's ``g``, ``session`` and ``current_app`` do not exist. Anything
    an adapter would otherwise have fished out of ``g`` is captured here instead.
    """

    def __init__(
        self,
        *,
        run_id=None,
        plan_id=None,
        conversation_id=None,
        user_id=None,
        turn_index=0,
        attempt_index=1,
        invoke_prompt=None,
        planner_client=None,
        planner_deployment=None,
        user_message='',
        user_message_id=None,
        answered_questions=None,
        elicitation_references=None,
        selected_document_ids=None,
        original_seeds=None,
        seeds=None,
        resolved_message=None,
        web_search_request=None,
        request_resolution=None,
        conversation_context=None,
        context_message_ids=None,
        allowed_user_urls=None,
        revalidate_conversation_context=None,
        memory_context=None,
        reload_memory_context=None,
        chat_type='personal',
        selection_mode=None,
        doc_scope='all',
        tags=None,
        document_filter_mode=None,
        active_group_ids=None,
        active_group_id=None,
        active_public_workspace_id=None,
        active_public_workspace_ids=None,
        gpt_model=None,
        model_context=None,
        request_correlation_id=None,
        durable_execution_callback=None,
        resolve_source_manifest=None,
        user_roles=None,
        user_email=None,
        agent_catalog=None,
        action_catalog=None,
        user_enable_agents=True,
        agent_execution_identity=None,
        delegation_budget=None,
        saved_analyses=None,
        analysis_result_contexts=None,
        plan_contract_version=DEPENDENCY_PLAN_CONTRACT_VERSION,
        result_service=None,
        task_results=None,
        result_aliases=None,
        result_guard_token_for_step=None,
        result_input_fingerprint_for_step=None,
        composition_profiles=None,
        composition_profile_validator=None,
        execution_deadline_at=None,
        native_bridge_for_step=None,
        external_source_admission=None,
        external_source_preflight=None,
        capture_external_source_configuration=None,
        rendering_service=None,
        document_transform_source_reader=None,
        document_transform_source_resolver=None,
        export_catalog=None,
        workflow_planning=None,
        time_zone=None,
        user_display_name=None,
        turn_started_at=None,
        attempt_root_run_id=None,
        signed_in_session=False,
        conversation_send_plan_revision=0,
        conversation_reference_snapshots=None,
    ):
        self.run_id = run_id
        self.plan_id = plan_id
        self.conversation_id = conversation_id
        self.user_id = user_id
        self.turn_index = turn_index
        self.attempt_index = attempt_index
        # The first attempt's run id, shared by every retry of the plan. A step that starts a saved
        # workflow derives its request id from it, so a retry finds the run instead of starting one.
        self.attempt_root_run_id = (
            attempt_root_run_id if isinstance(attempt_root_run_id, str) and attempt_root_run_id else run_id
        )
        # Whether the user's signed-in request is running this attempt. A saved workflow is started
        # only then, never while a run continues in the background.
        self.signed_in_session = signed_in_session is True
        self.conversation_send_plan_revision = (
            0 if conversation_send_plan_revision is None else conversation_send_plan_revision
        )
        self.conversation_reference_snapshots = dict(conversation_reference_snapshots or {})
        if type(plan_contract_version) is not int or plan_contract_version != DEPENDENCY_PLAN_CONTRACT_VERSION:
            raise ResultContractError('result_version_unsupported')
        self.plan_contract_version = plan_contract_version
        self.result_service = result_service
        self.task_results = dict(task_results or {})
        self.result_aliases = dict(result_aliases or {})
        if any(type(task) is not TaskResult or key != task.producer.step_id for key, task in self.task_results.items()):
            raise ResultContractError('result_producer_invalid')
        if any(type(reference) is not ResultRef for reference in self.result_aliases.values()):
            raise ResultContractError('result_reference_untrusted')
        if result_guard_token_for_step is not None and not callable(result_guard_token_for_step):
            raise ResultContractError('result_guard_required')
        self._result_guard_token_for_step = result_guard_token_for_step
        if result_input_fingerprint_for_step is not None and not callable(result_input_fingerprint_for_step):
            raise ResultContractError('result_input_fingerprint_required')
        self._result_input_fingerprint_for_step = result_input_fingerprint_for_step
        self.composition_profiles = dict(composition_profiles or {})
        self.composition_profile_validator = composition_profile_validator
        self.execution_deadline_at = execution_deadline_at
        self.pending_results = {}
        if native_bridge_for_step is not None and not callable(native_bridge_for_step):
            raise ResultContractError('result_adapter_unavailable')
        self.native_bridge_for_step = native_bridge_for_step
        for callback in (
            external_source_admission, external_source_preflight, capture_external_source_configuration,
        ):
            if callback is not None and not callable(callback):
                raise ResultContractError('result_external_reader_required')
        self.external_source_admission = external_source_admission
        self.external_source_preflight = external_source_preflight
        self.capture_external_source_configuration = capture_external_source_configuration
        self.rendering_service = rendering_service
        for callback in (document_transform_source_reader, document_transform_source_resolver):
            if callback is not None and not callable(callback):
                raise ResultContractError('result_adapter_unavailable')
        self.document_transform_source_reader = document_transform_source_reader
        self.document_transform_source_resolver = document_transform_source_resolver
        self.export_catalog = deepcopy(export_catalog)
        # The server-only workflow proposal context stored with the turn, including the map
        # from each planner handle to the record it names, and the user's validated browser
        # time zone. The planning context is None when workflow proposals do not apply to this
        # request. The zone is the turn's whenever the request carried one, whatever workflow
        # features are on, because Microsoft 365 times are shown and bounded in it (from
        # 1.0.6); it is None when the request carried none.
        self.workflow_planning = deepcopy(workflow_planning) if isinstance(workflow_planning, dict) else None
        self.time_zone = time_zone if isinstance(time_zone, str) and time_zone else None
        # The person's display name as the turn's request carried it, and when the turn began (its
        # first attempt's creation, the same on every attempt). The answer check is given both, with the local date and time in the turn's
        # zone, as the turn's own context (from 1.0.132). Never logged.
        self.user_display_name = (
            user_display_name.strip()[:200] if isinstance(user_display_name, str) and user_display_name.strip()
            else None
        )
        self.turn_started_at = (
            turn_started_at if isinstance(turn_started_at, str) and turn_started_at else None
        )

        self.invoke_prompt = invoke_prompt
        self.planner_client = planner_client
        self.planner_deployment = planner_deployment
        self.user_message = user_message
        self.answered_questions = deepcopy(answered_questions or [])
        self.resolved_message = resolved_message if resolved_message is not None else user_message
        # Set by a workflow task: the text a web search may send in place of user_message,
        # which also holds context the workflow appended (from 1.0.93).
        self.web_search_request = web_search_request if isinstance(web_search_request, str) else None
        self.user_request = build_elicitation_user_request(self.resolved_message, self.answered_questions)
        # The person's own words, beside the resolver's reading of them (from 1.0.262). They are
        # two texts only while the request is still the one the resolver read: a request the
        # person changed in the plan editor, or a workflow's, is the approved one as it stands.
        reading = (request_resolution or {}).get('resolved_message')
        self.person_request = (
            build_elicitation_user_request(self.user_message, self.answered_questions)
            if isinstance(reading, str) and reading == self.resolved_message
            and isinstance(self.user_message, str) and self.user_message.strip() else self.user_request
        )
        self.elicitation_references = list(elicitation_references or [])
        self.selected_document_ids = list(selected_document_ids or [])
        self.seeds = dict(seeds or {})
        self.public_workspace_selection = self.seeds.get('public_workspace_selection')
        self.original_seeds = dict(original_seeds or {})
        self.user_message_id = user_message_id
        self.conversation_context = deepcopy(conversation_context or {})
        self.context_message_ids = (
            list(context_message_ids) if context_message_ids is not None else None
        )
        self.allowed_user_urls = list(allowed_user_urls) if allowed_user_urls is not None else None
        self.revalidate_conversation_context = revalidate_conversation_context
        self.memory_context = deepcopy(memory_context or {})
        self.reload_memory_context = reload_memory_context
        # What the saved run is bound by, set where its binding is made or checked (from 1.0.423).
        self.binding_contract = None
        self.chat_type = chat_type

        self.selection_mode = selection_mode
        self.doc_scope = doc_scope
        # The tags the user picked in the composer. Carried for the whole run rather than
        # per step: a tag is a standing narrowing of what this turn is about, so a step that
        # searched without it would look more widely than the user asked.
        self.tags = list(tags or [])
        self.document_filter_mode = document_filter_mode or 'intersection'
        self.active_group_ids = list(active_group_ids or [])
        self.active_group_id = active_group_id
        self.active_public_workspace_id = active_public_workspace_id
        self.active_public_workspace_ids = _string_list(active_public_workspace_ids or active_public_workspace_id)

        self.gpt_model = gpt_model
        self.model_context = model_context
        self.request_correlation_id = request_correlation_id
        self.durable_execution_callback = durable_execution_callback

        # A route can inject a pre-scoped resolver (document_ids -> manifest); when absent the
        # adapters fall back to the real resolver. Held here so re-authorization and the
        # tabular adapter use the same seam.
        self.resolve_source_manifest = resolve_source_manifest

        # Request-scoped identity and catalog, captured on the request thread before the run's
        # worker thread starts. execute_plan runs in a threading.Thread with no Flask request
        # context, so adapters cannot read g/session/current_app; they read these instead.
        #
        # user_roles gates two app-role checks -- UrlAccessUser for reading URLs and
        # DeepResearchUser for the deep research crawl. It fails CLOSED: an unknown value is
        # normalized to "no roles", never to "all roles", so a break in this plumbing withholds
        # a capability rather than granting it to everyone. An empty list is preserved (it means
        # "authenticated, no roles"), but any non-list is treated as unknown for the same reason.
        if isinstance(user_roles, (list, tuple, set)):
            self.user_roles = list(user_roles)
        else:
            self.user_roles = None
        self.user_email = user_email
        # The agents this user may invoke, as full config records (not the planner projection).
        # The agent adapter refuses any agent name absent from this list, so a plan can never
        # invoke an agent the catalog did not offer this user, even after a repair.
        self.agent_catalog = list(agent_catalog) if agent_catalog else None
        self.action_catalog = list(action_catalog or [])
        # Semantic Kernel can be enabled deployment-wide while a user has agents switched off in
        # their own settings; carried so the agent adapter re-checks it without touching user
        # state it cannot reach from the worker thread.
        self.user_enable_agents = bool(user_enable_agents)
        self.agent_execution_identity = agent_execution_identity
        self.delegation_budget = delegation_budget if delegation_budget is not None else DelegationBudget()

        # Accumulators.
        self.evidence = []
        self.citations = []
        self.artifacts = []
        self.notes = []
        self.saved_analyses = deepcopy(saved_analyses or [])
        self.analysis_result_contexts = deepcopy(self.conversation_context.get('analysis_result_contexts') or [])
        for reference in analysis_result_contexts or []:
            if reference not in self.analysis_result_contexts:
                self.analysis_result_contexts.append(deepcopy(reference))
        self.token_usage = {}
        # Which model each request ran on, kept apart from the usage totals, which are counts.
        self.model_observations = {}
        self.failures = []
        # What became of each workflow proposal, by its step id, once that step ended
        # (``workflow_proposal_outcome``). The answer that reports a proposal is given it.
        self.workflow_proposal_outcomes = {}
        # What became of each workflow_run step, by its step id (``workflow_run_answer_fact``).
        # Every answer step of the plan is given them (run 26).
        self.workflow_run_outcomes = {}
        self.step_token_usage = {}

        # Documents any step produced evidence for, in first-seen order.
        self.documents_touched = []
        # Which documents each step reached, keyed by step id. A later step can name an
        # earlier one instead of naming documents, which is how a plan expresses "search,
        # then analyse what you found" -- something it could not say while every step's
        # documents had to be known when the plan was written.
        self.step_documents = {}

        # The manifest captured when execution began, and the authorized manifest resolved
        # again before finalization; the second is what the handoff is built from.
        self.execution_manifest = []
        self.source_manifest = []

    def result_producer(self, step):
        capability = get_capability(step.get('capability_id'))
        if capability is None:
            raise ResultContractError('result_producer_invalid')
        result_contract_version = capability.get('result_contract_version')
        if type(result_contract_version) is not str:
            raise ResultContractError('result_producer_invalid')
        return ProducerIdentity(
            self.user_id, self.conversation_id, self.run_id, self.attempt_index,
            step['step_id'], capability['id'], result_contract_version,
        )

    def result_guard_token_for_step(self, step_id):
        if not callable(self._result_guard_token_for_step):
            raise ResultContractError('result_guard_required')
        token = self._result_guard_token_for_step(step_id)
        if type(token) is not str or not token.strip() or token != token.strip():
            raise ResultContractError('result_guard_required')
        return token

    def result_input_fingerprint_for_step(self, step_id):
        if not callable(self._result_input_fingerprint_for_step):
            raise ResultContractError('result_input_fingerprint_required')
        value = self._result_input_fingerprint_for_step(step_id)
        digest(value)
        return value


# --------------------------------------------------------------------------------------
# Plan traversal
# --------------------------------------------------------------------------------------

def _collect_plan_document_ids(steps):
    ids = []
    for step in steps:
        arguments = step.get('arguments') if isinstance(step.get('arguments'), dict) else {}
        for key in ('document_ids', 'right_document_ids', 'target_document_ids', 'reference_document_ids'):
            for document_id in _string_list(arguments.get(key)):
                if document_id not in ids:
                    ids.append(document_id)
        for key in ('left_document_id', 'source_document_id'):
            document_id = _text(arguments.get(key))
            if document_id and document_id not in ids:
                ids.append(document_id)
    return ids


# --------------------------------------------------------------------------------------
# Step execution
# --------------------------------------------------------------------------------------

def _narrative_consumed_steps(steps, statuses, context, response_reference):
    """Evidence may stay partial after its narrative consumer has fulfilled the request.

    A step's readiness is read from the outputs its plan step declares. An answer step that
    read a native inspection also keeps the inspection's evidence records, which the plan did
    not ask for and which are never narrative (from 1.0.180).
    """
    by_id = {step['step_id']: step for step in steps}

    def declared(step_id, task):
        names = {output['name'] for output in (by_id.get(step_id) or {}).get('outputs') or ()}
        return [reference for reference in task.outputs if reference.output_name in names]

    pending = [
        step_id for step_id, task in context.task_results.items()
        if uses_available_information(by_id.get(step_id))
        and declared(step_id, task) and all(narrative_result_ready(reference) for reference in declared(step_id, task))
    ]
    if narrative_result_ready(response_reference):
        task = context.task_results.get(response_reference.producer.step_id)
        if task is not None and response_reference in task.outputs:
            pending.append(response_reference.producer.step_id)
    for step in steps:
        if step['role'] != 'render' or statuses.get(step['step_id']) != STEP_STATUS_COMPLETED:
            continue
        spec = step_input_specs(step)[0]
        binding = spec.binding
        if binding.step_id in context.task_results:
            reference = context.task_results[binding.step_id].output(binding.output_name)
        else:
            reference = context.result_aliases.get(binding.existing_result)
        if narrative_result_ready(reference, profile=step['arguments']['profile']):
            pending.append(binding.step_id)
    accepted = set()
    while pending:
        step_id = pending.pop()
        if step_id in accepted or step_id not in by_id or step_id not in context.task_results:
            continue
        accepted.add(step_id)
        pending.extend(
            spec.binding.step_id for spec in step_input_specs(by_id[step_id])
            if spec.binding.step_id in context.task_results
        )
    return accepted


def _record_step_ended(context, step, record, result):
    """Enter a step's outcome in the turn's ledger: codes and counts, never its result.

    ``calls`` is every model request the step made, which includes the calls its own
    correction loop recorded one by one. A reused step made none.
    """
    ledger = ledger_of(context)
    failure = record.get('failure') if isinstance(record.get('failure'), dict) else {}
    place = {
        'run_id': getattr(context, 'run_id', None), 'step_id': step.get('step_id'),
        'capability_id': step.get('capability_id'),
    }
    ledger.append(
        'step', 'server', 'ended', outcome=record.get('status'), code=failure.get('code'),
        rule=failure.get('calculation_cause'), reused=record.get('reused') is True,
        calls=sum(
            row.get('request_count', 0) for row in record.get('model_usage') or []
            if isinstance(row, dict) and type(row.get('request_count')) is int
        ),
        **place,
    )
    _record_shown_outputs(context, step, record, place)
    completeness = result.get('task_completeness') if isinstance(result, dict) else None
    if isinstance(completeness, dict):
        # The answer's check: how it ended, how many checks ran and how many corrections.
        ledger.append(
            'answer', 'checker', 'ended', outcome=completeness.get('status'),
            code=completeness.get('reason_code'), calls=completeness.get('checks'),
            count=completeness.get('corrections'), **place,
        )


def _record_shown_outputs(context, step, record, place):
    """Enter what a step showed and what it was made from in the turn's ledger (from 1.0.230).

    One ``output_made`` entry per output, with the ledger's ``artifact`` field (kind, digest,
    key), and one ``output_made_from`` entry per input the step read, naming the producer of
    that input. No content is recorded.
    """
    shown = record.get('shown_outputs') or ()
    if not shown:
        return
    ledger = ledger_of(context)
    aliases = getattr(context, 'result_aliases', None) or {}
    producers = []
    for declared in (step.get('inputs') or {}).values():
        binding = declared.get('binding') if isinstance(declared, dict) else None
        if not isinstance(binding, dict):
            continue
        if isinstance(binding.get('step_id'), str):
            producers.append({
                'producer_run_id': place.get('run_id'), 'producer_step_id': binding['step_id'],
            })
        elif isinstance(binding.get('existing_result'), str):
            reference = aliases.get(binding['existing_result'])
            if reference is not None:
                producers.append({
                    'producer_run_id': reference.producer.run_id,
                    'producer_step_id': reference.producer.step_id,
                    'producer_capability_id': reference.producer.capability_id,
                })
    for output in shown:
        ledger.append('step', 'server', 'observation', code='output_made', artifact=output, **place)
        for producer in producers:
            ledger.append(
                'step', 'server', 'observation', code='output_made_from',
                artifact={'kind': output['kind'], 'digest': output['digest'], 'key': output['key']},
                **producer, **place,
            )


def _recorded_observation_codes():
    """The observation codes a step record keeps."""
    # Imported here: the calculation engine is loaded where a calculation runs.
    from functions_tabular_relational import CALCULATION_OBSERVATION_CODES

    # An answer step's calculation inputs it could not use, or left out (from 1.0.86), what a
    # step asked of its source that the source does not hold (from 1.0.189), what an engine
    # that stopped said about it (from 1.0.221), a calculation author's statement that stood
    # (from 1.0.222), records whose rows differ from what their plan declares they
    # enumerate (from 1.0.232), an answer step refused for what its inputs are (1.0.248),
    # what an action step's calls came to: not found, or failed with its status (1.0.249), and
    # records with empty cells in columns their plan expects filled (from 1.0.254).
    return (
        ACTION_CALL_OUTCOMES,
        RESEARCH_SEARCH_FAILED, *CALCULATION_OBSERVATION_CODES,
        CALCULATION_INPUTS_NOT_SINGLE, CALCULATION_INPUTS_LEFT_OUT, REQUEST_NAMES_NOT_FOUND,
        ENGINE_FAULT, AUTHOR_STATEMENT_STANDS, RECORDS_ENUMERATION_DIFFERS,
        ANSWER_PREPARATION_REFUSED, RECORDS_COLUMNS_NOT_FILLED,
    )


# The gather capabilities whose completed step states no record of what it asked: each reads the one
# thing its plan names, so it completes only with that read, and a failed one is recorded here.
# A new gather capability states a record or is placed here with its reason.
GATHERS_WITHOUT_RECORD = {
    'document_inspect': 'Reads the structure of a document the plan names.',
    'tabular_inspect': 'Reads the sheets and columns of a file the plan names.',
    'conversation_read': 'Reads messages of the conversations the person named.',
    'workflow_results': 'Reads the saved result of a run the plan names, and its own note says what was read.',
    'workflow_run': 'Runs a saved workflow, whose reply carries its own lines about what was checked.',
}


def _step_coverage(step, status, result):
    """What a gather step covered: its own record, or one failed request for a step that failed.

    A step that ended before it could state its requests was not checked, whatever stopped it, so
    no producer has to remember to say so (from 1.0.414). A completed step with no record is left
    without one, which is never read as unchecked: ``GATHERS_WITHOUT_RECORD`` says why each such
    capability needs none.
    """
    if step['role'] != 'gather' or not isinstance(result, dict):
        return None
    if isinstance(result.get('request_coverage'), dict):
        return result['request_coverage']
    failure = result.get('failure')
    if status not in (STEP_STATUS_FAILED, STEP_STATUS_SKIPPED) or not isinstance(failure, dict):
        return None
    skipped = failure.get('code') == 'dependency_unavailable'
    return request_coverage([request_record(
        CALL_NOT_ASKED if skipped else CALL_FAILED,
        label=REQUEST_LABELS.get(step['capability_id']) or (get_capability(step['capability_id']) or {}).get('label'),
        capability_id=step['capability_id'],
        code=failure.get('code'), message=failure.get('message'),
        reads_only=(step.get('arguments') or {}).get('execution_intent') != 'operate',
    )])


def _step_record(context, step, index, status, result, started_at, completed_at, duration_ms):
    result = result if isinstance(result, dict) else {}
    record = {
        'run_id': getattr(context, 'run_id', None),
        'step_id': step.get('step_id'),
        'step_index': index,
        'capability_id': step.get('capability_id'),
        'title': step.get('title') or step.get('capability_id'),
        'status': status,
        'started_at': started_at,
        'completed_at': completed_at,
        'summary': result.get('summary') or '',
        'error': result.get('error'),
        'arguments': step.get('arguments') if isinstance(step.get('arguments'), dict) else {},
        'duration_ms': duration_ms,
        'replan_hint': result.get('replan_hint'),
        'failure': result.get('failure'),
        'checkpoint_available': False,
        'reused': False,
        'reused_from_run_id': None,
        'effects_uncertain': status == STEP_STATUS_RUNNING and step.get('capability_id') in _EFFECT_CAPABILITIES,
    }
    if step.get('step_id') in (getattr(context, 'read_only_action_steps', None) or ()):
        # The step ran an action whose functions only read (``action_is_read_only``), so
        # nothing it did is uncertain and it may be run again without confirmation.
        record['action_read_only'] = True
        record['effects_uncertain'] = False
    if result.get('saved_analyses'):
        record['saved_analyses'] = deepcopy(result['saved_analyses'])
    if isinstance(result.get('gathered'), dict):
        # What a gather step returned, for the gap loop: how many sources its result cited and a
        # digest of each one's identity (from 1.0.145). Server-only: public_step_record does not
        # name it.
        record['gathered'] = deepcopy(result['gathered'])
    if isinstance(result.get('request_coverage'), dict):
        # What the step's searches and calls covered (from 1.0.414): the reply's lines about what
        # was checked are written from it. Server-only: public_step_record does not name it.
        record['request_coverage'] = deepcopy(result['request_coverage'])
    if result.get('person_fields_not_made'):
        # The emails and invites this step did not make, by closed reason (from 1.0.268). The reply
        # states each. Server-only: public_step_record does not name it.
        record['person_fields_not_made'] = deepcopy(result['person_fields_not_made'])
    if result.get(REMOTE_UNCHECKED) is True:
        # A remote agent's step: what it sent or changed was not checked (from 1.0.325). The reply
        # says so. Server-only, as above.
        record[REMOTE_UNCHECKED] = True
    if result.get('model_binding'):
        record['model_binding'] = deepcopy(result['model_binding'])
    if result.get('task_completeness'):
        record['task_completeness'] = deepcopy(result['task_completeness'])
    if isinstance(result.get('held_result'), dict):
        # The answer this step holds, as it was retained, for whoever ends the hold (from 1.0.413).
        # Server-only: public_step_record does not name it.
        record['held_result'] = deepcopy(result['held_result'])
    if type(result.get('charts_left_out')) is int and result['charts_left_out'] > 0:
        # How many charts the step wrote with no values in them; they are not in its content.
        record['charts_left_out'] = result['charts_left_out']
    if result.get('delivered_as_written') is True:
        # The answer is a waited run's own final text; the reply's note says so (from 1.0.331).
        # Server-only: public_step_record does not name it.
        record['delivered_as_written'] = True
    observation = result.get('observation')
    if isinstance(observation, dict) and observation.get('code') in _recorded_observation_codes():
        # Which of a research step's searches returned nothing, by position and the provider's
        # code (from 1.0.19), and which of a calculation's filters kept none of their rows,
        # with what they asked for and what the data holds (from 1.0.46). A plan revision reads
        # it. Server-only: public_step_record does not name it.
        record['observation'] = deepcopy(observation)
    record['role'] = step['role']
    if status in (STEP_STATUS_COMPLETED, STEP_STATUS_PARTIAL):
        # What the step showed the person that a later turn can change (a map, a chart, an
        # operation, an image, a file), by kind and digest (from 1.0.230). The next planner is
        # told which earlier result holds it; the plan rule ``earlier_output_not_bound`` reads it.
        # Server-only: public_step_record does not name it.
        shown = step_shown_outputs(step, result)
        if shown:
            record['shown_outputs'] = shown
    task = result.get('task_result')
    if task is not None:
        record['task_result'] = task.to_dict()
    if result.get('wait') is not None:
        record['wait'] = deepcopy(result['wait'])
    if step['role'] == 'render':
        for field in ('outputs', 'output_error'):
            if field in result:
                record[field] = deepcopy(result[field])
    if step.get('capability_id') == CAPABILITY_WORKFLOW_PROPOSE and isinstance(result.get('workflow_proposal'), dict):
        # Server-only: the proposal card and its accept route read it; public_step_record drops it.
        record['workflow_proposal'] = deepcopy(result['workflow_proposal'])
    if step.get('capability_id') == CAPABILITY_WORKFLOW_RUN and isinstance(result.get('workflow_run'), dict):
        # Server-only: the workflow and run ids the run link reads; public_step_record drops it.
        record['workflow_run'] = deepcopy(result['workflow_run'])
    if step.get('capability_id') == CAPABILITY_WORKFLOW_RESULTS and isinstance(result.get('workflow_results'), dict):
        # Server-only: the result read's lineage and reply descriptor; public_step_record drops it.
        record['workflow_results'] = deepcopy(result['workflow_results'])
    if step.get('capability_id') == CAPABILITY_WORKFLOW_HANDOFF and isinstance(result.get('workflow_handoff'), dict):
        # Server-only: the blueprint, handles and selections the hand-off routes read; public_step_record drops it.
        record['workflow_handoff'] = deepcopy(result['workflow_handoff'])
    return record


def _restore_workflow_proposal(step, context, status, result, *, settings, user_id):
    """Describe again a completed workflow proposal whose step result came back without it.

    A retained or recovered result is rebuilt from the task result alone, which does not carry
    the proposal's description.
    """
    if (
        step.get('capability_id') != CAPABILITY_WORKFLOW_PROPOSE or status != STEP_STATUS_COMPLETED
        or not isinstance(result, dict) or result.get('task_result') is None
        or isinstance(result.get('workflow_proposal'), dict)
    ):
        return result
    try:
        from functions_orchestration_workflows import rebuild_workflow_proposal

        sidecar = rebuild_workflow_proposal(
            step, context, settings=settings, user_id=user_id, task=result['task_result'],
        )
    except Exception as exc:
        log_event(
            f'{_LOG_PREFIX} A recovered workflow proposal could not be described.',
            level=logging.WARNING,
            extra={**_step_log_context(context, step), 'error_type': type(exc).__name__},
        )
        return result
    return {**result, 'workflow_proposal': sidecar} if isinstance(sidecar, dict) else result


def _restore_workflow_run(step, context, status, result, *, user_id):
    """Describe again the run a completed workflow_run step started, when its result came back without it.

    A retained, recovered or reused result is rebuilt from the task result alone, which carries
    the workflow's name and start status but never its ids.
    """
    if (
        step.get('capability_id') != CAPABILITY_WORKFLOW_RUN or status != STEP_STATUS_COMPLETED
        or not isinstance(result, dict) or result.get('task_result') is None
        or isinstance(result.get('workflow_run'), dict)
    ):
        return result
    try:
        from functions_orchestration_workflow_runs import rebuild_workflow_run

        sidecar = rebuild_workflow_run(step, context, user_id=user_id, task=result['task_result'])
    except Exception as exc:
        log_event(
            f'{_LOG_PREFIX} A recovered workflow run could not be described.',
            level=logging.WARNING,
            extra={**_step_log_context(context, step), 'error_type': type(exc).__name__},
        )
        return result
    return {**result, 'workflow_run': sidecar} if isinstance(sidecar, dict) else result


def _restore_workflow_results(step, context, status, result, *, user_id):
    """Re-authorize a completed workflow_results step whose result came back without its sidecar.

    A retained, recovered or reused result is rebuilt from the task result alone. The read is
    authorized again here; when it no longer is, the sidecar stays missing and the answer fails
    closed when its lineage is checked.
    """
    if (
        step.get('capability_id') != CAPABILITY_WORKFLOW_RESULTS or status != STEP_STATUS_COMPLETED
        or not isinstance(result, dict) or result.get('task_result') is None
        or isinstance(result.get('workflow_results'), dict)
    ):
        return result
    try:
        from functions_orchestration_workflow_results import rebuild_workflow_results

        rebuilt = rebuild_workflow_results(step, context, user_id=user_id, task=result['task_result'])
    except Exception as exc:
        log_event(
            f'{_LOG_PREFIX} A recovered workflow result could not be described.',
            level=logging.WARNING,
            extra={**_step_log_context(context, step), 'error_type': type(exc).__name__},
        )
        return result
    sidecar = rebuilt.get('workflow_results') if isinstance(rebuilt, dict) else None
    return {**result, 'workflow_results': sidecar} if isinstance(sidecar, dict) else result


def _restore_workflow_handoff(step, context, status, result, *, settings, user_id):
    """Describe again a completed hand-off whose step result came back without its sidecar.

    A retained, recovered or reused result is rebuilt from the task result alone, which carries
    the card but never the blueprint's handles or the captured selections. The rebuild dry-runs
    the blueprint again and writes nothing.
    """
    if (
        step.get('capability_id') != CAPABILITY_WORKFLOW_HANDOFF or status != STEP_STATUS_COMPLETED
        or not isinstance(result, dict) or result.get('task_result') is None
        or isinstance(result.get('workflow_handoff'), dict)
    ):
        return result
    try:
        from functions_orchestration_workflow_handoffs import rebuild_workflow_handoff

        sidecar = rebuild_workflow_handoff(
            step, context, settings=settings, user_id=user_id, task=result['task_result'],
        )
    except Exception as exc:
        log_event(
            f'{_LOG_PREFIX} A recovered workflow hand-off could not be described.',
            level=logging.WARNING,
            extra={**_step_log_context(context, step), 'error_type': type(exc).__name__},
        )
        return result
    return {**result, 'workflow_handoff': sidecar} if isinstance(sidecar, dict) else result


def _persist(persist, record_type, record):
    if not callable(persist):
        return
    try:
        persist(record_type, record)
    except Exception as exc:
        log_event(
            f'{_LOG_PREFIX} Failed to persist {record_type} record: {exc}',
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        raise CheckpointError() from exc


# --------------------------------------------------------------------------------------
# execute_plan
# --------------------------------------------------------------------------------------

def execute_plan(
    plan,
    context,
    *,
    settings,
    user_id,
    emit=None,
    cancel_requested=None,
    persist=None,
    get_adapter=None,
    checkpoints=None,
):
    """Run a validated plan and return the run result.

    ``persist`` is an optional callable ``persist(record_type, record)`` where ``record_type``
    is ``'run'`` or ``'step'``; it is how the route writes progress to Cosmos without this
    module importing the persistence layer (which imports config). ``get_adapter`` is
    injectable for the same reason the persistence is: it lets a test drive the engine with
    fake adapters without importing the real ones.

    A plan from the removed legacy contract raises ``LegacyPlanError`` before any step runs.
    """
    version = plan_contract_version(plan)
    if version != getattr(context, 'plan_contract_version', None):
        raise ResultContractError('result_version_unsupported')
    with public_chat_execution_scope(context, user_id, settings):
        return _execute_dependency_plan(
            plan, context, settings=settings, user_id=user_id, emit=emit,
            cancel_requested=cancel_requested, persist=persist, get_adapter=get_adapter,
            checkpoints=checkpoints,
        )


def _dependency_request_context(context):
    request_context = {
        'user_id': context.user_id, 'user_email': context.user_email, 'user_roles': context.user_roles,
        'agent_catalog': context.agent_catalog, 'action_catalog': context.action_catalog,
        'user_enable_agents': context.user_enable_agents,
        'native_bridge_for_step': context.native_bridge_for_step,
        'external_source_admission': context.external_source_admission,
        'external_source_preflight': context.external_source_preflight,
        'capture_external_source_configuration': context.capture_external_source_configuration,
        'external_source_authorizer': getattr(
            getattr(context.result_service, 'access', None), 'external_source_authorizer', None,
        ),
        'rendering_service': context.rendering_service,
        'document_transform_source_reader': context.document_transform_source_reader,
        'document_transform_source_resolver': context.document_transform_source_resolver,
        'message_urls': context.allowed_user_urls if context.allowed_user_urls is not None else re.findall(
            r'https?://[^\s<>"]+', context.user_message,
        ),
    }
    # Present only when the turn stored one, matching build_capability_request_context.
    workflow_planning = getattr(context, 'workflow_planning', None)
    if workflow_planning is not None:
        request_context['workflow_planning'] = workflow_planning
    return request_context


def _dependency_source_manifest(context, document_ids, settings, cancel_probe):
    if not document_ids:
        return []
    manifest = resolve_context_source_manifest(
        context, document_ids, settings=settings, user_id=context.user_id, cancel_requested=cancel_probe,
    )
    by_id = {item.get('document_id'): item for item in manifest}
    original = {item.get('document_id'): item for item in context.execution_manifest}
    for document_id in document_ids:
        source = by_id.get(document_id)
        if not source or source.get('authorization_status') != AUTHORIZATION_STATUS_AUTHORIZED:
            raise ResultUnavailableError('result_source_unavailable')
        prior = original.get(document_id)
        if prior and any(
            prior.get(key) != source.get(key)
            for key in ('scope', 'scope_id', 'source_version', 'source_revision', 'content_sha256')
        ):
            raise ResultUnavailableError('result_source_snapshot_changed')
    return manifest


def _dependency_adapter_context(context, manifest, step, input_fingerprint):
    scoped = copy(context)
    # The files earlier steps of this run made, which an answer step is told about and its check
    # reads (from 1.0.87). ``artifacts`` below collects only this step's own files; before, the
    # answer step read that empty list and was never told about the run's files.
    scoped.run_files = deepcopy(getattr(context, 'artifacts', None) or [])
    for name in ('evidence', 'citations', 'artifacts', 'notes', 'saved_analyses', 'documents_touched'):
        setattr(scoped, name, [])
    scoped.step_documents = {}
    scoped.execution_manifest = deepcopy(manifest)
    scoped.source_manifest = deepcopy(manifest)
    scoped._result_input_fingerprint_for_step = (
        lambda step_id: input_fingerprint if step_id == step['step_id'] else None
    )
    return scoped


def _native_step_bridge(step, context, settings):
    # Bridge construction is an execution dependency, never an import-time dependency.
    from functions_orchestration_native_results import NativeOrchestrationBridge

    factory = context.native_bridge_for_step
    if not callable(factory):
        raise ResultContractError('result_adapter_unavailable')
    bridge = factory(step, context)
    arguments = step['arguments']
    if (
        type(bridge) is not NativeOrchestrationBridge or bridge.source_policy != 'current'
        or bridge.native_operation != arguments['native_operation']
        or bridge.task_type != arguments['task_type']
    ):
        raise ResultContractError('result_contract_invalid')
    fingerprint = context.result_input_fingerprint_for_step(step['step_id'])
    if (
        bridge.input_fingerprint_for_step is not None
        and bridge.input_fingerprint_for_step(step, context) != fingerprint
    ):
        raise ResultContractError('result_input_changed')
    return replace(bridge, input_fingerprint_for_step=lambda native_step, native_context: fingerprint)


def _raise_dependency_service_failure(step, error):
    raise_source_service_failure(error)
    if step['capability_id'] == CAPABILITY_TABULAR_ANALYZE:
        # Native failure contracts are execution-only, not startup dependencies.
        from functions_orchestration_native_results import raise_native_orchestration_infrastructure_failure

        raise_native_orchestration_infrastructure_failure(error)


def _run_dependency_step(
    step, context, settings, user_id, emit, cancel_probe, resolver, *,
    input_fingerprint, native_pending=None, finished_stop=None, execution_control=None,
):
    # The file policy is loaded where steps run, not when the executor is imported.
    from functions_orchestration_execution_policy import (
        OrchestrationFilePolicyError, StepPublications, orchestration_file_policy, step_publications_scope,
    )

    # Once the step's work has returned, the owner decides which stops still discard it.
    after_return = finished_stop if callable(finished_stop) else cancel_probe
    try:
        if step['role'] != 'render':
            assert_current_request_sources_available(user_id)
        service = require_result_service(context)
        producer = context.result_producer(step)
        service.access.authorize_producer(producer, for_write=True)
        if native_pending is None and step['role'] != 'render':
            recovered = service.recover_task_result(producer=producer, input_fingerprint=input_fingerprint)
            if recovered is not None:
                validate_task_outputs(step, context, recovered)
            assert_current_request_sources_available(user_id)
            if recovered is not None:
                return build_step_result(
                    status=STEP_STATUS_PARTIAL if recovered.status == 'partial' else STEP_STATUS_COMPLETED,
                    task_result=recovered, summary='Recovered the committed result without repeating the producer.',
                )
        readers = resolve_step_inputs(step, context)
        runtime_step = deepcopy(step)
        named_sources = []
        # Analyze, Inspect and Merge accept a search's source set in place of explicit document IDs.
        if 'sources' in readers and step['capability_id'] in (
            'document_analyze', CAPABILITY_TABULAR_INSPECT, CAPABILITY_TABULAR_MERGE, CAPABILITY_DOCUMENT_MERGE,
        ):
            named_sources = read_complete_input(readers['sources'])
            if not named_sources:
                raise ResultUnavailableError('result_source_selection_empty')
            runtime_step['arguments']['document_ids'] = [
                source['document_id'] for source in named_sources
            ]
            if len(set(runtime_step['arguments']['document_ids'])) != len(named_sources):
                raise ResultContractError('result_source_identity_ambiguous')
        document_ids = _collect_plan_document_ids([runtime_step])
        if step['capability_id'] == 'document_search' and not document_ids:
            document_ids = list(context.selected_document_ids)
        manifest = _dependency_source_manifest(context, document_ids, settings, cancel_probe)
        if named_sources:
            by_id = {source['document_id']: source for source in manifest}
            named_by = readers['sources'].reference.producer
            # Sources named earlier in this attempt must still be the version that step read.
            # A list reused from an earlier run or attempt only selects documents: they pass
            # the input check above and are read at their current version.
            same_attempt = (named_by.run_id, named_by.attempt_index) == (producer.run_id, producer.attempt_index)
            fields = ('scope', 'scope_id', 'source_version', 'source_revision') if same_attempt else ('scope', 'scope_id')
            for source in named_sources:
                current = by_id.get(source['document_id'], {})
                if any(current.get(field) != source.get(field) for field in fields) or (
                    same_attempt and source.get('content_sha256') is not None
                    and current.get('content_sha256') != source['content_sha256']
                ):
                    raise ResultUnavailableError('result_source_snapshot_changed')
        scoped = _dependency_adapter_context(context, manifest, step, input_fingerprint)
        scoped._execution_control = execution_control
        scoped.source_selection_reader = readers.get('sources') if named_sources else None
        binding_scope = getattr(context, 'step_model_scope', None)
        model_scope = (
            binding_scope(step, scoped)
            if callable(binding_scope) and step['role'] != 'render' else nullcontext()
        )
        # Render publishes files; generate_image publishes the one chat image it was approved
        # to create. Every other Gather or Reason step stays unable to publish anything.
        capability = get_capability(step['capability_id'], contract_version=DEPENDENCY_PLAN_CONTRACT_VERSION)
        publishes = step['role'] == 'render' or (capability or {}).get('publishes_generated_images') is True
        # An action or agent step may save a file only through a function its plugin declares as a
        # publisher (from 1.0.478); what those save is recorded here, never read from a model's text.
        publications = StepPublications(
            run_id=context.run_id, step_id=step['step_id'], user_id=user_id,
            conversation_id=context.conversation_id,
        ) if (capability or {}).get('runs_file_publishers') is True else None
        with (
            public_chat_execution_scope(scoped, user_id, settings),
            orchestration_file_policy(allow_generated_files=publishes),
            step_publications_scope(publications), model_scope,
        ):
            if step['capability_id'] == 'render_file':
                result = _render_dependency_step(
                    runtime_step, scoped, settings=settings, user_id=user_id, cancel_requested=cancel_probe,
                )
            elif step['capability_id'] == CAPABILITY_TABULAR_ANALYZE:
                bridge = _native_step_bridge(runtime_step, scoped, settings)
                if native_pending is None:
                    result = bridge.execute(
                        runtime_step, scoped, settings=settings, user_id=user_id,
                        emit=emit, cancel_requested=cancel_probe,
                    )
                else:
                    result = bridge.resume(
                        runtime_step, scoped, native_pending, settings=settings, user_id=user_id,
                        emit=emit, cancel_requested=cancel_probe,
                    )
            else:
                adapter = resolver(step['capability_id'])
                if not callable(adapter):
                    raise ResultContractError('result_adapter_unavailable')
                result = adapter(
                    runtime_step, scoped, settings=settings, user_id=user_id,
                    emit=emit, cancel_requested=cancel_probe,
                )
            if isinstance(result, dict) and result.get('status') == STEP_STATUS_FAILED:
                # A step that returns failed, as against one that raises, left no record of
                # why (run 10: deep research and a document analysis ended as step_failed
                # with nothing else logged). The cause is the adapter's own code and text.
                cause = result.pop('failure_cause', None)
                cause = cause if isinstance(cause, dict) else {}
                log_event(
                    f'{_LOG_PREFIX} A step returned failed.',
                    level=logging.WARNING,
                    extra={
                        **_step_log_context(context, step),
                        'failure_code': (result.get('failure') or {}).get('code'),
                        'failure_code_stated': isinstance(result.get('failure'), dict),
                        'reason': cause.get('reason'),
                        'error_type': cause.get('error_type'),
                        'execution_code': cause.get('execution_code'),
                        'error_site': cause.get('error_site'),
                    },
                )
            elif isinstance(result, dict):
                result.pop('failure_cause', None)
            if isinstance(result, dict) and step.get('model_binding') and step['role'] != 'render':
                # The executed binding, including the reasoning the provider actually accepted.
                result['model_binding'] = deepcopy(step['model_binding'])
                model = getattr(scoped, 'step_model', None)
                if model is not None:
                    result['model_binding']['selection'] = model.answer_model_selection()
                    result['model_binding']['reasoning'] = deepcopy(model.reasoning_resolution)
        context.token_usage = scoped.token_usage
        if hasattr(scoped, 'prompt_token_usage'):
            context.prompt_token_usage = scoped.prompt_token_usage
        if step['role'] != 'render':
            assert_current_request_sources_available(user_id)
        if after_return():
            raise MixedSourceCancellationError('orchestration_step')
        if type(result) is not dict or result.get('status') not in (
            STEP_STATUS_COMPLETED, STEP_STATUS_PARTIAL, STEP_STATUS_PENDING, STEP_STATUS_WAITING,
            STEP_STATUS_FAILED, STEP_STATUS_CANCELLED,
        ):
            raise ResultContractError('result_contract_invalid')
        if step['role'] != 'render' and (
            result.get('artifacts') or any(entry.get('generated_artifacts') for entry in result.get('evidence') or [])
        ):
            raise OrchestrationFilePolicyError()
        saved_files = publications.cards() if publications is not None else []
        if saved_files and result['status'] in (STEP_STATUS_COMPLETED, STEP_STATUS_PARTIAL):
            result[PUBLISHED_FILES_KEY] = saved_files
        if step['role'] == 'render':
            return _validate_render_step_result(step, result)
        task = result.get('task_result')
        if result.get("status") == STEP_STATUS_WAITING and (result.get("wait") or {}).get("kind") in {"action_credentials", "user_input"}:
            from functions_orchestration_result_contracts import TaskResult

            task = TaskResult(context.result_producer(step), step["role"], "pending", ())
        if result['status'] in (STEP_STATUS_FAILED, STEP_STATUS_CANCELLED):
            if result['status'] == STEP_STATUS_FAILED and task is not None:
                validate_task_diagnostics(step, context, task)
            return result
        if task is None and step['role'] == 'gather':
            gathered_ids = list(dict.fromkeys(
                entry['document_id'] for entry in [*(result.get('evidence') or []), *(result.get('citations') or [])]
                if isinstance(entry, dict) and entry.get('document_id')
            )) if step['capability_id'] == 'document_search' else []
            bound_document_action = (
                step['capability_id'] == 'action_invoke' and bool(runtime_step['arguments'].get('document_ids'))
            )
            if bound_document_action:
                gathered_ids = list(document_ids)
            manifest = _dependency_source_manifest(context, gathered_ids, settings, after_return)
            if is_debug_enabled():
                log_event('[ORCHESTRATION_EXECUTOR] Gather source handoff verified.', extra={
                    **_step_log_context(context, step), 'stage': 'gather_source_handoff',
                    'planned_source_count': len(document_ids), 'source_count': len(manifest),
                    'bound_document_action': bound_document_action,
                })
            task = retain_gather_result(step, scoped, result, source_manifest=manifest)
        validate_task_outputs(step, context, task)
        if task.status == 'pending':
            if type(result.get('wait')) is not dict or not result['wait']:
                raise ResultContractError('result_wait_required')
            result['status'] = STEP_STATUS_WAITING
        elif task.status in ('complete', 'partial'):
            result['status'] = STEP_STATUS_COMPLETED if task.status == 'complete' else STEP_STATUS_PARTIAL
        else:
            raise ResultContractError('result_not_ready')
        result['task_result'] = task
        return result
    except (MixedSourceCancellationError, OrchestrationExecutionStopped):
        raise
    except ModelProviderUnavailableError as exc:
        # The step's own model request met a rate limit, an outage, a timeout or a lost
        # connection. The step is settled here as failed with that typed code, never left
        # running (from 1.0.89; run 18: FDA-11), and the retry in place waits the provider.
        failure = safe_failure(exc.failure)
        log_event(
            f"{_LOG_PREFIX} A step's model request met a provider condition that passes.",
            level=logging.WARNING,
            extra={
                **_step_log_context(context, step), 'failure_code': failure['code'],
                'provider_status': failure.get('provider_status'),
                'retry_after_seconds': failure.get('retry_after_seconds'), 'stage': exc.stage,
            },
        )
        failed = build_step_result(
            status=STEP_STATUS_FAILED, failure=failure, summary=failure['message'], error=failure['message'],
        )
        failed[MODEL_REQUEST_FAILED] = True
        return failed
    except Exception as exc:
        unverified = source_verification_failure(exc) if _reads_only(step) else None
        if unverified is not None:
            # A source check that did not answer: a typed failure the retry in place asks again,
            # never an interrupted attempt (from 1.0.223).
            log_event(
                f'{_LOG_PREFIX} A source a step reads could not be confirmed; its service did not answer.',
                level=logging.WARNING,
                extra={
                    **_step_log_context(context, step), 'error_type': type(exc).__name__,
                    'failure_code': unverified['code'], 'execution_code': unverified.get('execution_code'),
                },
            )
            failed = build_step_result(
                status=STEP_STATUS_FAILED, failure=unverified, summary=unverified['message'],
                error=unverified['message'],
            )
            failed[SOURCE_READ_FAILED] = True
            return failed
        _raise_dependency_service_failure(step, exc)
        if isinstance(exc, OrchestrationFilePolicyError):
            failure = build_failure('file_publication_not_allowed')
        elif isinstance(exc, (ResultUnavailableError, ElicitationContextError, PermissionError, ScreeningError)):
            failure = access_failure(exc, capability_id=step['capability_id'])
        elif isinstance(exc, PartialInputNotAcceptedError):
            failure = build_failure('input_partial_not_accepted')
        elif step['capability_id'] == 'document_search' and isinstance(exc, CollectionSizeError):
            failure = build_failure('search_result_too_large')
        elif isinstance(exc, ResultContractError):
            # A step that did not produce an output its plan declares produces the same
            # outputs from the same inputs: the server does not start that attempt again
            # by itself (from 0.261.514). The person may still ask for it.
            failure = build_failure(
                'result_invalid',
                repeats_on_retry=True if _error_code(exc) == 'result_output_missing' else None,
            )
        else:
            # A provider run that ended on its own limit or refusal carries that code beside
            # the error's sentence: the one provider-condition policy types it (from 1.0.162).
            failure = provider_run_condition_of(exc) or failure_from_exception(exc)
        log_event(
            f'{_LOG_PREFIX} A dependency-bound step could not complete.',
            level=logging.WARNING,
            extra={
                **_step_log_context(context, step), 'error_type': type(exc).__name__,
                'failure_code': failure['code'], 'execution_code': _error_code(exc),
                'authority_reason': _authority_reason(exc),
                **_partial_input_log_fields(exc),
            },
        )
        failed = build_step_result(
            status=STEP_STATUS_FAILED, failure=failure, summary=failure['message'], error=failure['message'],
        )
        if isinstance(exc, PartialInputNotAcceptedError):
            # What the progress ledger needs to decide a recovery; server identifiers only.
            failed['observation'] = {'producer_step_id': exc.producer_step_id}
        return failed


def _dependency_adapter(capability_id):
    if capability_id == 'render_file':
        return _render_dependency_step
    return _default_get_adapter(capability_id, contract_version=DEPENDENCY_PLAN_CONTRACT_VERSION)


def _validate_render_step_result(step, result):
    """Files are service-verified deliveries, never fabricated typed data outputs."""
    if (
        type(result) is not dict or result.get('task_result') is not None
        or result.get('evidence') or result.get('notes') or result.get('citations')
    ):
        raise ResultContractError('result_contract_invalid')
    status = result.get('status')
    if status not in (STEP_STATUS_COMPLETED, STEP_STATUS_WAITING, STEP_STATUS_FAILED, STEP_STATUS_CANCELLED):
        raise ResultContractError('result_contract_invalid')
    if status in (STEP_STATUS_FAILED, STEP_STATUS_CANCELLED):
        if result.get('artifacts'):
            raise ResultContractError('result_contract_invalid')
        return result
    outputs = result.get('outputs')
    if status == STEP_STATUS_WAITING and type(outputs) is list and not outputs:
        # A committed file's DTO can be withheld after an uncertain read. Keep
        # only the admitted identity; load the output contract only when rendering runs.
        from functions_orchestration_output_store import _OUTPUT_ID

        wait = result.get('wait')
        error = result.get('output_error')
        if (
            result.get('artifacts') or result.get('failure') is not None
            or type(wait) is not dict or wait.get('kind') != 'orchestration_output'
            or type(wait.get('output_id')) is not str or _OUTPUT_ID.fullmatch(wait['output_id']) is None
            or type(error) is not dict or error.get('retryable') is not True
            or type(error.get('code')) is not str or not error['code']
            or ('error_code' in wait and wait['error_code'] != error['code'])
        ):
            raise ResultContractError('result_wait_required')
        return result
    if (
        type(outputs) is not list or len(outputs) != 1 or type(outputs[0]) is not dict
        or outputs[0].get('step_id') != step['step_id']
        or not isinstance(outputs[0].get('output_id'), str)
        or outputs[0].get('file_name') != secure_filename(step['arguments']['file_name'])
        or any(outputs[0].get(key) != step['arguments'][key] for key in ('output_format', 'profile'))
    ):
        raise ResultContractError('result_contract_invalid')
    if status == STEP_STATUS_COMPLETED:
        if (
            outputs[0].get('state') != 'completed' or outputs[0].get('available') is not True
            or type(result.get('artifacts')) is not list or len(result['artifacts']) != 1
        ):
            raise ResultContractError('result_contract_invalid')
    else:
        wait = result.get('wait')
        if (
            result.get('artifacts') or type(wait) is not dict
            or wait.get('kind') != 'orchestration_output'
            or wait.get('output_id') != outputs[0]['output_id']
        ):
            raise ResultContractError('result_wait_required')
    return result


def _context_rendering_service(context, *, settings, user_id):
    """Use only the initialized actor-bound service installed by the parent factory."""
    # Keep concrete output-service dependencies out of module import.
    from functions_orchestration_rendering import OrchestrationRenderingService

    service = context.rendering_service
    if not isinstance(service, OrchestrationRenderingService):
        raise ResultContractError('result_adapter_unavailable')
    if (
        service.results is not context.result_service
        or user_id != context.user_id or user_id != service.results.access.user_id
        or context.conversation_id != service.results.access.conversation_id
    ):
        raise ResultContractError('result_producer_mismatch')
    return service


def _dependency_file_outcomes(context, *, settings, user_id):
    """Project only current file outcomes and verified commits from the owning service."""
    if context.rendering_service is None:
        return [], []
    service = _context_rendering_service(context, settings=settings, user_id=user_id)
    return service.list_public_outputs(context.run_id), service.committed_artifacts(context.run_id)


def _log_output_wait_started(context, output_id, *, settings, user_id):
    """Record what a file step starts waiting on (from 1.0.19). Never changes the wait.

    Before, a run that waited on a file to its deadline left no record of the file, since when,
    who held its attempt or which attempt it was (item 70).
    """
    try:
        service = _context_rendering_service(context, settings=settings, user_id=user_id)
    except Exception:
        return
    facts = read_output_wait_facts(service, output_id)
    if facts is not None:
        log_output_wait(STAGE_WAIT_STARTED, facts)


def _waits_without_result(step, plan, context):
    """Whether a file step's text is an answer about a waited run whose result the plan never got."""
    outcomes = getattr(context, 'workflow_run_outcomes', None) or {}
    return any(
        (outcomes.get(source) or {}).get('result') != WORKFLOW_RUN_RESULT_IN_THIS_ANSWER
        for source in waited_run_file_sources(plan, step)
    )


def _render_dependency_step(
    step, context, *, settings, user_id, emit=None, cancel_requested=None, saved_result=None,
):
    # Rendering and its read-only resumer share the actual output service, not adapter tables.
    import functions_orchestration_rendering as rendering
    from functions_orchestration_execution_policy import orchestration_file_policy

    catalog = getattr(context, 'export_catalog', None)
    if catalog is not None and (
        step['arguments']['output_format'], step['arguments']['profile']
    ) not in admitted_export_pairs(catalog):
        raise ResultContractError('result_adapter_unavailable')
    arguments = {
        'service_factory': _context_rendering_service, 'resolve_inputs': resolve_step_inputs,
        'build_step_result': build_step_result, 'build_failure': build_failure,
        'settings': settings, 'user_id': user_id, 'cancel_requested': cancel_requested,
    }
    # The run that owns a file step makes every attempt at its file, the first and the ones
    # after an interrupted attempt (from 0.261.554). It holds the identity the file's results
    # are authorized with; the scheduler does not. A file that is already saved is only read.
    pending = saved_result is None or (
        type(saved_result) is dict and saved_result.get('status') == STEP_STATUS_WAITING
    )
    refusals = []

    def observe(facts):
        facts = dict(facts or {})
        refusal = facts.pop(rendering.RENDER_REFUSAL_FACT, None)
        if isinstance(refusal, dict):
            refusals.append(refusal)
        _log_render_attempt(context, step, facts)

    with orchestration_file_policy(allow_generated_files=pending):
        if saved_result is None:
            result = rendering.execute_render_file(step, context, **arguments, observe_render=observe)
        else:
            result = rendering.resume_render_file(
                step, context, saved_result, **arguments, observe_render=observe, continue_attempt=pending,
            )
    diagnostic = result.pop('render_diagnostic', None) if type(result) is dict else None
    if type(result) is dict and result.get('status') == STEP_STATUS_FAILED:
        refusal = refusals[-1] if refusals else None
        refusal_fields = (
            {'render_rule': refusal['rule'], **rendering.refusal_log_fields(refusal)} if refusal else None
        )
        _log_render_step_failure(
            context, step, result, diagnostic, resumed=saved_result is not None, refusal_fields=refusal_fields,
        )
        error = result.get('output_error') if type(result.get('output_error')) is dict else {}
        outputs = result.get('outputs') if type(result.get('outputs')) is list else []
        code = error.get('code') or (outputs[0].get('error_code') if outputs and type(outputs[0]) is dict else None)
        if type(result.get('failure')) is dict and rendering.render_refuses_content(code):
            # On 0.261.508 a PDF refused for its layout was rendered again unchanged by a second
            # attempt, with the two files that had already been delivered: twelve more minutes
            # for the same outcome.
            result['failure']['repeats_on_retry'] = True
            if refusals:
                # The rule the renderer refused the content for (from 1.0.2). It is what the
                # planner is given when it revises the plan, so the content is written again
                # to that rule and not rendered again as it stands.
                result['failure']['render_refusal'] = refusals[-1]
    result = _validate_render_step_result(step, result)
    if result['status'] == STEP_STATUS_WAITING:
        wait = result['wait']
        if saved_result is None:
            _log_output_wait_started(context, wait['output_id'], settings=settings, user_id=user_id)
        result['wait'] = {'kind': 'orchestration_output', 'output_id': wait['output_id']}
        if wait.get('error_code') is not None:
            result['wait']['error_code'] = wait['error_code']
    return result


def resume_native_dependency_step(
    step, context, *, settings, user_id, input_fingerprint, emit=None, cancel_requested=None,
):
    """Reopen one saved native wait once; the owning continuation commits the returned result."""
    if (
        context.plan_contract_version != DEPENDENCY_PLAN_CONTRACT_VERSION
        or user_id != context.user_id or step.get('capability_id') != CAPABILITY_TABULAR_ANALYZE
        or step.get('role') != 'reason' or step.get('enabled') is not True
    ):
        raise ResultContractError('result_producer_invalid')
    available = resolve_available_capability_ids(
        settings, allowed_ids=settings.get('chat_orchestration_enabled_capabilities'),
        request_context=_dependency_request_context(context),
        candidate_ids={CAPABILITY_TABULAR_ANALYZE}, contract_version=DEPENDENCY_PLAN_CONTRACT_VERSION,
        export_catalog=context.export_catalog,
    )
    if CAPABILITY_TABULAR_ANALYZE not in available:
        raise ResultContractError('result_adapter_unavailable')
    current_fingerprint = step_input_fingerprint(step, context, None, settings=settings)
    if type(input_fingerprint) is not str or input_fingerprint != current_fingerprint:
        raise ResultContractError('result_input_changed')
    task = context.task_results.get(step['step_id'])
    wait = context.pending_results.get(step['step_id'])
    validate_task_outputs(step, context, task)
    if task.status != 'pending' or type(wait) is not dict or not wait:
        raise ResultContractError('result_wait_required')
    if context.execution_deadline_at is not None:
        deadline = execution_deadline(context)
        if deadline.tzinfo is None:
            raise ResultContractError('result_deadline_invalid')
        if datetime.now(timezone.utc) >= deadline:
            return build_step_result(status=STEP_STATUS_FAILED, failure=build_failure('run_timeout'))
    pending = build_step_result(status=STEP_STATUS_WAITING, task_result=task, wait=wait)
    try:
        return _run_dependency_step(
            step, context, settings, user_id, emit, cancel_requested or (lambda: False),
            _dependency_adapter, input_fingerprint=input_fingerprint, native_pending=pending,
        )
    except MixedSourceCancellationError:
        return build_step_result(status=STEP_STATUS_CANCELLED, failure=build_failure('user_cancelled'))


def resume_waiting_dependency_step(
    step, context, *, settings, user_id, input_fingerprint, emit=None, cancel_requested=None,
    saved_result=None,
):
    """Refresh one authorized saved wait; never enter the ordinary producer resolver."""
    wait = context.pending_results.get(step['step_id'])
    if type(wait) is not dict:
        raise ResultContractError('result_wait_required')
    if wait.get("kind") in {"action_credentials", "user_input"}:
        from functions_action_credentials import authorize_request
        from functions_orchestration_adapters import _credential_step_continuation

        if (
            set(wait) != {"kind", "request_id"} or user_id != context.user_id
            or step.get("capability_id") not in {"action_invoke", "agent_invoke"}
        ):
            raise ResultContractError("result_wait_invalid")
        field_requests = getattr(context, "field_requests", None)
        if field_requests is not None and field_requests.owns(wait["request_id"], step["step_id"]):
            # The server's own form (from 1.0.268). Its outcome was settled when this execution
            # began, from the answer or from its expiry, and the question may be gone by now.
            if field_requests.waiting(wait["request_id"]):
                return build_step_result(
                    status=STEP_STATUS_WAITING, task_result=context.task_results[step["step_id"]],
                    wait=wait, summary="Waiting for your answers.",
                )
            return _run_dependency_step(
                step, context, settings=settings, user_id=user_id, emit=emit, cancel_probe=cancel_requested,
                resolver=_dependency_adapter, input_fingerprint=input_fingerprint,
            )
        try:
            identity = context.agent_execution_identity
            if (
                identity is None or identity.user_id != user_id
                or identity.conversation_id != context.conversation_id or not callable(identity.bridge)
            ):
                raise PermissionError("The credential execution identity is unavailable.")
            # Catalog authorization uses legacy request helpers, just like action invocation.
            with identity.bridge({}):
                if wait["kind"] == "user_input":
                    from functions_user_input import read_request

                    request = read_request(user_id, wait["request_id"])
                else:
                    request, _manifest = authorize_request(user_id, wait["request_id"])
        except Exception as error:
            log_event(
                f"{_LOG_PREFIX} Credential resume authorization failed.",
                level=logging.WARNING,
                extra={
                    **workflow_log_context(
                        run_id=context.run_id, conversation_id=context.conversation_id,
                        step_id=step["step_id"],
                    ),
                    "stage": "credential_resume_authorization", "error_type": type(error).__name__,
                },
            )
            raise
        descriptor = _credential_step_continuation(step, context)
        if any(
            request["continuation"].get(key) != descriptor.get(key) for key in ("run_id", "step_id", "checkpoint_id")
        ):
            raise ResultContractError("result_wait_invalid")
        if request["status"] in {"pending", "ready", "saving", "answered"}:
            # A sibling's explicit Continue never consumes this credential interaction.
            return build_step_result(
                status=STEP_STATUS_WAITING, task_result=context.task_results[step["step_id"]],
                wait=wait, summary="Waiting for your answers." if wait["kind"] == "user_input" else "Waiting for personal action credentials.",
            )
        if request["status"] != "continuing":
            raise ResultContractError("result_wait_invalid")
        # The adapter's SK journal resumes the paused tool; completed sibling
        # steps continue to come from ContinuationCheckpoints.
        return _run_dependency_step(
            step, context, settings=settings, user_id=user_id, emit=emit, cancel_probe=cancel_requested,
            resolver=_dependency_adapter, input_fingerprint=input_fingerprint,
        )
    if wait.get('kind') == 'native_tabular_compute':
        return resume_native_dependency_step(
            step, context, settings=settings, user_id=user_id, input_fingerprint=input_fingerprint,
            emit=emit, cancel_requested=cancel_requested,
        )
    if wait.get('kind') == 'orchestration_output':
        if (
            context.plan_contract_version != 2 or user_id != context.user_id
            or step.get('capability_id') != 'render_file' or step.get('role') != 'render'
            or step.get('enabled') is not True
            or input_fingerprint != step_input_fingerprint(step, context, None, settings=settings)
        ):
            raise ResultContractError('result_input_changed')
        if (
            type(saved_result) is not dict or saved_result.get('status') != STEP_STATUS_WAITING
            or type(saved_result.get('wait')) is not dict
            or saved_result['wait'].get('kind') != 'orchestration_output'
            or saved_result['wait'].get('output_id') != wait.get('output_id')
        ):
            raise ResultContractError('result_wait_invalid')
        return _render_dependency_step(
            step, context, settings=settings, user_id=user_id, cancel_requested=cancel_requested,
            saved_result=saved_result,
        )
    if wait.get('kind') == SAVED_WORKFLOW_RUN_WAIT_KIND:
        from functions_orchestration_workflow_runs import resume_workflow_run_wait

        return resume_workflow_run_wait(
            step, context, settings=settings, user_id=user_id, input_fingerprint=input_fingerprint,
            cancel_requested=cancel_requested, saved_result=saved_result,
        )
    if (
        context.plan_contract_version != 2 or user_id != context.user_id
        or step.get('role') not in ('gather', 'reason') or step.get('enabled') is not True
        or set(wait) != {'kind', 'input_fingerprint'} or wait['kind'] != 'orchestration_result'
        or wait['input_fingerprint'] != input_fingerprint
        or step_input_fingerprint(step, context, None, settings=settings) != input_fingerprint
    ):
        raise ResultContractError('result_wait_invalid')
    task = context.task_results.get(step['step_id'])
    validate_task_outputs(step, context, task)
    if task.status != 'pending' or task.outputs:
        raise ResultContractError('result_wait_invalid')
    if callable(cancel_requested) and cancel_requested():
        return build_step_result(status=STEP_STATUS_CANCELLED, failure=build_failure('user_cancelled'))
    if type(context.execution_deadline_at) is not str:
        raise ResultContractError('result_deadline_invalid')
    deadline = execution_deadline(context)
    if deadline.tzinfo is None:
        raise ResultContractError('result_deadline_invalid')
    if datetime.now(timezone.utc) >= deadline:
        return build_step_result(status=STEP_STATUS_FAILED, failure=build_failure('run_timeout'))
    service = require_result_service(context)
    resolve_step_inputs(step, context)
    _dependency_source_manifest(context, _collect_plan_document_ids([step]), settings, cancel_requested)
    completed = service.recover_task_result(producer=task.producer, input_fingerprint=input_fingerprint)
    if completed is None:
        return build_step_result(
            status=STEP_STATUS_WAITING, task_result=task, wait=wait,
            summary='Waiting for the retained producer result.',
        )
    validate_task_outputs(step, context, completed)
    return build_step_result(
        status=STEP_STATUS_PARTIAL if completed.status == 'partial' else STEP_STATUS_COMPLETED,
        task_result=completed, summary='Recovered the retained producer result.',
    )


def _execute_dependency_plan(
    plan, context, *, settings, user_id, emit, cancel_requested, persist, get_adapter, checkpoints,
):
    settings = settings or {}
    if user_id != context.user_id or any(
        plan.get(name, getattr(context, name)) != getattr(context, name)
        for name in ('run_id', 'conversation_id', 'user_id')
    ):
        raise ResultUnavailableError('result_owner_mismatch')
    service = require_result_service(context)
    available = resolve_available_capability_ids(
        settings, allowed_ids=settings.get('chat_orchestration_enabled_capabilities'),
        request_context=_dependency_request_context(context),
        candidate_ids={step.get('capability_id') for step in plan.get('steps') or []},
        contract_version=DEPENDENCY_PLAN_CONTRACT_VERSION,
        export_catalog=context.export_catalog,
    )
    # Whether the plan states where its person fields come from; one saved before 1.0.268 does not,
    # and runs as it did. Read here: the plan built below keeps only the plan's own contract.
    context.person_fields_stated = states_person_fields(plan)
    field_requests = getattr(context, 'field_requests', None) if context.person_fields_stated else None
    plan = validate_plan(
        plan, settings=settings, available_capability_ids=available,
        agent_names=[agent.get('name') for agent in context.agent_catalog or []],
        action_refs=[action.get('action_ref') for action in context.action_catalog],
        actions=context.action_catalog,
        existing_results=context.result_aliases, composition_profiles=context.composition_profiles,
        export_catalog=context.export_catalog, contract_version=DEPENDENCY_PLAN_CONTRACT_VERSION,
        seeds=getattr(context, 'seeds', None), workflow_step_preparers=build_workflow_step_preparers(),
    )
    steps = plan['steps']
    context.conversation_send_plan_revision = plan.get(
        'revision', getattr(context, 'conversation_send_plan_revision', 0),
    )
    # The server-computed run-step waits, and what a waited run step re-checks when it starts.
    context.workflow_run_waits = deepcopy(plan.get('workflow_run_waits') or {})
    context.plan_steps = deepcopy(steps)
    # What each step is to prepare for the person's approval, which its write gate holds it to.
    context.approval_functions = approval_functions(plan)
    context.workflow_run_headless = bool(context.workflow_run_waits) and plan_runs_headless(
        steps, settings, _dependency_request_context(context), export_catalog=context.export_catalog,
    )
    resolver = get_adapter or _dependency_adapter
    cancel_probe = _make_cancel_probe(cancel_requested)
    planned_ids = _collect_plan_document_ids([step for step in steps if step['enabled']])
    if any(
        step['enabled'] and step['capability_id'] == 'document_search' and not step['arguments'].get('document_ids')
        for step in steps
    ):
        planned_ids = list(dict.fromkeys([*planned_ids, *context.selected_document_ids]))
    step_timeout = step_timeout_seconds(settings)
    if context.execution_deadline_at is None:
        context.execution_deadline_at = initial_execution_deadline(datetime.now(timezone.utc), settings)
    context.execution_manifest = _dependency_source_manifest(context, planned_ids, settings, cancel_probe)
    if checkpoints is not None:
        context.durable_checkpoints = True
        checkpoints = checkpoints(context) if callable(checkpoints) else checkpoints
        checkpoints.initialize()
    context.completeness_store = getattr(checkpoints, 'store', None)
    context.completeness_binding = getattr(checkpoints, 'binding', None)
    context.completeness_final_step = (plan.get('final_response') or {}).get('step_id')
    # Whether an answer that states a gap in what was gathered may be held for another gather,
    # and if not, the condition that was not met (from 1.0.96), which the answer's record names.
    # An attempt that runs a round of the gap loop carries what that round was given
    # (``gap_round``; from 1.0.145; functions_gap_loop).
    context.gap_round = getattr(context, 'gap_round', None) if isinstance(getattr(context, 'gap_round', None), dict) else None
    context.gather_again_reason = gather_again_decision(
        settings, steps, attempt_index=getattr(context, 'attempt_index', 1),
        followed=getattr(context, 'failure_followed', False),
        final_step_id=context.completeness_final_step, gap_round=context.gap_round,
        hold_delivery=getattr(context, 'hold_delivery', False) is True,
    )
    context.gather_again_admitted = context.gather_again_reason is None
    # What each gather step of the turn returned, by step ID: how many sources its result cited
    # and a digest of each one's identity (from 1.0.145). A step this attempt reuses keeps what
    # its round saved; a step that runs records its own below. The planner is given the counts,
    # and a later round is asked for only after new sources.
    context.gather_evidence = {
        step_id: dict(facts) for step_id, facts in ((context.gap_round or {}).get('evidence') or {}).items()
        if isinstance(step_id, str) and isinstance(facts, dict)
    }
    context.gather_evidence.update({
        row['step_id']: deepcopy(row['gathered']) for row in (getattr(checkpoints, 'records', None) or ())
        if isinstance(row, dict) and isinstance(row.get('step_id'), str) and isinstance(row.get('gathered'), dict)
    })
    # What each gather step's searches and calls covered, by step ID (from 1.0.414;
    # functions_call_outcomes): the answer's check and the lines under the answer read it. A step
    # this attempt reuses keeps what its saved record states.
    context.request_coverage = {
        row['step_id']: deepcopy(row['request_coverage'])
        for row in (getattr(checkpoints, 'records', None) or ())
        if isinstance(row, dict) and isinstance(row.get('step_id'), str)
        and isinstance(row.get('request_coverage'), dict)
    }
    # Whether no attempt follows this one by itself: its answer is then delivered with what its
    # check found stated, never lost to the check alone (from 1.0.85).
    context.final_attempt = attempt_is_final(settings, attempt_index=getattr(context, 'attempt_index', 1))
    context.completeness_final_output = (plan.get('final_response') or {}).get('output_name')
    context.completeness_context_only_step_ids = context_only_review_step_ids(steps)
    context.completeness_plan_scope = [
        {'enabled': step['enabled'], 'instruction': step.get('arguments', {}).get('instruction', step.get('title', ''))}
        for step in steps
    ]
    deadline = execution_deadline(context)
    if deadline.tzinfo is None:
        raise ResultContractError('result_deadline_invalid')
    _persist(persist, 'run', {
        'run_id': context.run_id, 'status': PLAN_STATUS_RUNNING,
        'started_at': (
            checkpoints.record.get('started_at') if getattr(checkpoints, 'continuing', False) else None
        ) or _now_iso(),
        'planner_contract_version': DEPENDENCY_PLAN_CONTRACT_VERSION,
        'execution_deadline_at': context.execution_deadline_at,
    })
    records, statuses, hints = [], {}, []
    context.step_statuses = statuses
    if field_requests is not None:
        field_requests.settle(context)

    def asks_the_person(step):
        return field_requests is not None and step['enabled'] and bool(asked_points(step))

    hint_limit = _replan_hint_limit(settings)
    context.accepted_partial_inputs = set()
    # Steps that ran an action whose functions only read, added by the action adapter.
    context.read_only_action_steps = set()
    context.workflow_proposal_outcomes = {}
    context.workflow_run_outcomes = {}
    # Where this context's ledger entries belong: this run and, below, the running step.
    ledger_place = bind_ledger_scope(ledger_of(context), run_id=context.run_id)
    context.ledger_place = ledger_place
    ledger = ProgressLedger(settings, context)
    # The last attempt asks it whether one more check of an answer still follows (from 1.0.85).
    context.progress_ledger = ledger
    context._completed_result_step_ids = set()
    context._failed_result_step_ids = set()
    context.artifacts = []
    cancelled = False

    def save(record):
        if checkpoints is not None:
            checkpoints.save_step(record)
        else:
            _persist(persist, 'step', record)

    # Each step keeps its place in the plan; a step that asks the person runs after the others.
    for position, (index, step) in enumerate(execution_order(steps, asks_the_person)):
        step_id = step['step_id']
        ledger_place.update(step_id=step_id, capability_id=step['capability_id'])
        context.step_token_usage = {}
        context.step_model_usage = []
        # The answer request this step made in this execution, when it made one.
        answer_fill = None
        started_at, completed_at, elapsed = None, None, 0
        reused = None
        # Whether an adapter produced this step's result in this execution, fresh or resumed
        # from its wait, rather than restoring a saved one (the gap loop's evidence; 1.0.145).
        ran = False
        result = None
        if cancelled or cancel_probe():
            cancelled = True
            result = build_step_result(status=STEP_STATUS_CANCELLED, failure=build_failure('user_cancelled'))
        elif not step['enabled']:
            result = build_step_result(status=STEP_STATUS_SKIPPED, summary='Step is disabled.')
        elif any(statuses.get(dependency) == STEP_STATUS_WAITING for dependency in step['depends_on']):
            result = build_step_result(status=STEP_STATUS_WAITING, summary='Waiting for required results.')
        elif asks_the_person(step) and field_requests.held_by_another(step):
            # The run's one form asks for this step's fields too. The step that raised it holds it.
            result = build_step_result(status=STEP_STATUS_WAITING, summary='Waiting for your answers.')
        elif any(
            statuses.get(dependency) not in (STEP_STATUS_COMPLETED, STEP_STATUS_PARTIAL)
            # A producer bound only through optional inputs may fail; the consumer discloses it.
            and dependency not in optional_input_producers(step)
            for dependency in step['depends_on']
        ):
            result = build_step_result(
                status=STEP_STATUS_SKIPPED, failure=build_failure('dependency_unavailable'),
                summary=build_failure('dependency_unavailable')['message'],
            )
        elif _waits_without_result(step, plan, context):
            # The wait ended without the run's result, so the answer only says where it will
            # appear, and a file of that answer would hold nothing of the workflow (run 26).
            failure = build_failure('workflow_run_file_not_made', repeats_on_retry=True)
            result = build_step_result(status=STEP_STATUS_SKIPPED, failure=failure, summary=failure['message'])
        else:
            resolve_elicitation_references(
                context.elicitation_references, user_id, context.conversation_id, settings=settings,
            )
            revalidate = context.revalidate_conversation_context
            if callable(revalidate):
                revalidate()
            previous = checkpoints.previous_terminal_result(step) if checkpoints is not None else None
            reused, unverified = (
                _checked_reuse(checkpoints, step, cancel_probe)
                if checkpoints is not None and previous is None else (None, None)
            )
            input_fingerprint = step_input_fingerprint(
                step, context, checkpoints.binding if checkpoints is not None else None, settings=settings,
            )
            if previous is not None:
                result = previous
            elif unverified is not None:
                result = build_step_result(
                    status=STEP_STATUS_FAILED, failure=unverified, summary=unverified['message'],
                    error=unverified['message'],
                )
            elif reused and reused['result']['status'] == STEP_STATUS_WAITING:
                if not checkpoints.continuing:
                    raise CheckpointError('result_not_ready')
                restore_context(context, reused)
                ran = True
                resumed_before = begin_step_observations(getattr(context, 'model_observations', None))
                try:
                    result = resume_waiting_dependency_step(
                        step, context, settings=settings, user_id=user_id,
                        input_fingerprint=reused['input_fingerprint'], emit=emit, cancel_requested=cancel_probe,
                        saved_result=reused['result'],
                    )
                    # A step continued after its wait can write the answer then.
                    answer_fill = step_answer_context_fill(end_step_observations(
                        resumed_before, getattr(context, 'model_observations', None),
                    ))
                except (
                    ResultContractError, ResultUnavailableError, PermissionError, ScreeningError,
                    WorkflowResultIntegrityError, WorkflowResultStorageUnavailableError,
                ) as exc:
                    _raise_dependency_service_failure(step, exc)
                    if step['role'] == 'render':
                        raise
                    failure = access_failure(exc)
                    log_event(
                        f'{_LOG_PREFIX} A saved wait could not be resumed.',
                        level=logging.WARNING,
                        extra={
                            **_step_log_context(context, step), 'error_type': type(exc).__name__,
                            'failure_code': failure['code'], 'execution_code': _error_code(exc),
                            'authority_reason': _authority_reason(exc),
                        },
                    )
                    result = build_step_result(status=STEP_STATUS_FAILED, failure=failure)
                task = result.get('task_result')
                if result['status'] in (STEP_STATUS_COMPLETED, STEP_STATUS_PARTIAL, STEP_STATUS_WAITING):
                    if step['role'] == 'render':
                        _validate_render_step_result(step, result)
                    else:
                        validate_task_outputs(step, context, task)
                        context.task_results[step_id] = task
                    if result['status'] == STEP_STATUS_WAITING:
                        context.pending_results[step_id] = deepcopy(result['wait'])
                    else:
                        context.pending_results.pop(step_id, None)
                    checkpoints.commit(step, result, input_fingerprint)
                else:
                    context.task_results.pop(step_id, None)
                    context.pending_results.pop(step_id, None)
                reused = None
            elif reused:
                restore_context(context, reused)
                if step['role'] == 'render':
                    result = _render_dependency_step(
                        step, context, settings=settings, user_id=user_id,
                        cancel_requested=cancel_probe, saved_result=reused['result'],
                    )
                    if result['status'] == STEP_STATUS_COMPLETED:
                        context.pending_results.pop(step_id, None)
                        checkpoints.commit(step, result, input_fingerprint, reused=reused)
                else:
                    result = decode_step_result(reused['result'])
                    validate_task_outputs(step, context, result['task_result'], reused=True)
                    context.pending_results.pop(step_id, None)
                    checkpoints.commit(step, result, input_fingerprint, reused=reused)
            elif step_id in context.task_results:
                task = context.task_results[step_id]
                validate_task_outputs(step, context, task)
                if task.status == 'pending' and not context.pending_results.get(step_id):
                    raise ResultContractError('result_wait_required')
                result = build_step_result(
                    status=STEP_STATUS_WAITING if task.status == 'pending' else (
                        STEP_STATUS_PARTIAL if task.status == 'partial' else STEP_STATUS_COMPLETED
                    ), task_result=task, wait=context.pending_results.get(step_id),
                    summary='Retained task result; producer was not repeated.',
                )
                if task.status != 'pending':
                    context.pending_results.pop(step_id, None)
                if checkpoints is not None:
                    checkpoints.commit(step, result, input_fingerprint)
            elif datetime.now(timezone.utc) >= deadline:
                result = build_step_result(status=STEP_STATUS_FAILED, failure=build_failure('run_timeout'))
            else:
                started_at = _now_iso()
                started = time.monotonic()
                # The time the step waits for the planner's decision about a gap its answer
                # states is not the step's own (from 1.0.145): the step's budget stops for it,
                # the run's deadline does not (functions_orchestration_composition._ask_about_gap).
                paused = [0.0]
                context.step_budget_paused = paused
                ran = True
                reason = None
                # A time budget first noticed only after the step's work had returned.
                overrun = None
                usage_before = deepcopy(context.token_usage)
                prompt_usage_before = deepcopy(getattr(context, 'prompt_token_usage', {}) or {})
                observations_before = begin_step_observations(getattr(context, 'model_observations', None))

                def step_cancel():
                    nonlocal reason
                    if reason:
                        return True
                    if cancel_probe():
                        reason = 'user_cancelled'
                    elif datetime.now(timezone.utc) >= deadline:
                        reason = 'run_timeout'
                    elif time.monotonic() - started - paused[0] >= step_timeout:
                        reason = 'step_timeout'
                    return reason is not None

                def finished_stop():
                    """After the work returned: a cancellation still discards it, an overrun does not."""
                    nonlocal overrun
                    observed = reason
                    if not step_cancel():
                        return False
                    if reason == overrun or (observed is None and reason in _BUDGET_STOP_REASONS):
                        overrun = reason
                        return False
                    return True

                execution_control = OrchestrationExecutionControl(
                    step_deadline=started + step_timeout, run_deadline=deadline,
                    cancel_requested=step_cancel, monotonic=lambda: time.monotonic() - paused[0],
                    utcnow=lambda: datetime.now(timezone.utc),
                )
                running = _step_record(context, step, index, STEP_STATUS_RUNNING, None, started_at, None, 0)
                running.update({
                    'result_producer': context.result_producer(step).to_dict(),
                    'input_fingerprint': input_fingerprint,
                })
                if checkpoints is not None:
                    checkpoints.begin_step(step, input_fingerprint)
                save(running)
                _emit(emit, {'type': 'step', 'phase': STEP_STATUS_RUNNING, **running, 'completed': position, 'total': len(steps)})
                try:
                    result = _run_dependency_step(
                        step, context, settings, user_id, emit, step_cancel, resolver,
                        input_fingerprint=input_fingerprint, finished_stop=finished_stop,
                        execution_control=execution_control,
                    )
                    # A transient failure is retried in place under the one provider wait
                    # policy every model call shares (from 1.0.128; before, once): the
                    # provider's wait, again and again while the waits fit in the step's
                    # budget and in the time the step has left. A wait the time left cannot
                    # hold is not started: the deadline that leaves no room for it ends the
                    # step, as the step's or the run's timeout, at once.
                    waits = ProviderWaitBudget()
                    while _should_retry_transient(step, result, step_cancel):
                        delay = waits.next_wait(
                            result.get('failure'), available=execution_control.remaining_seconds(),
                        )
                        if delay is None:
                            if waits.outlasts_available:
                                step_left = step_timeout - (time.monotonic() - started - paused[0])
                                run_left = (deadline - datetime.now(timezone.utc)).total_seconds()
                                reason = 'run_timeout' if run_left <= step_left else 'step_timeout'
                            break
                        _log_transient_retry(context, step, result, delay=delay, waits=waits)
                        _emit(emit, {
                            'type': 'step', 'phase': STEP_STATUS_RUNNING, **running,
                            'summary': _TRANSIENT_RETRY_SUMMARY, 'completed': position, 'total': len(steps),
                        })
                        if not _pause_before_retry(step_cancel, delay=delay):
                            break
                        result = _run_dependency_step(
                            step, context, settings, user_id, emit, step_cancel, resolver,
                            input_fingerprint=input_fingerprint, finished_stop=finished_stop,
                            execution_control=execution_control,
                        )
                    # A typed failure is an observation: apply the one recovery the server
                    # defines for it and run the step again, bounded by the progress ledger.
                    while result.get('status') == STEP_STATUS_FAILED and not step_cancel():
                        recovery = ledger.recover(step, result, context)
                        if recovery is None:
                            break
                        _emit(emit, {
                            'type': 'step', 'phase': STEP_STATUS_RUNNING, **running,
                            'summary': recovery['summary'], 'completed': position, 'total': len(steps),
                        })
                        result = _run_dependency_step(
                            step, context, settings, user_id, emit, step_cancel, resolver,
                            input_fingerprint=input_fingerprint, finished_stop=finished_stop,
                            execution_control=execution_control,
                        )
                        ledger.settle(recovery, result)
                    if (
                        settings.get('enable_chat_orchestration_completeness_check', True)
                        and step_id == context.completeness_final_step
                        and step['capability_id'] != 'compose'
                        and result.get('status') in (STEP_STATUS_COMPLETED, STEP_STATUS_PARTIAL)
                    ):
                        # Optional final-report verification loads only in the execution path.
                        from functions_orchestration_composition import check_retained_final_response

                        result = check_retained_final_response(
                            step, result, context, settings=settings, emit=emit, cancel_requested=step_cancel,
                        )
                except (MixedSourceCancellationError, OrchestrationExecutionStopped):
                    step_cancel()
                    result = build_step_result(
                        status=STEP_STATUS_CANCELLED if reason == 'user_cancelled' else STEP_STATUS_FAILED,
                        failure=build_failure(reason or 'execution_interrupted'),
                    )
                # A stop the step's own work observed ends it. A time budget first noticed only
                # after that work returned does not discard a result it already finished and
                # committed (a rendered file is already stored and published by then).
                observed_reason = reason
                step_cancel()
                if reason and (
                    reason == overrun or (observed_reason is None and reason in _BUDGET_STOP_REASONS)
                ) and isinstance(result, dict) and result.get('status') in (
                    STEP_STATUS_COMPLETED, STEP_STATUS_PARTIAL, STEP_STATUS_WAITING,
                ):
                    _log_step_over_budget(context, step, reason, time.monotonic() - started - paused[0], step_timeout)
                elif reason:
                    result = build_step_result(
                        status=STEP_STATUS_CANCELLED if reason == 'user_cancelled' else STEP_STATUS_FAILED,
                        failure=build_failure(reason),
                    )
                context.step_token_usage = {
                    key: value - usage_before.get(key, 0)
                    for key, value in context.token_usage.items()
                    if type(value) is int and type(usage_before.get(key, 0)) is int
                }
                for key, value in (getattr(context, 'prompt_token_usage', {}) or {}).items():
                    if type(value) is int and type(prompt_usage_before.get(key, 0)) is int:
                        context.step_token_usage[key] = (
                            context.step_token_usage.get(key, 0) + value - prompt_usage_before.get(key, 0)
                        )
                context.step_model_usage = end_step_observations(
                    observations_before, getattr(context, 'model_observations', None),
                )
                answer_fill = step_answer_context_fill(context.step_model_usage)
                elapsed = int((time.monotonic() - started) * 1000)
                completed_at = None if result['status'] == STEP_STATUS_WAITING else _now_iso()
                task = result.get('task_result')
                if (task is not None or step['role'] == 'render') and result['status'] in (
                    STEP_STATUS_COMPLETED, STEP_STATUS_PARTIAL, STEP_STATUS_WAITING,
                ):
                    if task is not None:
                        context.task_results[step_id] = task
                    if result['status'] == STEP_STATUS_WAITING:
                        context.pending_results[step_id] = deepcopy(result['wait'])
                    else:
                        context.pending_results.pop(step_id, None)
                    if checkpoints is not None:
                        checkpoints.commit(step, result, input_fingerprint)
        status = result['status']
        if status == STEP_STATUS_CANCELLED:
            cancelled = True
        if status in (STEP_STATUS_FAILED, STEP_STATUS_CANCELLED):
            context._failed_result_step_ids.add(step_id)
            context.task_results.pop(step_id, None)
            context.pending_results.pop(step_id, None)
        if status in (STEP_STATUS_FAILED, STEP_STATUS_CANCELLED) or result.get('failure'):
            completeness = result.get('task_completeness')
            held_result = result.get('held_result')
            observation = result.get('observation')
            covered = result.get('request_coverage')
            # A waited run that failed, was cancelled or was left running when the user stopped the
            # plan was started: its step keeps saying so, for the answer's facts and the reply's note.
            run_sidecar = result.get('workflow_run') if step['capability_id'] == CAPABILITY_WORKFLOW_RUN else None
            delivery = {
                field: deepcopy(result[field]) for field in ('outputs', 'output_error')
                if step['role'] == 'render' and field in result
            }
            failure = safe_failure(
                result.get('failure') or build_failure('step_failed'), step_id=step_id,
                capability_id=step['capability_id'],
            )
            result = build_step_result(
                status=status, summary=failure['message'], failure=failure, error=failure['message'],
                task_result=result.get('task_result') if status == STEP_STATUS_FAILED else None,
                replan_hint=result.get('replan_hint'),
            )
            result.update(delivery)
            if isinstance(run_sidecar, dict):
                result['workflow_run'] = deepcopy(run_sidecar)
            if completeness:
                result['task_completeness'] = completeness
            if isinstance(held_result, dict):
                result['held_result'] = held_result
            if isinstance(observation, dict) and observation.get('code') in _recorded_observation_codes():
                # A step that failed on what it observed keeps the observation, so its step
                # record carries it to the plan revision (from 1.0.58: a filter whose values
                # lie outside the data, with each column's range).
                result['observation'] = deepcopy(observation)
            if isinstance(covered, dict):
                result['request_coverage'] = covered
            context.failures.append(failure)
        if result.get('replan_hint') and len(hints) < hint_limit:
            hints.append({'step_id': step_id, 'capability_id': step['capability_id'], 'hint': result['replan_hint']})
        statuses[step_id] = status
        if status in (STEP_STATUS_COMPLETED, STEP_STATUS_PARTIAL):
            context._completed_result_step_ids.add(step_id)
        if step['role'] == 'render' and status == STEP_STATUS_COMPLETED:
            context.artifacts.extend(deepcopy(result['artifacts']))
        result = _restore_workflow_proposal(step, context, status, result, settings=settings, user_id=user_id)
        if step['capability_id'] == CAPABILITY_WORKFLOW_PROPOSE:
            # The plan runs a proposal before every other step, so the answer that reports it
            # is given what its card will show (from 1.0.10).
            from functions_orchestration_workflows import workflow_proposal_outcome

            context.workflow_proposal_outcomes[step_id] = workflow_proposal_outcome(step, status, result)
        result = _restore_workflow_run(step, context, status, result, user_id=user_id)
        if step['capability_id'] == CAPABILITY_WORKFLOW_RUN:
            # Run steps run before every answer step, so each answer is told what became of them. An
            # answer that doesn't read a run the plan still waits for runs now, and is told as well.
            from functions_orchestration_workflow_runs import workflow_run_answer_fact

            fact = workflow_run_answer_fact(
                step, status, result, getattr(context, 'workflow_planning', None),
            )
            if fact is not None:
                context.workflow_run_outcomes[step_id] = fact
        result = _restore_workflow_results(step, context, status, result, user_id=user_id)
        result = _restore_workflow_handoff(step, context, status, result, settings=settings, user_id=user_id)
        context.step_budget_paused = None
        if ran and step['role'] == 'gather' and status in (STEP_STATUS_COMPLETED, STEP_STATUS_PARTIAL):
            # What this gather returned, for the gap loop (from 1.0.145; functions_gap_loop):
            # how many sources its result cited, and a digest of each one's identity. Its step
            # record keeps it, so an attempt continued after a wait or a restart still has it.
            context.gather_evidence[step_id] = gathered_evidence(result.get('citations'))
            result['gathered'] = deepcopy(context.gather_evidence[step_id])
        coverage = _step_coverage(step, status, result)
        if coverage is not None:
            context.request_coverage[step_id] = deepcopy(coverage)
            result['request_coverage'] = coverage
        elif status not in (STEP_STATUS_COMPLETED, STEP_STATUS_PARTIAL):
            context.request_coverage.pop(step_id, None)
        record = _step_record(context, step, index, status, result, started_at, completed_at, elapsed)
        record.update({
            'checkpoint_available': checkpoints is not None
            and (result.get('task_result') is not None or bool(result.get('outputs')))
            and status in (STEP_STATUS_COMPLETED, STEP_STATUS_PARTIAL, STEP_STATUS_WAITING),
            'token_usage': {} if reused else deepcopy(context.step_token_usage),
            'model_usage': [] if reused else deepcopy(getattr(context, 'step_model_usage', None) or []),
            # The step's fullest single request against its model's limit, for the Plan tab.
            'context_fill': None if reused else step_context_fill(getattr(context, 'step_model_usage', None)),
            # The request that wrote an answer in this step, which the reply's context ring
            # reads. A step that made none this time keeps the one its saved result came from
            # (from 1.0.334).
            'answer_context_fill': answer_fill or carried_answer_context_fill(
                step_id, getattr(checkpoints, 'records', None),
                getattr(context, 'inherited_answer_context_fills', None),
            ),
            'reused': bool(reused),
            'reused_from_run_id': (reused.get('provenance') or {}).get('run_id') if reused else None,
            'effects_uncertain': step['capability_id'] in _EFFECT_CAPABILITIES
            and status in (STEP_STATUS_FAILED, STEP_STATUS_CANCELLED)
            and record.get('action_read_only') is not True,
        })
        save(record)
        records.append(record)
        _record_step_ended(context, step, record, result)
        _emit(emit, {'type': 'step', 'phase': status, **record, 'completed': position + 1, 'total': len(steps)})

    records.sort(key=lambda record: record['step_index'])
    enabled = [step for step in steps if step['enabled']]
    required = [step for step in enabled if not step['optional']] or enabled
    # A step that waits on the run's form keeps the run open, optional or not: the form is shown.
    waiting = any(statuses[step['step_id']] == STEP_STATUS_WAITING for step in required) or any(
        statuses[step['step_id']] == STEP_STATUS_WAITING for step in enabled if asks_the_person(step)
    )
    complete = bool(required) and all(statuses[step['step_id']] == STEP_STATUS_COMPLETED for step in required)
    message, response_reference, citations = '', None, []
    authorized_references = set()
    finalization_authorized = False
    response_ready = not bool(plan.get('final_response'))
    if not cancelled:
        try:
            for task in context.task_results.values():
                if task.status in ('complete', 'partial'):
                    for reference in task.outputs:
                        service.open_result(reference, allow_partial=True, require_current_sources=True).recheck()
                        authorized_references.add(reference)
            if plan.get('final_response'):
                binding = InputBinding.from_dict(plan['final_response'])
                task = context.task_results.get(binding.step_id) if binding.step_id else None
                if binding.existing_result:
                    response_reference = context.result_aliases[binding.existing_result]
                elif task and task.status in ('complete', 'partial'):
                    response_reference = task.output(binding.output_name)
                else:
                    complete = False
                    waiting = waiting or bool(task and task.status == 'pending')
                if response_reference is not None:
                    reader = service.open_result(response_reference, allow_partial=True, require_current_sources=True)
                    message = read_complete_input(reader)
                    citations = read_result_document_citations(context, response_reference)
                    authorized_references.add(response_reference)
                    response_ready = (
                        response_reference.completeness.status == 'complete'
                        or narrative_result_ready(response_reference)
                    )
            finalization_authorized = True
        except (
            ResultContractError, ResultUnavailableError, PermissionError, ScreeningError,
            WorkflowResultIntegrityError, WorkflowResultStorageUnavailableError,
        ) as exc:
            raise_source_service_failure(exc)
            failure = access_failure(exc)
            log_event(
                f'{_LOG_PREFIX} Retained content could not be reauthorized for finalization.',
                level=logging.WARNING, extra={
                    'run_id': context.run_id, 'error_type': type(exc).__name__,
                    'failure_code': failure['code'], 'authority_reason': _authority_reason(exc),
                },
            )
            context.failures.append(failure)
            message, complete, response_reference, citations = '', False, None, []
            response_ready = False
            context.artifacts = []
    file_outputs, committed_artifacts = _dependency_file_outcomes(
        context, settings=settings, user_id=user_id,
    )
    accepted_steps = (
        _narrative_consumed_steps(steps, statuses, context, response_reference)
        if finalization_authorized else set()
    )
    complete = finalization_authorized and response_ready and bool(required) and all(
        statuses[step['step_id']] == STEP_STATUS_COMPLETED
        or (statuses[step['step_id']] == STEP_STATUS_PARTIAL and step['step_id'] in accepted_steps)
        for step in required
    )
    for step in required:
        if step['role'] == 'render' and sum(
            output.get('step_id') == step['step_id']
            and output.get('state') == 'completed' and output.get('available') is True
            for output in file_outputs
        ) != 1:
            complete = False
    # An image the user explicitly asked for is required even though its step is optional
    # work for the answer: a missing image must not be reported as a delivered request.
    if explicit_image_shortfalls(plan, statuses):
        complete = False
    partial = any(status in (STEP_STATUS_COMPLETED, STEP_STATUS_PARTIAL) for status in statuses.values())
    status = PLAN_STATUS_CANCELLED if cancelled else (
        PLAN_STATUS_WAITING if waiting else PLAN_STATUS_COMPLETED if complete else PLAN_STATUS_FAILED
    )
    outcome = 'cancelled' if cancelled else 'waiting' if waiting else (
        'completed' if complete else 'partial' if partial else 'failed'
    )
    answer_qualified = (
        outcome == 'partial'
        and response_reference is not None
        and not cancelled
        and all(
            output.get('state') == 'completed' and output.get('available') is True
            for output in file_outputs
        )
        and qualified_calculation_answer_ready(plan, response_reference, records)
    )
    if waiting:
        facts = build_failure('result_not_ready')['message']
    elif (cancelled or not complete) and not answer_qualified:
        if not context.failures:
            context.failures.append(build_failure('result_partial' if partial else 'result_invalid'))
        # Facts only: who acts next is decided when the attempt is closed, and the reply's
        # closing is written there (``failed_reply_closing``; from 1.0.190).
        facts = failure_explanation(
            context.failures, partial=partial, cancelled=cancelled, answered=bool(message),
        )
    else:
        facts = '' if message else (
            'The requested files are ready.' if committed_artifacts
            else 'The requested content is prepared. No downloadable files were created.'
        )
    if facts:
        message = f'{message}\n\n{facts}' if message else facts
    result_outputs = []
    for step in steps:
        task = context.task_results.get(step['step_id'])
        references = {reference.output_name: reference for reference in task.outputs} if task else {}
        for specification in step['outputs']:
            reference = references.get(specification['name'])
            authorized = reference is not None and reference in authorized_references
            result_outputs.append({
                'step_id': step['step_id'], 'name': specification['name'], 'kind': specification['kind'],
                'status': reference.completeness.status if authorized else (
                    'pending' if statuses[step['step_id']] == STEP_STATUS_WAITING else 'unavailable'
                ),
                **({'reference': reference.to_dict()} if authorized else {}),
            })
    run_result = {
        'run_id': context.run_id, 'plan_id': context.plan_id or plan.get('plan_id'),
        'conversation_id': context.conversation_id, 'planner_contract_version': DEPENDENCY_PLAN_CONTRACT_VERSION,
        'status': status, 'outcome': outcome, 'message': message, 'summary': message.split('\n', 1)[0][:600],
        'failure': context.failures[0] if context.failures else None, 'failures': list(context.failures),
        'evidence': [], 'citations': citations, 'artifacts': committed_artifacts,
        'notes': [], 'documents_touched': [],
        'capabilities_used': list(dict.fromkeys(
            step['capability_id'] for step in records if step['status'] in (STEP_STATUS_COMPLETED, STEP_STATUS_PARTIAL)
        )),
        'token_usage': dict(context.token_usage), 'steps': records, 'replan_hints': hints,
        'reauthorization': {'checked': not cancelled, 'reason': 'named_retained_results'},
        'completed_at': None if waiting else _now_iso(), 'error': None,
        'task_results': {step_id: task.to_dict() for step_id, task in context.task_results.items()},
        'outputs': file_outputs, 'result_outputs': result_outputs,
        'pending_results': deepcopy(context.pending_results),
        'execution_deadline_at': context.execution_deadline_at,
        'final_response': response_reference.to_dict() if response_reference else None,
        'delivery_facts': {'files': file_outputs},
        'answer_qualified': answer_qualified,
    }
    if ledger.entries:
        run_result['progress_ledger'] = ledger.to_list()
    _persist(persist, 'run', run_result)
    _emit(emit, {
        'type': 'run', 'phase': status, 'run_id': context.run_id, 'outcome': outcome, 'outputs': file_outputs,
    })
    return run_result
