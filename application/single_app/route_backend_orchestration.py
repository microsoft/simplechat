# route_backend_orchestration.py

"""
The V2 chat orchestration endpoints.

Two phases, deliberately two requests. The plan is durable in Cosmos between them, which
buys three things a single long-lived stream could not: a dropped connection cannot lose a
plan the user was reading, editing a plan before it runs is an ordinary request rather than
a message shoved back up a live stream, and re-planning after a question is answered is
just another call to the same endpoint.

It also means none of this touches ``route_backend_chats.py``. That file is over 24,000
lines and carries the entire existing chat contract; adding a second execution model to it
would put every existing conversation at risk for a feature that is off by default.

Request data is captured before streaming. The planning stream retains authenticated
request context for model authorization after canonical turn state is restored.
Execution workers receive explicit identity and model bindings, never Flask state.
Every plan uses the Gather / Reason / Render contract; Auto model routing binds and
enforces each model-backed step. Execution streams share chat's content-check event
filtering, and removed or pending replies hide their run files from history projections.

A saved run from the removed legacy plan contract is never opened, run, retried, edited,
restored or continued. Every by-id route answers it with HTTP 409 and the one stable
``LEGACY_PLAN_MESSAGE``, and conversation run listings omit it.

In a shared conversation the person who started it plans in a hidden backing conversation
with the shared conversation's id; the question and each final answer are mirrored into the
shared thread for every participant (0.261.270).

Version: 1.0.189
Referenced failed-turn source continuation added in: 0.261.437
The planner decides about a gap a held answer states, while the answer step waits, in: 1.0.145
"""

import hashlib
import hmac
import json
import logging
import os
import queue
import threading
import time
import uuid
from action_credential_deadline import execution_deadline, form_waits_over
from copy import deepcopy
from contextlib import ExitStack
from agent_execution_context import capture_execution_identity
from datetime import datetime, timezone
from contextvars import ContextVar
from functools import wraps

from azure.cosmos import exceptions
from azure.core.exceptions import AzureError
from azure.core import MatchConditions
from azure.cosmos.exceptions import CosmosResourceNotFoundError
from flask import Response, copy_current_request_context, g, has_request_context, jsonify, make_response, request, session, stream_with_context

from config import cosmos_conversations_container, cosmos_messages_container, cosmos_orchestration_runs_container
from content_screening.contracts import DocumentHeldError, ScreeningError
from elicitation_typed_choices import (
    ACCEPTED_CHOICES_FIELD, TYPED_CHOICE_SPEC_FIELD, TypedChoiceAnswerError, accepted_choices,
)
from functions_activity_logging import log_workflow_creation, log_workflow_update
from functions_appinsights import exception_log_fields, log_event, workflow_log_context
from functions_interaction_csrf import get_interaction_csrf_token
from functions_assist_submissions import SubmissionIdError, normalize_submission_id
from document_source_selection import DocumentSourceSelectionError
from public_chat_scope import (
    admit_request_sources, prepare_public_chat_scope, public_chat_execution_scope, public_chat_scope_required,
    source_admission_error,
)
from public_chat_scope_state import PublicChatScopeError, current_public_chat_scope
from public_source_policy import current_public_source_policy, public_source_policy_context
from functions_public_workspaces import resolve_public_chat_workspace_ids
from functions_chat_content_checks import (
    CHECK_METADATA, check_chat_content, check_display_text, orchestration_input_text,
    should_withhold_chat_event, strip_private_chat_checks,
)
from functions_chat_content_review import (
    checked_history_messages, patch_chat_message_metadata, record_blocked_chat_attempt, reply_is_retracted,
)
from functions_chat_retry import (
    MODEL_FIELDS, ChatRetryError, agent_request_from_metadata, available_retry_attempts,
    claim_retry_attempt, load_owned_retry_message,
    prepare_retry_attempt, reconcile_prepared_retry, retry_history_prefix, set_retry_attempt_state,
)
from functions_chat_stream_events import build_user_message_persisted_stream_payload
from functions_document_usage import USE_KIND_SELECTED, record_document_usage
from functions_message_deletion import is_soft_deleted_message
from functions_saved_analysis import (
    analysis_result_contexts,
    load_saved_analysis,
    sanitize_saved_analysis_messages,
)
from functions_authentication import (
    get_current_user_id,
    get_current_user_info,
    login_required,
    user_required,
)
from functions_orchestration_context import (
    ELICITATION_CONTEXT_BYTE_LIMIT,
    ElicitationContextError,
    HISTORY_MAX_MESSAGES,
    HISTORY_SCAN_LIMIT,
    CatalogResolutionError,
    ConversationContextError,
    authorize_conversation_source_access,
    build_capability_request_context as _capability_request_context,
    build_conversation_snapshot,
    build_conversation_signals,
    build_elicitation_user_request,
    build_planner_context,
    build_run_ledger,
    enrich_planner_candidates,
    collect_answered_questions,
    SOURCE_SCOPE_FORM_CODES,
    SOURCE_SCOPE_REQUEST_FIELDS,
    SourceScopeError,
    check_referenced_source_scopes,
    effective_source_scopes,
    latest_stated_scope,
    message_source_scope,
    referenced_source_scopes,
    request_source_scope_state,
    source_scope_record,
    source_scope_request,
    source_scope_summary,
    merge_elicitation_context,
    answered_question_record,
    normalize_elicitation_answer,
    conversation_user_urls,
    history_message_limit,
    normalize_history_message,
    typed_by_person,
    resolve_conversation_source_messages,
    resolve_action_catalog,
    resolve_agent_catalog,
    resolve_candidate_documents,
    resolve_elicitation_references,
    resolve_image_reference_candidates,
    resolve_conversation_attachments,
    image_reference_provenance_from_seeds,
    resolve_seeds,
    validate_clarification_answers,
    validate_conversation_snapshot,
)
from functions_image_references import ImageReferenceError
import functions_conversation_reference_runtime as _conversation_reference_runtime
from functions_conversation_references import ConversationReferenceError
from functions_person_wait import build_person_wait
from functions_orchestration_completed_results import STATE_SHOWN, listed_result, open_listed_result
from functions_orchestration_result_runtime import read_complete_input
from functions_orchestration_events import (
    build_cancelled_event,
    build_conversation_metadata_event,
    build_elicitation_event,
    build_error_event,
    build_model_reasoning_metadata,
    build_plan_event,
    build_planning_thought,
    build_reasoning_adjustment_event,
    merge_reasoning_adjustments,
    serialize_sse,
)
from functions_orchestration_executor import RunContext
from functions_orchestration_acts_on import (
    acts_on_answer_ids, acts_on_as_shown, acts_on_run_ids, offered_acts_on,
)
from functions_orchestration_artifacts import configure_orchestration_artifact_service
from functions_orchestration_output_store import (
    OutputConflictError, OutputError, OutputStorageError, OutputUnavailableError,
)
from functions_orchestration_result_contracts import ResultContractError
from functions_orchestration_services import (
    admitted_result_aliases, composition_profiles, describe_result_aliases, discover_result_aliases,
    offered_result_lineage, result_documents_by_digest,
    selected_conversation_results,
)
from functions_orchestration_checkpoints import (
    fingerprint, orchestration_answer_message_id,
)
from functions_orchestration_checkpoint_errors import CheckpointError
from functions_orchestration_approval import attempt_approval_row
from functions_orchestration_recovery import (
    ExecutionLease, RecoveryError, accepted_plan_revision, checkpoint_store, close_server_continuation,
    hand_back_server_continuation, prepare_held_answer,
    prepare_retry, public_execution_fields, recovery_projection, refused_plan_revision, request_cancellation,
    revision_basis, successor_reused_step_ids, validate_resume,
    reconcile_for_reading,
)
from functions_orchestration_failures import AUTHOR_STATEMENT_STANDS
from functions_orchestration_field_requests import form_choices, form_draft
from functions_orchestration_plan_successor import (
    ATTEMPT_OUTCOME_OBSERVATION, PlanRevision, RENDER_CONTENT_REFUSED, refused_content_producers,
)
from functions_orchestration_confirmation import Confirmation
from functions_orchestration_correction import turn_call_budget
from functions_orchestration_memory import (
    OrchestrationMemoryError,
    load_orchestration_memory,
    validate_memory_context,
)
from functions_orchestration_planning import (
    PLANNING_HEARTBEAT_SECONDS, PLANNING_METADATA, PlanningStateError,
    cancel_planning_attempt, claim_planning_attempt, heartbeat_planning_attempt,
    mark_planning_run_started, new_planning_attempt, planning_projection, planning_question_id,
    public_planning_message,
    planning_was_cancelled, read_planning_attempt, record_planning_cancellation,
    require_planning_claim, settle_planning_attempt, update_planning_attempt,
)
from functions_orchestration_collaboration import (
    SHARED_ORCHESTRATION_STALE_COPY,
    SharedOrchestrationError,
    authorize_shared_orchestration,
    is_orchestration_backing,
    log_mirror_failure,
    mirror_orchestration_answer,
    mirror_orchestration_turn,
    shared_conversation,
)
from collaboration_models import normalize_collaboration_user
from functions_orchestration_external_configuration_contracts import ExternalConfigurationServiceError
from functions_orchestration_external_identity_errors import ExternalIdentityServiceError
from functions_orchestration_workflow_context import (
    build_workflow_planning_context,
    refresh_workflow_planning_privacy,
    validated_request_time_zone,
    workflow_planning_configured,
    workflow_planning_documents,
    workflow_planning_option,
    workflow_run_options,
    workflow_time_zone_configured,
)
from functions_orchestration_workflow_availability import (
    workflow_planning_ready,
    workflow_proposals_configured,
)
from functions_orchestration_plan_editing import (
    build_plan_edit_outcome,
    resolve_plan_edit_conversation_references,
    resolve_plan_edit_references,
    revision_allowed_urls,
    validate_edited_plan,
)
from functions_orchestration_plan_revisions import (
    PlanRevisionError,
    begin_plan_edit,
    claim_plan_revision,
    claim_plan_run,
    complete_plan_revision,
    plan_editor_state,
    read_revision_run,
    release_plan_revision,
)
from functions_assist_submissions import SubmissionIdError, normalize_submission_id
from functions_orchestration_planner import (
    ConversationResolutionError,
    conversation_retrieval_allowed,
    plan_request,
    resolve_conversation_request,
)
from functions_orchestration_model_failures import model_limit_failure, model_limit_stop
from functions_orchestration_models import resolve_orchestration_model
from functions_orchestration_planner_client import PlannerError
from functions_orchestration_progress import (
    ANSWER_STATES_GAP_CODE, HELD_ANSWER_KIND, HOLD_ENDING_REASONS, OFFER_PATH_RETRY_REQUEST,
    OFFER_PATH_RUN_READ, OFFER_PATH_STREAM_END,
    OUTCOME_NEEDS_APPROVAL, answer_held, automatic_continuation, held_answer_continuation,
    is_hold_delivery, log_automatic_continuation,
    log_continuation_offer, one_turn_enabled, reactive_loop_enabled, repeated_correction_finding,
    round_limit,
)
from functions_gap_loop import (
    GAP_CANNOT_BE_FILLED, GAP_DECISION_UNAVAILABLE, GAP_GATHER, GAP_NO_PLAN_ACCEPTED, GAP_TURN_CALL_BUDGET,
    NOT_ATTRIBUTED, gap_decision, gap_round_facts, gap_statements, turn_rounds,
)
from functions_orchestration_turn_ledger import (
    FINDING_ASKED_AGAIN, ledger_of, open_turn_ledger, read_turn_ledger, turn_ledger_enabled,
)
from functions_orchestration_registry import (
    DEPENDENCY_PLAN_CONTRACT_VERSION,
    required_capability_ids,
    resolve_available_capability_ids,
)
from functions_orchestration_capability_allowlist import CapabilityResolutionError
from functions_orchestration_runs import (
    ElicitationStateError,
    cancel_pending_question,
    claim_elicitation_submission,
    complete_elicitation_submission,
    create_orchestration_run,
    create_pending_elicitation,
    clear_pending_turn_context,
    get_latest_turn_run,
    get_pending_elicitation,
    get_pending_turn_context,
    get_orchestration_run,
    list_conversation_runs,
    list_pending_questions,
    list_turn_runs,
    list_run_steps,
    prepare_elicitation_outcome,
    release_elicitation_submission,
    save_orchestration_step,
    public_step_record,
    save_pending_turn_context,
    update_orchestration_run,
)
from functions_orchestration_schema import (
    build_failure,
    ELICITATION_ACTION_ACCEPT,
    ELICITATION_ACTION_CANCEL,
    LEGACY_PLAN_CODE,
    LEGACY_PLAN_MESSAGE,
    PLAN_STATUS_CANCELLED,
    PLAN_STATUS_COMPLETED,
    PLAN_STATUS_FAILED,
    PLAN_STATUS_RUNNING,
    PLAN_STATUS_WAITING,
    TURN_DISPOSITIONS,
    TURN_SERVER_CONTINUES,
    LegacyPlanError,
    PlanValidationError,
    apply_plan_edits,
    failed_reply_closing,
    is_legacy_plan,
    turn_disposition,
    plan_contract_version,
    normalize_elicitation,
    plan_approval_floor,
    safe_failure,
)
from functions_settings import (
    enabled_required,
    get_settings,
    is_chat_orchestration_enabled_for_user,
    workflow_user_required,
)
from functions_model_catalog import ModelCatalogError
from functions_orchestration_model_routing import answer_selection, validate_auto_bindings
from functions_prompt_metadata import build_prompt_selection_metadata
from functions_source_review import is_url_access_enabled_for_user
from functions_workflow_definitions import WorkflowPublicValidationError
from swagger_wrapper import get_auth_security, swagger_route

# SSE responses must not be buffered by an intermediary, or progress arrives all at once at
# the end, which is indistinguishable from the feature not working.
SSE_HEADERS = {
    'Cache-Control': 'no-cache, no-transform',
    'X-Accel-Buffering': 'no',
    'Connection': 'keep-alive',
}

# Azure App Service drops a response that sends nothing for 230 seconds, and one step (an
# Office render, a series of generated images) can be silent for longer than that. An idle
# execution stream therefore sends an SSE comment, which every event parser skips.
SSE_KEEPALIVE_SECONDS = 15
SSE_KEEPALIVE_FRAME = ': keep-alive\n\n'
_DEFAULT_CONVERSATION_RESOLVER = _conversation_reference_runtime.resolve_conversation_references
resolve_conversation_references = _DEFAULT_CONVERSATION_RESOLVER


def _conversation_resolver():
    if resolve_conversation_references is not _DEFAULT_CONVERSATION_RESOLVER:
        return resolve_conversation_references
    return _conversation_reference_runtime.resolve_conversation_references

def _now_iso():
    return datetime.now(timezone.utc).isoformat()


def _text(value, limit=None):
    if value is None:
        return ''
    value = str(value).strip()
    return value[:limit].rstrip() if limit and len(value) > limit else value


def _coerce_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _sse(generator, *, check_settings=None):
    def public_events():
        try:
            for frame in generator:
                if frame.startswith("data:"):
                    payload = json.loads(frame.partition("data:")[2].strip())
                    if check_settings is not None and should_withhold_chat_event(payload, check_settings):
                        continue
                    yield serialize_sse(strip_private_chat_checks(payload))
                else:
                    yield frame
        finally:
            close = getattr(generator, "close", None)
            if callable(close):
                close()
    return Response(public_events(), mimetype='text/event-stream', headers=dict(SSE_HEADERS))


def _require_planning_owner(holder):
    if not holder.get('owned'):
        return
    _authorize_context_conversation(holder['conversation_id'], holder['user_id'])
    if planning_was_cancelled(
        cosmos_orchestration_runs_container, holder['conversation_id'], holder['user_id'],
        holder['turn_id'], holder['submission_id'],
    ):
        cancel_planning_attempt(
            cosmos_messages_container, holder['conversation_id'], holder['message_id'], holder['turn_id'],
            submission_id=holder['submission_id'], claim_id=holder['claim_id'],
        )
        raise PlanningStateError('Planning was cancelled.', code='planning_cancelled')
    require_planning_claim(
        cosmos_messages_container, holder['conversation_id'], holder['message_id'],
        holder['turn_id'], holder['claim_id'],
    )


def _update_planning_owner(holder, **updates):
    return update_planning_attempt(
        cosmos_messages_container, holder['conversation_id'], holder['message_id'],
        holder['turn_id'], updates, claim_id=holder['claim_id'],
    )


_ATTEMPT_CHAIN_LIMIT = 8


def _last_started_attempt(record, user_id, conversation_id):
    """The last attempt of this run's turn that started, following each attempt to its next one.

    An attempt that was prepared and never started is not followed: it is waiting for the
    person, and the attempt before it is still what the turn shows.
    """
    for _step in range(_ATTEMPT_CHAIN_LIMIT):
        latest = record.get('latest_attempt_run_id')
        if not isinstance(latest, str) or not latest or latest == record.get('id'):
            break
        successor = get_orchestration_run(latest, user_id, conversation_id, strict=True)
        if (
            not successor or not successor.get('started_at')
            or successor.get('retry_of_run_id') != record.get('id')
        ):
            break
        record = successor
    return record


def _planning_turn_row(conversation_id, user_id, message_id, turn_id, *, include_request=False):
    _authorize_context_conversation(conversation_id, user_id)
    question, state = read_planning_attempt(
        cosmos_messages_container, conversation_id, message_id, turn_id,
    )
    row = planning_projection(question, state, include_request=include_request)
    if state.get('run_id'):
        record = get_orchestration_run(state['run_id'], user_id, conversation_id, strict=True)
        if record:
            if record.get('superseded_by_run_id'):
                record = read_revision_run(record['run_id'], user_id, conversation_id, follow_current=True)
                row['run_id'] = record['run_id']
            if record.get('latest_attempt_run_id') and one_turn_enabled(get_settings()):
                # One turn: the question's row is the last attempt that started, so a page
                # loaded during or after a later attempt shows that attempt, not the first.
                record = _last_started_attempt(record, user_id, conversation_id)
                row['run_id'] = record['run_id']
            row['run_started'] = bool(record.get('started_at'))
            if record.get('started_at') or record.get('status') in ('failed', 'cancelled', 'completed'):
                row['status'] = record['status']
            elif state['status'] not in ('planning', 'cancelled', 'failed', 'interrupted'):
                row['status'] = 'awaiting_review'
    if row['status'] == 'awaiting_clarification':
        pending = get_pending_elicitation(user_id, conversation_id, turn_id)
        if not pending or pending.get('status') == 'completed':
            raise PlanningStateError('The clarification changed. Reload its saved state.')
        _validate_turn_memory_context(pending['turn_context'], user_id, conversation_id)
        row['elicitation'] = pending['question']
    return row


# How often a planning wait for the model service reads whether the person cancelled.
PLANNING_WAIT_CANCEL_PROBE_SECONDS = 5


def _stream_planning(events, holder, context, user_id, settings, run_plan):
    """The browser observes a worker; disconnecting never closes its planner."""
    frames = queue.Queue(maxsize=128)
    attached = threading.Event()
    attached.set()
    finished = threading.Event()
    stop_heartbeat = threading.Event()
    heartbeat = None
    started = False
    end = object()
    admitted_public_scope = current_public_chat_scope(user_id)
    if admitted_public_scope is not None:
        admitted_public_scope = {
            **admitted_public_scope,
            'workspace_ids': list(admitted_public_scope['workspace_ids']),
        }

    def emit(frame):
        if attached.is_set():
            try:
                frames.put_nowait(frame)
            except queue.Full:
                attached.clear()

    # Planning waits for the model service inside this stream (from 1.0.128; run 20: FAA-07):
    # the page is told each wait, and a cancellation stops it. The saved attempt is read at
    # most every few seconds while it waits; a cancellation is raised as the fence's own stop.
    probed = {'at': None}

    def planning_wait_notice(seconds):
        emit(build_planning_thought(
            f'The model service asked to wait; trying again in {seconds} seconds.',
        ))

    def planning_wait_cancelled():
        now = time.monotonic()
        if probed['at'] is None or now - probed['at'] >= PLANNING_WAIT_CANCEL_PROBE_SECONDS:
            probed['at'] = now
            _require_planning_owner(holder)
        return False

    holder['provider_wait_notice'] = planning_wait_notice
    holder['provider_wait_cancelled'] = planning_wait_cancelled

    def renew():
        while not stop_heartbeat.wait(PLANNING_HEARTBEAT_SECONDS):
            try:
                heartbeat_planning_attempt(
                    cosmos_messages_container, holder['conversation_id'], holder['message_id'],
                    holder['turn_id'], holder['claim_id'],
                )
            except (PlanningStateError, AzureError) as exc:
                log_event(
                    '[ORCHESTRATION] Planning heartbeat could not retain its claim.',
                    level=logging.WARNING, extra={
                        **workflow_log_context(conversation_id=holder['conversation_id'], turn_id=holder['turn_id']),
                        'stage': 'planning_heartbeat', 'error_type': type(exc).__name__,
                    },
                )
                return

    def fail(message, code='planning_failed', limit=None, **fields):
        if holder.get('owned'):
            try:
                _update_planning_owner(holder, status='failed', error=message, error_code=code, **fields)
            except (PlanningStateError, AzureError) as exc:
                log_event(
                    '[ORCHESTRATION] Planning failure could not update its saved question.',
                    level=logging.WARNING, extra={'stage': 'planning_finalize', 'error_type': type(exc).__name__},
                )
        emit(serialize_sse({'error': message, 'code': code, 'done': True, **fields, **(limit or {})}))

    @copy_current_request_context
    def worker():
        nonlocal heartbeat
        auto_plan = None
        terminal = False
        # How planning ended, for the turn's summary record when no run follows it here.
        planning_outcome = None
        scope = {
            'seeds': context['seeds'], 'conversation_id': context.get('conversation_id'),
            'resolve_public_chat_workspace_ids': resolve_public_chat_workspace_ids,
            'read_conversation_for_public_chat': lambda value: _authorize_context_conversation(value, user_id),
        }
        try:
            with ExitStack() as scopes:
                scopes.enter_context(public_source_policy_context(
                    user_id, context['seeds'].get('public_source_policy'),
                ))
                if admitted_public_scope is not None:
                    g.public_chat_scope = admitted_public_scope
                for frame in events:
                    if holder.get('owned') and heartbeat is None:
                        heartbeat = threading.Thread(target=renew, name='orchestration-planning-heartbeat', daemon=True)
                        heartbeat.start()
                    if not frame.startswith('data:'):
                        emit(frame)
                        continue
                    payload = json.loads(frame.partition('data:')[2].strip())
                    if holder.get('owned'):
                        _require_planning_owner(holder)
                        if payload.get('error'):
                            fail(
                                payload['error'], payload.get('code') or 'planning_failed',
                                limit={key: payload[key] for key in ('rate_limited', 'token_quota') if key in payload},
                                **{key: payload[key] for key in ('error_stage', 'error_rule', 'error_attempt')
                                   if key in payload},
                            )
                            terminal = True
                            planning_outcome = 'plan_failed'
                            continue
                        if payload.get('type') == 'orchestration_elicitation':
                            _update_planning_owner(holder, status='awaiting_clarification')
                            terminal = True
                            planning_outcome = 'question'
                        elif payload.get('type') == 'orchestration_plan':
                            plan = payload['plan']
                            automatic = (
                                (plan.get('approval') or {}).get('mode') == 'auto'
                                and (plan.get('approval') or {}).get('state') == 'approved'
                                and not plan.get('requires_fresh_review')
                                and not plan_approval_floor(plan)
                            )
                            _update_planning_owner(
                                holder, status='planning' if automatic else 'awaiting_review',
                                run_id=plan['run_id'],
                            )
                            payload['server_managed'] = True
                            auto_plan = plan if automatic else None
                            terminal = True
                            planning_outcome = None if automatic else 'awaiting_review'
                    emit(serialize_sse(payload))
                    if holder.get('owned') and payload.get('type') == 'user_message_persisted':
                        scope.update(seeds=context['seeds'], conversation_id=holder['conversation_id'])
                        scopes.enter_context(public_chat_execution_scope(scope, user_id, settings))
                if auto_plan is not None:
                    _require_planning_owner(holder)
                    response = make_response(run_plan({
                        'run_id': auto_plan['run_id'], 'conversation_id': holder['conversation_id'],
                    }))
                    try:
                        if response.status_code >= 400:
                            failure = response.get_json(silent=True) or {}
                            record = get_orchestration_run(
                                auto_plan['run_id'], user_id, holder['conversation_id'], strict=True,
                            )
                            if record and record.get('started_at'):
                                _update_planning_owner(holder, status='running', run_started=True)
                            else:
                                fail(
                                    failure.get('error') or 'The saved plan could not start. Reload to review its status.',
                                    'auto_admission_failed', run_started=False,
                                )
                        else:
                            _update_planning_owner(holder, status='running', run_started=True)
                            for frame in response.response:
                                text = frame.decode('utf-8') if isinstance(frame, bytes) else frame
                                if text.startswith('data:'):
                                    payload = json.loads(text.partition('data:')[2].strip())
                                    if payload.get('done'):
                                        status = payload.get('status') or ('failed' if payload.get('error') else 'completed')
                                        if status in ('completed', 'failed', 'cancelled'):
                                            # The attempt said so itself when it ended; this
                                            # adds the error text its last frame carries.
                                            settle_planning_attempt(
                                                cosmos_messages_container, holder['conversation_id'],
                                                holder['message_id'], holder['turn_id'], status,
                                                error=payload.get('error'),
                                            )
                    finally:
                        response.close()
                elif holder.get('owned') and not terminal:
                    fail('Planning ended without a saved result. Your question was saved. Retry to create a new plan.')
                    planning_outcome = 'plan_failed'
                if planning_outcome and holder.get('turn_ledger') is not None and holder['turn_ledger'].saved:
                    # A run this worker starts logs the turn when its last attempt ends.
                    holder['turn_ledger'].log_summary(planning_outcome)
        except PlanningStateError as exc:
            log_event(
                '[ORCHESTRATION] Planning stopped because its saved attempt changed.',
                level=logging.WARNING, extra={'stage': 'planning_fence', 'code': exc.code},
            )
            if auto_plan is not None:
                try:
                    request_cancellation(
                        auto_plan['run_id'], user_id, holder['conversation_id'],
                        lambda: _authorize_context_conversation(holder['conversation_id'], user_id),
                    )
                except (AzureError, RecoveryError, ConversationContextError) as cancellation_error:
                    log_event(
                        '[ORCHESTRATION] A fenced plan could not confirm cancellation.',
                        level=logging.ERROR, extra={'error_type': type(cancellation_error).__name__},
                    )
            emit(serialize_sse({'error': exc.public_message, 'code': exc.code, 'done': True}))
        except Exception as exc:
            log_event(
                '[ORCHESTRATION] Background planning could not finish.',
                level=logging.ERROR, extra={'stage': 'planning_worker', **exception_log_fields(exc)},
            )
            fail('Planning could not finish. Reload to check the saved question and retry.')
        finally:
            try:
                events.close()
            except Exception as exc:
                log_event(
                    '[ORCHESTRATION] Planning resources could not be closed.',
                    level=logging.ERROR, extra={'stage': 'planning_close', 'error_type': type(exc).__name__},
                )
            finally:
                stop_heartbeat.set()
                if heartbeat is not None:
                    heartbeat.join(timeout=1)
                emit(end)
                finished.set()

    def observe():
        nonlocal started
        thread = threading.Thread(target=worker, name='orchestration-planning', daemon=True)
        try:
            thread.start()
            started = True
            while not finished.is_set() or not frames.empty():
                try:
                    frame = frames.get(timeout=SSE_KEEPALIVE_SECONDS)
                    if frame is end:
                        return
                    yield frame
                except queue.Empty:
                    if not finished.is_set():
                        yield SSE_KEEPALIVE_FRAME
        finally:
            attached.clear()
            if not started:
                events.close()

    response = _sse(observe())
    response.call_on_close(attached.clear)
    return response


def _orchestration_enabled(settings):
    """Whether chat orchestration is on for the signed-in caller.

    The deployment switch and, when required, the caller's OrchestrationUser app role. Outside
    a request there is no caller, so a role requirement is not met.
    """
    roles = (session.get('user') or {}).get('roles', []) if has_request_context() else []
    return is_chat_orchestration_enabled_for_user(settings, user_roles=roles)


def _legacy_plan_response():
    """The one refusal for a saved plan from the removed legacy contract."""
    return jsonify({'error': LEGACY_PLAN_MESSAGE, 'code': LEGACY_PLAN_CODE}), 409


def _legacy_turn(turn_context, outcome=None):
    """Whether saved turn state belongs to the removed legacy plan contract.

    A turn context records the contract it was planned under; one without the marker, or
    with the earlier value, is legacy. So is a saved outcome whose plan is legacy.
    """
    if not isinstance(turn_context, dict) or is_legacy_plan(turn_context):
        return True
    return (
        isinstance(outcome, dict) and outcome.get('kind') == 'plan'
        and is_legacy_plan(outcome.get('document'))
    )


def _orchestration_services(user_id, conversation_id, *, settings=None):
    # Bind initialized application resources only at an authorized request boundary;
    # importing this route must not initialize artifact transport owners.
    from functions_orchestration_bootstrap import build_orchestration_services

    return build_orchestration_services(user_id, conversation_id, settings=settings)


def _admitted_export_catalog(user_id, conversation_id, *, settings=None, services=None):
    settings = get_settings() if settings is None else settings
    if services is None:
        services = _orchestration_services(user_id, conversation_id, settings=settings)
    export_catalog = services.export_catalog()
    available = resolve_available_capability_ids(
        settings, allowed_ids=settings.get('chat_orchestration_enabled_capabilities'),
        candidate_ids={'render_file'}, contract_version=2, export_catalog=export_catalog,
        request_context=_capability_request_context(
            user_id, {}, '', [], rendering_service=services.rendering,
        ),
    )
    if 'render_file' not in available:
        return []
    return export_catalog


def _offered_results(all_runs, resolution, context_ids, results, *, conversation_id, user_id):
    """The earlier runs and results this turn is offered: the one place that decides it.

    The turns the request names (or, for a request that also reads sources, every turn it may
    read), then every result theirs were made from (``offered_result_lineage``, from 1.0.250).
    ``context_ids`` are the messages a fresh content review admitted: a run outside them is
    neither selected nor followed. An earlier run the lineage reaches is offered only while its
    own turn is still visible in the conversation. A run that holds what the request acts on is
    offered with the turns it names (from 1.0.262); what is still not offered is counted.
    """
    readable = [
        record for record in all_runs
        if context_ids is None
        or record.get('user_message_id') in context_ids or record.get('assistant_message_id') in context_ids
    ]
    selected = readable
    if resolution['requires_retrieval'] is False and resolution['message_ids']:
        selected = [record for record in all_runs if record.get('assistant_message_id') in resolution['message_ids']]
    acted_on = acts_on_run_ids(resolution)
    if acted_on:
        # Last, so the run limit keeps them.
        held = [record for record in readable if record.get('id') in acted_on]
        selected = [record for record in selected if record.get('id') not in acted_on] + held
    if selected is not readable:
        admitted = {record.get('id') for record in (*readable, *selected)}
        readable = [record for record in all_runs if record.get('id') in admitted]
    visible_ids = None

    def visible(record):
        nonlocal visible_ids
        if visible_ids is None:
            visible_ids = _offerable_message_ids(readable, conversation_id, user_id)
        return record.get('user_message_id') in visible_ids and (
            not record.get('assistant_message_id') or record['assistant_message_id'] in visible_ids
        )

    lineage = offered_result_lineage(selected, readable, visible=visible)
    retained = discover_result_aliases(
        lineage['runs'], results,
        # From every run read, before they are narrowed to the ones this turn may use:
        # a result made from an earlier result has that result's documents.
        documents_by_result=result_documents_by_digest(all_runs), offered=lineage['offered'],
    )
    if acted_on:
        resolution['acts_on'], missing = offered_acts_on(resolution['acts_on'], retained['aliases'])
        if missing:
            resolution['acts_on_not_offered'] = missing
    return lineage['runs'], {**retained, 'runs_not_offered': lineage['runs_not_offered']}


def _offerable_message_ids(runs, conversation_id, user_id):
    """The messages of these runs that are still shown as they were saved; none when unreadable."""
    try:
        sources = _run_source_messages(runs, conversation_id)
    except AzureError as exc:
        log_event(
            '[ORCHESTRATION] Could not check the earlier turns a result was made from; not offering them.',
            level=logging.WARNING, extra={'error_type': type(exc).__name__},
        )
        return set()
    return _visible_source_ids([
        source for source in sanitize_saved_analysis_messages(sources, user_id) if not reply_is_retracted(source)
    ])


def _result_alias_facts(conversation_id, user_id):
    """The reader a plan edit or revision uses to describe the earlier results it holds."""
    def facts(aliases):
        try:
            return describe_result_aliases(
                aliases, list_conversation_runs(conversation_id, user_id, limit=50, strict=True),
            )
        except Exception:
            # Planning goes on with the aliases alone, as it did before 0.261.553.
            return None

    return facts


def _plan_result_options(record, user_id, settings):
    services = _orchestration_services(user_id, record['conversation_id'], settings=settings)
    return {
        'result_alias_resolver': lambda current: admitted_result_aliases(current, services.results),
        'export_catalog': services.export_catalog(),
        'composition_profiles': composition_profiles(),
        'document_transform_candidate_reader': services.document_transform_candidate_reader,
        'selected_source_context_reader': services.selected_source_context_reader,
        **services.capability_request_bindings(),
    }


def _stream_execution(execution, *, run_id, conversation_id, settings=None, after=None, terminal=None):
    """Detach the browser on stream loss, not the owning durable execution.

    ``after`` runs on the worker once the run has been closed and its stream ended, whether or
    not a browser is still attached. It is how a failed attempt is followed by the next one.

    ``terminal`` is given the run's last frames once the run is closed, before they are sent,
    and returns the frames to send. It is how a failed attempt's last frame says that its turn
    goes on.
    """
    worker_started = False

    def generate():
        nonlocal worker_started
        frames = queue.Queue()
        attached = threading.Event()
        attached.set()
        finished = object()

        def emit(frame):
            if attached.is_set():
                frames.put(frame)

        def worker():
            try:
                frames = list(execution.execute(emit=emit))
                if terminal is not None:
                    try:
                        frames = terminal(frames)
                    except Exception as exc:
                        # The frames the run produced are sent as they are.
                        log_event(
                            '[ORCHESTRATION_RUNS] The last frames of this execution were sent unchanged.',
                            level=logging.WARNING, extra={
                                **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                                'stage': 'execution_terminal', **exception_log_fields(exc),
                            },
                        )
                for frame in frames:
                    emit(frame)
            except Exception as exc:
                log_event(
                    '[ORCHESTRATION_RUNS] Headless execution could not return its saved outcome.',
                    level=logging.ERROR, extra={
                        **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                        'stage': 'execution_stream', **exception_log_fields(exc),
                    },
                )
                emit(build_error_event(
                    'The execution status could not be confirmed. Reload the run to check its saved state.',
                    conversation_id,
                ))
            finally:
                try:
                    execution.close()
                except Exception as exc:
                    log_event(
                        '[ORCHESTRATION_RUNS] Headless execution resources could not be closed.',
                        level=logging.ERROR, extra={
                            **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                            'stage': 'execution_close', 'error_type': type(exc).__name__,
                        },
                    )
                finally:
                    emit(finished)
            if after is not None:
                try:
                    after()
                except Exception as exc:
                    log_event(
                        '[ORCHESTRATION_RUNS] The step after this execution could not finish.',
                        level=logging.ERROR, extra={
                            **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                            'stage': 'execution_after', **exception_log_fields(exc),
                        },
                    )

        thread = threading.Thread(target=worker, name=f'orchestration-run-{run_id}', daemon=True)
        try:
            thread.start()
            worker_started = True
            while True:
                try:
                    frame = frames.get(timeout=SSE_KEEPALIVE_SECONDS)
                except queue.Empty:
                    yield SSE_KEEPALIVE_FRAME
                    continue
                if frame is finished:
                    return
                yield frame
        finally:
            attached.clear()
            if not worker_started:
                execution.close()

    response = _sse(generate(), check_settings=settings)
    response.call_on_close(lambda: execution.close() if not worker_started else None)
    return response


def _prepare_execution_stream(
    record, data, user_id, settings, snapshot, identity, execution_identity, services, after=None,
    terminal=None, server_continuation=False,
):
    """Claim a saved plan and prepare its execution stream.

    ``server_continuation`` is set only when the server starts an attempt it prepared to follow
    a failed one. That claim keeps the approval the attempt was prepared with; every other claim
    is the person running the plan, and records them as its approver (from 1.0.50).
    """
    # Initialize the shared web/scheduler runner only after the run is authorized.
    from functions_orchestration_execution import HarnessExecutionError, prepare_harness_execution

    run_id, conversation_id = record['id'], record['conversation_id']
    try:
        claimed = claim_plan_run(
            run_id, user_id, conversation_id, plan_id=data.get('plan_id'),
            expected_version=data.get('expected_version'), edits=data.get('edits'),
            conversation_context=snapshot,
            result_alias_resolver=lambda current: admitted_result_aliases(current, services.results),
            export_catalog=services.export_catalog(), composition_profiles=composition_profiles(),
            settings=settings,
            reviewed_regeneration=data.get('reviewed_regeneration') is True,
            server_continuation=server_continuation is True,
        )
    except (
        PlanRevisionError, AzureError, ResultContractError, PermissionError,
        ScreeningError, ExternalIdentityServiceError, ExternalConfigurationServiceError,
        CapabilityResolutionError, PlanValidationError,
    ) as exc:
        payload, status = _plan_edit_error(exc)
        return jsonify(payload), status
    if claimed.get('requires_fresh_review'):
        set_retry_attempt_state(
            cosmos_messages_container, conversation_id, claimed.get('user_message_id'), 'running',
            run_id=claimed['run_id'], expected_states={'awaiting_review'},
        )
    lease = ExecutionLease(
        claimed, lambda: _authorize_context_conversation(conversation_id, user_id),
        message_container=cosmos_messages_container,
    )
    try:
        execution = prepare_harness_execution(
            claimed, settings=settings, identity_context=identity,
            execution_identity=execution_identity, lease=lease,
        )
    except HarnessExecutionError as exc:
        log_event(
            '[ORCHESTRATION_RUNS] Execution preparation did not produce an executable run.',
            level=logging.WARNING, extra={
                **workflow_log_context(
                    run_id=run_id, conversation_id=conversation_id, turn_id=record.get('turn_id'),
                ),
                'stage': 'execution_prepare', 'execution_code': exc.code,
                'durable_status': exc.durable_status, 'error_type': type(exc).__name__,
            },
        )
        if exc.durable_status is not None and exc.final_frames:
            return _sse(iter(exc.final_frames), check_settings=settings)
        return jsonify({
            'error': 'Execution could not start. Reload the run to check its saved status.',
            'code': exc.code,
        }), 503
    except (
        CheckpointError, RecoveryError, ConversationContextError, PermissionError, AzureError,
    ) as exc:
        # Never turn an unconfirmed claim into permission to modify another worker.
        try:
            lease.close(release=True)
        except (CheckpointError, RecoveryError, ConversationContextError, PermissionError, AzureError) as close_error:
            log_event(
                '[ORCHESTRATION_RUNS] Execution preparation lease is no longer writable.',
                level=logging.WARNING, extra={
                    **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                    'stage': 'execution_close', 'error_type': type(close_error).__name__,
                },
            )
        log_event(
            '[ORCHESTRATION_RUNS] This execution could not be prepared.',
            level=logging.ERROR, extra={
                **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                'stage': getattr(exc, 'stage', None) or 'execution_prepare',
                'validation_code': getattr(exc, 'code', None),
                'validation_rule': getattr(exc, 'validation_rule', None),
                'producer_capability_id': getattr(exc, 'producer_capability_id', None),
                'error_type': type(exc).__name__,
            },
        )
        return jsonify({
            'error': 'Execution could not start. Reload the run to check its saved status.',
            'code': 'recovery_unavailable',
        }), 503
    # A plan the person approved by hand starts here. Its question says so from now on, so
    # the end of the run is settled on it as for a plan the server started (from 1.0.3).
    try:
        mark_planning_run_started(
            cosmos_messages_container, conversation_id, record.get('user_message_id'), record.get('turn_id'),
        )
    except Exception as exc:
        log_event(
            '[ORCHESTRATION_RUNS] A question could not be marked as running.',
            level=logging.WARNING, extra={
                **workflow_log_context(run_id=run_id, conversation_id=conversation_id, turn_id=record.get('turn_id')),
                'stage': 'execution_prepare', 'error_type': type(exc).__name__,
            },
        )
    # This attempt is followed by the server when it ends: ``after`` runs on its worker. An
    # answer step may then hold an answer that states a gap (from 0.261.555), once the planner
    # has decided to gather again for it (from 1.0.145).
    _follow_attempt(
        execution, run_id=run_id, conversation_id=conversation_id, user_id=user_id, settings=settings,
        followed=after is not None and reactive_loop_enabled(settings),
    )
    return _stream_execution(
        execution, run_id=run_id, conversation_id=conversation_id, settings=settings, after=after,
        terminal=terminal,
    )


def _authorized_document_ids(candidates, seeds):
    """Documents a plan is allowed to name.

    The candidate probe only returns documents this user can already read, so its results
    are an authorization answer as well as a relevance one. Seeded ids are included because
    the user selected them through a surface that had already checked access, and the
    executor re-authorizes everything again before the answer is composed regardless.
    """
    allowed = {
        _text(candidate.get('document_id'))
        for candidate in candidates or ()
        if _text(candidate.get('document_id'))
    }
    allowed.update(_text(value) for value in (seeds or {}).get('document_ids') or () if _text(value))
    allowed.update(
        _text(item.get('document_id')) for item in (seeds or {}).get('image_reference_documents') or ()
        if isinstance(item, dict) and _text(item.get('document_id'))
    )
    return allowed


def _document_labels(candidates):
    return {
        _text(candidate.get('document_id')): (
            _text(candidate.get('title')) or _text(candidate.get('file_name'))
        )
        for candidate in candidates or ()
        if _text(candidate.get('document_id'))
    }


def _visible_question(message):
    metadata = message.get('metadata') if isinstance(message.get('metadata'), dict) else {}
    return (
        message.get('role') == 'user'
        and not metadata.get('masked') and not metadata.get('masked_ranges')
        and not is_soft_deleted_message(message)
        and (metadata.get('thread_info') or {}).get('active_thread') is not False
    )


def _conversation_source_scopes(conversation_id, user_id, *, exclude_message_id=None):
    """The conversation's visible questions with their saved metadata, newest first.

    Each holds the source scope its turn stated, cleared or continued (from 1.0.193). Read from
    the owned partition after the conversation is authorized; hidden questions supply nothing.
    """
    _authorize_context_conversation(conversation_id, user_id)
    messages = cosmos_messages_container.query_items(
        query=(
            'SELECT c.id, c.conversation_id, c.role, c.timestamp, c.metadata FROM c '
            'WHERE c.conversation_id = @conversation_id AND c.role = "user" '
            'ORDER BY c.timestamp DESC'
        ),
        parameters=[{'name': '@conversation_id', 'value': conversation_id}],
        partition_key=conversation_id,
    )
    return [
        message for message in messages
        if message.get('id') != exclude_message_id and _visible_question(message)
    ]


def _source_scope_summaries(conversation_id, user_id, scope_messages=None):
    """Each visible question's scope as the ledger names it: by reference, never by ids."""
    if scope_messages is None:
        try:
            scope_messages = _conversation_source_scopes(conversation_id, user_id)
        except AzureError as exc:
            log_event(
                '[ORCHESTRATION] Could not read the conversation\'s source scopes; the ledger names none.',
                level=logging.WARNING, extra={'error_type': type(exc).__name__},
            )
            return {}
    effective = effective_source_scopes(scope_messages)
    summaries = {}
    for message in scope_messages:
        record = message_source_scope(message)
        if record is not None:
            summaries[message['id']] = source_scope_summary(
                record, effective.get(message['id']), message_id=message['id'],
            )
    return summaries


def _run_source_messages(runs, conversation_id):
    """The questions and answers of these runs, with the metadata that says whether each is shown."""
    source_ids = list({
        run[key] for run in runs for key in ('user_message_id', 'assistant_message_id')
        if isinstance(run.get(key), str) and run[key]
    })
    return list(cosmos_messages_container.query_items(
        query=(
            'SELECT c.id, c.conversation_id, c.role, c.metadata FROM c WHERE c.conversation_id = @conversation_id '
            'AND ARRAY_CONTAINS(@message_ids, c.id)'
        ),
        parameters=[
            {'name': '@conversation_id', 'value': conversation_id},
            {'name': '@message_ids', 'value': source_ids},
        ],
        partition_key=conversation_id,
    )) if source_ids else []


def _visible_source_ids(sources):
    """The ids of the messages still shown whole: not masked, deleted or on another thread."""
    visible = set()
    for source in sources:
        metadata = source.get('metadata') or {}
        thread = (metadata.get('thread_info') or {}) if isinstance(metadata, dict) else None
        if (
            source.get('role') in ('user', 'assistant')
            and isinstance(metadata, dict) and isinstance(thread, dict)
            and not metadata.get('masked') and not metadata.get('masked_ranges')
            and not metadata.get('is_generated_chat_artifact')
            and not is_soft_deleted_message(source)
            and (metadata.get('saved_analysis') or {}).get('available') is not False
            and thread.get('active_thread') is not False
        ):
            visible.add(source['id'])
    return visible


def _load_ledger(conversation_id, user_id, settings, *, message_ids=None, scope_messages=None):
    """Earlier runs in this conversation, summarised for the planner.

    A ledger that cannot be read is not a reason to refuse to plan; it only means this turn
    plans without knowing what earlier turns found, which is the behaviour before the ledger
    existed rather than a failure.
    """
    if not conversation_id:
        return build_run_ledger([], settings=settings)
    try:
        limit = int(settings.get('chat_orchestration_ledger_max_runs', 10))
    except (TypeError, ValueError):
        limit = 10
    if limit <= 0:
        return build_run_ledger([], settings=settings)
    try:
        runs = list_conversation_runs(conversation_id, user_id, limit=min(limit, 50))
    except Exception as exc:
        log_event(
            f"[ORCHESTRATION] Could not read the run ledger; planning without it: {exc}",
            level=logging.WARNING,
        )
        return build_run_ledger([], settings=settings)
    # A derived intent or clarification can repeat redacted text even when the message
    # snapshot excludes it. Omit the whole ledger entry when its source turn is hidden.
    _authorize_context_conversation(conversation_id, user_id)
    try:
        sources = _run_source_messages(runs, conversation_id)
    except AzureError as exc:
        log_event(
            '[ORCHESTRATION] Could not revalidate earlier run context; omitting the ledger.',
            level=logging.WARNING, extra={'error_type': type(exc).__name__},
        )
        return {'runs': [], 'answered_questions': [], 'truncated': True}
    sources = sanitize_saved_analysis_messages(sources, user_id)
    inherited_contexts = _remember_analysis_history_contexts(sources)
    visible = _visible_source_ids(sources)
    runs = [
        run for run in runs
        if run.get('user_message_id') in visible
        and (not run.get('assistant_message_id') or run['assistant_message_id'] in visible)
        and (message_ids is None or run.get('user_message_id') in message_ids)
    ]
    safe_runs = []
    for run in runs:
        try:
            contexts = run.get('analysis_result_contexts') or (
                run.get('conversation_context') or {}
            ).get('analysis_result_contexts') or []
            for context in contexts:
                load_saved_analysis(user_id, context)
                if context not in inherited_contexts:
                    inherited_contexts.append(context)
            safe_runs.append(run)
        except (PermissionError, ValueError, LookupError, AzureError):
            continue
    ledger = build_run_ledger(
        safe_runs, settings=settings, answered_questions=collect_answered_questions(safe_runs),
        source_scopes=_source_scope_summaries(conversation_id, user_id, scope_messages),
        # A turn whose plan was refused has no run; its question, visible, holds the failure
        # (from 1.0.200).
        planning_questions=[
            question for question in scope_messages or ()
            if message_ids is None or question.get('id') in message_ids
        ],
    )
    if inherited_contexts:
        ledger['analysis_result_contexts'] = inherited_contexts
        if has_request_context():
            prior = list(getattr(g, 'orchestration_analysis_result_contexts', []) or [])
            g.orchestration_analysis_result_contexts = prior + [item for item in inherited_contexts if item not in prior]
    return ledger


def _remember_analysis_history_contexts(messages):
    contexts = []
    for message in messages:
        if ((message.get('metadata') or {}).get('saved_analysis') or {}).get('available') is False:
            continue
        for context in analysis_result_contexts(message):
            if context not in contexts:
                contexts.append(context)
    if has_request_context() and contexts:
        prior = list(getattr(g, 'orchestration_analysis_result_contexts', []) or [])
        g.orchestration_analysis_result_contexts = prior + [item for item in contexts if item not in prior]
    return contexts


# The conversations a hand-over's proof or a planner's decision has confirmed, by conversation
# and user, while one runs (``_confirming_conversation_reads``; from 1.0.165).
_CONVERSATION_CONFIRMATIONS = ContextVar('orchestration_conversation_confirmations', default=None)


def _confirming_conversation_reads(function):
    """Within the call, each check of the conversation that only reads accepts a confirmation.

    A proof of retained work and a planner's context build each authorize the conversation
    in every helper they call: the saved snapshot, the ledger, each checkpoint the proof reads.
    Within one such call each authorization is a ``Confirmation`` of the last
    ``CONFIRMATION_SECONDS`` (functions_orchestration_confirmation), so the conversation is
    read once an interval, not once a helper. Nothing outside the call is changed.
    """
    @wraps(function)
    def confirming(*args, **kwargs):
        if _CONVERSATION_CONFIRMATIONS.get() is not None:
            return function(*args, **kwargs)
        token = _CONVERSATION_CONFIRMATIONS.set({})
        try:
            return function(*args, **kwargs)
        finally:
            _CONVERSATION_CONFIRMATIONS.reset(token)
    return confirming


def _authorize_context_conversation(conversation_id, user_id):
    confirmations = _CONVERSATION_CONFIRMATIONS.get()
    if confirmations is None:
        return _read_context_conversation(conversation_id, user_id)
    key = conversation_id, user_id
    confirmation = confirmations.get(key)
    if confirmation is None:
        confirmation = confirmations[key] = Confirmation(
            lambda: _read_context_conversation(conversation_id, user_id),
        )
    return confirmation()


def _read_context_conversation(conversation_id, user_id):
    try:
        conversation = cosmos_conversations_container.read_item(
            item=conversation_id, partition_key=conversation_id
        )
    except CosmosResourceNotFoundError:
        raise ConversationContextError('That conversation could not be opened.') from None
    if conversation.get('user_id') != user_id or conversation.get('orchestration_deleted'):
        raise ConversationContextError('That conversation could not be opened.')
    authorize_conversation_source_access(conversation, user_id)
    return conversation


WORKFLOW_REPLAY_RUN_MANAGED_CODE = 'workflow_replay_run_managed'


def _regeneration_unavailable():
    return ChatRetryError(
        'This request has no complete saved planning inputs. Copy the question to the composer, '
        'review its selections, and deliberately create a new plan.',
        code='orchestration_regeneration_context_unavailable',
    )


def _regeneration_source(message_id, user_id):
    clicked, _ = load_owned_retry_message(
        cosmos_messages_container, cosmos_conversations_container, user_id, message_id,
    )
    metadata = clicked.get('metadata') or {}
    orchestration = metadata.get('orchestration') or {}
    run_id = orchestration.get('run_id') or (metadata.get('response_attempt') or {}).get('run_id')
    turn_id = orchestration.get('turn_id') or metadata.get('orchestration_turn_id')
    record = (
        get_latest_turn_run(clicked['conversation_id'], user_id, turn_id)
        if clicked.get('role') == 'user' and turn_id
        else get_orchestration_run(run_id, user_id, clicked['conversation_id'], strict=True) if run_id else None
    )
    if not record and clicked.get('role') == 'user':
        attempt = metadata.get('response_attempt') or {}
        if attempt.get('kind') == 'orchestration' and attempt.get('state') in ('failed', 'interrupted'):
            _restore_prepared_regeneration(clicked, user_id, get_settings())
            parent = get_orchestration_run(
                (metadata.get('orchestration_regeneration') or {}).get('source_run_id'),
                user_id, clicked['conversation_id'], strict=True,
            )
            return clicked, parent
    if not record or is_legacy_plan(record.get('plan')):
        raise _regeneration_unavailable()
    if _is_workflow_replay_run(record):
        raise ChatRetryError(_workflow_replay_run_message(), code=WORKFLOW_REPLAY_RUN_MANAGED_CODE)
    if clicked.get('role') == 'user':
        source = clicked
    elif clicked.get('role') == 'assistant' and record.get('user_message_id'):
        source, _ = load_owned_retry_message(
            cosmos_messages_container, cosmos_conversations_container, user_id, record['user_message_id'],
        )
    else:
        raise _regeneration_unavailable()
    if record.get('user_message_id') != source['id'] or record.get('user_message') != source.get('content'):
        raise _regeneration_unavailable()
    if record.get('latest_attempt_run_id'):
        latest = get_orchestration_run(
            record['latest_attempt_run_id'], user_id, source['conversation_id'], strict=True,
        )
        if not latest or latest.get('user_message_id') != source['id']:
            raise _regeneration_unavailable()
        record = latest
    _require_regeneration_source_idle(record)
    return source, record


def _require_regeneration_source_idle(record):
    terminal = {'completed', 'failed', 'cancelled', 'canceled', 'interrupted', 'expired', 'timed_out'}
    if record.get('status') in ('running', 'waiting') or (
        record.get('started_at') and record.get('status') not in terminal
    ):
        raise ChatRetryError(
            'This execution is still active or waiting for input. Finish or cancel it before regenerating its plan.',
            code='orchestration_regeneration_busy',
        )


def _regeneration_request(record, *, require_selection=True):
    seeds = record.get('seeds') or record.get('original_seeds')
    if not isinstance(seeds, dict) or (require_selection and not (
        seeds.get('model') or seeds.get('agent') or seeds.get('model_routing') == 'auto'
    )):
        raise _regeneration_unavailable()
    body = {
        'message': record['user_message'], 'conversation_id': record['conversation_id'],
        'selected_document_ids': deepcopy(seeds.get('document_ids') or []),
        'doc_scope': seeds.get('doc_scope') or 'all',
        'tags': deepcopy(seeds.get('tags') or []),
        'document_filter_mode': seeds.get('document_filter_mode') or 'intersection',
        'active_group_ids': deepcopy(seeds.get('active_group_ids') or []),
        'active_public_workspace_ids': deepcopy(seeds.get('active_public_workspace_ids') or []),
        'public_workspace_selection': deepcopy(seeds.get('public_workspace_selection')),
        **({'document_source_selection': deepcopy(seeds['document_source_selection'])}
           if seeds.get('document_source_selection') is not None else {}),
        **({'public_source_policy': seeds['public_source_policy']}
           if 'public_source_policy' in seeds else {}),
        'reasoning_effort': seeds.get('reasoning_effort'),
        'web_search_enabled': bool(seeds.get('web_search')),
        'image_generation_enabled': bool(seeds.get('image_generation')),
        'image_references': deepcopy(seeds.get('image_references') or []),
        'required_capabilities': deepcopy(seeds.get('required_capabilities') or []),
        'elicitation_references': deepcopy(seeds.get('elicitation_references') or []),
        'conversation_references': deepcopy(seeds.get('conversation_references') or []),
    }
    if seeds.get('agent'):
        body['agent_info'] = agent_request_from_metadata(seeds['agent'])
    if seeds.get('model_routing') == 'auto':
        body['model_routing'] = 'auto'
    elif seeds.get('model'):
        body.update({key: value for key, value in seeds['model'].items() if key in MODEL_FIELDS})
    if seeds.get('prompt'):
        body['prompt_info'] = deepcopy(seeds['prompt'])
    if record.get('time_zone'):
        body['time_zone'] = record['time_zone']
    return body


def _planning_request(context, data):
    body = _regeneration_request(context, require_selection=False)
    body.update({
        'turn_id': context['turn_id'], 'approval_mode': context.get('approval_mode') or '',
        'revision': context.get('revision', 0),
    })
    if context.get('requires_fresh_review'):
        body['requires_fresh_review'] = True
    body.update(deepcopy(context.get('collaboration') or {}))
    if 'elicitation_response' in data:
        for key in (
            'elicitation_response', 'elicitation_context', 'elicitation_id',
            'elicitation_revision', 'elicitation_submission_id',
        ):
            if key in data:
                body[key] = deepcopy(data[key])
    return body


def _restore_turn_selections(context, previous):
    for key in (
        'user_message_id', 'user_message_fingerprint', 'seeds', 'original_seeds',
        'answered_questions', 'prompt_selection', 'memory_audience', 'memory_scope', 'time_zone',
        'user_display_name', 'turn_started_at',
    ):
        if key in previous:
            context[key] = deepcopy(previous[key])


def _regeneration_input_fingerprint(record):
    return hashlib.sha256(json.dumps(
        {'request': _regeneration_request(record), 'answers': record.get('answered_questions') or []},
        sort_keys=True, ensure_ascii=False, separators=(',', ':'),
    ).encode('utf-8')).hexdigest()


def _authorize_regeneration_request(source, body, user_id, settings, *, overrides=None):
    # Shared replay authorization loads after both route modules have registered.
    from route_backend_conversations import _build_authorized_message_replay_request

    seeds = resolve_seeds(body)
    seeds['elicitation_references'] = deepcopy(body.get('elicitation_references') or [])
    synthetic = deepcopy(source)
    metadata = synthetic.setdefault('metadata', {})
    metadata['image_generation'] = {'enabled': False}
    metadata.pop('agent_selection', None)
    metadata['model_selection'] = {
        'selected_model': body.get('model_deployment'),
        **{key: body[key] for key in MODEL_FIELDS if key != 'model_deployment' and key in body},
        'reasoning_effort': body.get('reasoning_effort'),
    }
    if body.get('agent_info'):
        metadata['agent_selection'] = deepcopy(body['agent_info'])
    metadata['workspace_search'] = {
        'document_source_selection': seeds.get('document_source_selection'),
        'requested_document_ids': seeds['document_ids'], 'document_scope': seeds['doc_scope'],
        'tags': seeds['tags'], 'active_group_ids': seeds['active_group_ids'],
        'active_public_workspace_ids': seeds['active_public_workspace_ids'],
        'public_workspace_selection': seeds['public_workspace_selection'],
        'public_source_policy': seeds.get('public_source_policy', current_public_source_policy(user_id)),
        'document_filter_mode': seeds['document_filter_mode'],
    }
    authorized = _build_authorized_message_replay_request(
        user_id, synthetic, overrides or {}, settings, allow_auto_selection=seeds.get('model_routing') == 'auto',
    )
    result = deepcopy(body)
    explicit_selection = any((overrides or {}).get(key) for key in (*MODEL_FIELDS, 'model', 'agent_info'))
    if explicit_selection:
        result.pop('model_routing', None)
    for key in (*MODEL_FIELDS, 'agent_info', 'reasoning_effort'):
        result.pop(key, None)
    if authorized.get('agent_info'):
        result['agent_info'] = authorized['agent_info']
    else:
        for key in (*MODEL_FIELDS, 'reasoning_effort'):
            if authorized.get(key):
                result[key] = authorized[key]
    if seeds.get('public_workspace_selection'):
        prepare_public_chat_scope(
            seeds, user_id, settings, resolve_public_chat_workspace_ids,
            _authorize_context_conversation(source['conversation_id'], user_id),
        )
    resolve_elicitation_references(
        seeds['elicitation_references'], user_id, source['conversation_id'], settings=settings,
    )
    if seeds['document_ids']:
        candidates, _ = resolve_candidate_documents(
            source['content'], user_id, seeds=seeds,
            conversation_id=source['conversation_id'], settings=settings,
        )
        available = {candidate.get('document_id') for candidate in candidates}
        if set(seeds['document_ids']) - available:
            raise ChatRetryError('An original document is unavailable. Review the request sources.', code='retry_source_unavailable')
    else:
        candidates = []
    if seeds.get('image_references'):
        resolve_image_reference_candidates(
            seeds, user_id, source['conversation_id'], candidates=candidates, settings=settings,
        )
    if seeds.get('conversation_references'):
        _conversation_resolver()(
            user_id, seeds['conversation_references'], destination_id=source['conversation_id'],
        )
    return result


def _load_regeneration_snapshot(source, user_id, settings):
    """Bound context by the original logical turn, including earlier retried turns."""
    _authorize_context_conversation(source['conversation_id'], user_id)
    preview = deepcopy(source)
    metadata = preview.setdefault('metadata', {})
    metadata['retried'] = True
    thread = metadata.setdefault('thread_info', {})
    thread.setdefault('thread_id', f"orchestration_thread_{uuid.uuid5(uuid.NAMESPACE_URL, source['id']).hex}")
    anchor = thread.get('root_timestamp') or source['timestamp']
    thread['root_timestamp'] = anchor
    rows = list(cosmos_messages_container.query_items(
        query=(
            f'SELECT TOP {HISTORY_SCAN_LIMIT} * FROM c WHERE c.conversation_id = @conversation_id '
            'AND (c.timestamp < @anchor OR c.metadata.thread_info.root_timestamp < @anchor) '
            'AND c.role IN ("user", "assistant") ORDER BY c.timestamp DESC'
        ),
        parameters=[
            {'name': '@conversation_id', 'value': source['conversation_id']},
            {'name': '@anchor', 'value': anchor},
        ],
        partition_key=source['conversation_id'],
    ))
    truncated = len(rows) >= HISTORY_SCAN_LIMIT
    rows = retry_history_prefix([*rows, preview], preview['id'])[:-1]
    rows = checked_history_messages(rows, for_model=True)
    rows = sanitize_saved_analysis_messages(rows, user_id)
    return build_conversation_snapshot(
        rows, settings, truncated=truncated, logical_order=True,
    )


def _link_regeneration_thread(source, record, user_id):
    if (source.get('metadata') or {}).get('thread_info', {}).get('thread_id'):
        return source
    thread = {
        'thread_id': f"orchestration_thread_{uuid.uuid5(uuid.NAMESPACE_URL, source['id']).hex}",
        'thread_attempt': 1, 'active_thread': True, 'previous_thread_id': None,
        'root_timestamp': source['timestamp'],
    }
    source.setdefault('metadata', {})['thread_info'] = thread
    source = patch_chat_message_metadata(cosmos_messages_container, source)
    records = [record, *list_conversation_runs(source['conversation_id'], user_id, limit=100, strict=True)]
    linked = set()
    for saved_run in records:
        answer_id = saved_run.get('assistant_message_id')
        if not answer_id or answer_id in linked or saved_run.get('user_message_id') != source['id']:
            continue
        linked.add(answer_id)
        try:
            answer = cosmos_messages_container.read_item(item=answer_id, partition_key=source['conversation_id'])
        except CosmosResourceNotFoundError:
            continue
        if answer.get('conversation_id') != source['conversation_id'] or is_soft_deleted_message(answer):
            continue
        answer.setdefault('metadata', {})['thread_info'] = deepcopy(thread)
        patch_chat_message_metadata(cosmos_messages_container, answer)
    return source


def _prepared_regeneration_response(question):
    turn_id = (question.get('metadata') or {}).get('orchestration', {}).get('turn_id')
    if not turn_id:
        turn_id = f"turn_regeneration_{uuid.uuid5(uuid.NAMESPACE_URL, question['id']).hex}"
        metadata = question.setdefault('metadata', {})
        metadata.setdefault('orchestration', {}).update({'turn_id': turn_id, 'requires_fresh_review': True})
        metadata['orchestration_turn_id'] = turn_id
        question = patch_chat_message_metadata(
            cosmos_messages_container, question, fields=('orchestration', 'orchestration_turn_id'),
        )
    thread = question['metadata']['thread_info']
    return {
        'success': True, 'user_message': question, 'user_message_id': question['id'],
        'thread_id': thread['thread_id'], 'new_attempt': thread['thread_attempt'],
        'attempt_state': question['metadata']['response_attempt']['state'],
        'turn_id': turn_id, 'requires_fresh_review': True,
        'available_attempts': available_retry_attempts(cosmos_messages_container, question['conversation_id'], thread['thread_id']),
        'plan_request': {
            **deepcopy(question['metadata']['orchestration_inputs']),
            'turn_id': turn_id, 'retry_user_message_id': question['id'], 'approval_mode': 'manual',
            'retry_thread_id': thread['thread_id'], 'retry_thread_attempt': thread['thread_attempt'],
        },
    }


def _restore_prepared_regeneration(question, user_id, settings):
    metadata = question.get('metadata') or {}
    lineage = metadata.get('orchestration_regeneration') or {}
    parent = get_orchestration_run(
        lineage.get('source_run_id'), user_id, question['conversation_id'], strict=True,
    )
    if not parent or _regeneration_input_fingerprint(parent) != lineage.get('source_input_fingerprint'):
        raise ChatRetryError('The original planning inputs changed. Review a new request.', code='retry_source_changed')
    _require_regeneration_source_idle(parent)
    if parent.get('latest_attempt_run_id'):
        latest = get_orchestration_run(
            parent['latest_attempt_run_id'], user_id, question['conversation_id'], strict=True,
        )
        if not latest or latest.get('user_message_id') != parent.get('user_message_id'):
            raise _regeneration_unavailable()
        _require_regeneration_source_idle(latest)
    body = metadata.get('orchestration_inputs')
    if not isinstance(body, dict) or body.get('message') != question.get('content') or body.get('conversation_id') != question['conversation_id']:
        raise _regeneration_unavailable()
    normalized = normalize_history_message(question)
    if not normalized:
        raise ChatRetryError('This question is unavailable or no longer selected. Reload it.', code='retry_source_changed')
    body = _authorize_regeneration_request(question, body, user_id, settings)
    snapshot = _load_regeneration_snapshot(question, user_id, settings)
    answers = deepcopy(metadata.get('orchestration_clarification_answers', parent.get('answered_questions') or []))
    validate_clarification_answers(answers)
    return body, {
        'user_message_id': question['id'], 'user_message_fingerprint': normalized['fingerprint'],
        'conversation_context': snapshot, 'answered_questions': answers,
        'regeneration_of_run_id': parent['run_id'], 'requires_fresh_review': True,
        'prompt_selection': deepcopy(metadata.get('prompt_selection') or parent.get('prompt_selection')),
        'retry_thread_info': deepcopy(metadata.get('thread_info') or {}),
    }


def _save_regeneration_inputs(turn_context, user_id, conversation_id):
    if not turn_context.get('requires_fresh_review') or not turn_context.get('user_message_id'):
        return
    question, _ = load_owned_retry_message(
        cosmos_messages_container, cosmos_conversations_container, user_id, turn_context['user_message_id'],
    )
    metadata = question.setdefault('metadata', {})
    if (metadata.get('response_attempt') or {}).get('kind') != 'orchestration':
        return
    metadata['orchestration_inputs'] = _regeneration_request({
        **turn_context, 'conversation_id': conversation_id,
    })
    metadata['orchestration_clarification_answers'] = deepcopy(turn_context.get('answered_questions') or [])
    patch_chat_message_metadata(
        cosmos_messages_container, question, fields=('orchestration_inputs', 'orchestration_clarification_answers'),
    )
    set_retry_attempt_state(
        cosmos_messages_container, conversation_id, question['id'], 'planning',
        expected_states={'awaiting_clarification'},
    )


def _regeneration_error(exc):
    if isinstance(exc, ChatRetryError):
        payload, status = {'error': exc.public_message, 'code': exc.code}, exc.status_code
    elif isinstance(exc, SubmissionIdError):
        payload, status = {'error': 'The retry request identifier is invalid.', 'code': 'invalid_request'}, 400
    elif isinstance(exc, (ModelCatalogError, ImageReferenceError, PublicChatScopeError, ConversationReferenceError)):
        payload, status = {'error': exc.public_message, 'code': exc.code}, getattr(exc, 'status_code', 400)
    else:
        return _plan_edit_error(exc)
    log_event('[ORCHESTRATION] Regeneration was refused.', level=logging.WARNING, extra={'code': payload['code']})
    return payload, status


def _with_prepared_regeneration(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        data = request.get_json(silent=True) or {}
        question_id = data.get('retry_user_message_id') if isinstance(data, dict) else None
        if not question_id:
            return view(*args, **kwargs)
        question = None
        try:
            user_id = get_current_user_id()
            question, _ = load_owned_retry_message(
                cosmos_messages_container, cosmos_conversations_container, user_id, question_id,
            )
            body, context = _restore_prepared_regeneration(question, user_id, get_settings())
            planning_submission_id = data.get('planning_submission_id')
            question = claim_retry_attempt(
                cosmos_messages_container, cosmos_conversations_container, user_id,
                question['conversation_id'], question['id'], kind='orchestration',
                thread_id=data.get('retry_thread_id'), thread_attempt=data.get('retry_thread_attempt'),
            )
            turn_id = question['metadata']['orchestration']['turn_id']
            body.update({'turn_id': turn_id, 'retry_user_message_id': question['id'], 'approval_mode': 'manual'})
            if planning_submission_id is not None:
                body['planning_submission_id'] = planning_submission_id
            data.clear()
            data.update(body)
            g.orchestration_regeneration_context = context
            result = make_response(view(*args, **kwargs))
            if result.status_code >= 400:
                payload = result.get_json(silent=True) or {}
                set_retry_attempt_state(
                    cosmos_messages_container, question['conversation_id'], question['id'], 'failed',
                    error=payload.get('error') or 'Planning could not start.', expected_states={'planning'},
                )
            return result
        except (
            ChatRetryError, SubmissionIdError, ConversationContextError, ElicitationContextError, ModelCatalogError,
            ImageReferenceError, PublicChatScopeError, CatalogResolutionError,
            PermissionError, ScreeningError, AzureError,
        ) as exc:
            payload, status = _regeneration_error(exc)
            if question:
                set_retry_attempt_state(
                    cosmos_messages_container, question['conversation_id'], question['id'], 'failed',
                    error=payload['error'], expected_states={'prepared'},
                )
            return jsonify(payload), status
        except Exception:
            if question:
                set_retry_attempt_state(
                    cosmos_messages_container, question['conversation_id'], question['id'], 'failed',
                    error='The regenerated plan could not be confirmed.', expected_states={'prepared', 'planning'},
                )
            raise
    return wrapped


def _regeneration_planning_events(events, context):
    question_id = context.get('user_message_id') if context.get('requires_fresh_review') else None
    terminal = False
    try:
        for frame in events:
            if not question_id or not frame.startswith('data:'):
                yield frame
                continue
            event = json.loads(frame.partition('data:')[2].strip())
            state = {
                'orchestration_plan': 'awaiting_review', 'orchestration_elicitation': 'awaiting_clarification',
            }.get(event.get('type'))
            if event.get('error'):
                state = 'failed'
            if state:
                set_retry_attempt_state(
                    cosmos_messages_container, context['conversation_id'], question_id, state,
                    error=event.get('error'), run_id=(event.get('plan') or {}).get('run_id'),
                )
                terminal = True
            thread = context.get('retry_thread_info') or {}
            yield serialize_sse({
                **event, 'user_message_id': question_id,
                'retry_thread_id': thread.get('thread_id'), 'retry_thread_attempt': thread.get('thread_attempt'),
                'requires_fresh_review': True,
            })
    finally:
        try:
            if question_id and not terminal:
                set_retry_attempt_state(
                    cosmos_messages_container, context['conversation_id'], question_id, 'interrupted',
                    error='Planning was interrupted. Retry this question to create another plan.',
                    expected_states={'planning'},
                )
        finally:
            close = getattr(events, 'close', None)
            if callable(close):
                close()


def _plan_replay():
    """The saved-plan replay module, imported on first use like the proposal decisions module."""
    import functions_workflow_plan_replay

    return functions_workflow_plan_replay


def _is_workflow_replay_run(record):
    """A saved-workflow plan replay is started, retried and cancelled only by its workflow run."""
    return isinstance(record, dict) and bool(record.get('workflow_replay'))


def _workflow_replay_run_message():
    return _plan_replay().REFUSAL_MESSAGES[WORKFLOW_REPLAY_RUN_MANAGED_CODE]


def _workflow_replay_run_payload():
    return {'error': _workflow_replay_run_message(), 'code': WORKFLOW_REPLAY_RUN_MANAGED_CODE}


def _refuse_workflow_replay_revision(record):
    if _is_workflow_replay_run(record):
        raise PlanRevisionError(
            _workflow_replay_run_message(), code=WORKFLOW_REPLAY_RUN_MANAGED_CODE, status_code=409,
        )


def _load_conversation_snapshot(
    conversation_id, user_id, settings, *, turn_id=None, before_message_id=None
):
    """Read history from the owned partition, never from the browser's loaded page."""
    _authorize_context_conversation(conversation_id, user_id)
    parameters = [{'name': '@conversation_id', 'value': conversation_id}]
    before_clause = ''
    if before_message_id:
        try:
            before = cosmos_messages_container.read_item(
                item=before_message_id, partition_key=conversation_id
            )
        except CosmosResourceNotFoundError:
            raise ConversationContextError('This request needs a new plan.') from None
        if (
            before.get('conversation_id') != conversation_id
            or before.get('role') != 'user'
            or not before.get('timestamp')
        ):
            raise ConversationContextError('This request needs a new plan.')
        before_clause = ' AND c.timestamp < @before_timestamp'
        parameters.append({'name': '@before_timestamp', 'value': before['timestamp']})

    limit = history_message_limit(settings)
    if not limit:
        return build_conversation_snapshot([], settings)
    scan_limit = min(HISTORY_SCAN_LIMIT, limit * 2 + 1)
    messages = list(cosmos_messages_container.query_items(
        query=(
            f'SELECT TOP {scan_limit} * FROM c '
            'WHERE c.conversation_id = @conversation_id '
            'AND c.role IN ("user", "assistant") '
            'AND (NOT IS_DEFINED(c.metadata.masked) OR c.metadata.masked != true) '
            'AND (NOT IS_DEFINED(c.metadata.is_generated_chat_artifact) '
            'OR c.metadata.is_generated_chat_artifact != true) '
            'AND (NOT IS_DEFINED(c.metadata.thread_info.active_thread) '
            'OR c.metadata.thread_info.active_thread != false)'
            f'{before_clause} ORDER BY c.timestamp DESC'
        ),
        parameters=parameters,
        partition_key=conversation_id,
    ))
    messages = checked_history_messages(messages, for_model=True)
    messages = sanitize_saved_analysis_messages(messages, user_id)
    snapshot = build_conversation_snapshot(
        messages, settings, turn_id=turn_id, truncated=len(messages) >= scan_limit
    )
    selected_ids = {message['id'] for message in snapshot.get('messages') or []}
    contexts = _remember_analysis_history_contexts([
        message for message in messages if message.get('id') in selected_ids
    ])
    if contexts:
        snapshot['analysis_result_contexts'] = contexts
    return snapshot


def _validate_saved_conversation_context(snapshot, conversation_id, user_id, *, full_message_ids=None):
    _authorize_context_conversation(conversation_id, user_id)
    entries = snapshot.get('messages') if isinstance(snapshot, dict) else None
    if not isinstance(entries, list) or len(entries) > HISTORY_MAX_MESSAGES:
        raise ConversationContextError('This request needs a new plan.')
    message_ids = [
        entry['id'] for entry in entries
        if isinstance(entry, dict) and isinstance(entry.get('id'), str) and entry['id']
    ]
    if len(message_ids) != len(entries) or len(set(message_ids)) != len(message_ids):
        raise ConversationContextError('This request needs a new plan.')
    messages = list(cosmos_messages_container.query_items(
        query=(
            'SELECT * FROM c WHERE c.conversation_id = @conversation_id '
            'AND ARRAY_CONTAINS(@message_ids, c.id)'
        ),
        parameters=[
            {'name': '@conversation_id', 'value': conversation_id},
            {'name': '@message_ids', 'value': message_ids},
        ],
        partition_key=conversation_id,
    )) if message_ids else []
    messages = checked_history_messages(messages, for_model=True)
    messages = sanitize_saved_analysis_messages(messages, user_id)
    contexts = snapshot.get('analysis_result_contexts') or []
    for context in contexts:
        load_saved_analysis(user_id, context)
    validated = validate_conversation_snapshot(
        {key: value for key, value in snapshot.items() if key != 'analysis_result_contexts'},
        messages,
    )
    current_contexts = _remember_analysis_history_contexts(messages)
    if contexts or current_contexts:
        validated['analysis_result_contexts'] = contexts + [item for item in current_contexts if item not in contexts]
    if full_message_ids is not None:
        return resolve_conversation_source_messages(validated, messages, full_message_ids)
    return validated


def _messages_the_person_typed(conversation_id, user_id):
    """The reader the planner's rule on addresses uses for the person's earlier messages (1.0.268)."""
    def read(message_ids):
        return [
            message['content']
            for message in _answers_as_they_stand(message_ids, conversation_id, user_id, typed_only=True)
        ]

    return read


def _answers_as_they_stand(message_ids, conversation_id, user_id, *, typed_only=False):
    """These answers with their current text, wherever each is in the conversation (from 1.0.262).

    With ``typed_only`` they are user messages instead, and only those this person typed (1.0.268).

    The checks are the history's own: a message that is masked, removed, blocked, replaced or
    that cannot be read is not returned, and masked parts are taken out of one that is. Nothing
    here ends a turn: an answer that cannot be checked is one the plan is not told to read.
    """
    if not message_ids:
        return []

    def unreadable(exc):
        facts = {**workflow_log_context(conversation_id=conversation_id), 'error_type': type(exc).__name__}
        if typed_only:
            log_event(
                '[ORCHESTRATION] Could not check an earlier message; nothing in the plan is taken from it.',
                level=logging.WARNING, extra={**facts, 'stage': 'person_messages'},
            )
            return
        log_event(
            '[ORCHESTRATION] Could not check an answer the request acts on; no plan is held to it.',
            level=logging.WARNING, extra={**facts, 'stage': 'acts_on_answers'},
        )

    try:
        _authorize_context_conversation(conversation_id, user_id)
        saved = list(cosmos_messages_container.query_items(
            query=(
                'SELECT * FROM c WHERE c.conversation_id = @conversation_id '
                'AND ARRAY_CONTAINS(@message_ids, c.id)'
            ),
            parameters=[
                {'name': '@conversation_id', 'value': conversation_id},
                {'name': '@message_ids', 'value': message_ids},
            ],
            partition_key=conversation_id,
        ))
    except Exception as exc:
        unreadable(exc)
        return []
    current = []
    for message in saved:
        if typed_only and not typed_by_person(message, user_id):
            continue
        try:
            checked = checked_history_messages([message], for_model=True)
            for item in sanitize_saved_analysis_messages(checked, user_id):
                shown = normalize_history_message(item)
                if shown is not None:
                    current.append(shown)
        except Exception as exc:
            # One answer that cannot be checked never hides another.
            unreadable(exc)
    return current


def _conversation_context_for_run(record, user_id, settings):
    conversation_id = record['conversation_id']
    _authorize_context_conversation(conversation_id, user_id)
    if history_message_limit(settings) == 0 and (record.get('conversation_context') or {}).get('messages'):
        raise ConversationContextError('Conversation history is disabled. Create a new request without prior content.')
    for context in record.get('analysis_result_contexts') or []:
        load_saved_analysis(user_id, context)
    if record.get('user_message_id'):
        try:
            current = cosmos_messages_container.read_item(
                item=record['user_message_id'], partition_key=conversation_id
            )
        except CosmosResourceNotFoundError:
            raise ConversationContextError('This request needs a new plan.') from None
        normalized = normalize_history_message(current)
        if (
            not normalized
            or normalized['role'] != 'user'
            or current.get('conversation_id') != conversation_id
            or (
                record.get('user_message_fingerprint')
                and normalized['fingerprint'] != record['user_message_fingerprint']
            )
            or (
                not record.get('user_message_fingerprint')
                and normalized['content'] != record.get('user_message')
            )
        ):
            raise ConversationContextError('This request needs a new plan.')
    if 'conversation_context' in record:
        return _validate_saved_conversation_context(
            record['conversation_context'], conversation_id, user_id
        )
    if not record.get('user_message_id'):
        raise ConversationContextError('This older request needs a new plan.')
    return _load_conversation_snapshot(
        conversation_id, user_id, settings, before_message_id=record['user_message_id']
    )


def _ensure_conversation(conversation_id, user_id, title=''):
    """Make sure a conversation exists for this run to belong to.

    The first message of a new chat arrives with no conversation, exactly as it does for
    ordinary chat, and the run record is partitioned by conversation id -- so one has to
    exist before a plan can be stored against it. Created here with the same shape
    ``route_backend_chats`` uses, so a conversation started by orchestration is
    indistinguishable from any other and the classic interface can open it.

    A shared conversation's id gets a hidden backing conversation with that same id, owned by
    the person who started the shared conversation, so plans never become a private copy that
    other participants cannot see. A backing record created before shared conversations had
    one is adopted in place, and the backing keeps the shared conversation's workspace lock.
    Raises ``SharedOrchestrationError`` for any other participant; anyone who is not a
    participant gets the same answer as for a conversation that does not exist. A backing
    conversation is never reported as created, because the browser already holds its id.
    """


    requested = bool(conversation_id)
    conversation_id = conversation_id or f"conv_{uuid.uuid4().hex}"
    now = _now_iso()

    try:
        existing = cosmos_conversations_container.read_item(
            item=conversation_id, partition_key=conversation_id
        ) if requested else None
    except CosmosResourceNotFoundError:
        existing = None
    except Exception as exc:
        log_event(
            '[ORCHESTRATION] Conversation ownership could not be verified.',
            extra={'exception_type': type(exc).__name__}, level=logging.WARNING,
        )
        return None, False

    try:
        # A new chat's generated id can't belong to a shared conversation.
        collaboration = shared_conversation(conversation_id) if requested else None
        backing = authorize_shared_orchestration(collaboration, user_id) if collaboration is not None else {}
    except SharedOrchestrationError:
        raise
    except Exception as exc:
        log_event(
            '[ORCHESTRATION] Shared conversation access could not be verified.',
            extra={'exception_type': type(exc).__name__}, level=logging.WARNING,
        )
        return None, False

    if existing is not None:
        if existing.get('user_id') != user_id:
            if backing:
                # The person who started this shared conversation, blocked by a private copy that
                # an earlier version made for another participant under the same id.
                log_event(
                    '[ORCHESTRATION] A shared conversation has another participant\'s private copy.',
                    extra={'reason': 'shared_conversation_stale_copy'}, level=logging.WARNING,
                )
                raise SharedOrchestrationError(SHARED_ORCHESTRATION_STALE_COPY)
            # Someone else's conversation. Treated as absent rather than reported, so an
            # id cannot be used to probe for conversations that exist.
            return None, False
        if any(existing.get(key) != value for key, value in backing.items()):
            existing.update(backing)
            try:
                cosmos_conversations_container.upsert_item(existing)
            except Exception as exc:
                log_event(
                    '[ORCHESTRATION] A shared conversation backing could not be updated.',
                    extra={'exception_type': type(exc).__name__}, level=logging.WARNING,
                )
                return None, False
        return conversation_id, False

    try:
        cosmos_conversations_container.create_item({
            'id': conversation_id,
            'user_id': user_id,
            'last_updated': now,
            'title': _text((collaboration or {}).get('title') or title, 80) or 'New Conversation',
            'context': [],
            'tags': [],
            'strict': False,
            'chat_type': 'new',
            **backing,
        })
    except Exception as exc:
        log_event(
            f"[ORCHESTRATION] Could not create a conversation: {exc}",
            level=logging.ERROR, exceptionTraceback=True,
        )
        return None, False

    return conversation_id, not backing


def _request_identity(user_id=None, seeded_agent=None):
    """Capture the request-scoped identity a run needs, before any thread starts.

    ``execute_plan`` runs on a worker thread with no Flask request context: no ``g``, no
    ``session``, no ``current_app``. An adapter that reached for ``session`` there would
    raise, and one that quietly defaulted instead would be worse -- ``user_roles`` gates the
    ``UrlAccessUser`` and ``DeepResearchUser`` app roles, so guessing it would either deny a
    permitted user or, far worse, admit one who is not.

    So the values are read here, on the request thread, and carried explicitly on the run
    context. Roles come from the session the same way the classic chat route reads them,
    which keeps one source of truth for what a role claim looks like.
    """
    try:
        info = get_current_user_info() or {}
    except Exception:
        info = {}
    try:
        roles = (session.get('user') or {}).get('roles', [])
    except Exception:
        # No session to read (an unusual transport, or a torn-down context). Absent roles
        # must read as "no roles", never as "unknown, allow anyway".
        roles = []

    # The classic /chats composer toolbar button stores its Model-vs-Agent dropdown state
    # in user_settings.settings.enable_agents. The V2 interface has no such toggle, and
    # orchestration is a V2-only feature whose agent availability is governed by Semantic
    # Kernel, the orchestration capability allowlist, and the user's accessible catalog.
    return {
        'user_email': _text(info.get('email')) or None,
        'user_roles': list(roles) if isinstance(roles, (list, tuple, set)) else [],
        'user_enable_agents': True,
    }


def _save_message(conversation_id, role, content, metadata=None, extra=None, message_id=None, persist=None):
    """Write one message, returning its id.

    ``extra`` carries the citation fields an assistant message needs. They are top-level
    rather than nested in metadata because that is where every existing reader looks for
    them -- the renderer, the citation lookup and the used-document tracking alike.
    """
    message_id = message_id or f"{role}_{uuid.uuid4().hex}"
    document = {
        'id': message_id,
        'conversation_id': conversation_id,
        'role': role,
        'content': content or '',
        'timestamp': _now_iso(),
    }
    if isinstance(extra, dict):
        document.update(extra)
    if metadata:
        document['metadata'] = metadata

    try:
        if persist:
            persist(document)
        else:
            cosmos_messages_container.upsert_item(document)
    except Exception as exc:
        log_event(
            f'[ORCHESTRATION] Could not save a {role} message.',
            extra={'exception_type': type(exc).__name__},
            level=logging.ERROR,
        )
        return None
    return message_id


def _validate_turn_memory_context(turn_context, user_id, conversation_id):
    validate_memory_context(
        _authorize_context_conversation(conversation_id, user_id), user_id,
        turn_context.get('memory_audience'), turn_context.get('memory_scope'),
    )


_SHARED_TARGET_KEYS = (
    'target_type', 'display_name', 'mention_text', 'source_mode', 'selection_key', 'agent_selection_key',
)


def _shared_turn_details(data):
    """Who a shared conversation's orchestrated question addressed, bounded and display-only.

    Mentions are resolved against the conversation's participants when the question is
    mirrored, so nothing here grants access or names anyone who is not already a member.
    """
    details = {}
    target = data.get('invocation_target')
    if isinstance(target, dict):
        details['invocation_target'] = {
            key: _text(target.get(key), 200) for key in _SHARED_TARGET_KEYS if _text(target.get(key))
        }
    mentions = data.get('mentioned_participants')
    if isinstance(mentions, list):
        details['mentioned_participants'] = [
            {key: _text(mention.get(key), 320) for key in ('user_id', 'display_name', 'email') if _text(mention.get(key))}
            for mention in mentions[:50] if isinstance(mention, dict)
        ]
    reply_to = _text(data.get('reply_to_message_id'), 200)
    if reply_to:
        details['reply_to_message_id'] = reply_to
    return {key: value for key, value in details.items() if value}


def _mirror_planned_turn(conversation_id, user_id, message_id, turn_context, *, required=False):
    """Admission can require a durable shared copy before acknowledging the question."""
    try:
        conversation = cosmos_conversations_container.read_item(
            item=conversation_id, partition_key=conversation_id,
        )
        if not is_orchestration_backing(conversation) or conversation.get('user_id') != user_id:
            return
        message = public_planning_message(
            cosmos_messages_container.read_item(item=message_id, partition_key=conversation_id),
        )
        sender = normalize_collaboration_user(get_current_user_info() or {}) or {'user_id': user_id}
        mirror_orchestration_turn(conversation, message, sender, details=turn_context.get('collaboration'))
    except Exception as exc:
        log_mirror_failure('question', exc)
        if required:
            raise PlanningStateError(
                'The question could not be posted to the shared conversation. Retry to save it there.',
                code='planning_mirror_unavailable', status_code=503,
            ) from exc


def _elicitation_outcome_events(outcome, turn_context, user_id, conversation_id):
    context = {
        **turn_context,
        **{key: outcome[key] for key in ('memory_audience', 'memory_scope') if key in outcome},
    }
    try:
        _validate_turn_memory_context(context, user_id, conversation_id)
    except (OrchestrationMemoryError, ConversationContextError, AzureError) as exc:
        log_event(
            '[ORCHESTRATION] Saved context could not be authorized for publication.',
            level=logging.WARNING, extra={'error_type': type(exc).__name__},
        )
        yield build_error_event(
            exc.message if isinstance(exc, OrchestrationMemoryError)
            else 'Conversation context changed or is unavailable. Create a new request.',
            conversation_id,
        )
        return
    if outcome['kind'] == 'elicitation':
        yield build_elicitation_event(outcome['document'])
    else:
        yield build_planning_thought('Plan ready.', status='completed')
        yield build_plan_event(
            outcome['document'], export_catalog=_admitted_export_catalog(user_id, conversation_id),
            turn_identity={
                'conversation_id': conversation_id,
                'turn_id': outcome['document']['turn_id'],
                'run_id': outcome['document']['run_id'],
                'user_message_id': context['user_message_id'],
            } if context.get('user_message_id') else None,
        )


def _persist_planned_turn(
    plan, turn_context, user_id, conversation_id, submission=None, expected_previous_run=None,
    before_commit=None,
):
    if turn_context.get('requires_fresh_review'):
        plan['requires_fresh_review'] = True
        plan['approval_mode'] = 'manual'
        plan['approval'] = {**(plan.get('approval') or {}), 'mode': 'manual', 'state': 'pending'}
        plan['status'] = 'awaiting_approval'
    _validate_turn_memory_context(turn_context, user_id, conversation_id)
    if has_request_context() and getattr(g, 'orchestration_analysis_result_contexts', None):
        turn_context['analysis_result_contexts'] = list(g.orchestration_analysis_result_contexts)
    latest = get_latest_turn_run(conversation_id, user_id, turn_context['turn_id'])
    if latest and latest['run_id'] != plan['run_id']:
        expected_previous_run = expected_previous_run or read_revision_run(
            latest['run_id'], user_id, conversation_id,
        )
    message_id, fingerprint, _scope = _save_turn_message(
        conversation_id, user_id, turn_context['turn_id'], turn_context['user_message'],
        previous=turn_context, prompt_selection=turn_context.get('prompt_selection'),
        content_check={
            **turn_context[CHECK_METADATA], "source": {"kind": "orchestration_turn", "run_id": plan["run_id"]},
        } if turn_context.get(CHECK_METADATA) else None,
        image_references=image_reference_provenance_from_seeds(turn_context.get('seeds')),
    )
    turn_context['user_message_id'] = message_id
    turn_context['user_message_fingerprint'] = fingerprint
    _mirror_planned_turn(conversation_id, user_id, message_id, turn_context)
    if before_commit is not None:
        before_commit()
    create_orchestration_run(
        plan, user_id, conversation_id=conversation_id, idempotent=True,
        turn_context=turn_context, expected_previous_run=expected_previous_run,
    )
    if turn_context.get('requires_fresh_review'):
        question = cosmos_messages_container.read_item(item=message_id, partition_key=conversation_id)
        question.setdefault('metadata', {}).setdefault('orchestration', {}).update({
            'run_id': plan['run_id'], 'turn_id': turn_context['turn_id'], 'requires_fresh_review': True,
        })
        patch_chat_message_metadata(cosmos_messages_container, question, fields=('orchestration',))
        set_retry_attempt_state(
            cosmos_messages_container, conversation_id, message_id, 'awaiting_review', run_id=plan['run_id'],
        )
    if submission:
        prepare_elicitation_outcome(submission, 'plan', plan, turn_context)


def _prepare_source_scope(data, user_id, settings, conversation_id, turn_id):
    """Classify a new turn's sources and, when it states none, apply the chat's latest statement.

    A turn whose request states nothing is handled exactly as if it had carried the source
    fields of the conversation's latest turn that stated them: those fields replace the page
    default and go through the admission page-sent sources go through, so a source the person
    can no longer read fails the same way. A shared conversation's turn inherits nothing: its
    composer cannot show an inherited scope. Returns what the turn's record will say.
    """
    state = request_source_scope_state(data)
    data.pop('source_scope', None)
    if state != 'none':
        return {'state': state, 'origin': 'request' if state == 'stated' else None}
    if not conversation_id:
        return {'state': 'none'}
    try:
        conversation = _authorize_context_conversation(conversation_id, user_id)
    except ConversationContextError:
        return {'state': 'none'}
    if is_orchestration_backing(conversation):
        return {'state': 'none'}
    found = latest_stated_scope(_conversation_source_scopes(
        conversation_id, user_id, exclude_message_id=planning_question_id(conversation_id, turn_id),
    ))
    if found is None:
        return {'state': 'none'}
    stated_message_id, fields = found
    for field in SOURCE_SCOPE_REQUEST_FIELDS:
        data.pop(field, None)
    data.update(fields)
    admit_request_sources(data, user_id, settings, resolve_public_chat_workspace_ids, conversation)
    log_event(
        '[ORCHESTRATION_CONTEXT] A turn that stated no sources reads the chat\'s latest stated sources.',
        extra={
            **workflow_log_context(conversation_id=conversation_id, turn_id=turn_id),
            'stage': 'source_scope', 'outcome': 'continued',
            'selection': ((fields.get('document_source_selection') or {}).get('mode') or 'public'),
            'source_count': len((fields.get('document_source_selection') or {}).get('sources') or []),
        },
    )
    return {'state': 'none', 'origin': 'continued', 'continued_from': stated_message_id}


def _restate_turn_source_scope(conversation_id, user_id, turn_context):
    """A plan-editor answer that added sources makes them the turn's stated scope."""
    _save_turn_message(
        conversation_id, user_id, turn_context['turn_id'], turn_context['user_message'],
        previous=turn_context,
        source_scope=source_scope_record(
            'stated', origin='form', request=source_scope_request(turn_context.get('seeds')),
        ),
    )


def _turn_source_scope_record(pending, seeds):
    if pending is None:
        return None
    return source_scope_record(
        pending['state'], origin=pending.get('origin'),
        request=source_scope_request(seeds) if pending['state'] == 'stated' else None,
        continued_from=pending.get('continued_from'),
    )


def _with_source_scope(workspace_search, record):
    """Save a turn's source scope where the composer restores the chat's chips from."""
    workspace_search = dict(workspace_search or {})
    workspace_search['source_scope'] = deepcopy(record)
    selection = ((record.get('request') or {}) if record.get('state') == 'stated' else {}).get(
        'document_source_selection'
    )
    if selection is not None:
        workspace_search['document_source_selection'] = deepcopy(selection)
    else:
        workspace_search.pop('document_source_selection', None)
    return workspace_search


def _record_turn_sources(conversation, scope_record, message_id):
    """Index the documents this question named as its sources, once they are saved on it."""
    scope_record = scope_record if isinstance(scope_record, dict) else {}
    if scope_record.get('state') != 'stated':
        return
    selection = (scope_record.get('request') or {}).get('document_source_selection') or {}
    document_ids = [
        source.get('id') for source in selection.get('sources') or []
        if isinstance(source, dict) and source.get('kind') == 'document'
    ]
    record_document_usage(conversation, document_ids, USE_KIND_SELECTED, message_id=message_id)
    if document_ids:
        from functions_saved_blocks import attach_selected_blocks

        attach_selected_blocks(
            conversation, conversation.get('user_id'), None, message_id=message_id, selected_document_ids=document_ids,
        )


def _save_turn_message(
    conversation_id, user_id, turn_id, message, previous=None, prompt_selection=None,
    content_check=None, image_references=None, planning=None, source_scope=None,
):
    """A stable ID makes retries and revised plans reuse their original user message.

    Returns the message id, its fingerprint and its saved source scope record (None for a
    question saved before records). ``source_scope`` is written on a new question, and replaces
    the record of an existing one when a form answer stated its sources.
    """
    conversation = _authorize_context_conversation(conversation_id, user_id)
    message_id = (previous or {}).get('user_message_id') or (
        planning_question_id(conversation_id, turn_id)
    )

    def validate(stored):
        normalized = normalize_history_message(stored)
        if (
            not normalized or normalized['role'] != 'user'
            or stored.get('conversation_id') != conversation_id
            or normalized['content'] != message
            or (
                (previous or {}).get('user_message_fingerprint')
                and normalized['fingerprint'] != previous['user_message_fingerprint']
            )
        ):
            raise ConversationContextError('This turn changed. Submit a new request.')
        return normalized

    try:
        stored = cosmos_messages_container.read_item(
            item=message_id, partition_key=conversation_id
        )
    except CosmosResourceNotFoundError:
        stored = None
    if stored is not None:
        normalized = validate(stored)
        saved_scope = message_source_scope(stored)
        replace_scope = source_scope is not None and source_scope != saved_scope
        if content_check or image_references or replace_scope:
            metadata = stored.setdefault("metadata", {})
            if content_check:
                metadata[CHECK_METADATA] = deepcopy(content_check)
            if image_references:
                metadata['image_references'] = deepcopy(image_references)
            if replace_scope:
                metadata['workspace_search'] = _with_source_scope(metadata.get('workspace_search'), source_scope)
                saved_scope = source_scope
            patch_chat_message_metadata(
                cosmos_messages_container, stored,
                fields=(CHECK_METADATA, 'image_references', 'workspace_search'),
            )
            if replace_scope:
                _record_turn_sources(conversation, saved_scope, message_id)
        return message_id, normalized['fingerprint'], saved_scope
    # The flat turn id is what ties a reloaded thread back to its run: the live card stamps
    # the same field on its optimistic bubble, and a message fetched from the server has
    # nothing to match against without it. It belongs on every orchestrated question, not
    # only the ones that happened to carry a saved prompt.
    metadata = {
        'orchestration': {'turn_id': turn_id},
        'orchestration_turn_id': turn_id,
        'workspace_search': _with_source_scope({
            'public_workspace_selection': (current_public_chat_scope(user_id) or {}).get('selection'),
            'public_source_policy': current_public_source_policy(user_id),
        }, source_scope or source_scope_record('none')),
    }
    if prompt_selection:
        metadata['prompt_selection'] = prompt_selection
    if content_check:
        metadata[CHECK_METADATA] = deepcopy(content_check)
    if image_references:
        metadata['image_references'] = deepcopy(image_references)
    if planning is not None:
        metadata[PLANNING_METADATA] = deepcopy(planning)

    def create_question(document):
        try:
            cosmos_messages_container.create_item(document)
        except exceptions.CosmosResourceExistsError:
            validate(cosmos_messages_container.read_item(item=message_id, partition_key=conversation_id))

    saved = _save_message(
        conversation_id, 'user', message,
        metadata=metadata,
        message_id=message_id,
        persist=create_question,
    )
    if not saved:
        raise ConversationContextError('The user message could not be saved.')
    stored = cosmos_messages_container.read_item(item=saved, partition_key=conversation_id)
    saved_scope = message_source_scope(stored)
    _record_turn_sources(conversation, saved_scope, saved)
    return saved, validate(stored)['fingerprint'], saved_scope


def _sum_token_usage(*usages):
    total = {}
    for usage in usages:
        if not isinstance(usage, dict):
            continue
        for field in ('prompt_tokens', 'completion_tokens', 'total_tokens'):
            value = usage.get(field)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                total[field] = total.get(field, 0) + value
    return total


def _workflow_schedule_answer_fields(spec, validated, settings):
    """What an answered workflow schedule question adds to its answered record (from 1.0.179).

    Every such record is marked, so the planner never asks the schedule twice in a turn. An
    accepted answer also carries ``workflow_schedule``: ``{'target', 'value'}``, the trigger (or
    File Sync schedule) it makes, checked with the rules every proposed trigger meets. An answer
    that makes no real trigger is refused as a field error on the same card.
    """
    # Loaded only when a schedule question is answered.
    from functions_orchestration_workflow_schedule import (
        SCHEDULE_QUESTION_MARKER, SCHEDULE_SPEC_FIELD, WorkflowScheduleAnswerError, workflow_schedule_answer,
    )

    fields = {SCHEDULE_QUESTION_MARKER: True}
    if validated.get('action') != ELICITATION_ACTION_ACCEPT:
        return fields
    try:
        value = workflow_schedule_answer(spec, validated.get('content'), settings=settings)
    except WorkflowScheduleAnswerError as exc:
        raise ElicitationContextError(exc.message, field=exc.field, reason='workflow_schedule_invalid') from exc
    fields[SCHEDULE_SPEC_FIELD] = {'target': spec.get('target'), 'value': value}
    return fields


def _typed_choice_answer_fields(spec, validated):
    """What an answered typed choice question adds to its answered record (from 1.0.231).

    An accepted answer carries ``accepted_choices``: the typed values of the options the person
    chose and of those they did not, which the next plan is checked against. A value that is not
    one of the question's options is refused as a field error on the same card.
    """
    try:
        record = accepted_choices(spec, validated)
    except TypedChoiceAnswerError as exc:
        raise ElicitationContextError(exc.message, field=exc.field, reason='typed_choice_invalid') from exc
    return {ACCEPTED_CHOICES_FIELD: record} if record else {}


def _save_pending_elicitation(
    elicitation, turn_context, user_id, conversation_id, turn_id,
    *, submission=None, expected_pending=None,
):
    _validate_turn_memory_context(turn_context, user_id, conversation_id)
    question = {
        **elicitation,
        'turn_id': turn_id,
        'conversation_id': conversation_id,
    }
    if submission:
        outcome = prepare_elicitation_outcome(submission, 'elicitation', question, turn_context)
        complete_elicitation_submission(submission)
        return outcome
    pending = create_pending_elicitation(
        question, turn_context, user_id, conversation_id, turn_id,
        expected_pending=expected_pending,
    )
    if pending.get('status') == 'completed':
        return pending['submissions'][-1]['outcome']
    return {'kind': 'elicitation', 'document': pending['question']}


def _touch_conversation(conversation_id, user_id, title=None):
    """Move a conversation to the top of the list, and name it if it has no name yet."""


    try:
        item = cosmos_conversations_container.read_item(
            item=conversation_id, partition_key=conversation_id
        )
    except Exception:
        return None

    if item.get('user_id') != user_id or item.get('orchestration_deleted'):
        return None

    item['last_updated'] = _now_iso()
    if title and item.get('title') in (None, '', 'New Conversation'):
        item['title'] = _text(title, 80)

    try:
        cosmos_conversations_container.replace_item(
            item=conversation_id, body=item, etag=item['_etag'],
            match_condition=MatchConditions.IfNotModified,
        )
    except Exception as exc:
        log_event(f"[ORCHESTRATION] Could not touch a conversation: {exc}",
                  level=logging.WARNING)
    return item


def _run_response_removed(record):
    if record.get("chat_content_output_pending"):
        return True
    if not record.get("chat_content_checked_output") or not record.get("assistant_message_id"):
        return False
    try:
        message = cosmos_messages_container.read_item(
            item=record["assistant_message_id"], partition_key=record["conversation_id"],
        )
    except CosmosResourceNotFoundError:
        return True
    return reply_is_retracted(message)


def _hide_removed_step_summaries(steps):
    return [
        {**step, "summary": "Response details are unavailable during content review."}
        for step in steps or []
    ]


# The waits only the person can end: their answers to a form, or their action credentials.
_PERSON_WAIT_KINDS = frozenset({'user_input', 'action_credentials'})


def _run_waiting_on(record, row):
    """Who a waiting run waits on (from 1.0.82): ``person`` or ``work``; None when it is not waiting.

    A run waiting on the person shows their form; any other waiting run is still the server's
    work (a scheduled check, the next continuation), so the page shows it as working, with Stop.
    Read from the typed wait each waiting step records, as the continuation reads it.
    """
    if row.get('status') != 'waiting':
        return None
    for step in record.get('execution_steps') or ():
        if not isinstance(step, dict) or step.get('status') != 'waiting':
            continue
        wait = step.get('wait')
        if isinstance(wait, dict) and wait.get('kind') in _PERSON_WAIT_KINDS:
            return 'person'
    return 'work'


def _run_person_wait(record):
    """The typed wait of the run's first step waiting on the person (from 1.0.194)."""
    for step in record.get('execution_steps') or ():
        wait = step.get('wait') if isinstance(step, dict) and step.get('status') == 'waiting' else None
        if isinstance(wait, dict) and wait.get('kind') in _PERSON_WAIT_KINDS:
            return build_person_wait(
                wait['kind'], subject_type='orchestration_run', subject_id=record.get('id'),
                request_id=wait.get('request_id'), choices=form_choices(record, wait.get('request_id')),
            )
    return None


def _run_summary_row(record, *, include_artifacts=False):
    """Project a stored run down to what the drawer's map view actually reads.

    An allowlist rather than a blocklist, and deliberately so. The stored run holds the whole
    plan -- every step, with its inputs and its document lists -- alongside the ``seeds`` that
    constrained it, and the map view needs none of it: ``plan_summary`` already carries the
    intent, the step count and the capabilities. Returning the record as stored would put
    twenty-five full plans on the wire to draw twenty-five one-line rows, and would ship the
    request's internal seeding to the browser as a side effect of a listing. Anything a future
    field adds to the record therefore stays server-side until it is named here.
    Current output states are needed even on lean rows to recover pending file work.
    Callers never project a legacy run: listings omit it and by-id routes refuse it first.
    """
    record = record if isinstance(record, dict) else {}
    approval = record.get('approval') if isinstance(record.get('approval'), dict) else {}
    row = {
        'run_id': record.get('run_id') or record.get('id'),
        'conversation_id': record.get('conversation_id'),
        'turn_id': record.get('turn_id'),
        'turn_index': _coerce_int(record.get('turn_index')),
        'status': record.get('status'),
        'created_at': record.get('created_at'),
        'started_at': record.get('started_at'),
        'completed_at': record.get('completed_at'),
        'error': safe_failure(record['failure'])['message'] if record.get('failure') else (
            'This run did not complete.' if record.get('error') else None
        ),
        'user_message': _text(record.get('user_message'), 400),
        'user_message_id': record.get('user_message_id'),
        'assistant_message_id': record.get('assistant_message_id'),
        'plan_summary': record.get('plan_summary') or {},
        'capabilities_used': list(record.get('capabilities_used') or ()),
        'artifact_count': len(record.get('artifacts') or ()),
        'revision': _coerce_int(record.get('revision')),
        # Only the two approval fields the card reads. `approved_by` is a user id and has no
        # business being echoed back to a browser that already knows whose runs these are.
        'approval': {
            'mode': approval.get('mode'),
            'state': approval.get('state'),
        },
        **public_execution_fields(record),
    }
    waiting_on = _run_waiting_on(record, row)
    if waiting_on:
        row['waiting_on'] = waiting_on
        # The typed wait every reader reports, beside who it waits on (from 1.0.194).
        waiting = _run_person_wait(record) if waiting_on == 'person' else None
        if waiting:
            row['waiting'] = waiting
    removed = _run_response_removed(record)
    plan = record.get('plan')
    if removed:
        # Files rendered from a pending or removed reply stay private with it.
        row['outputs'] = []
        if include_artifacts:
            row['generated_artifacts'] = []
    elif isinstance(plan, dict) and not is_legacy_plan(plan):
        services = _orchestration_services(record['user_id'], record['conversation_id'])
        if include_artifacts:
            # One read of each file for both lists (from 0.261.549); see the service.
            row['outputs'], row['generated_artifacts'] = services.rendering.public_outputs_and_artifacts(
                record['id'],
            )
            row['artifact_count'] = len(row['generated_artifacts'])
        else:
            row['outputs'] = services.rendering.list_public_outputs(record['id'])
            row['artifact_count'] = sum(
                output['state'] == 'completed' and output.get('available') is True
                for output in row['outputs']
            )
    else:
        # A partly written record has no plan, so it has no files to show.
        row['outputs'] = []
        if include_artifacts:
            row['generated_artifacts'] = []
        row['artifact_count'] = 0
    if removed:
        if "execution_steps" in row:
            row["execution_steps"] = _hide_removed_step_summaries(row["execution_steps"])
        row["artifact_count"] = 0
        # A removed reply names no result, and the result route serves none.
        row.pop("completed_results", None)
    return row


def _run_detail_row(record):
    """One run in full, for opening a stored plan rather than listing it.

    The summary plus the plan itself, which is the only heavy field the client ever wants and
    only ever for one run at a time. Built on the same allowlist so that the listing and the
    detail cannot drift into disagreeing about what a run looks like.
    """
    record = record if isinstance(record, dict) else {}
    row = _run_summary_row(record, include_artifacts=True)
    row['plan'] = deepcopy(record['plan']) if isinstance(record.get('plan'), dict) else {}
    if row['plan']:
        if not isinstance(row['plan'].get('inputs'), dict):
            row['plan']['inputs'] = {}
        if isinstance(record.get('seeds'), dict):
            row['plan']['inputs']['required_capabilities'] = required_capability_ids(record['seeds'])
        else:
            row['plan']['inputs'].setdefault('required_capabilities', [])
        row['plan']['reasoning_adjustments'] = merge_reasoning_adjustments(
            row['plan'].get('reasoning_adjustments'), record.get('reasoning_adjustments'),
        )
    return row


def _validate_checkpoint_artifacts(artifacts, conversation_id, user_id):
    _authorize_context_conversation(conversation_id, user_id)
    for artifact in artifacts:
        artifact_id = artifact.get('artifact_message_id') if isinstance(artifact, dict) else None
        if not artifact_id:
            return False
        try:
            message = cosmos_messages_container.read_item(item=artifact_id, partition_key=conversation_id)
        except CosmosResourceNotFoundError:
            return False
        metadata = message.get('metadata') or {}
        if (
            message.get('conversation_id') != conversation_id or metadata.get('masked')
            or metadata.get('deleted') or message.get('deleted')
            or message.get('user_id', user_id) != user_id
        ):
            return False
        expires = artifact.get('expires_at') or metadata.get('expires_at')
        if expires:
            try:
                if datetime.fromisoformat(expires.replace('Z', '+00:00')) <= datetime.now(timezone.utc):
                    return False
            except (ValueError, TypeError):
                return False
    return True


def _checkpoint_artifact_versions(artifacts, conversation_id, user_id):
    if not _validate_checkpoint_artifacts(artifacts, conversation_id, user_id):
        raise CheckpointError('context_unavailable')
    return {
        artifact['artifact_message_id']: fingerprint(cosmos_messages_container.read_item(
            item=artifact['artifact_message_id'], partition_key=conversation_id,
        ))
        for artifact in artifacts
    }


def _current_workflow_planning(record, user_id, settings, conversation_id=None):
    """The turn's stored workflow planning context, with its privacy read again now.

    None when both workflow capabilities are off or the turn has no such context, so the run's
    capability context is exactly what it was before workflow proposals existed. A conversation
    that became shared since planning makes both workflow capabilities unavailable.
    """
    stored = record.get('workflow_planning')
    if not workflow_planning_configured(settings) or not isinstance(stored, dict):
        return None
    conversation = _authorize_context_conversation(conversation_id or record['conversation_id'], user_id)
    return refresh_workflow_planning_privacy(stored, conversation, user_id)


def _automatic_continuation(record, recovery, user_id, settings):
    """The server's decision on following a failed attempt without the user's sign-off."""
    if not reactive_loop_enabled(settings) or record.get('status') != PLAN_STATUS_FAILED:
        return None, 'disabled'
    parent = None
    if record.get('retry_of_run_id'):
        try:
            parent = get_orchestration_run(
                record['retry_of_run_id'], user_id,
                conversation_id=record.get('conversation_id'), strict=True,
            )
        except AzureError:
            # History that cannot be read is treated as a repeat: nothing continues by itself.
            parent = None
    decision, reason = automatic_continuation(record, recovery, settings, parent=parent)
    if decision is not None and _turn_calls_used(record, user_id, settings) >= turn_call_budget(settings):
        if answer_held(record):
            # The attempt holds a prepared answer. Delivering it makes no model call, so the
            # spent budget does not stop it; running the planner's plan that gathers again, or
            # asking the planner for another, would. The same plan again delivers it.
            return automatic_continuation(
                record, {
                    **recovery, 'can_revise_plan': False, 'revised_plan_ready': False,
                    'can_use_available_information': False,
                }, settings, parent=parent,
            )
        # The turn's budget of model calls is spent (from 0.261.514): no attempt follows.
        decision, reason = None, 'turn_call_budget'
    if decision is None and reason in HOLD_ENDING_REASONS:
        # The attempts after a hold ended without an answer: the held answer is the turn's, and
        # one more attempt delivers it from its saved check (from 1.0.223).
        delivery = held_answer_continuation(
            record, reason, _answer_holder(record, user_id, parent), settings,
        )
        if delivery is not None:
            return delivery, None
    return decision, reason


# How far back the lineage of a turn's attempts is read for the attempt that held its answer. A
# turn has at most ``MAX_ROUND_LIMIT`` rounds, each of a few attempts.
_HOLDER_LOOKBACK = 16


def _answer_holder(record, user_id, parent=None):
    """The nearest earlier attempt of this attempt's turn that holds an answer, or None (1.0.223).

    Read along ``retry_of_run_id``; every link must be the one its parent names as its next
    attempt, in the same turn. An attempt that delivered a held answer ends the search: its hold
    has already ended. Read only; history that cannot be read gives None, so nothing follows.
    """
    current = record
    candidate = parent
    for _step in range(_HOLDER_LOOKBACK):
        parent_id = current.get('retry_of_run_id') if isinstance(current, dict) else None
        if not parent_id or is_hold_delivery(current):
            return None
        if not isinstance(candidate, dict) or candidate.get('id') != parent_id:
            try:
                candidate = get_orchestration_run(
                    parent_id, user_id, conversation_id=record.get('conversation_id'), strict=True,
                )
            except AzureError:
                return None
        if (
            not isinstance(candidate, dict) or candidate.get('id') != parent_id
            or candidate.get('latest_attempt_run_id') != current.get('id')
            or candidate.get('turn_id') != record.get('turn_id') or is_hold_delivery(candidate)
        ):
            return None
        if answer_held(candidate):
            return candidate
        current, candidate = candidate, None
    return None


def _turn_calls_used(record, user_id, settings):
    """How many model calls this run's turn has made, from its saved ledger. Read only.

    Asked by every reader of a failed run, so nothing is created or written here. A turn
    with no saved ledger, or one that cannot be read, has used none that this can count.
    """
    if not turn_ledger_enabled(settings) or not record.get('conversation_id') or not record.get('turn_id'):
        return 0
    try:
        ledger = read_turn_ledger(
            cosmos_orchestration_runs_container, record['conversation_id'], user_id, record['turn_id'],
        )
    except Exception:
        return 0
    return sum(1 for entry in (ledger or {}).get('entries') or () if entry.get('kind') == 'call')


def _turn_continuation(record, decision, user_id, settings):
    """What a failed attempt's reader is told when its turn goes on past it, or ``None``.

    The turn goes on when another attempt of it has started after this one, or when the
    server has decided to start one. A later attempt that was prepared and never started is
    waiting for the person, so it does not count.
    """
    if not one_turn_enabled(settings) or not isinstance(record, dict) or record.get('status') != PLAN_STATUS_FAILED:
        return None
    latest = record.get('latest_attempt_run_id')
    if isinstance(latest, str) and latest and latest != record.get('id'):
        try:
            successor = get_orchestration_run(
                latest, user_id, conversation_id=record.get('conversation_id'), strict=True,
            )
        except AzureError:
            return None
        if (
            isinstance(successor, dict) and successor.get('retry_of_run_id') == record.get('id')
            and (successor.get('started_at') or _server_start_pending(successor))
        ):
            return {'run_id': latest}
        return None
    if decision is not None and not record.get('server_continuation_ended_at'):
        # A decision the server has since given up on is not a turn that goes on (0.261.554).
        return {'round': decision['round'], 'round_limit': decision['round_limit']}
    return None


# How long the server may take to start an attempt it has prepared, or to prepare one it has
# decided on, before readers stop counting the turn as going on. It only bounds a worker
# that died in between; the attempt itself is not stopped by it.
_SERVER_START_GRACE_SECONDS = 600


def _within_start_grace(timestamp):
    try:
        moment = datetime.fromisoformat(str(timestamp))
    except (TypeError, ValueError):
        return False
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return 0 <= (datetime.now(timezone.utc) - moment).total_seconds() <= _SERVER_START_GRACE_SECONDS


def _server_start_pending(record):
    """Whether this attempt was prepared by the server and is about to be started by it."""
    return (
        isinstance(record, dict) and record.get('server_continuation') is True
        and not record.get('started_at') and not record.get('completed_at')
        and not record.get('cancellation_requested_at')
        and _within_start_grace(record.get('created_at'))
    )


def _turn_in_progress(conversation_id, user_id, settings, turn_id):
    """The server code for why another turn of this conversation is still being worked on, or None.

    One turn at a time (from 0.261.514). A turn is being worked on while an attempt of it
    runs, while the server has prepared its next attempt and not yet started it, and while
    the server has decided to follow a failed attempt and not yet prepared the next. A turn
    planned alongside it read a conversation that was about to change, and was refused at
    the end of its planning or ran beside the attempt. Anything this cannot read is not a
    reason to refuse a request.
    """
    if not one_turn_enabled(settings) or not conversation_id:
        return None
    try:
        runs = list_conversation_runs(conversation_id, user_id, limit=6)
    except Exception:
        return None
    for run in reversed(runs or []):
        if not isinstance(run, dict) or run.get('turn_id') == turn_id or _is_workflow_replay_run(run):
            continue
        try:
            if run.get('status') == PLAN_STATUS_RUNNING:
                if recovery_projection(run).get('reason_code') == 'execution_live':
                    return 'attempt_running'
            elif _server_start_pending(run):
                return 'attempt_prepared'
            elif (
                run.get('status') == PLAN_STATUS_FAILED and not run.get('latest_attempt_run_id')
                and not run.get('server_continuation_ended_at')
                and _within_start_grace(run.get('completed_at'))
                and _automatic_continuation(run, recovery_projection(run), user_id, settings)[0] is not None
            ):
                return 'attempt_decided'
        except Exception:
            continue
    return None


_TERMINAL_RELEASE_CHECKS = 6
_TERMINAL_RELEASE_PAUSE_SECONDS = 0.25


def _with_turn_continuation(frames, run_id, conversation_id, user_id, settings):
    """Say on a failed attempt's last frame that its turn goes on, when the server will go on.

    Called once the attempt is closed and before its last frames are sent. The decision is
    the one the server acts on a moment later, so a page is never told a turn goes on when
    the server would not go on. Any other run's frames are returned as they are.
    """
    if not one_turn_enabled(settings) or not frames:
        return frames
    last = frames[-1]
    if not isinstance(last, str) or not last.startswith('data:'):
        return frames
    payload = json.loads(last.partition('data:')[2].strip())
    if type(payload) is not dict or payload.get('done') is not True or payload.get('status') != PLAN_STATUS_FAILED:
        return frames
    authorize = lambda: _authorize_context_conversation(conversation_id, user_id)
    record, recovery = None, {}
    for _check in range(_TERMINAL_RELEASE_CHECKS):
        record = get_orchestration_run(run_id, user_id, conversation_id=conversation_id, strict=True)
        if not record or record.get('status') != PLAN_STATUS_FAILED:
            return frames
        record = reconcile_for_reading(record, authorize)
        recovery = recovery_projection(record)
        if recovery.get('reason_code') != 'execution_live':
            break
        # The attempt is released just after its outcome is saved.
        time.sleep(_TERMINAL_RELEASE_PAUSE_SECONDS)
    decision, _reason = _automatic_continuation(record, recovery, user_id, settings)
    continuation = _turn_continuation(record, decision, user_id, settings)
    if continuation is None:
        return frames
    return [*frames[:-1], serialize_sse({**payload, 'turn_continues': continuation})]


def _finding_has_detail(row, finding):
    """Whether the planner is given something to act on for a failed step (from 1.0.222).

    Its observation, or a finding with its detail. Before, only the observation was counted, so
    the turn's ``finding_without_detail_count`` counted a finding whose detail the planner had.
    """
    if isinstance(row, dict) and isinstance(row.get('observation'), dict) and row['observation']:
        return True
    return isinstance(finding, dict) and isinstance(finding.get('detail'), dict) and bool(finding['detail'])


def _step_findings(record, steps, turn_ledger, authorize):
    """What the author of each failed step was last told, by step ID.

    The code and rule are the turn ledger's. For a calculation the finding itself is read
    from the step's own authoring record. A finding that cannot be read is left out.
    """
    try:
        told = turn_ledger.entries(kind='finding', run_id=record.get('id'))
    except Exception:
        told = []
    findings = {}
    for row in steps or ():
        if not isinstance(row, dict) or row.get('status') != 'failed' or not isinstance(row.get('step_id'), str):
            continue
        observation = row.get('observation') if isinstance(row.get('observation'), dict) else {}
        if observation.get('code') == AUTHOR_STATEMENT_STANDS:
            # The step ended on its author's own statement, which is its observation (from
            # 1.0.222). The statement was not a finding its author was given, so no finding is
            # shown for it. Before, the planner read the statement as the detail of the last
            # finding the author had been given, under that finding's code (TRE-15 t1, run 24).
            finding = {}
        else:
            last = next((entry for entry in reversed(told) if entry.get('step_id') == row['step_id']), None) or {}
            finding = {name: last[name] for name in ('author', 'code', 'rule') if isinstance(last.get(name), str)}
            authoring = _calculation_authoring_row(record, row, authorize)
            if isinstance(authoring, dict) and isinstance(authoring.get('last_finding'), dict):
                finding['detail'] = authoring['last_finding']
        refusal = (row.get('failure') or {}).get('render_refusal')
        if isinstance(refusal, dict) and isinstance(refusal.get('rule'), str):
            # A file refused for the content it was given (from 1.0.2). The rule is the
            # renderer's; the step that wrote the content is the one the planner changes.
            finding = {
                **finding, 'author': 'content', 'code': RENDER_CONTENT_REFUSED,
                'rule': refusal['rule'],
                'detail': {
                    'the_file_was_refused_for_the_content_it_was_given': deepcopy(refusal),
                    'content_written_by_steps': refused_content_producers(record.get('plan'), row['step_id']),
                },
            }
        repeated = repeated_correction_finding(row)
        if repeated is not None:
            # The answer's check returned a finding its correction was already given, so the
            # attempt is not checked again; the planner is given what the check found (from
            # 1.0.89). The requirements and the check's reasons, as the run saved them.
            finding = {**finding, **repeated}
        if finding:
            findings[row['step_id']] = finding
    return findings


# The parts of a revision's build before the planner is called, as its log names them
# (from 1.0.165): run 21's builds took 8 to 20 seconds and its telemetry could not divide them.
_BUILD_PHASES = ('inputs', 'plan_inputs', 'memory', 'sources', 'catalogs', 'planner_context')


def _inputs_started(phases):
    """Mark when a revision's build starts gathering its inputs (``inputs`` in its log).

    Passed as the build's first keyword argument, so the mark is set before the inputs that
    follow it are read; the build measures ``inputs`` up to its own start.
    """
    phases['started'] = time.monotonic()
    return phases


def _build_phase_fields(phases):
    """The build's durations for a log record, in whole milliseconds; a part not reached is None."""
    return {
        f'build_{name}_ms': int(phases[name] * 1000) if isinstance(phases.get(name), float) else None
        for name in _BUILD_PHASES
    }


@_confirming_conversation_reads
def _revise_failed_plan(record, decision, user_id, settings, turn_ledger):
    """Ask the planner for the plan that follows this failed attempt, and save its answer.

    The planner is given how every step of the attempt ended. Its plan goes through the
    same planning call, checks and bounded correction as a first plan, and through the
    check every successor plan passes. An accepted plan is saved on the failed attempt,
    which is what makes it the plan the next attempt runs; anything else is saved as not
    accepted, so the planner is asked once per attempt and no reader counts the turn as
    going on. Returns whether a plan was accepted. Never raises.

    An attempt that holds an answer stating a gap is not asked about here: the planner decided
    about that gap while the answer step waited (``_decide_gap``; from 1.0.145). From 1.0.96 until
    1.0.145 it was asked here once the attempt had ended, and a plan that did not gather again
    was refused (``PlanRevision.require_gather``).
    """
    run_id, conversation_id = record['id'], record['conversation_id']
    authorize = lambda: _authorize_context_conversation(conversation_id, user_id)
    correlation = workflow_log_context(
        run_id=run_id, conversation_id=conversation_id, turn_id=record.get('turn_id'),
    )
    started = time.monotonic()
    phases = {}
    plan, successor, code, rule, error_type = None, None, None, None, None
    try:
        steps, kept = revision_basis(record)
        findings = _step_findings(record, steps, turn_ledger, authorize)
        successor = PlanRevision(
            record, steps, kept, findings=findings,
            round_number=decision['round'], round_limit=decision['round_limit'],
            reusable=lambda candidate: successor_reused_step_ids(record, candidate),
            earlier=_earlier_attempts(record, user_id, decision['round_limit']),
        )
        # What the planner is told before it revises: how the attempt ended. Counts only.
        turn_ledger.append(
            'plan', 'planner', 'observation', run_id=run_id, code=ATTEMPT_OUTCOME_OBSERVATION,
            count=successor.failed_step_count(), attempt=record.get('attempt_index') or 1,
        )
        # Each failed step's failure is a finding its plan's author is given now (from 1.0.189),
        # so the turn's summary no longer counts it as a failure nobody was told of.
        for row in steps or ():
            failure = row.get('failure') if isinstance(row, dict) and isinstance(row.get('failure'), dict) else {}
            if row.get('status') == 'failed' and failure.get('code') not in (None, 'dependency_unavailable'):
                turn_ledger.append(
                    'step', 'planner', 'finding', run_id=run_id, step_id=row.get('step_id'),
                    capability_id=row.get('capability_id'), code=failure['code'], outcome=FINDING_ASKED_AGAIN,
                    detail=_finding_has_detail(row, findings.get(row.get('step_id'))),
                )
        outcome = build_plan_edit_outcome(
            record, {'action': 'revise'}, user_id, settings, phase_seconds=_inputs_started(phases),
            identity=_request_identity(user_id, seeded_agent=(record.get('seeds') or {}).get('agent')),
            conversation_context=_conversation_context_for_run(record, user_id, settings),
            conversation=authorize(), ledger=_load_ledger(conversation_id, user_id, settings),
            successor=successor, turn_ledger=turn_ledger,
            result_alias_facts=_result_alias_facts(conversation_id, user_id),
            person_messages=_messages_the_person_typed(conversation_id, user_id),
            **_plan_result_options(record, user_id, settings),
        )
        plan = successor.check(outcome['document'])
        update_orchestration_run(
            run_id, user_id, {'plan_revision': accepted_plan_revision(plan, wider=successor.wider)},
            conversation_id=conversation_id,
        )
        saved = get_orchestration_run(run_id, user_id, conversation_id=conversation_id, strict=True)
        if recovery_projection(reconcile_for_reading(saved, authorize)).get('revised_plan_ready') is not True:
            # Saved, and not the plan the next attempt may run: preparing it would be refused.
            plan, code = None, 'revision_not_preparable'
    except Exception as exc:
        # Asking for another plan is the server's own attempt to go on. Whatever stops it,
        # the failed attempt stays exactly as it was, with its own retry controls.
        plan = None
        code = getattr(exc, 'code', None) if isinstance(getattr(exc, 'code', None), str) else 'revision_failed'
        rule = getattr(exc, 'rule', None) if isinstance(getattr(exc, 'rule', None), str) else None
        error_type = type(exc).__name__
    if plan is None:
        try:
            update_orchestration_run(
                run_id, user_id, {'plan_revision': refused_plan_revision(code, rule)},
                conversation_id=conversation_id,
            )
        except Exception as exc:
            error_type = error_type or type(exc).__name__
    kept_count = len(successor.kept) if successor is not None else 0
    log_event(
        '[ORCHESTRATION_RUNS] The planner was asked to revise a failed attempt\'s plan.',
        level=logging.INFO if plan is not None else logging.WARNING, extra={
            **correlation, 'stage': 'plan_revision',
            'revision_outcome': 'accepted' if plan is not None else 'not_accepted',
            'validation_code': code, 'validation_rule': rule, 'error_type': error_type,
            'attempt_index': record.get('attempt_index') or 1,
            'round': decision['round'], 'round_limit': decision['round_limit'],
            'failed_step_count': successor.failed_step_count() if successor is not None else None,
            'kept_step_count': kept_count,
            'new_step_count': (
                sum(1 for step in plan['steps'] if step.get('step_id') not in successor.kept)
                if plan is not None else None
            ),
            'not_delivered_count': len(plan.get('not_delivered') or ()) if plan is not None else None,
            # A plan that adds to the approved one waits for the person's approval.
            'needs_approval': bool(getattr(successor, 'wider', None)) if plan is not None else None,
            'added_capability_count': len((getattr(successor, 'wider', None) or {}).get('capabilities') or ())
            if plan is not None else None,
            'added_source_count': len((getattr(successor, 'wider', None) or {}).get('sources') or ())
            if plan is not None else None,
            'duration_ms': int((time.monotonic() - started) * 1000), **_build_phase_fields(phases),
        },
    )
    turn_ledger.append(
        'attempt', 'planner', 'recovery', run_id=run_id, recovery=decision['recovery'],
        outcome='accepted' if plan is not None else 'not_accepted',
        **({'code': code} if code else {}), **({'rule': rule} if rule else {}),
        round=decision['round'], round_limit=decision['round_limit'],
    )
    return plan is not None


def _earlier_attempts(record, user_id, round_limit):
    """The turn's attempts before ``record``, oldest first, as ``(plan, step rows)`` (from 1.0.221).

    Read by following each attempt to the one it followed, no further back than the turn's
    rounds. What the repeat rule counts with the failed attempt's own steps. An attempt that
    cannot be read, or whose steps cannot be trusted, ends the history there: the rule then
    counts fewer failures, never more.
    """
    earlier = []
    parent_id = record.get('retry_of_run_id')
    seen = {record.get('id')}
    limit = max(0, int(round_limit or 0)) + 1
    while isinstance(parent_id, str) and parent_id and parent_id not in seen and len(earlier) < limit:
        seen.add(parent_id)
        try:
            parent = get_orchestration_run(
                parent_id, user_id, conversation_id=record.get('conversation_id'), strict=True,
            )
            if not isinstance(parent, dict) or parent.get('turn_id') != record.get('turn_id'):
                break
            rows, _kept = revision_basis(parent)
        except Exception:
            break
        earlier.append((parent.get('plan'), rows))
        parent_id = parent.get('retry_of_run_id')
    return list(reversed(earlier))


def _follow_attempt(execution, *, run_id, conversation_id, user_id, settings, followed):
    """Mark whether the server follows this attempt when it ends, and give it the gap decision.

    An answer step of an attempt the server follows may hold an answer that states a gap in
    what was gathered (from 0.261.555). From 1.0.145 the planner decides about such a gap while
    the answer step waits (``_decide_gap``), called by the attempt (``context.gap_decider``) in a
    copy of this request's context when there is one: the planner's request reads the person's
    signed-in session, and the attempt runs on its own worker.

    From 1.0.190 the attempt is also given the server's decision on following it
    (``continuation_decider``), so the reply it saves if it fails says who acts next
    (``turn_disposition``). It is the decision ``_continue_failed_run`` applies once the attempt
    is released; an attempt nothing follows is given none.
    """
    execution.context.failure_followed = followed
    if not followed:
        execution.context.gap_decider = None
        execution.continuation_decider = None
        return
    context = execution.context
    execution.continuation_decider = (
        lambda record, recovery: _automatic_continuation(record, recovery, user_id, settings)[0]
    )

    def decide(request_facts):
        return _decide_gap(run_id, conversation_id, user_id, settings, context, request_facts)

    context.gap_decider = copy_current_request_context(decide) if has_request_context() else decide


@_confirming_conversation_reads
def _decide_gap(run_id, conversation_id, user_id, settings, context, facts):
    """The planner's decision about the gaps a held answer states (from 1.0.145; functions_gap_loop).

    Asked by the answer step of the attempt that would hold the answer, while it waits. The
    planner is given, as the revision of a failed attempt is, how every step of the attempt
    ended and what each completed step returned (``PlanRevision``), with the gaps (``gap``)
    and the two replies it may give:

    - a plan whose new steps gather again. It goes through the same planning call, checks and
      bounded correction as every revision, and a plan that gathers nothing new is a finding
      the planner is given back within that allowance (``no_new_gather_step``). An accepted
      plan is saved on the attempt as the plan the next attempt runs, with the round of the
      loop it begins (``gap_round_facts``): ``gather``. A plan that adds a capability or a
      source waits for the person's approval, as every such revision does;
    - ``cannot_be_filled`` with its reason: the answer is delivered now.

    Anything else delivers the answer now with what stopped the question: ``no_plan_accepted``
    when the planner gave no plan the server accepts, ``turn_call_budget`` when the turn's
    model calls are spent, ``decision_unavailable`` when the planner could not be asked. Never
    raises. ``facts`` are the answer step's: ``step_id``, ``gaps``, ``gathered``, ``round``,
    ``earlier``, the round this attempt runs, and ``anchors``, what each gap that is a claim item
    covers, which the round saves (``functions_gap_loop.gap_anchors``). From 1.0.253 they are also
    ``closure``, what became of that round's gaps, and ``statements``, how many statements of what
    was not found each step's result shows: the planner is given the turn's earlier rounds made
    from them (``turn_rounds``), and the round it begins carries those rounds on.

    Before 1.0.145 the planner was asked only after the attempt ended, only when the server had
    found a selected document or a web capability the attempt had not used, and its plan was
    refused when it did not gather with one of them. In run 21 three held answers were refused
    that way and delivered 96 to 275 seconds later, and one that a second web search could have
    filled was not held.
    """
    correlation = workflow_log_context(
        run_id=run_id, conversation_id=conversation_id, turn_id=getattr(context, 'turn_id', None),
    )
    authorize = lambda: _authorize_context_conversation(conversation_id, user_id)
    turn_ledger = ledger_of(context)
    gaps = facts.get('gaps') if isinstance(facts.get('gaps'), list) else []
    gathered = facts.get('gathered') if isinstance(facts.get('gathered'), dict) else {}
    round_number = facts.get('round') if type(facts.get('round')) is int and facts['round'] > 0 else 1
    statements = facts.get('statements') if isinstance(facts.get('statements'), dict) else None
    rounds = turn_rounds(facts.get('earlier'), gathered, facts.get('closure'), statements)
    limit = round_limit(settings)
    started = time.monotonic()
    phases = {}
    successor, error_type = None, None
    if turn_ledger.calls() >= turn_call_budget(settings):
        decision = gap_decision(GAP_TURN_CALL_BUDGET)
    else:
        try:
            record = get_orchestration_run(run_id, user_id, conversation_id=conversation_id, strict=True)
            steps, kept = revision_basis(record)
            successor = PlanRevision(
                record, steps, kept, findings=_step_findings(record, steps, turn_ledger, authorize),
                round_number=round_number, round_limit=limit,
                reusable=lambda candidate: successor_reused_step_ids(record, candidate),
                gap={
                    'step_id': facts.get('step_id'), 'gaps': gaps, 'gathered': gathered,
                    **({'rounds': rounds} if rounds else {}),
                },
            )
            # What the planner is told before it decides: how many gaps the answer states.
            turn_ledger.append(
                'plan', 'planner', 'observation', run_id=run_id, code=ANSWER_STATES_GAP_CODE,
                count=len(gaps), round=round_number, round_limit=limit,
            )
            outcome = build_plan_edit_outcome(
                record, {'action': 'revise'}, user_id, settings, phase_seconds=_inputs_started(phases),
                identity=_request_identity(user_id, seeded_agent=(record.get('seeds') or {}).get('agent')),
                conversation_context=_conversation_context_for_run(record, user_id, settings),
                conversation=authorize(), ledger=_load_ledger(conversation_id, user_id, settings),
                successor=successor, turn_ledger=turn_ledger,
                result_alias_facts=_result_alias_facts(conversation_id, user_id),
                person_messages=_messages_the_person_typed(conversation_id, user_id),
                **_plan_result_options(record, user_id, settings),
            )
            if outcome.get('kind') == GAP_CANNOT_BE_FILLED:
                decision = gap_decision(GAP_CANNOT_BE_FILLED, reason=outcome.get('reason'))
            else:
                plan = successor.check(outcome['document'])
                update_orchestration_run(
                    run_id, user_id, {'plan_revision': accepted_plan_revision(
                        plan, wider=successor.wider, gap=gap_round_facts(
                            round_number, successor.new_gather, gaps, gathered, earlier=facts.get('earlier'),
                            anchors=facts.get('anchors'), rounds=rounds, statements=statements,
                            # The answer step whose answer the round revises (gap round speed).
                            held_step_id=facts.get('step_id'),
                        ),
                    )},
                    conversation_id=conversation_id,
                )
                decision = gap_decision(
                    GAP_GATHER, gather_step_ids=list(successor.new_gather or ()),
                    needs_approval=True if successor.wider else None,
                )
        except (PlanRevisionError, PlannerError, PlanValidationError) as exc:
            # The planner gave no plan the server accepts, within its correction allowance.
            error_type = type(exc).__name__
            decision = gap_decision(
                GAP_NO_PLAN_ACCEPTED,
                code=exc.code if isinstance(getattr(exc, 'code', None), str) else None,
                rule=exc.rule if isinstance(getattr(exc, 'rule', None), str) else None,
            )
        except Exception as exc:
            error_type = type(exc).__name__
            decision = gap_decision(GAP_DECISION_UNAVAILABLE)
    log_event(
        '[ORCHESTRATION_RUNS] The planner decided about a gap the answer states.',
        level=logging.INFO if error_type is None else logging.WARNING, extra={
            **correlation, 'stage': 'gap_loop', 'gap_outcome': decision['outcome'],
            'gap_reason': decision.get('reason'), 'validation_code': decision.get('code'),
            'validation_rule': decision.get('rule'), 'error_type': error_type,
            'attempt_index': getattr(context, 'attempt_index', None),
            'round': round_number, 'round_limit': limit, 'information_gap_count': len(gaps),
            # What the planner was given of the gaps and the rounds before (from 1.0.253).
            'earlier_round_count': len(rounds), 'gap_statement_count': len(gap_statements(gaps)),
            'gap_statement_not_attributed_count': (statements or {}).get(NOT_ATTRIBUTED, 0),
            'gathered_step_count': len(gathered),
            'gathered_source_count': sum(
                item.get('sources') for item in gathered.values()
                if isinstance(item, dict) and type(item.get('sources')) is int
            ),
            'kept_step_count': len(successor.kept) if successor is not None else None,
            'gather_step_count': len(decision.get('gather_step_ids') or ()) if decision['outcome'] == GAP_GATHER else None,
            'needs_approval': decision.get('needs_approval') is True,
            'duration_ms': int((time.monotonic() - started) * 1000), **_build_phase_fields(phases),
        },
    )
    turn_ledger.append(
        'answer', 'planner', 'recovery', run_id=run_id, step_id=facts.get('step_id'),
        outcome=decision['outcome'],
        **({'rule': decision['reason']} if isinstance(decision.get('reason'), str) else {}),
        **({'code': decision['code']} if isinstance(decision.get('code'), str) else {}),
        round=round_number, round_limit=limit,
    )
    return decision


# The refusals of execution admission that the same attempt meets every time it is run, by
# ``(code, reason_code)``: the attempt's saved context (its plan, request, settings, model or
# catalogs) no longer matches the attempt it continues, which only a new plan resolves. A
# refusal that can pass later, such as storage that could not be read, is not one (1.0.61).
ADMISSION_REFUSALS_THAT_END_AN_ATTEMPT = frozenset({('recovery_unavailable', 'recovery_changed')})


def _release_server_continuation(record, user_id, conversation_id, refusal_code, reason_code=None):
    """Hand an attempt the server prepared and could not start back to the person.

    It becomes what a prepared retry always was: saved, not started, and theirs to start.
    The mark that the server is about to start it is taken off, so no reader counts the turn
    as going on through it, and so is the server's approval of it (from 1.0.50): it waits for
    the person's. Only an attempt that has not started changes. A failure here changes nothing
    else: the mark lapses by itself after the start grace, and a person who runs the attempt
    is recorded as its approver.

    An attempt admission refused because its saved context changed is never handed back:
    running it would be refused again, so it ends as a failed attempt (from 1.0.61).
    """
    if not isinstance(record, dict) or record.get('started_at') or not record.get('id'):
        return
    # Admission refused the attempt because its saved context no longer matches it. Running
    # it again is refused the same way, so it ends instead of waiting for a person (1.0.61).
    closes = (refusal_code, reason_code) in ADMISSION_REFUSALS_THAT_END_AN_ATTEMPT
    try:
        outcome = (close_server_continuation if closes else hand_back_server_continuation)(
            record['id'], user_id, conversation_id,
            authorize=lambda: _authorize_context_conversation(conversation_id, user_id),
        )
    except Exception as exc:
        outcome = type(exc).__name__
    log_event(
        '[ORCHESTRATION_RUNS] An attempt the server could not start was ended.' if closes else
        '[ORCHESTRATION_RUNS] An attempt the server could not start was left for the person.',
        level=logging.WARNING, extra={
            **workflow_log_context(
                run_id=record['id'], conversation_id=conversation_id, turn_id=record.get('turn_id'),
            ),
            'stage': 'automatic_continuation',
            'validation_code': refusal_code if isinstance(refusal_code, str) else None,
            'validation_rule': reason_code if isinstance(reason_code, str) else None,
            'release_outcome': outcome,
        },
    )


def _restated_reply(content, old_closing, new_closing):
    """The reply with its closing paragraph replaced, or None when it does not end with it."""
    if not isinstance(content, str):
        return None
    if old_closing:
        if not content.endswith('\n\n' + old_closing):
            return None
        content = content[:-(len(old_closing) + 2)]
    return content + ('\n\n' + new_closing if new_closing else '')


def _settle_attempt_reply(conversation_id, run_id, user_id, disposition, recovery=None, successor_run_id=None):
    """Record on a failed attempt's saved message who acts next, and the attempt that followed it.

    Every reader hides a replaced attempt (``superseded_by_run_id``). Without this mark a reader
    could do so only once the next attempt had a message of its own, so a page loaded in between
    showed the failure beside a turn that was still running.

    From 1.0.190 the message also says who acts next after the attempt (``turn_disposition``),
    first saved when the attempt was closed. When that has changed, the reply's closing, written
    from it, is written again from the new value (``failed_reply_closing``), and the run's own
    copy of the reply and the shared conversation's copy follow. A reply that does not end with
    the closing it was saved with (an administrator retracted it, or its output check replaced
    it) keeps its text and the change is logged. A message saved without the fact (before
    1.0.190) gets the mark only. Returns whether the message holds both facts.
    """
    message_id = orchestration_answer_message_id(run_id)
    for _try in range(4):
        try:
            message = cosmos_messages_container.read_item(item=message_id, partition_key=conversation_id)
        except exceptions.CosmosResourceNotFoundError:
            return False
        metadata = message.get('metadata') if isinstance(message.get('metadata'), dict) else {}
        orchestration = metadata.get('orchestration') if isinstance(metadata.get('orchestration'), dict) else {}
        if message.get('role') != 'assistant' or orchestration.get('run_id') != run_id:
            return False
        saved = orchestration.get('turn_disposition')
        settled = {
            **({'superseded_by_run_id': successor_run_id} if successor_run_id else {}),
            **({'turn_disposition': disposition} if saved in TURN_DISPOSITIONS else {}),
        }
        if all(orchestration.get(name) == value for name, value in settled.items()):
            return True
        body = {key: value for key, value in message.items() if not str(key).startswith('_')}
        changed = saved in TURN_DISPOSITIONS and saved != disposition
        restated = None
        if changed:
            failures = orchestration.get('failures')
            restated = _restated_reply(
                message.get('content'),
                failed_reply_closing(failures, saved, orchestration.get('recovery')),
                failed_reply_closing(failures, disposition, recovery),
            )
            if restated is None:
                log_event(
                    '[ORCHESTRATION_RUNS] A failed attempt\'s reply was kept as saved; who acts next changed.',
                    level=logging.WARNING, extra={
                        **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                        'stage': 'turn_disposition', 'saved_disposition': saved, 'disposition': disposition,
                    },
                )
            else:
                body['content'] = restated
        body['metadata'] = {**metadata, 'orchestration': {**orchestration, **settled}}
        try:
            cosmos_messages_container.replace_item(
                item=message_id, body=body, etag=message.get('_etag'),
                match_condition=MatchConditions.IfNotModified,
            )
        except exceptions.CosmosAccessConditionFailedError:
            continue
        if changed:
            _restate_reply_copies(
                conversation_id, run_id, user_id, body if restated is not None else None, disposition,
            )
        return True
    return False


def _restate_reply_copies(conversation_id, run_id, user_id, message, disposition):
    """Bring the run's fact and copy of a restated reply, and a shared conversation's copy, up to date.

    ``message`` is the reply as now saved, or None when its text was kept. Each copy is written
    after the message, so a reader that sees the run change sees the message as it now stands.
    A copy that cannot be written is logged; the message keeps what it holds.
    """
    try:
        update_orchestration_run(
            run_id, user_id, {
                'turn_disposition': disposition, **({'message': message['content']} if message else {}),
            },
            conversation_id=conversation_id,
        )
    except Exception as exc:
        log_event(
            '[ORCHESTRATION_RUNS] A restated reply could not be saved on its run.',
            level=logging.WARNING, extra={
                **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                'stage': 'turn_disposition', 'error_type': type(exc).__name__,
            },
        )
    if not message:
        return
    try:
        conversation = cosmos_conversations_container.read_item(
            item=conversation_id, partition_key=conversation_id,
        )
        if is_orchestration_backing(conversation):
            mirror_orchestration_answer(conversation, message, owner_user_id=user_id)
    except Exception as exc:
        log_mirror_failure('turn_disposition', exc)


_CONTINUATION_RELEASE_CHECKS = 10
# How often the server prepares the next attempt again when the failed one was written meanwhile.
_PREPARE_NEXT_TRIES = 3
_PREPARE_NEXT_PAUSE_SECONDS = 1.0
_CONTINUATION_RELEASE_PAUSE_SECONDS = 1.0
# How long the request's worker waits between tries to continue its own paused run. The pause
# grows with each try so pending work that takes long is not asked about every few seconds.
_SESSION_CONTINUATION_PAUSE_SECONDS = 5.0
_SESSION_CONTINUATION_MAX_PAUSE_SECONDS = 30.0


def _session_continuation_due(record):
    """Whether this paused run is one the signed-in request, not the scheduler, continues."""
    if (
        not isinstance(record, dict) or record.get('status') != PLAN_STATUS_WAITING
        or record.get('continuation_requires_session') is not True
        or record.get('cancellation_requested_at')
    ):
        return False
    if any(
        row.get('status') == 'waiting' and (row.get('wait') or {}).get('kind') in ('action_credentials', 'user_input')
        for row in record.get('execution_steps') or [] if isinstance(row, dict)
    ) and not form_waits_over(record):
        # The user's answer continues that wait, through its own signed-in request. The server's
        # own form that is over has none to come, so the page completes the run (from 1.0.268).
        return False
    try:
        deadline = execution_deadline(record)
    except (TypeError, ValueError):
        return False
    # Past its deadline the scheduler closes it as timed out; nothing is continued here.
    return deadline.tzinfo is not None and deadline > datetime.now(timezone.utc)


# The request that started a paused run tries to continue it at least every
# _SESSION_CONTINUATION_MAX_PAUSE_SECONDS, and every try writes the run. A paused run nothing
# has written for twice that has lost that worker: a restart, a deploy or a scale event.
_PAGE_CONTINUATION_QUIET_SECONDS = 2 * _SESSION_CONTINUATION_MAX_PAUSE_SECONDS


def _page_continuation_due(record, *, now=None):
    """Whether the run's own page continues this paused run with its session (from 1.0.19).

    True only for a run the signed-in request continues (``_session_continuation_due``) that
    nothing holds now (no live lease) and that nothing has written for longer than its request
    would pause. Before, such a run was continued only by the worker of the request that
    started it; if that worker was lost, the run was closed at its deadline (item 28). The
    scheduler, which has no session, still never continues it (item 83).
    """
    if not _session_continuation_due(record):
        return False
    now = now or datetime.now(timezone.utc)
    lease = record.get('execution_lease')
    if isinstance(lease, dict) and lease.get('token'):
        try:
            expires_at = datetime.fromisoformat(lease['expires_at'])
        except (KeyError, TypeError, ValueError):
            return False
        if expires_at.tzinfo is None or expires_at > now:
            return False
    try:
        written_at = datetime.fromisoformat(record.get('updated_at'))
    except (TypeError, ValueError):
        return False
    if written_at.tzinfo is None:
        return False
    return (now - written_at).total_seconds() > _PAGE_CONTINUATION_QUIET_SECONDS


def _seconds_between(later, earlier):
    """Whole seconds from ``earlier`` to ``later`` (times or ISO texts), never negative; None if unreadable."""
    try:
        later = later if isinstance(later, datetime) else datetime.fromisoformat(later)
        earlier = earlier if isinstance(earlier, datetime) else datetime.fromisoformat(earlier)
        return max(0, int((later - earlier).total_seconds()))
    except (TypeError, ValueError):
        return None


def _continue_waiting_run(run_id, conversation_id, user_id):
    """Continue a paused run whose results need this request's signed-in session.

    Called on the run's own worker after its stream ended, inside a copy of the request context
    that started it, like the next attempt of a failed run. A run pauses when a step's work is
    still pending. The scheduler resumes a paused run without a session, which cannot read a
    result that names an external source, so it leaves such a run alone and this continues it:
    the same claim the scheduler makes, the same saved-wait checkpoints, with the identity the
    request already holds. It does not depend on any page staying open. If this worker is lost
    the run stays paused until its deadline closes it.
    """
    from functions_orchestration_continuation import ContinuationCheckpoints, claim_run_continuation
    from functions_orchestration_execution import HarnessExecutionError, prepare_harness_execution

    authorize = lambda: _authorize_context_conversation(conversation_id, user_id)
    correlation = workflow_log_context(run_id=run_id, conversation_id=conversation_id)
    tries = 0
    while True:
        record = get_orchestration_run(run_id, user_id, conversation_id=conversation_id, strict=True)
        if not _session_continuation_due(record):
            return
        tries += 1
        time.sleep(min(_SESSION_CONTINUATION_PAUSE_SECONDS * tries, _SESSION_CONTINUATION_MAX_PAUSE_SECONDS))
        try:
            owned = claim_run_continuation(
                run_id, user_id, conversation_id, authorize=authorize,
                message_container=cosmos_messages_container,
            )
        except (CheckpointError, RecoveryError, ConversationContextError, PermissionError) as exc:
            log_event(
                '[ORCHESTRATION_RUNS] A paused run could not be claimed by its request.',
                level=logging.WARNING, extra={
                    **correlation, 'stage': 'session_continuation',
                    'validation_code': getattr(exc, 'code', None), 'error_type': type(exc).__name__,
                },
            )
            return
        if owned is None:
            # Still released by its last owner, already claimed, or no longer waiting: read again.
            continue
        record, lease = owned
        try:
            settings = get_settings()
            snapshot = _conversation_context_for_run(record, user_id, settings)
            execution = prepare_harness_execution(
                {**record, 'conversation_context': snapshot}, settings=settings,
                identity_context=_request_identity(user_id),
                execution_identity=capture_execution_identity(user_id, conversation_id),
                lease=lease, checkpoint_factory=ContinuationCheckpoints,
            )
        except HarnessExecutionError as exc:
            # Preparation saved its own outcome on the run.
            log_event(
                '[ORCHESTRATION_RUNS] A paused run could not be continued by its request.',
                level=logging.WARNING, extra={
                    **correlation, 'stage': 'session_continuation', 'execution_code': exc.code,
                    'durable_status': exc.durable_status, 'error_type': type(exc).__name__,
                },
            )
            return
        except BaseException:
            lease.close()
            raise
        # Continued on the request's worker, which follows the attempt when it ends.
        _follow_attempt(
            execution, run_id=run_id, conversation_id=conversation_id, user_id=user_id, settings=settings,
            followed=reactive_loop_enabled(settings),
        )
        log_event(
            '[ORCHESTRATION_RUNS] A paused run is continued by the request that started it.',
            extra={**correlation, 'stage': 'session_continuation', 'attempt': tries, 'continued_by': 'request'},
        )
        try:
            # Reading the execution to its end is what runs it; nobody is listening.
            for _frame in execution.execute(emit=lambda _frame: None):
                pass
        finally:
            execution.close()


def _continue_failed_run(run_id, conversation_id, user_id, run_plan):
    """Follow a failed attempt with its next one, on the server.

    Called on the run's own worker after the attempt was closed, inside a copy of the request
    context that started it. The next attempt does not depend on any page: the user may have
    moved to another conversation or closed the tab. The decision is the same one the retry
    route applies to an automatic request, the attempt is prepared by the same fenced code as a
    clicked retry, and it runs through the same execution admission as every run. A failure
    here leaves the failed attempt exactly as it was, with its own retry controls.
    """
    settings = get_settings()
    if not reactive_loop_enabled(settings):
        return False
    # Every check of the hand-over that only reads accepts the conversation's authorization
    # from the last second (functions_orchestration_confirmation; from 1.0.165).
    authorize = Confirmation(lambda: _authorize_context_conversation(conversation_id, user_id))
    record, recovery = None, None
    entered_at = time.monotonic()
    started_next = False
    try:
        for _check in range(_CONTINUATION_RELEASE_CHECKS):
            record = get_orchestration_run(run_id, user_id, conversation_id=conversation_id, strict=True)
            if not record or record.get('status') != PLAN_STATUS_FAILED:
                return False
            record = reconcile_for_reading(record, authorize)
            recovery = recovery_projection(record)
            if recovery.get('reason_code') != 'execution_live':
                break
            # The attempt is released just after its outcome is saved.
            time.sleep(_CONTINUATION_RELEASE_PAUSE_SECONDS)
        released_at = time.monotonic()
        decision, reason = _automatic_continuation(record, recovery, user_id, settings)
        turn_ledger = open_turn_ledger(
            settings, cosmos_orchestration_runs_container, conversation_id, user_id, record.get('turn_id'),
        )
        failure = record.get('failure') if isinstance(record.get('failure'), dict) else {}
        if decision is None:
            log_continuation_offer(None, reason, record, recovery, path=OFFER_PATH_STREAM_END)
            # Why this failed attempt is the turn's last one, in the server's code for it.
            turn_ledger.append(
                'attempt', 'server', 'recovery', run_id=run_id, outcome=reason, code=failure.get('code'),
                attempt=record.get('attempt_index') or 1,
            )
            return False
        if decision['kind'] == 'revise_plan':
            # No plan follows this attempt yet: the planner is asked for one. Once it is
            # accepted and saved it is prepared below exactly like a server-written one.
            revised = _revise_failed_plan(record, decision, user_id, settings, turn_ledger)
            if not revised:
                return False
            record = reconcile_for_reading(
                get_orchestration_run(run_id, user_id, conversation_id=conversation_id, strict=True), authorize,
            )
            recovery = recovery_projection(record)
            if recovery.get('revised_plan_needs_approval') is True:
                # The plan adds a capability or a source to the approved plan. It is saved
                # and offered; the server stops here and the person decides (from 1.0.3).
                log_automatic_continuation(None, OUTCOME_NEEDS_APPROVAL, record, path=OFFER_PATH_STREAM_END)
                turn_ledger.append(
                    'attempt', 'server', 'recovery', run_id=run_id, outcome=OUTCOME_NEEDS_APPROVAL,
                    code=failure.get('code'), attempt=record.get('attempt_index') or 1,
                )
                return False
        use_available = decision['kind'] in ('available_information', 'revise_plan')
        expected_kind = 'available_information' if use_available else decision['kind']
        held_answer = decision['kind'] == HELD_ANSWER_KIND

        def confirm_held(current):
            # The server still decides to deliver the same held answer (from 1.0.223).
            again, _why = _automatic_continuation(current, recovery_projection(current), user_id, settings)
            if again is None or again['kind'] != HELD_ANSWER_KIND or again.get('held_run_id') != decision['held_run_id']:
                raise RecoveryError(
                    'This attempt is not continued automatically.', code='automatic_continuation_unavailable',
                )

        def validate_retry(current):
            if _is_workflow_replay_run(current):
                raise RecoveryError(
                    _workflow_replay_run_message(),
                    code=WORKFLOW_REPLAY_RUN_MANAGED_CODE, status_code=409,
                )
            again, _why = _automatic_continuation(current, recovery_projection(current), user_id, settings)
            if again is None or again['kind'] != expected_kind:
                raise RecoveryError(
                    'This attempt is not continued automatically.', code='automatic_continuation_unavailable',
                )
            return _validate_retry_context(current, user_id, settings, preparing=True)

        submission_id = uuid.uuid4().hex
        for prepare_try in range(1, _PREPARE_NEXT_TRIES + 1):
            try:
                if held_answer:
                    # The attempts after a hold ended without an answer: the next attempt
                    # delivers the held one from its saved check (from 1.0.223).
                    child = prepare_held_answer(
                        run_id, user_id, {
                            'conversation_id': conversation_id, 'submission_id': submission_id,
                            'expected_version': recovery.get('expected_version'),
                        },
                        held_run_id=decision['held_run_id'], authorize=authorize, confirm=confirm_held,
                        validate=lambda held: _validate_retry_context(held, user_id, settings, preparing=True),
                        message_container=cosmos_messages_container, server_continuation=True,
                    )
                    break
                child = prepare_retry(
                    run_id, user_id, {
                        'conversation_id': conversation_id, 'submission_id': submission_id,
                        'expected_version': recovery.get('expected_version'),
                        **({'use_available_information': True} if use_available else {}),
                    },
                    authorize=authorize, validate=validate_retry, message_container=cosmos_messages_container,
                    server_continuation=True,
                )
                break
            except RecoveryError as exc:
                # The failed attempt's record was written between the read and the claim: a
                # status read reconciling its files, a progress note. Its recovery is read
                # again and the same preparation is tried again. In run 14 one such write ended
                # a turn that the server had decided to continue.
                if exc.code != 'recovery_changed' or prepare_try == _PREPARE_NEXT_TRIES:
                    raise
                time.sleep(_PREPARE_NEXT_PAUSE_SECONDS * prepare_try)
                record = reconcile_for_reading(
                    get_orchestration_run(run_id, user_id, conversation_id=conversation_id, strict=True),
                    authorize,
                )
                recovery = recovery_projection(record)
        prepared_at = time.monotonic()
        log_automatic_continuation(
            decision, None, record, successor_run_id=child['id'], path=OFFER_PATH_STREAM_END,
        )
        turn_ledger.append(
            'attempt', 'server', 'recovery', run_id=child['id'], follows_run_id=run_id,
            recovery=decision['recovery'], outcome='applied', code=failure.get('code'),
            round=decision['round'], round_limit=decision['round_limit'],
        )
        response = make_response(run_plan({
            'run_id': child['id'], 'conversation_id': conversation_id,
            'plan_id': (child.get('plan') or {}).get('plan_id'),
            'expected_version': child.get('edit_version'),
        }, chained=True))
        # Where the time between a failed attempt and the next one goes (from 0.261.514):
        # waiting for the failed attempt to be released, preparing the next, admitting it.
        log_event(
            '[ORCHESTRATION_RUNS] The next attempt was prepared and admitted.',
            extra={
                **workflow_log_context(run_id=child['id'], conversation_id=conversation_id),
                'stage': 'automatic_continuation', 'status_code': response.status_code,
                'attempt_index': child.get('attempt_index'),
                'release_wait_ms': int((released_at - entered_at) * 1000),
                'prepare_ms': int((prepared_at - released_at) * 1000),
                'admission_ms': int((time.monotonic() - prepared_at) * 1000),
            },
        )
        started_next = response.status_code < 400
        try:
            if response.status_code >= 400:
                refusal = response.get_json(silent=True) or {}
                log_event(
                    '[ORCHESTRATION_RUNS] The next attempt was prepared but could not start.',
                    level=logging.WARNING, extra={
                        **workflow_log_context(run_id=child['id'], conversation_id=conversation_id),
                        'stage': 'automatic_continuation', 'validation_code': refusal.get('code'),
                        'status_code': response.status_code,
                    },
                )
                # An attempt the server prepared and could not start is the person's to start,
                # and no reader counts the turn as going on through it.
                _release_server_continuation(
                    child, user_id, conversation_id, refusal.get('code'), refusal.get('reason_code'),
                )
            else:
                if one_turn_enabled(settings):
                    # The next attempt is admitted, so the failed one is no longer the turn's
                    # answer for any reader. A mark that cannot be saved changes nothing else.
                    try:
                        marked = _settle_attempt_reply(
                            conversation_id, run_id, user_id, TURN_SERVER_CONTINUES, successor_run_id=child['id'],
                        )
                    except AzureError as exc:
                        marked = False
                        log_event(
                            '[ORCHESTRATION_RUNS] A replaced attempt could not be marked on its message.',
                            level=logging.WARNING, extra={
                                **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                                'stage': 'automatic_continuation', 'error_type': type(exc).__name__,
                            },
                        )
                    turn_ledger.append(
                        'attempt', 'server', 'observation', run_id=run_id,
                        code='attempt_replaced', outcome='marked' if marked else 'not_marked',
                        disposition=TURN_SERVER_CONTINUES,
                    )
                # Reading the stream to its end is what runs the attempt; nobody is listening.
                for _frame in response.response:
                    pass
        finally:
            response.close()
    except RecoveryError as exc:
        log_event(
            '[ORCHESTRATION_RUNS] The next attempt could not be prepared.',
            level=logging.WARNING, extra={
                **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                'stage': 'automatic_continuation', 'validation_code': exc.code,
                **_refusal_detail(exc),
            },
        )
    finally:
        if not started_next:
            _mark_turn_not_continued(run_id, user_id, conversation_id)
    return started_next


def _mark_turn_not_continued(run_id, user_id, conversation_id):
    """Record on a failed attempt that the server is not going on from it.

    A new request is held while the server has decided to follow a failed attempt and has not
    yet prepared the next one. That decision is read from the failed attempt, so an attempt
    the server then could not prepare, or chose not to follow, kept every new request waiting
    for the whole start grace. Once this is recorded the turn is over for every reader. A
    failure to record it changes nothing else: the hold lapses by itself.

    From 1.0.190 the attempt's reply is first settled on who acts next now that the server does
    not go on (``_settle_attempt_reply``), so the reply is as the person can act on it by the
    time any reader sees the turn end.
    """
    try:
        current = get_orchestration_run(run_id, user_id, conversation_id=conversation_id, strict=True)
        if (
            not isinstance(current, dict) or current.get('status') != PLAN_STATUS_FAILED
            or current.get('latest_attempt_run_id') or current.get('server_continuation_ended_at')
        ):
            return
        if current.get('turn_disposition') in TURN_DISPOSITIONS:
            try:
                recovery = recovery_projection(current)
                disposition = turn_disposition(None, recovery, current.get('failures'))
                if disposition != current['turn_disposition']:
                    _settle_attempt_reply(conversation_id, run_id, user_id, disposition, recovery)
            except Exception as exc:
                # The end of the turn is still recorded below.
                log_event(
                    '[ORCHESTRATION_RUNS] A failed attempt\'s reply could not be settled at the end of its turn.',
                    level=logging.WARNING, extra={
                        **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                        'stage': 'turn_disposition', 'error_type': type(exc).__name__,
                    },
                )
        update_orchestration_run(
            run_id, user_id, {'server_continuation_ended_at': datetime.now(timezone.utc).isoformat()},
            conversation_id=conversation_id,
        )
    except Exception as exc:
        log_event(
            '[ORCHESTRATION_RUNS] The end of a turn could not be recorded on its failed attempt.',
            level=logging.WARNING, extra={
                **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                'stage': 'automatic_continuation', 'error_type': type(exc).__name__,
            },
        )


def _log_turn_summary(run_id, conversation_id, user_id, settings):
    """One record for the turn when its last attempt here has ended: counts and codes only."""
    if not turn_ledger_enabled(settings):
        return
    record = get_orchestration_run(run_id, user_id, conversation_id=conversation_id, strict=True)
    if not record or not record.get('turn_id'):
        return
    latest = get_latest_turn_run(conversation_id, user_id, record['turn_id']) or record
    open_turn_ledger(
        settings, cosmos_orchestration_runs_container, conversation_id, user_id, record['turn_id'],
    ).log_summary(latest.get('status'))


def _answer_check_row(step):
    """What the answer's check found for each requirement of one step, or None."""
    report = step.get('task_completeness')
    if not isinstance(report, dict):
        return None
    return {
        'status': report.get('status'), 'reason_code': report.get('reason_code'),
        'corrections': report.get('corrections'), 'checks': report.get('checks'),
        'delivered_with_gaps': report.get('delivered_with_gaps') is True,
        # The calls the answer step and its check made, and their milliseconds, by stage; and the
        # held answer it revised, for a round of the gap loop (gap round speed).
        **({'timing': report['timing']} if isinstance(report.get('timing'), dict) else {}),
        **({'continued_from_step_id': report['continued_from_step_id']}
           if isinstance(report.get('continued_from_step_id'), str) else {}),
        'requirements': [
            {key: item.get(key) for key in ('id', 'status', 'requirement', 'reason', 'aspect') if key in item}
            for item in report.get('requirements') or () if isinstance(item, dict)
        ],
    }


def _calculation_authoring_row(record, step, authorize):
    """The program a calculation step ran, or last wrote, and what its author was told, or None."""
    if step.get('capability_id') != 'tabular_analyze' or not isinstance(step.get('step_id'), str):
        return None
    try:
        return checkpoint_store(record, authorize).read_authoring_record(step['step_id'])
    except Exception as exc:
        log_event(
            '[ORCHESTRATION] A calculation\'s authoring record could not be read.',
            level=logging.WARNING, extra={
                **workflow_log_context(run_id=record.get('id'), conversation_id=record.get('conversation_id')),
                'stage': 'turn_ledger_export', 'error_type': type(exc).__name__,
            },
        )
        return None


def _turn_attempt_row(record, authorize=None):
    """One run of a turn, for the person whose turn it is: its plan and how each step ended.

    With ``authorize`` (the turn's own record route), each calculation step also carries
    the program it ran and what its author was told, and each answer step what its check
    found for every requirement (from 0.261.514).

    ``approval`` says who approved the attempt, the person or the server, and for an attempt
    the server started itself, which approval of the person's it continued under (from 1.0.50).
    """
    plan = record.get('plan')
    return {
        'run_id': record.get('id'), 'attempt_index': record.get('attempt_index') or 1,
        'retry_of_run_id': record.get('retry_of_run_id'),
        'superseded_by_run_id': record.get('superseded_by_run_id'),
        'revision': _coerce_int(record.get('revision')),
        'approval': attempt_approval_row(record),
        'status': record.get('status'), 'outcome': record.get('outcome'),
        'created_at': record.get('created_at'), 'started_at': record.get('started_at'),
        'completed_at': record.get('completed_at'),
        'failure': safe_failure(record['failure']) if record.get('failure') else None,
        'assistant_message_id': record.get('assistant_message_id'),
        'plan': deepcopy(plan) if isinstance(plan, dict) and not is_legacy_plan(plan) else None,
        'steps': [
            {
                'step_id': step.get('step_id'), 'capability_id': step.get('capability_id'),
                'status': step.get('status'), 'reused': step.get('reused') is True,
                'duration_ms': step.get('duration_ms'),
                'failure': safe_failure(step['failure']) if step.get('failure') else None,
                **({
                    name: value for name, value in (
                        ('answer_check', _answer_check_row(step)),
                        ('calculation_authoring', _calculation_authoring_row(record, step, authorize)),
                    ) if value is not None
                } if authorize is not None else {}),
            }
            for step in record.get('execution_steps') or [] if isinstance(step, dict)
        ],
        'progress_ledger': deepcopy(record.get('progress_ledger') or []),
    }


def _refusal_detail(exc):
    """Say which check refused a next attempt, without any of the run's content.

    Most refusals share one public code. The check that raised is on the error it was raised
    from: its code, rule and stage, and the file and line that raised it.
    """
    cause = exc.__cause__ if isinstance(exc.__cause__, Exception) else exc
    frame = None
    trace = cause.__traceback__
    while trace is not None:
        frame, trace = trace, trace.tb_next
    detail = {
        'reason_code': (exc.recovery or {}).get('reason_code') if isinstance(exc.recovery, dict) else None,
        'cause_type': type(cause).__name__,
        'cause_code': getattr(cause, 'code', None),
        'validation_rule': getattr(cause, 'validation_rule', None) or exc.validation_rule,
        'refusal_stage': getattr(cause, 'stage', None) or exc.stage,
        'producer_capability_id': getattr(cause, 'producer_capability_id', None) or exc.producer_capability_id,
        'error_site': (
            f'{os.path.basename(frame.tb_frame.f_code.co_filename)}:{frame.tb_lineno}' if frame is not None else None
        ),
    }
    return {key: value for key, value in detail.items() if isinstance(value, str) and value}


@_confirming_conversation_reads
def _validate_retry_context(record, user_id, settings, *, preparing=False):
    """Rebuild the same authorized execution inputs without invoking a model."""
    conversation_id = record['conversation_id']
    contract_version = plan_contract_version(record['plan'])
    snapshot = _conversation_context_for_run(record, user_id, settings)
    services = _orchestration_services(user_id, conversation_id, settings=settings)
    seeds = record.get('seeds') or {}
    resolve_elicitation_references(seeds.get('elicitation_references') or [], user_id, conversation_id, settings=settings)
    identity = _request_identity(user_id, seeded_agent=seeds.get('agent'))
    agents = resolve_agent_catalog(
        user_id, seeds=seeds, settings=settings, user_groups=seeds.get('active_group_ids') or None,
    ) if identity.get('user_enable_agents', True) else []
    actions = resolve_action_catalog(
        user_id, seeds=seeds, settings=settings, user_groups=seeds.get('active_group_ids') or None,
        user_roles=identity.get('user_roles') or [],
    )
    allowed_urls = revision_allowed_urls(record)
    workflow_planning = _current_workflow_planning(record, user_id, settings, conversation_id)
    required = {step['capability_id'] for step in record['plan'].get('steps') or [] if step.get('enabled', True)}
    available = set(resolve_available_capability_ids(
        settings, allowed_ids=settings.get('chat_orchestration_enabled_capabilities'), candidate_ids=required,
        request_context=_capability_request_context(
            user_id, identity, record.get('user_message'), agents, actions, allowed_user_urls=allowed_urls,
            **workflow_planning_option(workflow_planning),
            **services.capability_request_bindings(),
        ),
        contract_version=contract_version, export_catalog=services.export_catalog(),
    ))
    if required - available:
        raise CheckpointError('context_unavailable')
    _validate_turn_memory_context(record, user_id, conversation_id)
    memory = load_orchestration_memory(
        user_id, _authorize_context_conversation(conversation_id, user_id),
        build_elicitation_user_request(record.get('resolved_message') or record.get('user_message'), record.get('answered_questions')),
        settings=settings, seeds=seeds, expected_audience=record.get('memory_audience'),
        conversation_context=snapshot,
    )
    validate_auto_bindings(
        record['plan'], seeds, settings,
        lambda selected, current: resolve_orchestration_model(current, user_id=user_id, seeds=selected, identity_context=identity),
    )
    model = resolve_orchestration_model(
        settings, user_id=user_id, seeds=answer_selection(record['plan'], seeds), identity_context=identity,
    )
    def read_conversation_for_public_chat(requested_conversation_id):
        if requested_conversation_id != conversation_id:
            raise PermissionError("That conversation is not available.")
        return _authorize_context_conversation(requested_conversation_id, user_id)

    try:
        principal = capture_execution_identity(user_id, conversation_id)
        context = RunContext(
            run_id=record['id'], plan_id=record['plan'].get('plan_id'),
            conversation_id=conversation_id, user_id=user_id,
            attempt_index=record.get('attempt_index') or 1,
            attempt_root_run_id=record.get('attempt_root_run_id') or record['id'],
            signed_in_session=getattr(principal, 'bridge', None) is not None,
            plan_contract_version=contract_version,
            user_message=record.get('user_message'), user_message_id=record.get('user_message_id'),
            answered_questions=record.get('answered_questions') or [],
            elicitation_references=seeds.get('elicitation_references') or [],
            selected_document_ids=seeds.get('document_ids') or [],
            seeds=seeds,
            original_seeds=record.get('original_seeds') or {},
            resolved_message=record.get('resolved_message') or record.get('user_message'),
            request_resolution=record.get('request_resolution'),
            conversation_context=snapshot, context_message_ids=(record.get('request_resolution') or {}).get('message_ids'),
            analysis_result_contexts=record.get('analysis_result_contexts'),
            allowed_user_urls=allowed_urls, memory_context=memory, doc_scope=seeds.get('doc_scope') or 'all',
            tags=seeds.get('tags') or None, document_filter_mode=seeds.get('document_filter_mode') or None,
            active_group_ids=seeds.get('active_group_ids') or None,
            active_group_id=(seeds.get('active_group_ids') or [None])[0],
            active_public_workspace_id=(seeds.get('active_public_workspace_ids') or [None])[0],
            active_public_workspace_ids=seeds.get('active_public_workspace_ids') or None,
            agent_catalog=agents, action_catalog=actions, user_enable_agents=identity.get('user_enable_agents', True),
            user_roles=identity.get('user_roles'), user_email=identity.get('user_email'),
            gpt_model=model.deployment, model_context={
                'model_id': model.model_id, 'endpoint_id': model.endpoint_id,
                'provider': model.provider, 'model_deployment': model.deployment,
            },
            agent_execution_identity=principal,
            # The turn's zone on every turn, as execution gives it (from 1.0.6).
            **workflow_run_options(workflow_planning, record.get('time_zone')),
        )
        context.resolve_public_chat_workspace_ids = resolve_public_chat_workspace_ids
        context.read_conversation_for_public_chat = read_conversation_for_public_chat
        context.validate_checkpoint_artifacts = lambda artifacts: _validate_checkpoint_artifacts(artifacts, conversation_id, user_id)
        context.checkpoint_artifact_versions = lambda artifacts: _checkpoint_artifact_versions(artifacts, conversation_id, user_id)
        context.result_service = services.results
        context.result_aliases = admitted_result_aliases(record, services.results)
        context.external_source_admission = services.external_source_admission
        context.external_source_preflight = services.external_source_preflight
        context.capture_external_source_configuration = services.capture_external_source_configuration
        context.export_catalog = services.export_catalog()
        context.composition_profiles = composition_profiles()
        context.native_bridge_for_step = services.native_bridge_for_step
        context.rendering_service = services.rendering
        return validate_resume(
            record, context, settings,
            lambda: _authorize_context_conversation(conversation_id, user_id),
            source_run_id=record['id'] if preparing else None,
        )
    finally:
        model.close()


def _plan_edit_identity(data, settings):
    if not isinstance(data, dict):
        raise PlanRevisionError('An editor request must be an object.', code='invalid_request', status_code=400)
    user_id = get_current_user_id()
    if not user_id:
        raise PlanRevisionError('User not authenticated.', code='unauthenticated', status_code=401)
    if not _orchestration_enabled(settings):
        raise PlanRevisionError('Chat orchestration is not enabled.', code='disabled', status_code=403)
    conversation_id = data.get('conversation_id')
    if not isinstance(conversation_id, str) or not conversation_id.strip():
        raise PlanRevisionError('A conversation is required.', code='invalid_request', status_code=400)
    conversation_id = conversation_id.strip()
    try:
        _authorize_context_conversation(conversation_id, user_id)
    except ConversationContextError as exc:
        raise PlanRevisionError('Plan not found.', code='not_found', status_code=404) from exc
    return user_id, conversation_id


def _plan_edit_error(exc):
    if isinstance(exc, LegacyPlanError) or (
        isinstance(exc, RecoveryError) and exc.code == LEGACY_PLAN_CODE
    ):
        payload = {'error': LEGACY_PLAN_MESSAGE, 'code': LEGACY_PLAN_CODE}
        log_event(
            '[ORCHESTRATION] A saved legacy plan was refused.',
            level=logging.INFO, extra={'error_type': type(exc).__name__, 'code': LEGACY_PLAN_CODE},
        )
        return payload, 409
    if isinstance(exc, PlanRevisionError):
        payload = {'error': exc.message, 'code': exc.code}
        if exc.current_run_id:
            payload['current_run_id'] = exc.current_run_id
        status = exc.status_code
    elif isinstance(exc, ConversationReferenceError):
        payload = {'error': exc.public_message, 'code': exc.code}
        status = exc.status_code
    elif isinstance(exc, OrchestrationMemoryError):
        payload = {'error': exc.message, 'code': exc.code}
        status = 409 if exc.code in ('memory_audience_changed', 'memory_scope_unavailable') else 503
    elif isinstance(exc, ElicitationContextError):
        payload = {'error': 'The answers were not valid.', 'code': 'invalid_request', 'details': [exc.message]}
        if exc.field:
            payload['field_errors'] = {exc.field: exc.message}
        status = 400
    elif isinstance(exc, ConversationContextError):
        payload = {
            'error': 'Conversation context changed or is unavailable. Create a new plan.',
            'code': 'plan_changed',
        }
        status = 409
    elif isinstance(exc, PlannerError) and model_limit_failure(exc) is not None:
        limited = model_limit_stop(exc, get_settings(), 'Your previous plan is unchanged: the change was not planned')
        payload = {'error': limited['message'], 'code': limited['code'], **limited['limit']}
        status = 429
    elif isinstance(exc, PlannerError):
        payload = {
            'error': 'The requested change could not be planned. Your previous plan is unchanged. Please retry.',
            'code': 'unavailable',
        }
        status = 503
    elif isinstance(exc, CatalogResolutionError):
        payload = {'error': exc.message, 'code': exc.code}
        status = 409 if exc.code == 'selected_agent_unavailable' else 503
    elif isinstance(exc, CapabilityResolutionError):
        payload = {
            'error': 'Available capabilities could not be loaded. Your previous plan is unchanged. Please retry.',
            'code': 'capability_context_unavailable',
        }
        status = 503
    elif isinstance(exc, (
        ExternalIdentityServiceError, ExternalConfigurationServiceError, ScreeningError,
    )) and not isinstance(exc, DocumentHeldError):
        payload = {
            'error': 'Current source access could not be verified. Your previous plan is unchanged. Please retry.',
            'code': 'source_access_unavailable',
        }
        status = 503
    elif isinstance(exc, (PlanValidationError, ResultContractError, PermissionError, DocumentHeldError, OutputError)):
        payload = {
            'error': 'Saved inputs or access changed. Review or recreate the plan.',
            'code': 'plan_changed',
        }
        status = 409
    else:
        payload = {
            'error': 'The plan change could not be confirmed. Reload the plan or retry to recover its saved state.',
            'code': 'unavailable',
        }
        status = 503
    log_event(
        '[ORCHESTRATION] Plan editor request could not be completed.',
        level=logging.WARNING, extra={'error_type': type(exc).__name__, 'code': payload['code']},
    )
    return payload, status


def _plan_editor_event(record, user_id):
    editor = plan_editor_state(record, user_id)
    question = editor['pending']
    return serialize_sse({
        'type': 'orchestration_elicitation' if question else 'orchestration_plan',
        **({'elicitation': question} if question else {'plan': editor['plan']}),
        'export_catalog': _admitted_export_catalog(user_id, record['conversation_id']),
        'editor': editor, 'done': True,
    })


def _workflow_proposals():
    """The workflow proposal decisions module, imported on first use.

    It builds on the workflow draft service, which cannot be imported until the settings module
    has finished loading, so importing it here leaves this module's import order unchanged.
    """
    import functions_orchestration_workflow_proposals

    return functions_orchestration_workflow_proposals


def _planning_with_turn_facts(workflow_planning, answered_questions, *, settings, retained_runs, user_id,
                              conversation_id, turn_id):
    """The turn's workflow planning context with what this conversation adds to it (from 1.0.179).

    * ``conversation_proposals``: the latest proposals of this conversation's earlier turns and
      their states, so a follow-up can say whether it replaces an open one. It is written into the
      stored context too: the proposal step reads the handle's record when it runs.
    * ``schedule_answer``: the trigger this turn's schedule question was answered with. Only the
      returned copy carries it, for this planning request alone, so a later edit of the plan may
      change the schedule.

    Read only while a workflow may be proposed; any other context comes back unchanged.
    """
    if not isinstance(workflow_planning, dict) or not workflow_proposals_configured(settings):
        return workflow_planning
    # Loaded only while workflow proposals are on.
    from functions_orchestration_workflow_schedule import schedule_answer_from

    if workflow_planning_ready(workflow_planning) and 'conversation_proposals' not in workflow_planning:
        try:
            workflow_planning['conversation_proposals'] = _workflow_proposals().conversation_proposal_facts(
                retained_runs, user_id=user_id, turn_id=turn_id, response_removed=_run_response_removed,
            )
        except Exception as exc:
            log_event(
                "[ORCHESTRATION] This conversation's earlier workflow proposals could not be read.",
                level=logging.WARNING, extra={
                    'stage': 'workflow_planning', 'conversation_id': conversation_id, 'error_type': type(exc).__name__,
                },
            )
    schedule_answer = schedule_answer_from(answered_questions)
    if schedule_answer is None:
        return workflow_planning
    return {**workflow_planning, 'schedule_answer': schedule_answer}


def _workflow_run_links():
    """The workflow run links module, imported on first use like the proposal decisions module."""
    import functions_orchestration_workflow_run_links

    return functions_orchestration_workflow_run_links


def _workflow_run_status():
    """The workflow run status module, imported on first use like the run links module."""
    import functions_workflow_chat_delivery_status

    return functions_workflow_chat_delivery_status


def _workflow_handoffs():
    """The workflow hand-off decisions module, imported on first use like the proposal decisions module."""
    import functions_orchestration_workflow_handoff_decisions

    return functions_orchestration_workflow_handoff_decisions


def _proposal_identity(user_id):
    """The requester's id, email, roles and tenant for a workflow proposal request.

    Read from the session as the chat routes read them: absent roles are no roles.
    """
    try:
        user = session.get('user') or {}
    except Exception:
        user = {}
    user = user if isinstance(user, dict) else {}
    try:
        email = (get_current_user_info() or {}).get('email')
    except Exception:
        email = None
    roles = user.get('roles')
    tenant_id = user.get('tid')
    return {
        'user_id': user_id,
        'email': email if isinstance(email, str) else None,
        'roles': [role for role in roles if isinstance(role, str)] if isinstance(roles, (list, tuple)) else [],
        'tenant_id': tenant_id if isinstance(tenant_id, str) and tenant_id else None,
    }


# A run read that takes this long logs where its time went.
RUN_READ_SLOW_MS = 2000


def register_route_backend_orchestration(bp):
    configure_orchestration_artifact_service(
        lambda user_id, conversation_id: _orchestration_services(user_id, conversation_id).rendering,
    )

    @bp.route("/api/v2/orchestration/export-catalog", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def orchestration_export_catalog():
        """Describe admitted render formats without exposing settings or storage handles."""
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401
        conversation_id = _text(request.args.get('conversation_id'))
        run_id = _text(request.args.get('run_id'))
        if not conversation_id:
            return jsonify({'error': 'A conversation id is required.'}), 400
        try:
            _authorize_context_conversation(conversation_id, user_id)
            settings = get_settings()
            if run_id:
                record = get_orchestration_run(run_id, user_id, conversation_id, strict=True)
                if not record:
                    return jsonify({'error': 'Run not found.'}), 404
                if is_legacy_plan(record.get('plan')):
                    return _legacy_plan_response()
            elif not _orchestration_enabled(settings):
                return jsonify({'error': 'Chat orchestration is not enabled.', 'code': 'disabled'}), 403
            formats = _admitted_export_catalog(user_id, conversation_id, settings=settings)
            if not formats:
                log_event(
                    '[ORCHESTRATION] File rendering is not available for the export catalog.',
                    level=logging.INFO, extra={'conversation_id': conversation_id}, debug_only=True,
                )
                return jsonify({
                    'error': 'File rendering is not available for this conversation.',
                    'code': 'rendering_unavailable',
                }), 403
            return jsonify({'formats': formats}), 200
        except ConversationContextError:
            return jsonify({'error': 'Conversation not found.'}), 404
        except (
            AzureError, PermissionError, ValueError, ExternalIdentityServiceError,
            ExternalConfigurationServiceError, CapabilityResolutionError,
        ) as exc:
            log_event(
                '[ORCHESTRATION] The export catalog could not be loaded.',
                level=logging.WARNING, extra={'error_type': type(exc).__name__},
            )
            return jsonify({'error': 'The export catalog is unavailable.', 'code': 'unavailable'}), 503

    @bp.route("/api/v2/orchestration/runs/<run_id>/outputs/<output_id>/retry", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def orchestration_retry_output(run_id, output_id):
        """Admit one idempotent file attempt without replaying the parent computation."""
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401
        data = request.get_json(silent=True)
        if type(data) is not dict or set(data) != {'conversation_id', 'submission_id'}:
            return jsonify({'error': 'A conversation and file retry submission id are required.'}), 400
        conversation_id, submission_id = data['conversation_id'], data['submission_id']
        if type(conversation_id) is not str or not conversation_id or type(submission_id) is not str:
            return jsonify({'error': 'Invalid file retry request.'}), 400
        try:
            if str(uuid.UUID(submission_id)) != submission_id:
                raise ValueError('Noncanonical submission id.')
        except ValueError:
            return jsonify({'error': 'A valid file retry submission id is required.'}), 400
        try:
            _authorize_context_conversation(conversation_id, user_id)
            record = get_orchestration_run(run_id, user_id, conversation_id, strict=True)
            if not record:
                return jsonify({'error': 'Run not found.'}), 404
            if is_legacy_plan(record.get('plan')):
                return _legacy_plan_response()
            services = _orchestration_services(user_id, conversation_id)
            output = services.outputs.get(output_id)
            if output['run_id'] != run_id:
                return jsonify({'error': 'File not found.'}), 404
            # Durable admission is the scheduling boundary. The existing scheduler
            # claims this individual output; no request worker replays the plan.
            public = services.rendering.manual_retry(output_id, submission_id)
            record = get_orchestration_run(run_id, user_id, conversation_id, strict=True)
            if not record:
                raise OutputUnavailableError("output_run_unavailable")
            _authorize_context_conversation(conversation_id, user_id)
            return jsonify({'output': public, 'run': _run_detail_row(record)}), 202
        except (ConversationContextError, OutputUnavailableError, PermissionError, DocumentHeldError):
            return jsonify({'error': 'File not found or no longer available.', 'code': 'output_unavailable'}), 404
        except (OutputError, OutputConflictError) as exc:
            log_event(
                '[ORCHESTRATION] File retry was not admitted.',
                level=logging.WARNING, extra={'error_type': type(exc).__name__, 'code': exc.code},
            )
            return jsonify({
                'error': 'This file cannot be retried in its current state.', 'code': exc.code,
            }), 409
        except (
            AzureError, OutputStorageError, ExternalIdentityServiceError,
            ExternalConfigurationServiceError, ScreeningError,
        ) as exc:
            log_event(
                '[ORCHESTRATION] File retry admission could not be confirmed.',
                level=logging.WARNING, extra={'error_type': type(exc).__name__},
            )
            return jsonify({
                'error': 'The file retry could not be confirmed. Retry the same action.',
                'code': 'output_storage_unavailable',
            }), 503

    @bp.route("/api/v2/orchestration/messages/<message_id>/regenerate", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def regenerate_orchestration_message(message_id):
        settings = get_settings()
        if not _orchestration_enabled(settings):
            return jsonify({'error': 'Chat orchestration is not enabled.'}), 403
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401
        data = request.get_json(silent=True)
        if data is None and not request.get_data():
            data = {}
        if not isinstance(data, dict):
            return jsonify({'error': 'A regeneration request must be an object.'}), 400
        try:
            normalize_submission_id(data.get('submission_id'))
            clicked, _ = load_owned_retry_message(
                cosmos_messages_container, cosmos_conversations_container, user_id, message_id,
            )
            attempt = (clicked.get('metadata') or {}).get('response_attempt') or {}
            if attempt.get('kind') == 'orchestration' and attempt.get('state') == 'prepared':
                if any(data.get(key) for key in (*MODEL_FIELDS, 'model', 'agent_info', 'reasoning_effort')):
                    raise ChatRetryError(
                        'This plan request is already prepared. Plan it before changing selections.',
                        code='retry_in_progress',
                    )
                _restore_prepared_regeneration(clicked, user_id, settings)
                question = reconcile_prepared_retry(
                    cosmos_messages_container, cosmos_conversations_container, user_id, clicked, kind='orchestration',
                )
                return jsonify(_prepared_regeneration_response(question))
            source, record = _regeneration_source(message_id, user_id)
            source_metadata = source.get('metadata') or {}
            failed_planning = record.get('user_message_id') != source['id']
            inputs = source_metadata['orchestration_inputs'] if failed_planning else _regeneration_request(record)
            answers = source_metadata.get('orchestration_clarification_answers', record.get('answered_questions') or [])
            body = _authorize_regeneration_request(source, inputs, user_id, settings, overrides=data)
            validate_clarification_answers(answers)
            _load_regeneration_snapshot(source, user_id, settings)
            source = _link_regeneration_thread(source, record, user_id)
            question = prepare_retry_attempt(
                cosmos_messages_container, cosmos_conversations_container, user_id, source, body,
                submission_id=data.get('submission_id'), kind='orchestration',
                extra_metadata={
                    'orchestration_inputs': body,
                    'orchestration_clarification_answers': deepcopy(answers),
                    'orchestration_regeneration': {
                        'source_run_id': record['run_id'],
                        'source_input_fingerprint': _regeneration_input_fingerprint(record),
                    },
                    'prompt_selection': deepcopy(record.get('prompt_selection')),
                },
            )
            return jsonify(_prepared_regeneration_response(question))
        except (
            ChatRetryError, SubmissionIdError, ConversationContextError, ElicitationContextError, ModelCatalogError,
            ImageReferenceError, PublicChatScopeError, CatalogResolutionError,
            PlanRevisionError, PermissionError, ScreeningError, AzureError,
        ) as exc:
            payload, status = _regeneration_error(exc)
            return jsonify(payload), status

    @bp.route("/api/v2/orchestration/turns/<turn_id>", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def orchestration_turn_status(turn_id):
        """Read an owned question's planning state without starting or approving work."""
        user_id = get_current_user_id()
        conversation_id = _text(request.args.get('conversation_id'))
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401
        if not conversation_id:
            return jsonify({'error': 'A conversation id is required.'}), 400
        message_id = _text(request.args.get('message_id')) or planning_question_id(conversation_id, turn_id)
        try:
            row = _planning_turn_row(
                conversation_id, user_id, message_id, turn_id,
                include_request=request.args.get('include_request') == '1',
            )
            response = jsonify({'turn': row})
            response.headers['Cache-Control'] = 'no-store'
            return response
        except PlanningStateError as exc:
            return jsonify({'error': exc.public_message, 'code': exc.code}), exc.status_code
        except ConversationContextError:
            return jsonify({'error': 'Conversation not found.'}), 404
        except (PlanRevisionError, PlanValidationError, OrchestrationMemoryError) as exc:
            payload, status = _plan_edit_error(exc)
            return jsonify(payload), status
        except (AzureError, TypeError) as exc:
            log_event(
                '[ORCHESTRATION] Saved planning status could not be read.',
                level=logging.ERROR, extra={'stage': 'planning_status', 'error_type': type(exc).__name__},
            )
            return jsonify({'error': 'Planning status is unavailable. Reload to try again.'}), 503

    @bp.route("/api/v2/orchestration/turns/<turn_id>/ledger", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def orchestration_turn_ledger(turn_id):
        """The record of one turn, for the person whose turn it is.

        The ledger's entries are codes and counts. They are joined here with that person's
        own runs of the turn: each plan and how each of its steps ended. Nothing is returned
        for a turn that is someone else's, and nothing while the ledger is not kept.
        """
        settings = get_settings()
        if not _orchestration_enabled(settings):
            return jsonify({'error': 'Chat orchestration is not enabled.'}), 403
        user_id = get_current_user_id()
        conversation_id = _text(request.args.get('conversation_id'))
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401
        if not conversation_id or not turn_id or len(turn_id) > 256:
            return jsonify({'error': 'A conversation id and a turn id are required.'}), 400
        try:
            _authorize_context_conversation(conversation_id, user_id)
            ledger = read_turn_ledger(cosmos_orchestration_runs_container, conversation_id, user_id, turn_id)
            if ledger is None:
                return jsonify({'error': 'No record is kept for this turn.', 'code': 'not_found'}), 404
            response = jsonify({
                'turn_ledger': ledger,
                'attempts': [
                    _turn_attempt_row(
                        record, lambda: _authorize_context_conversation(conversation_id, user_id),
                    ) for record in list_turn_runs(conversation_id, user_id, turn_id)
                ],
            })
            response.headers['Cache-Control'] = 'no-store'
            return response
        except ConversationContextError:
            return jsonify({'error': 'Conversation not found.'}), 404
        except AzureError as exc:
            log_event(
                '[ORCHESTRATION] A turn record could not be read.',
                level=logging.ERROR, extra={'stage': 'turn_ledger_export', 'error_type': type(exc).__name__},
            )
            return jsonify({'error': 'The turn record is unavailable. Reload to try again.'}), 503

    @bp.route("/api/v2/orchestration/turns/<turn_id>/cancel", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def orchestration_turn_cancel(turn_id):
        """Durably stop a submission, including the interval before its acknowledgement."""
        user_id = get_current_user_id()
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            return jsonify({'error': 'A stop request must be an object.'}), 400
        conversation_id = _text(data.get('conversation_id'))
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401
        if not conversation_id:
            return jsonify({'error': 'A conversation id is required.'}), 400
        message_id = _text(data.get('message_id')) or planning_question_id(conversation_id, turn_id)
        try:
            _authorize_context_conversation(conversation_id, user_id)
            submission_id = _text(data.get('submission_id'))
            try:
                _question, current = read_planning_attempt(
                    cosmos_messages_container, conversation_id, message_id, turn_id,
                )
            except PlanningStateError as exc:
                if exc.status_code != 404 or not submission_id:
                    raise
                current = None
            submission_id = submission_id or current['submission_id']
            if not submission_id or len(submission_id) > 256 or len(turn_id) > 256:
                raise PlanningStateError('The stop request is invalid.', code='invalid_request', status_code=400)
            record_planning_cancellation(
                cosmos_orchestration_runs_container, conversation_id, user_id, turn_id, submission_id,
            )
            # Admission or Auto handoff may have advanced since the first read.
            try:
                _question, current = read_planning_attempt(
                    cosmos_messages_container, conversation_id, message_id, turn_id,
                )
            except PlanningStateError as exc:
                if exc.status_code != 404:
                    raise
                current = None
            if current is not None and current['submission_id'] == submission_id:
                current = cancel_planning_attempt(
                    cosmos_messages_container, conversation_id, message_id, turn_id,
                    submission_id=submission_id,
                )
                if current.get('run_id'):
                    target = read_revision_run(current['run_id'], user_id, conversation_id, follow_current=True)
                    request_cancellation(
                        target['run_id'], user_id, conversation_id,
                        lambda: _authorize_context_conversation(conversation_id, user_id),
                    )
            row = _planning_turn_row(
                conversation_id, user_id, message_id, turn_id, include_request=True,
            ) if current is not None and current['submission_id'] == submission_id else None
            return jsonify({
                'success': True, 'turn_id': turn_id, 'submission_id': submission_id,
                **({'turn': row} if row is not None else {}),
            })
        except PlanningStateError as exc:
            return jsonify({'error': exc.public_message, 'code': exc.code}), exc.status_code
        except ConversationContextError:
            return jsonify({'error': 'Conversation not found.'}), 404
        except (PlanRevisionError, PlanValidationError, CheckpointError) as exc:
            payload, status = _plan_edit_error(exc)
            return jsonify(payload), status
        except (AzureError, RecoveryError, TypeError) as exc:
            log_event(
                '[ORCHESTRATION] Planning stop could not be confirmed.',
                level=logging.ERROR, extra={'stage': 'planning_cancel', 'error_type': type(exc).__name__},
            )
            return jsonify({'error': 'Stop could not be confirmed. Retry Stop or check saved status.'}), 503

    @bp.route("/api/v2/orchestration/plan", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_with_prepared_regeneration
    @public_chat_scope_required(
        lambda user_id, conversation_id: _authorize_context_conversation(conversation_id, user_id),
        get_current_user_id, get_settings, resolve_public_chat_workspace_ids, log_event,
    )
    def orchestration_plan():
        """Plan one request, streaming progress and ending with a plan or a question."""
        settings = get_settings()
        if not _orchestration_enabled(settings):
            return jsonify({'error': 'Chat orchestration is not enabled.'}), 403

        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            return jsonify({'error': 'A plan request must be an object.'}), 400
        message = _text(data.get('message'))
        is_reply = 'elicitation_response' in data
        if not message and not is_reply:
            return jsonify({'error': 'A message is required.'}), 400

        conversation_id = _text(data.get('conversation_id'))
        turn_id = _text(data.get('turn_id')) or f"turn_{uuid.uuid4().hex}"
        busy = None if is_reply else _turn_in_progress(conversation_id, user_id, settings, turn_id)
        if busy:
            log_event(
                '[ORCHESTRATION] A new request waited on the turn before it.',
                level=logging.WARNING, extra={
                    **workflow_log_context(conversation_id=conversation_id, turn_id=turn_id),
                    'stage': 'turn_admission', 'validation_code': 'turn_in_progress',
                    'validation_rule': busy,
                },
            )
            return jsonify({
                'error': (
                    'The request before this one is still being worked on in this conversation. '
                    'Send this one when it finishes.'
                ),
                'code': 'turn_in_progress',
            }), 409
        revision = 0
        try:
            revision = max(0, int(data.get('revision') or 0))
        except (TypeError, ValueError):
            revision = 0

        approval_mode = _text(data.get('approval_mode')).lower()
        if not settings.get('chat_orchestration_allow_user_approval_override', True):
            approval_mode = ''

        # A new turn's source scope (from 1.0.193). A reply, a revision or a regeneration keeps
        # the scope its turn saved; only an accepted form answer that adds sources restates it.
        pending_scope = None
        if not is_reply and not revision and not getattr(g, 'orchestration_regeneration_context', None):
            try:
                pending_scope = _prepare_source_scope(data, user_id, settings, conversation_id, turn_id)
            except SourceScopeError as exc:
                return jsonify({'error': exc.message, 'field': 'source_scope'}), 400
            except AzureError as exc:
                log_event(
                    '[ORCHESTRATION_CONTEXT] The chat\'s source scope could not be read.',
                    level=logging.WARNING, extra={
                        **workflow_log_context(conversation_id=conversation_id, turn_id=turn_id),
                        'stage': 'source_scope', 'error_type': type(exc).__name__,
                    },
                )
                return jsonify({'error': 'The chat\'s sources could not be read. Please retry.'}), 503
            except (DocumentSourceSelectionError, PublicChatScopeError, LookupError, PermissionError) as error:
                return source_admission_error(error, log_event)

        try:
            seeds = resolve_seeds(data)
        except ModelCatalogError as exc:
            return jsonify({'error': exc.public_message, 'field': exc.field}), 400
        except ImageReferenceError as exc:
            return jsonify({'error': exc.public_message, 'error_code': exc.code}), exc.status_code
        except ConversationReferenceError as exc:
            return jsonify({'error': exc.public_message, 'code': exc.code}), exc.status_code
        replan_hint = _text(data.get('replan_hint'), 600)
        answered_record = []
        submission = None
        allow_elicitation = True
        prompt_selection = build_prompt_selection_metadata(data.get('prompt_info'), message)
        turn_context = {
            'user_message': message,
            'turn_id': turn_id,
            'seeds': seeds,
            'original_seeds': deepcopy(seeds),
            'answered_questions': [],
            'prompt_selection': prompt_selection,
            'planning_token_usage': {},
            'approval_mode': approval_mode,
            'replan_hint': replan_hint,
            'planner_contract_version': DEPENDENCY_PLAN_CONTRACT_VERSION,
        }
        if data.get('requires_fresh_review') is True:
            turn_context['requires_fresh_review'] = True
            approval_mode = 'manual'
            turn_context['approval_mode'] = 'manual'
        regeneration_context = getattr(g, 'orchestration_regeneration_context', None)
        if regeneration_context:
            turn_context.update(regeneration_context)
            approval_mode = 'manual'
            turn_context['approval_mode'] = 'manual'
            answered_record = deepcopy(turn_context.get('answered_questions') or [])
        turn_context['conversation_id'] = conversation_id
        shared_details = _shared_turn_details(data)
        if shared_details:
            turn_context['collaboration'] = shared_details
        # The planner's calendar facts (today's weekday and the weeks around it) are in the user's
        # browser time zone, workflow proposals schedule in it, and a workflow results step names
        # the local day a run finished on, so it is validated here and kept with the turn. Before
        # 1.0.6 it was kept only while a workflow feature was on, and the planner counted the
        # week out from the UTC time. Execution gives it to every step too, so Microsoft 365
        # times are shown in it and a date given to their tools is the user's day.
        workflow_configured = workflow_time_zone_configured(settings)
        request_time_zone = validated_request_time_zone(data.get('time_zone'))
        if request_time_zone:
            turn_context['time_zone'] = request_time_zone
        # The person's display name, from their signed-in account. The answer check is given it
        # as the turn's own context, so a line such as "prepared for" a person is checked against
        # who asked rather than against the sources (from 1.0.132: run 20, USFS-08). Never logged.
        user_display_name = _text((get_current_user_info() or {}).get('displayName'), 200)
        if user_display_name:
            turn_context['user_display_name'] = user_display_name
        prior_elicitation = data.get('elicitation')
        if is_reply:
            try:
                if not conversation_id or not data.get('turn_id'):
                    raise ElicitationStateError('This question has expired. Please send the request again.')
                # Do not create a missing conversation on the answer path, and never use a
                # browser-supplied question/schema as the authority for validating a reply.
                conversation = cosmos_conversations_container.read_item(
                    item=conversation_id, partition_key=conversation_id,
                )
                if conversation.get('user_id') != user_id:
                    raise ElicitationStateError('This question has expired. Please send the request again.')
                if isinstance(prior_elicitation, dict) and (
                    prior_elicitation.get('conversation_id') not in (None, '', conversation_id)
                    or prior_elicitation.get('turn_id') not in (None, '', turn_id)
                ):
                    raise ElicitationContextError('The clarification belongs to a different turn.')
                response = data.get('elicitation_response')
                if not isinstance(response, dict):
                    raise ElicitationContextError('The question response must be an object.')
                answer_context = data.get('elicitation_context')
                if response.get('action') in ('decline', 'cancel'):
                    response = {'action': response['action'], 'content': {}}
                    answer_context = {}
                try:
                    fingerprint_data = json.dumps(
                        {'response': response, 'context': answer_context or {}},
                        sort_keys=True, ensure_ascii=False, allow_nan=False,
                    ).encode('utf-8')
                except (TypeError, ValueError) as exc:
                    raise ElicitationContextError('The answer contains an invalid value.') from exc
                if len(fingerprint_data) > ELICITATION_CONTEXT_BYTE_LIMIT:
                    raise ElicitationContextError('The answer is too large. Shorten it and try again.')
                fingerprint = hashlib.sha256(fingerprint_data).hexdigest()
                question_id = data.get('elicitation_id')
                question_revision = data.get('elicitation_revision')
                submission_id = data.get('elicitation_submission_id')
                if (
                    all(value is None for value in (question_id, question_revision, submission_id))
                    and isinstance(prior_elicitation, dict)
                    and prior_elicitation.get('elicitation_id') is not None
                ):
                    # Older upstream clients return the question envelope. Only its
                    # identity is used; its schema, labels, and message are never trusted.
                    question_id = prior_elicitation.get('elicitation_id')
                    question_revision = prior_elicitation.get('revision')
                    submission_id = 'legacy_' + hashlib.sha256(
                        f'{question_id}:{question_revision}:{fingerprint}'.encode('utf-8')
                    ).hexdigest()
                submission = claim_elicitation_submission(
                    user_id, conversation_id, turn_id,
                    fingerprint, elicitation_id=question_id,
                    revision=question_revision, submission_id=submission_id,
                )
                if _legacy_turn(submission['record'].get('turn_context'), submission.get('outcome')):
                    # A question asked while planning with the removed legacy contract.
                    release_elicitation_submission(submission)
                    return _legacy_plan_response()
                if submission.get('replayed'):
                    _conversation_context_for_run({
                        **submission['record']['turn_context'], 'conversation_id': conversation_id,
                    }, user_id, settings)
                    return _sse(_elicitation_outcome_events(
                        submission['outcome'], submission['record']['turn_context'],
                        user_id, conversation_id,
                    ))
                pending = submission['record']
                if submission.get('outcome'):
                    turn_context = deepcopy(pending['prepared']['turn_context'])
                else:
                    turn_context = deepcopy(pending['turn_context'])
                    if request_time_zone and not turn_context.get('time_zone'):
                        turn_context['time_zone'] = request_time_zone
                    question = pending['question']
                    validated, normalized_context = normalize_elicitation_answer(
                        question, response, answer_context,
                        user_id, conversation_id, settings=settings,
                    )
                    answered = answered_question_record(question, validated, normalized_context)
                    if isinstance(question.get('workflow_schedule'), dict):
                        answered.update(_workflow_schedule_answer_fields(
                            question['workflow_schedule'], validated, settings,
                        ))
                    if isinstance(question.get(TYPED_CHOICE_SPEC_FIELD), dict):
                        answered.update(_typed_choice_answer_fields(question[TYPED_CHOICE_SPEC_FIELD], validated))
                    turn_context['answered_questions'] = [
                        *(turn_context.get('answered_questions') or []),
                        answered,
                    ]
                    if len(json.dumps(turn_context['answered_questions']).encode('utf-8')) > ELICITATION_CONTEXT_BYTE_LIMIT:
                        raise ElicitationContextError('This turn has too much answer context. Start a new request with a shorter summary.')
                    if validated['action'] == ELICITATION_ACTION_ACCEPT:
                        turn_context['seeds'] = merge_elicitation_context(turn_context['seeds'], normalized_context)
                        if any((item or {}).get('references') for item in (normalized_context or {}).values()):
                            pending_scope = {'state': 'stated', 'origin': 'form'}
                    allow_elicitation = validated['action'] == ELICITATION_ACTION_ACCEPT
                # These values come from the original turn, not the answer request. In
                # particular a local answer prompt cannot replace the main prompt/model.
                message = turn_context['user_message']
                seeds = turn_context['seeds']
                answered_record = turn_context['answered_questions']
                validate_clarification_answers(answered_record)
                _conversation_context_for_run({
                    **turn_context, 'conversation_id': conversation_id,
                }, user_id, settings)
                approval_mode = turn_context.get('approval_mode', '')
                if not settings.get('chat_orchestration_allow_user_approval_override', True):
                    approval_mode = ''
                if turn_context.get('requires_fresh_review'):
                    approval_mode = 'manual'
                replan_hint = turn_context.get('replan_hint', '')
                revision = pending['question']['revision'] + 1
                resolve_elicitation_references(
                    seeds.get('elicitation_references') or [],
                    user_id, conversation_id, settings=settings,
                )
            except ElicitationStateError as exc:
                release_elicitation_submission(submission)
                if (
                    exc.code == 'elicitation_expired'
                    and not isinstance(prior_elicitation, dict)
                    and not any(key in data for key in (
                        'elicitation_id', 'elicitation_revision', 'elicitation_submission_id',
                    ))
                ):
                    return jsonify({'error': exc.message, 'code': exc.code}), 400
                return jsonify({'error': exc.message, 'code': exc.code}), exc.status_code
            except ElicitationContextError as exc:
                release_elicitation_submission(submission)
                payload = {'error': 'The answers were not valid.', 'details': [exc.message]}
                if exc.field:
                    payload['field_errors'] = {exc.field: exc.message}
                return jsonify(payload), 400
            except ConversationContextError:
                release_elicitation_submission(submission)
                return jsonify({
                    'error': 'Conversation context changed or is unavailable. Create a new request.',
                }), 409
            except exceptions.CosmosResourceNotFoundError:
                release_elicitation_submission(submission)
                return jsonify({
                    'error': 'This question has expired. Please send the request again.',
                    'code': 'elicitation_expired',
                }), 409
            except Exception as exc:
                release_elicitation_submission(submission)
                log_event(
                    '[ORCHESTRATION] Clarification could not be resumed.',
                    extra={
                        **workflow_log_context(conversation_id=conversation_id),
                        'stage': 'clarification_resume', **exception_log_fields(exc),
                    }, level=logging.ERROR,
                )
                return jsonify({'error': 'The answer could not be checked. Please retry.'}), 503

        # Capture stable caller identity now; resolve the model only after the stream
        # restores the original turn's canonical seeds.
        identity = _request_identity(user_id)
        planner_model = None
        planning_holder = {}

        def close_planning_resources():
            try:
                if planner_model is not None:
                    planner_model.close()
            finally:
                release_elicitation_submission(submission)

        def generate():
            nonlocal turn_context, seeds, answered_record, approval_mode, replan_hint, planner_model
            resolved_conversation_id = conversation_id
            try:
                if submission:
                    _authorize_context_conversation(conversation_id, user_id)
                    resolved_conversation_id, created = conversation_id, False
                else:
                    resolved_conversation_id, created = _ensure_conversation(
                        conversation_id, user_id
                    )
                if not resolved_conversation_id:
                    yield build_error_event('That conversation could not be opened.')
                    return
                input_check = check_chat_content(
                    orchestration_input_text(message, answered_record),
                    "chat_input", user_id=user_id, settings=settings,
                )
                if input_check.blocked:
                    record_blocked_chat_attempt(input_check, user_id, resolved_conversation_id)
                    yield build_error_event(input_check.notice, resolved_conversation_id)
                    return
                if input_check.metadata:
                    turn_context[CHECK_METADATA] = input_check.metadata
                turn_context.update({'conversation_id': resolved_conversation_id, 'revision': revision})
                if revision and not submission and not turn_context.get('regeneration_of_run_id'):
                    previous_selection = get_latest_turn_run(resolved_conversation_id, user_id, turn_id)
                    if previous_selection:
                        if previous_selection.get('user_message') != message:
                            raise ConversationContextError('This turn changed. Submit a new request.')
                        _restore_turn_selections(turn_context, previous_selection)
                        seeds = turn_context['seeds']
                        answered_record = turn_context['answered_questions']
                prepared = new_planning_attempt(
                    _planning_request(turn_context, data), turn_id,
                    _text(data.get('planning_submission_id')) or _text(data.get('elicitation_submission_id'))
                    or f'{turn_id}:{revision}',
                    revision=revision,
                )
                message_id, message_fingerprint, scope_record = _save_turn_message(
                    resolved_conversation_id, user_id, turn_id, message,
                    previous=turn_context, prompt_selection=turn_context.get('prompt_selection'),
                    content_check=input_check.metadata,
                    image_references=image_reference_provenance_from_seeds(seeds),
                    planning=prepared,
                    source_scope=_turn_source_scope_record(pending_scope, seeds),
                )
                # What the planner is told about this turn's sources: state, origin and
                # counts, never the ids (they are the selected sources themselves).
                seeds['source_scope'] = source_scope_summary(
                    scope_record or {}, source_scope_request(seeds), message_id=message_id,
                )
                claim, owned = claim_planning_attempt(
                    cosmos_messages_container, resolved_conversation_id, message_id, prepared,
                    retry=turn_context.get('requires_fresh_review') is True, continuation=is_reply,
                    retry_failed_submission=is_reply or not data.get('planning_submission_id'),
                )
                planning_holder.update({
                    'conversation_id': resolved_conversation_id, 'user_id': user_id,
                    'turn_id': turn_id, 'message_id': message_id, 'claim_id': claim['claim_id'],
                    'owned': owned,
                    'submission_id': claim['submission_id'],
                })
                _authorize_context_conversation(resolved_conversation_id, user_id)
                if planning_was_cancelled(
                    cosmos_orchestration_runs_container, resolved_conversation_id, user_id,
                    turn_id, claim['submission_id'],
                ):
                    cancel_planning_attempt(
                        cosmos_messages_container, resolved_conversation_id, message_id, turn_id,
                        submission_id=claim['submission_id'],
                    )
                    planning_holder['owned'] = owned = False
                turn_context['user_message_id'] = message_id
                turn_context['user_message_fingerprint'] = message_fingerprint
                if owned:
                    saved_model = {
                        key: claim['request'][key] for key in MODEL_FIELDS if claim['request'].get(key)
                    }
                    if saved_model and not seeds.get('agent') and seeds.get('model_routing') != 'auto':
                        seeds = {**seeds, 'model': saved_model}
                    turn_context['seeds'] = seeds
                    _touch_conversation(resolved_conversation_id, user_id)
                    _mirror_planned_turn(
                        resolved_conversation_id, user_id, message_id, turn_context, required=True,
                    )
                    log_event(
                        '[ORCHESTRATION] Initial planning question saved.',
                        extra={
                            **workflow_log_context(conversation_id=resolved_conversation_id, turn_id=turn_id),
                            'stage': 'planning_admission', 'status': 'saved',
                        },
                    )
                if created or not conversation_id:
                    # Announced with the same event the chat stream uses, so the client
                    # adopts a new conversation's id by the path it already knows.
                    yield build_conversation_metadata_event(
                        resolved_conversation_id, _text(message, 80)
                    )
                yield serialize_sse({
                    **build_user_message_persisted_stream_payload(resolved_conversation_id, message_id),
                    'turn_id': turn_id, 'server_managed': True,
                    'planning_submission_id': claim['submission_id'],
                })
                if not owned:
                    yield serialize_sse({
                        'type': 'orchestration_turn', 'done': True,
                        'turn': _planning_turn_row(
                            resolved_conversation_id, user_id, message_id, turn_id, include_request=True,
                        ),
                    })
                    return
                if submission and submission.get('outcome'):
                    outcome = submission['outcome']
                    _validate_turn_memory_context(turn_context, user_id, resolved_conversation_id)
                    if outcome['kind'] == 'plan':
                        _persist_planned_turn(
                            outcome['document'], turn_context, user_id, resolved_conversation_id, submission,
                            before_commit=lambda: _require_planning_owner(planning_holder),
                        )
                    complete_elicitation_submission(submission)
                    yield from _elicitation_outcome_events(outcome, turn_context, user_id, resolved_conversation_id)
                    return

                observed_pending = None
                current_revision = revision
                planning_base = None
                if submission or turn_context.get('regeneration_of_run_id'):
                    snapshot = _conversation_context_for_run({
                        **turn_context, 'conversation_id': resolved_conversation_id,
                    }, user_id, settings)
                else:
                    previous = get_latest_turn_run(resolved_conversation_id, user_id, turn_id)
                    observed_pending = get_pending_elicitation(
                        user_id, resolved_conversation_id, turn_id,
                    )
                    if observed_pending and observed_pending.get('status') != 'completed':
                        pending_context = observed_pending['turn_context']
                        if _legacy_turn(pending_context):
                            yield serialize_sse({'error': LEGACY_PLAN_MESSAGE, 'code': LEGACY_PLAN_CODE})
                            return
                        if pending_context['user_message'] != message:
                            raise ConversationContextError('This turn changed. Submit a new request.')
                        _conversation_context_for_run({
                            **pending_context, 'conversation_id': resolved_conversation_id,
                        }, user_id, settings)
                        yield from _elicitation_outcome_events(
                            {'kind': 'elicitation', 'document': observed_pending['question']},
                            pending_context, user_id, resolved_conversation_id,
                        )
                        return
                    if observed_pending:
                        completed = (observed_pending.get('submissions') or [])[-1:]
                        completed_plan = (completed[0].get('outcome') or {}).get('document') if completed else None
                        if completed_plan and (
                            not previous or int(completed_plan.get('revision') or 0) > int(previous.get('revision') or 0)
                        ):
                            previous = get_orchestration_run(
                                completed_plan['run_id'], user_id, resolved_conversation_id,
                            )
                            if not previous:
                                raise ConversationContextError('The last plan could not be opened. Submit a new request.')
                    if previous:
                        planning_base = read_revision_run(
                            previous['run_id'], user_id, resolved_conversation_id,
                        )
                        if (
                            planning_base.get('edit_version') or planning_base.get('started_at')
                            or planning_base.get('status') not in ('draft', 'awaiting_approval', 'approved')
                        ):
                            raise PlanRevisionError(
                                'Use the plan editor to revise this plan, or send a new request.',
                                current_run_id=planning_base.get('superseded_by_run_id') or planning_base['run_id'],
                            )
                        if previous.get('user_message') != message:
                            raise ConversationContextError('This turn changed. Submit a new request.')
                        snapshot = _conversation_context_for_run(previous, user_id, settings)
                        current_revision = max(revision, int(previous.get('revision') or 0) + 1)
                        _restore_turn_selections(turn_context, previous)
                        seeds = turn_context['seeds']
                        answered_record = turn_context['answered_questions']
                    else:
                        snapshot = _load_conversation_snapshot(
                            resolved_conversation_id, user_id, settings, turn_id=turn_id,
                            before_message_id=message_id,
                        )
                turn_context['conversation_context'] = snapshot
                turn_context['revision'] = current_revision
                # The workflow catalog is rebuilt for every planning pass, so a reply or replan
                # never plans against a stale one.
                turn_context.pop('workflow_planning', None)
                validate_clarification_answers(answered_record)
                resolve_elicitation_references(
                    seeds.get('elicitation_references') or [],
                    user_id, resolved_conversation_id, settings=settings,
                )
                _save_regeneration_inputs(turn_context, user_id, resolved_conversation_id)
                action_catalog = resolve_action_catalog(
                    user_id, seeds=seeds, settings=settings,
                    user_groups=seeds.get('active_group_ids') or None,
                    user_roles=identity.get('user_roles') or [],
                )
                planning_identity = dict(identity)
                if isinstance(seeds.get('agent'), dict) and seeds['agent'].get('name'):
                    planning_identity['user_enable_agents'] = True
                try:
                    planner_model = resolve_orchestration_model(
                        settings, user_id=user_id, seeds=seeds, planner=True,
                        identity_context=planning_identity,
                    )
                    seeds['model'] = planner_model.answer_model_selection()
                    seeds['apply_model_persona'] = planner_model.answer_model_persona_enabled()
                    turn_context['original_seeds'] = {
                        **(turn_context.get('original_seeds') or seeds),
                        'model': dict(seeds['model']),
                    }
                    frozen_request = _planning_request(turn_context, data)
                    frozen_request.pop('message')
                    _update_planning_owner(planning_holder, request=frozen_request, revision=current_revision)
                except (ValueError, PermissionError, PlannerError, AzureError) as exc:
                    log_event(
                        '[ORCHESTRATION] The planner model could not be selected.',
                        level=logging.WARNING, extra={'error_type': type(exc).__name__},
                    )
                    yield build_error_event(
                        'The selected model is unavailable. Choose an enabled model you can access.',
                        resolved_conversation_id,
                    )
                    return
                conversation_document = _authorize_context_conversation(resolved_conversation_id, user_id)
                if seeds.get('public_workspace_selection'):
                    prepare_public_chat_scope(
                        seeds, user_id, settings, resolve_public_chat_workspace_ids, conversation_document,
                    )
                services = _orchestration_services(
                    user_id, resolved_conversation_id, settings=settings,
                )
                seeds = resolve_conversation_attachments(
                    message, user_id, resolved_conversation_id, seeds=seeds, settings=settings,
                )
                selected_candidates = None
                source_scopes = {} if workflow_configured else None
                if seeds.get('document_ids'):
                    selected_candidates, _probed = resolve_candidate_documents(
                        message, user_id, seeds=seeds,
                        conversation_id=resolved_conversation_id, settings=settings,
                    )
                    selected_candidates = enrich_planner_candidates(
                        selected_candidates, user_id, conversation_id=resolved_conversation_id,
                        seeds=seeds, source_scopes=source_scopes,
                        selected_source_context_reader=services.selected_source_context_reader,
                    )
                selected_sources = [
                    item['planning_source'] for item in selected_candidates or []
                    if item.get('planning_source')
                ]
                for source in selected_sources:
                    if source['document_id'] in (seeds.get('resolved_attachment_ids') or []):
                        source['resolved_attachment'] = True
                resolved_conversations = {'references': []}
                if seeds.get('conversation_references'):
                    resolved_conversations = _conversation_resolver()(
                        user_id, seeds['conversation_references'],
                        query=message, destination_id=resolved_conversation_id,
                    ) or {'references': []}
                seeds['planning_source_revisions'] = {
                    **{item['document_id']: item['revision'] for item in selected_sources},
                    **{
                        item['id']: item['revision']
                        for item in (resolved_conversations.get('references') or [])
                        if isinstance(item, dict) and item.get('id') and item.get('revision')
                    },
                }
                turn_context['seeds'] = deepcopy(seeds)
                log_event(
                    '[ORCHESTRATION_CONTEXT] Prepared selected sources for planning.',
                    extra={
                        **workflow_log_context(conversation_id=resolved_conversation_id, turn_id=turn_id),
                        'stage': 'source_preparation', 'selected_source_count': len(selected_sources),
                        'inspected_source_count': sum(
                            item['inspection']['status'] == 'inspected' for item in selected_sources
                        ),
                        'limited_source_count': sum(
                            item['inspection']['status'] == 'limited' for item in selected_sources
                        ),
                    },
                )
                memory_request = build_elicitation_user_request(message, answered_record)
                memory_context = load_orchestration_memory(
                    user_id, conversation_document,
                    memory_request, settings=settings, seeds=seeds,
                    expected_audience=turn_context.get('memory_audience'),
                    conversation_context=snapshot,
                )
                turn_context['memory_audience'] = memory_context['audience']
                turn_context['memory_scope'] = memory_context['scope']
                for notice in memory_context['notices']:
                    yield build_planning_thought(notice)
                context_ids = (
                    {item['id'] for item in snapshot['messages']}
                    if turn_context.get('requires_fresh_review') else None
                )
                scope_messages = _conversation_source_scopes(resolved_conversation_id, user_id)
                effective_scopes = effective_source_scopes(scope_messages)
                ledger = _load_ledger(
                    resolved_conversation_id, user_id, settings, message_ids=context_ids,
                    scope_messages=scope_messages,
                )
                # What is done to answer this message is recorded from here on.
                turn_ledger = open_turn_ledger(
                    settings, cosmos_orchestration_runs_container, resolved_conversation_id, user_id, turn_id,
                )
                planning_holder['turn_ledger'] = turn_ledger
                all_runs = list_conversation_runs(resolved_conversation_id, user_id, limit=50, strict=True)
                resolution = resolve_conversation_request(
                    message, snapshot, settings=settings, answered_questions=answered_record,
                    planner_model=planner_model, seeds=seeds, memory_context=memory_context,
                    selected_sources=selected_sources,
                    previous_source_requests=ledger.get('runs') or [], earlier_runs=all_runs,
                    conversation_id=resolved_conversation_id, turn_id=turn_id,
                    ledger=turn_ledger,
                    provider_wait_notice=planning_holder.get('provider_wait_notice'),
                    provider_wait_cancelled=planning_holder.get('provider_wait_cancelled'),
                )
                log_event(
                    '[ORCHESTRATION_PLANNER] Resolved request with saved memory context.',
                    extra={
                        **workflow_log_context(conversation_id=resolved_conversation_id, turn_id=turn_id),
                        'stage': 'request_resolution', 'status': memory_context['status'],
                        'outcome': resolution['relationship'],
                        # What the resolver decided, typed (from 1.0.200): no message ids.
                        'requires_retrieval': resolution.get('requires_retrieval'),
                        'source_requirement': resolution.get('source_requirement'),
                        'message_count': len(resolution.get('message_ids') or ()),
                        'memory_context_included': bool(memory_context['context_messages']),
                        'clarification_answer_count': len(answered_record),
                    },
                )
                reasoning_adjustments = build_model_reasoning_metadata(
                    planner_model, 'planner',
                ).get('reasoning_adjustments', [])
                if reasoning_adjustments:
                    yield build_reasoning_adjustment_event(reasoning_adjustments)
                planning_usage = _sum_token_usage(
                    turn_context.get('planning_token_usage'), resolution.get('token_usage')
                )
                turn_context['planning_token_usage'] = planning_usage
                if (
                    resolution.get('relationship') == 'clarification'
                    and resolution.get('source_requirement') == 'historical_originals'
                    and referenced_source_scopes(resolution, ledger)
                ):
                    # A missing-source question is not an admission outcome when the
                    # resolver supplied one exact historical source set. Restore and
                    # reauthorize that set below, then let the main planner run.
                    resolution['relationship'] = 'follow_up'
                    resolution['requires_retrieval'] = True
                    resolution['clarification'] = ''
                if resolution['relationship'] == 'clarification':
                    if not allow_elicitation:
                        raise PlannerError(
                            'A required choice is still unresolved. Start a new request with that choice.'
                            if selected_sources else
                            'Select or paste the text you want to use, then create a new request.',
                            reason='conversation_target_required',
                        )
                if resolution['relationship'] == 'clarification':
                    # One author asks the person about the work: the planner, which knows the
                    # capabilities, agents and actions this request has (from 0.261.514). The
                    # resolver reads the conversation only, and asked which source to use for
                    # a request an available action could answer. Its question goes to the
                    # planner as an open question, with what the resolver said it was about;
                    # the planner asks it, as its own question, or plans the work.
                    resolution['open_question'] = resolution['clarification']
                    resolution['relationship'] = 'follow_up' if resolution.get('message_ids') else 'new_topic'
                    resolution['clarification'] = ''
                    # What the resolver said about sources was about a request it did not
                    # resolve, so it limits nothing (from 1.0.247): whether to retrieve is
                    # undecided, as for a request with nothing to resolve, and the planner
                    # decides. Original sources the request needs are still required.
                    resolution['requires_retrieval'] = None
                    if resolution.get('source_requirement') == 'conversation_only':
                        resolution['source_requirement'] = 'none'
                    if resolution['relationship'] == 'new_topic' and not answered_record:
                        resolution['resolved_message'] = message
                    turn_ledger.append(
                        'resolve', 'server', 'observation', code='resolver_question_given_to_planner',
                        outcome='open_question',
                    )
                    log_event(
                        '[ORCHESTRATION_PLANNER] The resolver\'s question was given to the planner.',
                        extra={
                            **workflow_log_context(conversation_id=resolved_conversation_id, turn_id=turn_id),
                            'stage': 'request_resolution', 'outcome': resolution['relationship'],
                            'selected_source_count': len(selected_sources or ()),
                            'history_message_count': len(snapshot.get('messages') or ()),
                        },
                    )

                effective_message = resolution['resolved_message']
                turn_context['request_resolution'] = resolution
                turn_context['resolved_message'] = effective_message
                def source_scope_question(exc):
                    """The source form, offering the documents the named turns read."""
                    elicitation = normalize_elicitation({
                        'message': exc.message,
                        # Its answer is the turn's answer on which sources (from 1.0.224).
                        'clarification_context': {'reason': 'source_selection'},
                        'requested_schema': {
                            'type': 'object',
                            'properties': {
                                'source_documents': {
                                    'type': 'array',
                                    'title': 'Source documents',
                                    'items': {'type': 'string'},
                                    'minItems': 1,
                                },
                            },
                            'required': ['source_documents'],
                        },
                        'ui_hints': {
                            'fields': {
                                'source_documents': {
                                    'input': 'files',
                                    'candidate_ids': [
                                        reference['id']
                                        for reference in exc.continuation_candidates
                                    ],
                                },
                            },
                        },
                    }, run_id=None, revision=current_revision,
                        candidate_references=exc.continuation_candidates)
                    _require_planning_owner(planning_holder)
                    outcome = _save_pending_elicitation(
                        elicitation, turn_context, user_id, resolved_conversation_id, turn_id,
                        submission=submission, expected_pending=observed_pending,
                    )
                    yield from _elicitation_outcome_events(
                        outcome, turn_context, user_id, resolved_conversation_id,
                    )

                def check_source_scopes(required=False):
                    check_referenced_source_scopes(
                        resolution, ledger, effective_scopes,
                        state=(seeds.get('source_scope') or {}).get('state'),
                        current=source_scope_request(seeds), user_id=user_id,
                        conversation_id=resolved_conversation_id, settings=settings,
                        turn_id=turn_id, required=required,
                    )

                try:
                    check_source_scopes()
                except CatalogResolutionError as exc:
                    if exc.code not in SOURCE_SCOPE_FORM_CODES:
                        raise
                    yield from source_scope_question(exc)
                    return
                effective_request = build_elicitation_user_request(effective_message, answered_record)
                if effective_request != memory_request:
                    memory_context = load_orchestration_memory(
                        user_id, _authorize_context_conversation(resolved_conversation_id, user_id),
                        effective_request, settings=settings, seeds=seeds,
                        expected_audience=turn_context['memory_audience'],
                        conversation_context=snapshot,
                    )
                    turn_context['memory_scope'] = memory_context['scope']
                    for notice in memory_context['notices']:
                        yield build_planning_thought(notice)
                else:
                    _validate_turn_memory_context(turn_context, user_id, resolved_conversation_id)
                if selected_candidates is not None:
                    candidates = selected_candidates
                elif not conversation_retrieval_allowed(resolution, message, seeds):
                    candidates = []
                else:
                    candidates, _probed = resolve_candidate_documents(
                        effective_request, user_id, seeds=seeds,
                        conversation_id=resolved_conversation_id, settings=settings,
                    )
                if selected_candidates is None:
                    candidates = enrich_planner_candidates(
                        candidates, user_id, conversation_id=resolved_conversation_id, seeds=seeds,
                        source_scopes=source_scopes,
                    )
                if seeds.get('image_generation') or seeds.get('image_references'):
                    seeds = resolve_image_reference_candidates(
                        seeds, user_id, resolved_conversation_id, candidates=candidates, settings=settings,
                    )
                else:
                    seeds = {
                        **seeds,
                        'image_reference_documents': [],
                        'image_reference_messages': [],
                    }
                turn_context['seeds'] = seeds
                signals = build_conversation_signals(
                    snapshot['messages'], message, truncated=snapshot['truncated'],
                    message_ids=resolution['message_ids'],
                )
                allowed_user_urls = conversation_user_urls(
                    message, snapshot, resolution['message_ids'], answered_record
                )
                signals['urls'] = allowed_user_urls

                authorized = _authorized_document_ids(candidates, seeds)
                labels = _document_labels(candidates)

                yield build_planning_thought('Deciding what this question needs.')
                agent_catalog = resolve_agent_catalog(
                    user_id, seeds=seeds, settings=settings,
                    user_groups=seeds.get('active_group_ids') or None,
                ) if planning_identity.get('user_enable_agents', True) else []
                workflow_planning = None
                if workflow_planning_configured(settings):
                    workflow_planning = build_workflow_planning_context(
                        settings, user_id=user_id,
                        user_info={
                            'userId': user_id,
                            'email': identity.get('user_email'),
                            'roles': identity.get('user_roles') or [],
                        },
                        conversation=conversation_document,
                        time_zone=turn_context.get('time_zone'),
                        documents=workflow_planning_documents(
                            source_scopes, labels, seeds.get('document_ids'),
                        ),
                        # Ranks a workflow the request names first when a plan may start one.
                        request_text=f'{message}\n{effective_request}',
                        # The links a proposed task that reads linked pages may name, and whether
                        # this user may read linked pages at all (from 1.0.320).
                        user_urls=allowed_user_urls,
                        url_access_allowed=is_url_access_enabled_for_user(
                            settings, user_roles=identity.get('user_roles') or [],
                        ),
                        # The workspaces a hand-off's workspace query may search, each rechecked
                        # on the server; only read when hand-offs are open to the user.
                        scope_seeds={
                            'doc_scope': seeds.get('doc_scope') or 'all',
                            'active_group_ids': list(seeds.get('active_group_ids') or []),
                            'active_public_workspace_ids': list(seeds.get('active_public_workspace_ids') or []),
                        },
                    )
                    turn_context['workflow_planning'] = workflow_planning

                context = build_planner_context(
                    effective_message, candidates=candidates, seeds=seeds, ledger=ledger,
                    signals=signals, agents=agent_catalog, original_message=message,
                    request_resolution=resolution, actions=action_catalog,
                    answered_questions=answered_record,
                    memory_context=memory_context,
                    selected_sources=selected_sources,
                    time_zone=turn_context.get('time_zone'),
                )
                if answered_record:
                    context['answered_now'] = answered_record
                context['person_words'] = {
                    'read_messages': _messages_the_person_typed(resolved_conversation_id, user_id),
                }

                # Every plan uses the one contract; a legacy turn was refused before this point.
                contract_version = DEPENDENCY_PLAN_CONTRACT_VERSION
                if services.document_transform_candidate_reader is not None:
                    chat_attachment_ids = {
                        item['id'] for item in seeds.get('elicitation_references') or []
                        if item.get('kind') == 'chat_attachment'
                    }
                    seeds['document_transform_references'] = services.document_transform_candidate_reader(
                        [candidate['document_id'] for candidate in candidates
                         if candidate['document_id'] not in chat_attachment_ids],
                    )
                    turn_context['seeds'] = deepcopy(seeds)
                    context['document_transform_references'] = deepcopy(seeds['document_transform_references'])
                retained_runs, retained = _offered_results(
                    all_runs, resolution, context_ids, services.results,
                    conversation_id=resolved_conversation_id, user_id=user_id,
                )
                if retained['unavailable_count']:
                    yield build_planning_thought(
                        'Some saved results are no longer accessible and are not offered as inputs.',
                    )
                existing_results = retained['aliases']
                # What each offered result is, for the planner only: never saved with the turn.
                context['retained_result_details'] = retained.get('details') or {}
                context['retained_result_documents'] = retained.get('documents') or {}
                if retained['runs_not_offered']:
                    context['retained_results_lineage'] = {'runs_not_offered': retained['runs_not_offered']}
                turn_context['result_aliases'] = {
                    alias: reference.to_dict() for alias, reference in existing_results.items()
                }
                # Every assistant message the resolver names is associated with its kept answer,
                # whether or not this turn also reads sources (from 1.0.200).
                if resolution['message_ids']:
                    selected_messages = _validate_saved_conversation_context(
                        snapshot, resolved_conversation_id, user_id,
                        full_message_ids=resolution['message_ids'],
                    )
                    conversation_results = selected_conversation_results(
                        retained_runs, existing_results, services.results, selected_messages,
                    )
                    if conversation_results:
                        resolution['conversation_results'] = conversation_results
                if resolution.get('acts_on'):
                    # An answer it acts on is held to the same rule (from 1.0.262).
                    answer_ids = list(acts_on_answer_ids(resolution['acts_on'], all_runs).values())
                    resolution['acts_on'], changed = acts_on_as_shown(
                        resolution['acts_on'], all_runs,
                        _answers_as_they_stand(answer_ids, resolved_conversation_id, user_id),
                    )
                    if changed:
                        resolution['acts_on_not_offered'] = resolution.get('acts_on_not_offered', 0) + changed
                context['export_catalog'] = _admitted_export_catalog(
                    user_id, resolved_conversation_id, settings=settings, services=services,
                )
                turn_context['planner_contract_version'] = contract_version
                capability_request_context = _capability_request_context(
                    user_id, planning_identity, message, agent_catalog,
                    action_catalog,
                    allowed_user_urls=allowed_user_urls,
                    **workflow_planning_option(_planning_with_turn_facts(
                        workflow_planning, answered_record, settings=settings, retained_runs=all_runs,
                        user_id=user_id, conversation_id=resolved_conversation_id, turn_id=turn_id,
                    )),
                    **services.capability_request_bindings(),
                )
                capability_request_context['image_reference_documents'] = (
                    seeds.get('image_reference_documents') or []
                )
                capability_request_context['image_reference_messages'] = (
                    seeds.get('image_reference_messages') or []
                )
                def request_plan():
                    return plan_request(
                        effective_message, context, resolved_conversation_id, user_id,
                        settings=settings,
                        approval_mode=approval_mode,
                        authorized_document_ids=authorized,
                        replan_hint=replan_hint or None,
                        revision=current_revision,
                        allow_elicitation=allow_elicitation,
                        turn_id=turn_id, seeds=seeds, document_labels=labels,
                        request_context=capability_request_context,
                        planner_model=planner_model,
                        contract_version=contract_version, existing_results=existing_results,
                        export_catalog=context['export_catalog'],
                        composition_profiles=composition_profiles(),
                        ledger=turn_ledger,
                        provider_wait_notice=planning_holder.get('provider_wait_notice'),
                        provider_wait_cancelled=planning_holder.get('provider_wait_cancelled'),
                    )

                try:
                    kind, plan = request_plan()
                except PlannerError as exc:
                    if (
                        exc.code != 'referenced_source_set_requires_restore'
                        or not referenced_source_scopes(resolution, ledger)
                    ):
                        raise
                    # The planner asked for sources the named turns read while this turn reads
                    # none of them: the person chooses, offered what those turns read.
                    try:
                        check_source_scopes(required=True)
                    except CatalogResolutionError as form:
                        if form.code not in SOURCE_SCOPE_FORM_CODES:
                            raise
                        yield from source_scope_question(form)
                        return
                    raise

                planning_usage = _sum_token_usage(planning_usage, plan.get('token_usage'))
                turn_context['planning_token_usage'] = planning_usage
                if kind == 'elicitation':
                    plan['revision'] = current_revision
                    _require_planning_owner(planning_holder)
                    outcome = _save_pending_elicitation(
                        plan, turn_context, user_id, resolved_conversation_id, turn_id,
                        submission=submission, expected_pending=observed_pending,
                    )
                    yield from _elicitation_outcome_events(
                        outcome, turn_context, user_id, resolved_conversation_id,
                    )
                    return

                plan['revision'] = current_revision
                outcome = {'kind': kind, 'document': plan}
                if submission:
                    outcome = prepare_elicitation_outcome(submission, kind, plan, turn_context)
                _persist_planned_turn(
                    plan, turn_context, user_id, resolved_conversation_id, submission,
                    expected_previous_run=planning_base,
                    before_commit=lambda: _require_planning_owner(planning_holder),
                )
                if submission:
                    complete_elicitation_submission(submission)
                yield from _elicitation_outcome_events(
                    outcome, turn_context, user_id, resolved_conversation_id,
                )

            except PlanningStateError as exc:
                yield serialize_sse({'error': exc.public_message, 'code': exc.code, 'done': True})
            except PlanRevisionError as exc:
                payload, _status = _plan_edit_error(exc)
                yield serialize_sse(payload)
            except ConversationResolutionError as exc:
                log_event(
                    '[ORCHESTRATION] The conversational request could not be interpreted.',
                    level=logging.WARNING,
                    extra={
                        'stage': 'request_resolution', 'reason': exc.reason,
                        'attempt': exc.attempts, 'error_type': type(exc).__name__,
                        'resource': f"conversation:{hashlib.sha256(resolved_conversation_id.encode('utf-8')).hexdigest()}",
                    },
                )
                limited = model_limit_stop(exc, settings, 'Your request was not planned')
                yield build_error_event(
                    limited['message'], resolved_conversation_id, code=limited['code'], limit=limited['limit'],
                ) if limited else build_error_event(
                    'The conversation could not be interpreted. Please retry your request.',
                    resolved_conversation_id,
                )
            except ConversationContextError as exc:
                log_event(
                    '[ORCHESTRATION] Conversation context could not be used for planning.',
                    level=logging.WARNING, extra={'error_type': type(exc).__name__},
                )
                yield build_error_event(
                    'Conversation context could not be used. Retry or create a new plan.',
                    conversation_id,
                )
            except PlannerError as exc:
                limited = model_limit_stop(exc, settings, 'Your request was not planned')
                if limited:
                    yield build_error_event(
                        limited['message'], resolved_conversation_id, code=limited['code'],
                        stage=exc.stage, attempt=exc.attempt, limit=limited['limit'],
                    )
                    return
                yield build_error_event(
                    exc.message, resolved_conversation_id,
                    code=exc.code, stage=exc.stage, rule=exc.rule, attempt=exc.attempt,
                )
            except OrchestrationMemoryError as exc:
                yield build_error_event(exc.message, resolved_conversation_id)
            except ModelCatalogError as exc:
                log_event('[ORCHESTRATION] Model routing failed.', level=logging.WARNING, extra={'code': exc.code})
                yield build_error_event(exc.public_message, resolved_conversation_id)
            except (CatalogResolutionError, CapabilityResolutionError) as exc:
                log_event(
                    '[ORCHESTRATION] Capability context could not be loaded.',
                    level=logging.WARNING, extra={
                        **workflow_log_context(
                            conversation_id=resolved_conversation_id,
                            turn_id=turn_id,
                        ),
                        'reason': 'capability_context_failed', 'validation_code': getattr(exc, 'code', None),
                        'error_type': type(exc).__name__,
                    },
                )
                yield build_error_event(exc.message, resolved_conversation_id)
            except SharedOrchestrationError as exc:
                yield build_error_event(exc.message, conversation_id)
            except ConversationReferenceError as exc:
                yield build_error_event(exc.public_message, resolved_conversation_id)
            except Exception as exc:
                log_event(
                    '[ORCHESTRATION] Planning failed.',
                    extra={
                        **workflow_log_context(conversation_id=resolved_conversation_id),
                        'stage': 'planning_stream', **exception_log_fields(exc),
                    }, level=logging.ERROR,
                )
                yield build_error_event('The request could not be planned or saved. Please retry.', conversation_id)
            finally:
                close_planning_resources()

        return _stream_planning(
            _regeneration_planning_events(generate(), turn_context),
            planning_holder, turn_context, user_id, settings, _run_saved_plan,
        )

    @bp.route("/api/v2/orchestration/runs/<run_id>/editor", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def orchestration_plan_editor(run_id):
        """Read the current revision and paged history without approving or pausing it."""
        try:
            settings = get_settings()
            user_id, conversation_id = _plan_edit_identity(request.args.to_dict(), settings)
            before = request.args.get('before_revision')
            if before is not None:
                if len(before) > 10 or not before.isdecimal():
                    raise PlanRevisionError('Invalid history cursor.', code='invalid_request', status_code=400)
                before = int(before)
            record = read_revision_run(run_id, user_id, conversation_id, follow_current=True)
            return jsonify({'editor': plan_editor_state(record, user_id, before_revision=before)})
        except (PlanRevisionError, ConversationContextError, AzureError) as exc:
            payload, status = _plan_edit_error(exc)
            return jsonify(payload), status

    @bp.route("/api/v2/orchestration/runs/<run_id>/edit", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def orchestration_begin_plan_edit(run_id):
        """Acquire a durable manual approval hold before editing."""
        try:
            settings = get_settings()
            data = request.get_json(silent=True)
            user_id, conversation_id = _plan_edit_identity(data, settings)
            if set(data) - {'conversation_id', 'plan_id', 'edits', 'expected_version'}:
                raise PlanRevisionError('Invalid edit request fields.', code='invalid_request', status_code=400)
            record = read_revision_run(run_id, user_id, conversation_id)
            _refuse_workflow_replay_revision(record)
            _conversation_context_for_run(record, user_id, settings)
            record = begin_plan_edit(
                run_id, user_id, conversation_id, plan_id=data.get('plan_id'),
                edits=data.get('edits'), expected_version=data.get('expected_version'),
            )
            return jsonify({'editor': plan_editor_state(record, user_id)})
        except (PlanRevisionError, ConversationContextError, AzureError) as exc:
            payload, status = _plan_edit_error(exc)
            return jsonify(payload), status

    @bp.route("/api/v2/orchestration/runs/<run_id>/revisions", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def orchestration_revise_plan(run_id):
        """Ask, answer a planner question, restore a version, or discard a pending change."""
        claim = None
        try:
            settings = get_settings()
            data = request.get_json(silent=True)
            user_id, conversation_id = _plan_edit_identity(data, settings)
            # The same id rule as the diagram, chart and image assist routes, checked before any
            # plan is read. The id is stored on the editor's chat turns and echoed back to it.
            try:
                normalize_submission_id(data.get('submission_id'))
            except SubmissionIdError as exc:
                raise PlanRevisionError(str(exc), code='invalid_request', status_code=400) from exc
            record = read_revision_run(run_id, user_id, conversation_id)
            _refuse_workflow_replay_revision(record)
            snapshot = _conversation_context_for_run(record, user_id, settings)
            claim = claim_plan_revision(run_id, user_id, conversation_id, data)
            identity = _request_identity(user_id, seeded_agent=(record.get('seeds') or {}).get('agent'))
            references = None
            conversation_references = None
            if not claim.get('replayed') and (
                claim['request'].get('references') or claim['request'].get('conversation_references')
            ):
                # Checked for this user now, before anything streams, so a stale or
                # unreadable reference is a plain 4xx that leaves the plan unchanged. A
                # replay returns its stored turn and is never checked or merged again.
                conversation_doc = _authorize_context_conversation(conversation_id, user_id)
                if claim['request'].get('references'):
                    references = resolve_plan_edit_references(
                        claim['record'], claim['request']['references'], user_id, settings,
                        conversation=conversation_doc,
                    )
                if claim['request'].get('conversation_references'):
                    conversation_references = resolve_plan_edit_conversation_references(
                        claim['record'], claim['request']['conversation_references'], user_id,
                        conversation_id=conversation_id, query=claim['request'].get('instruction') or '',
                    )
        except (PlanRevisionError, ConversationContextError, ElicitationContextError, ConversationReferenceError, AzureError) as exc:
            release_plan_revision(claim)
            payload, status = _plan_edit_error(exc)
            return jsonify(payload), status

        def generate_revision():
            try:
                if claim.get('replayed'):
                    saved = read_revision_run(
                        claim['outcome_run_id'], user_id, conversation_id, follow_current=True,
                    )
                else:
                    yield build_planning_thought('Updating the plan without running it.')
                    result_options = _plan_result_options(claim['record'], user_id, settings)
                    outcome = build_plan_edit_outcome(
                        claim['record'], claim['request'], user_id, settings,
                        identity=identity, conversation_context=snapshot,
                        conversation=_authorize_context_conversation(conversation_id, user_id),
                        ledger=_load_ledger(conversation_id, user_id, settings),
                        references=references,
                        conversation_references=conversation_references,
                        result_alias_facts=_result_alias_facts(conversation_id, user_id),
                        person_messages=_messages_the_person_typed(conversation_id, user_id),
                        **result_options,
                    )
                    _conversation_context_for_run(record, user_id, settings)
                    _validate_turn_memory_context(
                        outcome.get('turn_context') or record, user_id, conversation_id,
                    )
                    if outcome['kind'] == 'plan':
                        outcome['document'] = validate_edited_plan(
                            outcome['document'], outcome['turn_context'], user_id,
                            get_settings(), identity,
                            result_alias_facts=_result_alias_facts(conversation_id, user_id),
                            **result_options,
                        )
                    saved = complete_plan_revision(claim, **outcome)
                    if (outcome.get('turn_context') or {}).get('source_scope_restated'):
                        _restate_turn_source_scope(conversation_id, user_id, outcome['turn_context'])
                _validate_turn_memory_context(saved, user_id, conversation_id)
                yield _plan_editor_event(saved, user_id)
            except (
                PlanRevisionError, ConversationContextError, ElicitationContextError,
                PlannerError, CatalogResolutionError, CapabilityResolutionError, OrchestrationMemoryError, AzureError,
                ResultContractError, PermissionError, ScreeningError, OutputError, OutputStorageError,
                ExternalIdentityServiceError, ExternalConfigurationServiceError,
            ) as exc:
                payload, _status = _plan_edit_error(exc)
                yield serialize_sse(payload)
            finally:
                release_plan_revision(claim)

        streamed = _sse(stream_with_context(generate_revision()))
        streamed.call_on_close(lambda: release_plan_revision(claim))
        return streamed

    @bp.route("/api/v2/orchestration/runs/<run_id>/retry", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def orchestration_retry(run_id):
        settings = get_settings()
        if not _orchestration_enabled(settings):
            return jsonify({'error': 'Chat orchestration is not enabled.'}), 403
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401
        data = request.get_json(silent=True)
        conversation_id = data.get('conversation_id') if isinstance(data, dict) else None
        # ``automatic`` is the client saying nobody clicked. The server then decides whether
        # this attempt may be followed without sign-off; a click is never held to that rule.
        automatic = False
        if isinstance(data, dict) and 'automatic' in data:
            if type(data['automatic']) is not bool:
                return jsonify({'error': 'Invalid retry request.', 'code': 'invalid_request'}), 400
            automatic = data['automatic']
            data = {key: value for key, value in data.items() if key != 'automatic'}
        continued = {}

        def validate_retry(record):
            if _is_workflow_replay_run(record):
                raise RecoveryError(
                    _workflow_replay_run_message(),
                    code=WORKFLOW_REPLAY_RUN_MANAGED_CODE, status_code=409,
                )
            if automatic:
                decision, reason = _automatic_continuation(
                    record, recovery_projection(record), user_id, settings,
                )
                if decision is not None and (
                    (decision['kind'] == 'available_information')
                    != (data.get('use_available_information') is True)
                ):
                    decision, reason = None, 'not_eligible'
                if decision is None:
                    log_automatic_continuation(None, reason, record, path=OFFER_PATH_RETRY_REQUEST)
                    raise RecoveryError(
                        'This attempt is not continued automatically. Review it and retry if you want to.',
                        code='automatic_continuation_unavailable',
                    )
                continued.update(decision=decision, record=record)
            return _validate_retry_context(record, user_id, settings, preparing=True)

        try:
            child = prepare_retry(
                run_id, user_id, data,
                authorize=lambda: _authorize_context_conversation(conversation_id, user_id),
                validate=validate_retry,
                message_container=cosmos_messages_container,
            )
            if continued:
                log_automatic_continuation(
                    continued['decision'], None, continued['record'], successor_run_id=child['id'],
                    path=OFFER_PATH_RETRY_REQUEST,
                )
            return jsonify({'run': _run_detail_row(child)}), 200
        except RecoveryError as exc:
            payload = {'error': exc.message, 'code': exc.code}
            if exc.recovery:
                payload['recovery'] = exc.recovery
            if exc.current_run_id:
                payload['current_run_id'] = exc.current_run_id
            return jsonify(payload), exc.status_code
        except (ConversationContextError, PermissionError, LookupError):
            return jsonify({'error': 'Run not found.', 'code': 'not_found'}), 404
        except Exception as exc:
            log_event(
                '[ORCHESTRATION_RUNS] Recovery preparation failed closed.',
                extra={'run_id': run_id, 'error_type': type(exc).__name__}, level=logging.ERROR,
            )
            return jsonify({'error': 'Saved progress could not be verified. Please retry.', 'code': 'recovery_unavailable'}), 503

    def _run_saved_plan(data, *, chained=False):
        """One execution-admission boundary for reviewed and server-owned Auto plans.

        ``chained`` is set for an attempt this server started after a failed one. The request
        that started the first attempt logs the turn once, when the last one has ended.
        """
        settings = get_settings()
        if not _orchestration_enabled(settings):
            return jsonify({'error': 'Chat orchestration is not enabled.'}), 403

        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        if not isinstance(data, dict) or 'plan' in data:
            return jsonify({'error': 'Run the saved plan by its ID, not a submitted plan.'}), 400
        run_id = _text(data.get('run_id'))
        conversation_id = _text(data.get('conversation_id'))
        if not run_id:
            return jsonify({'error': 'A run id is required.'}), 400

        try:
            record = get_orchestration_run(run_id, user_id, conversation_id=conversation_id, strict=True)
        except AzureError as exc:
            log_event(
                '[ORCHESTRATION_RUNS] Execution admission could not read the saved plan.',
                level=logging.ERROR, extra={'run_id': run_id, 'error_type': type(exc).__name__},
            )
            return jsonify({'error': 'The saved plan is unavailable. Please retry.'}), 503
        if not record:
            # Ownership is enforced inside the store, so a run belonging to somebody else is
            # indistinguishable from one that does not exist. That is the intent.
            return jsonify({'error': 'Run not found.'}), 404
        if _is_workflow_replay_run(record):
            # Never run a frozen replay with this session's roles; its workflow run drives it.
            return jsonify(_workflow_replay_run_payload()), 409

        plan = record.get('plan') or {}
        try:
            contract_version = plan_contract_version(plan)
        except PlanValidationError as exc:
            payload, status = _plan_edit_error(exc)
            return jsonify(payload), status
        if record.get('started_at') or record.get('status') in (PLAN_STATUS_RUNNING, PLAN_STATUS_COMPLETED):
            return jsonify({'error': 'This plan has already been run.', 'code': 'already_run'}), 409

        conversation_id = conversation_id or _text(record.get('conversation_id'))
        try:
            snapshot = _conversation_context_for_run(record, user_id, settings)
            services = _orchestration_services(
                user_id, conversation_id or record['conversation_id'], settings=settings,
            )
            existing_results = admitted_result_aliases(record, services.results)
            workflow_planning = _current_workflow_planning(record, user_id, settings, conversation_id)
            if record.get('retry_of_run_id'):
                if data.get('edits'):
                    raise CheckpointError('recovery_changed')
                _validate_retry_context(record, user_id, settings)
        except CheckpointError as exc:
            log_event(
                '[ORCHESTRATION_RUNS] Execution resume refused changed recovery state.',
                level=logging.WARNING, extra={
                    **workflow_log_context(
                        run_id=run_id, conversation_id=conversation_id,
                        turn_id=record.get('turn_id'),
                    ),
                    'stage': exc.stage or 'execution_resume',
                    'validation_code': exc.code, 'validation_rule': exc.validation_rule,
                    'producer_capability_id': exc.producer_capability_id,
                },
            )
            # The checkpoint's own code says which of those it was (from 1.0.61): the server ends
            # an attempt of its own that can never pass, and hands back one that can.
            return jsonify({
                'error': 'Saved progress or access changed. Create a new plan.', 'code': 'recovery_unavailable',
                'reason_code': exc.code,
            }), 409
        except ConversationContextError as exc:
            # Which message of the plan's saved conversation is not what it was, by what
            # happened to it and whose it is. Not logged before 0.261.514.
            log_event(
                '[ORCHESTRATION_RUNS] Execution admission refused a changed conversation.',
                level=logging.WARNING, extra={
                    **workflow_log_context(
                        run_id=run_id, conversation_id=conversation_id, turn_id=record.get('turn_id'),
                    ),
                    'stage': 'execution_admission', 'validation_code': 'plan_changed',
                    'validation_rule': getattr(exc, 'reason', None),
                    'message_role': getattr(exc, 'role', None),
                    'attempt_index': record.get('attempt_index') or 1,
                },
            )
            return jsonify({
                'error': 'Conversation context changed or is unavailable. Create a new plan.',
                'code': 'plan_changed',
            }), 409
        except (
            ResultContractError, PermissionError, ScreeningError, OutputError, OutputStorageError,
            ExternalIdentityServiceError, ExternalConfigurationServiceError,
        ) as exc:
            payload, status = _plan_edit_error(exc)
            return jsonify(payload), status
        except AzureError as exc:
            log_event(
                '[ORCHESTRATION] Could not load conversation context for execution.',
                level=logging.ERROR, extra={'error_type': type(exc).__name__},
            )
            return jsonify({'error': 'Conversation history could not be loaded. Please retry.'}), 503
        # A record without a saved snapshot is hydrated once. Finalization validates this
        # exact snapshot rather than silently loading a different history and discarding it.
        record = {**record, 'conversation_context': snapshot}

        seeds = record.get('seeds') if isinstance(record.get('seeds'), dict) else {}
        try:
            resolve_elicitation_references(
                seeds.get('elicitation_references') or [],
                user_id, conversation_id, settings=settings,
            )
        except ElicitationContextError as exc:
            return jsonify({
                'error': 'Some accepted answer context is no longer available.',
                'code': 'plan_changed',
                'details': [exc.message],
            }), 409

        user_message = _text(record.get('user_message')) or _text(
            (plan.get('intent') or {}).get('summary')
        )
        input_check = check_chat_content(
            orchestration_input_text(user_message, record.get("answered_questions")),
            "chat_input", user_id=user_id, settings=settings,
        )
        if input_check.blocked:
            record_blocked_chat_attempt(input_check, user_id, conversation_id)
            return jsonify({"error": input_check.notice, "blocked": True}), 422
        if input_check.metadata:
            _save_turn_message(
                conversation_id, user_id, record["turn_id"], record["user_message"],
                previous=record,
                content_check={
                    **input_check.metadata,
                    "source": {"kind": "orchestration_turn", "run_id": run_id},
                },
            )
        allowed_user_urls = revision_allowed_urls({
            **record, 'user_message': user_message, 'conversation_context': snapshot,
        })

        # Captured out here, on the request thread, and closed over by the generator. A
        # streamed response's generator body runs after the view has returned, so reading
        # the session from inside it would be reading a context that is already gone.
        identity = _request_identity(user_id, seeded_agent=seeds.get('agent'))
        agent_execution_identity = capture_execution_identity(user_id, conversation_id)

        # Resolved again rather than read back off the plan. Planning and running are
        # separate requests, and an agent the user could reach when the plan was made is not
        # necessarily one they can reach now -- the same reason document authorization is
        # rechecked before the answer is composed. Still once per run, never per step.
        try:
            agent_catalog = resolve_agent_catalog(
                user_id, seeds=seeds, settings=settings,
                user_groups=seeds.get('active_group_ids') or None,
            ) if identity.get('user_enable_agents', True) else []
            action_catalog = resolve_action_catalog(
                user_id, seeds=seeds, settings=settings,
                user_groups=seeds.get('active_group_ids') or None,
                user_roles=identity.get('user_roles') or [],
            )
            effective_plan = apply_plan_edits(
                deepcopy(plan), data.get('edits', record.get('edit_narrowing')),
                existing_results=existing_results, contract_version=contract_version,
                export_catalog=services.export_catalog(), composition_profiles=composition_profiles(),
            )
            required_steps = {
                step['capability_id'] for step in effective_plan.get('steps') or []
                if step.get('enabled', True)
            }
            available_steps = set(resolve_available_capability_ids(
                settings, allowed_ids=settings.get('chat_orchestration_enabled_capabilities'),
                candidate_ids=required_steps,
                request_context=_capability_request_context(
                    user_id, identity, user_message, agent_catalog, action_catalog,
                    allowed_user_urls=allowed_user_urls,
                    **workflow_planning_option(workflow_planning),
                    **services.capability_request_bindings(),
                ),
                contract_version=contract_version, export_catalog=services.export_catalog(),
            ))
            if required_steps - available_steps:
                return jsonify({
                    'error': 'A planned operation is no longer available. Review or recreate the plan.',
                    'code': 'plan_changed',
                }), 409
        except (
            CatalogResolutionError, CapabilityResolutionError, AzureError,
            ExternalIdentityServiceError, ExternalConfigurationServiceError,
        ) as exc:
            log_event(
                '[ORCHESTRATION] Execution capability context could not be loaded.',
                level=logging.WARNING, extra={'reason': 'capability_context_failed', 'error_type': type(exc).__name__},
            )
            return jsonify({
                'error': exc.message if isinstance(exc, (CatalogResolutionError, CapabilityResolutionError))
                else 'Available capabilities could not be loaded. Please retry.',
                'code': exc.code if isinstance(exc, CatalogResolutionError) else 'capability_context_unavailable',
            }), 409 if isinstance(exc, CatalogResolutionError) and exc.code == 'selected_agent_unavailable' else 503
        except PlanValidationError as exc:
            payload, status = _plan_edit_error(exc)
            return jsonify(payload), status
        # Bound to this request's identity now; it runs after the attempt, on its worker. A run
        # that paused on results needing this session is continued first; then a failed attempt
        # is followed by its next one, which is also how a run that fails after its pause is.
        @copy_current_request_context
        def after():
            try:
                _continue_waiting_run(run_id, conversation_id or record['conversation_id'], user_id)
            except Exception as exc:
                # The run keeps whatever state it saved; a failed attempt is still followed.
                log_event(
                    '[ORCHESTRATION_RUNS] A paused run could not be continued by its request.',
                    level=logging.ERROR, extra={
                        **workflow_log_context(
                            run_id=run_id, conversation_id=conversation_id or record['conversation_id'],
                        ),
                        'stage': 'session_continuation', **exception_log_fields(exc),
                    },
                )
            # The turn's one summary record is written by its last attempt (from 0.261.514).
            # It was written by the first attempt's request once the second had ended, which
            # was before a third attempt ran.
            followed = False
            if reactive_loop_enabled(settings):
                followed = _continue_failed_run(run_id, conversation_id or record['conversation_id'], user_id, _run_saved_plan)
            if not followed:
                _log_turn_summary(run_id, conversation_id or record['conversation_id'], user_id, settings)

        @copy_current_request_context
        def terminal(frames):
            return _with_turn_continuation(
                frames, run_id, conversation_id or record['conversation_id'], user_id, settings,
            )

        return _prepare_execution_stream(
            record, data, user_id, settings, snapshot, identity, agent_execution_identity, services,
            after=after, terminal=terminal if one_turn_enabled(settings) else None,
            server_continuation=chained,
        )

    @bp.route("/api/v2/orchestration/run", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def orchestration_run():
        """Execute an approved plan, streaming step progress and the answer."""
        return _run_saved_plan(request.get_json(silent=True) or {})

    @bp.route("/api/v2/orchestration/runs/<run_id>/continue", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def orchestration_continue_paused_run(run_id):
        """Continue the caller's own paused run with the session as it is now (from 1.0.19).

        A run whose retained results are authorized against the person's session pauses while
        a step's work is pending, and only a signed-in request can continue it: the scheduler
        has no session and leaves such a run alone (item 83). The request that started the run
        continues it from its worker (``_continue_waiting_run``). When that worker is lost, to a
        restart, a deploy or a scale event, the run read says so (``session_continuation``) and
        the run's own page calls this. Before 1.0.19 nothing continued such a run, and its
        deadline closed it (item 28).

        The claim is the compare-and-swap claim every continuation makes, so a run that is held,
        or that another continuation took first, is refused: a run is never continued twice at
        once. This request's worker then follows the run as its first request did: a run that
        pauses again is continued from here, and a failed attempt is followed by its next one.
        """
        from functions_orchestration_continuation import ContinuationCheckpoints, claim_run_continuation
        from functions_orchestration_execution import HarnessExecutionError, prepare_harness_execution

        settings = get_settings()
        if not _orchestration_enabled(settings):
            return jsonify({'error': 'Chat orchestration is not enabled.'}), 403
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401
        data = request.get_json(silent=True)
        conversation_id = _text(data.get('conversation_id')) if isinstance(data, dict) else None
        if not conversation_id or set(data) != {'conversation_id'}:
            return jsonify({'error': 'Invalid continuation request.', 'code': 'invalid_request'}), 400
        correlation = workflow_log_context(run_id=run_id, conversation_id=conversation_id)
        authorize = lambda: _authorize_context_conversation(conversation_id, user_id)

        def refused(code, message, *, level=logging.WARNING, status=409, **fields):
            log_event(
                '[ORCHESTRATION_RUNS] A paused run was not continued by its page.', level=level,
                extra={
                    **correlation, 'stage': 'session_continuation', 'continued_by': 'page',
                    'validation_code': code, **fields,
                },
            )
            return jsonify({'error': message, 'code': code}), status

        try:
            authorize()
            due = get_orchestration_run(run_id, user_id, conversation_id=conversation_id, strict=True)
            if not due:
                return jsonify({'error': 'Run not found.'}), 404
            if is_legacy_plan(due.get('plan')):
                return _legacy_plan_response()
            if _is_workflow_replay_run(due):
                # Its workflow run drives a frozen replay, never this session.
                return jsonify(_workflow_replay_run_payload()), 409
            if not _page_continuation_due(due):
                return refused(
                    'continuation_not_due', 'This run is not paused for this page to continue.',
                    task_status=due.get('status'),
                )
            owned = None
            for _try in range(_PREPARE_NEXT_TRIES):
                owned = claim_run_continuation(
                    run_id, user_id, conversation_id, authorize=authorize,
                    message_container=cosmos_messages_container,
                )
                if owned is not None:
                    break
                # Taken by another continuation, or written meanwhile without a new write time
                # (a file's state is saved on its run): claimed again only while still due.
                due = get_orchestration_run(run_id, user_id, conversation_id=conversation_id, strict=True)
                if not due or not _page_continuation_due(due):
                    break
            now = datetime.now(timezone.utc)
        except (ConversationContextError, PermissionError):
            return jsonify({'error': 'Run not found.'}), 404
        except (CheckpointError, RecoveryError, PlanRevisionError) as exc:
            return refused(
                'recovery_unavailable', 'Saved progress could not be verified. Reload the run.',
                error_type=type(exc).__name__, validation_rule=getattr(exc, 'code', None),
            )
        except AzureError as exc:
            return refused(
                'run_unavailable', 'The run could not be read. Please retry.', level=logging.ERROR,
                status=503, error_type=type(exc).__name__,
            )
        if owned is None:
            # Held by a live continuation, or taken by one between this read and the claim.
            return refused('continuation_claimed', 'This run is already being continued.')
        record, lease = owned
        try:
            snapshot = _conversation_context_for_run(record, user_id, settings)
            execution = prepare_harness_execution(
                {**record, 'conversation_context': snapshot}, settings=settings,
                identity_context=_request_identity(user_id),
                execution_identity=capture_execution_identity(user_id, conversation_id),
                lease=lease, checkpoint_factory=ContinuationCheckpoints,
            )
        except HarnessExecutionError as exc:
            # Preparation saved its own outcome on the run.
            log_event(
                '[ORCHESTRATION_RUNS] A paused run could not be continued by its page.',
                level=logging.WARNING, extra={
                    **correlation, 'stage': 'session_continuation', 'continued_by': 'page',
                    'execution_code': exc.code, 'durable_status': exc.durable_status,
                    'error_type': type(exc).__name__,
                },
            )
            if exc.durable_status is not None and exc.final_frames:
                return _sse(iter(exc.final_frames), check_settings=settings)
            return jsonify({
                'error': 'The paused run could not be continued. Reload the run to check its saved status.',
                'code': exc.code,
            }), 503
        except Exception as exc:
            # Never turn an unconfirmed claim into permission to modify another worker: the
            # release is fenced by this claim, so a claim lost meanwhile is left alone.
            try:
                lease.close(release=True)
            except Exception as close_error:
                log_event(
                    '[ORCHESTRATION_RUNS] A paused run claim could not be released.',
                    level=logging.WARNING, extra={
                        **correlation, 'stage': 'execution_close', 'error_type': type(close_error).__name__,
                    },
                )
            log_event(
                '[ORCHESTRATION_RUNS] A paused run could not be prepared for its page.',
                level=logging.ERROR, extra={
                    **correlation, 'stage': 'session_continuation', 'continued_by': 'page',
                    'validation_code': getattr(exc, 'code', None), **exception_log_fields(exc),
                },
            )
            return jsonify({
                'error': 'The paused run could not be continued. Reload the run to check its saved status.',
                'code': 'recovery_unavailable',
            }), 503
        except BaseException:
            lease.close()
            raise
        # Continued on this request's worker, which follows the attempt when it ends.
        _follow_attempt(
            execution, run_id=run_id, conversation_id=conversation_id, user_id=user_id, settings=settings,
            followed=reactive_loop_enabled(settings),
        )
        lease_before = due.get('execution_lease') if isinstance(due.get('execution_lease'), dict) else {}
        log_event(
            '[ORCHESTRATION_RUNS] A paused run is continued by its page.',
            extra={
                **correlation, 'stage': 'session_continuation', 'continued_by': 'page',
                # How long nothing had written the run, and whether its last holder's lease
                # had run out rather than been released: a worker lost while holding it.
                'quiet_seconds': _seconds_between(now, due.get('updated_at')),
                'expired_lease': bool(lease_before.get('token')),
                'deadline_remaining_seconds': _seconds_between(due.get('execution_deadline_at'), now),
                'attempt_index': due.get('attempt_index') or 1,
            },
        )

        @copy_current_request_context
        def after():
            try:
                _continue_waiting_run(run_id, conversation_id, user_id)
            except Exception as exc:
                log_event(
                    '[ORCHESTRATION_RUNS] A paused run could not be continued by its request.',
                    level=logging.ERROR, extra={
                        **correlation, 'stage': 'session_continuation', **exception_log_fields(exc),
                    },
                )
            followed = False
            if reactive_loop_enabled(settings):
                followed = _continue_failed_run(run_id, conversation_id, user_id, _run_saved_plan)
            if not followed:
                _log_turn_summary(run_id, conversation_id, user_id, settings)

        @copy_current_request_context
        def terminal(frames):
            return _with_turn_continuation(frames, run_id, conversation_id, user_id, settings)

        return _stream_execution(
            execution, run_id=run_id, conversation_id=conversation_id, settings=settings,
            after=after, terminal=terminal if one_turn_enabled(settings) else None,
        )

    @bp.route("/api/v2/orchestration/cancel/<run_id>", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def orchestration_cancel(run_id):
        """Ask a running plan to stop.

        Recorded on the run rather than signalled in memory, because the request almost
        never reaches the worker holding the stream.
        """
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        data = request.get_json(silent=True) or {}
        conversation_id = _text(data.get('conversation_id'))

        record = get_orchestration_run(run_id, user_id, conversation_id=conversation_id)
        if not record:
            return jsonify({'error': 'Run not found.'}), 404
        if is_legacy_plan(record.get('plan')):
            return _legacy_plan_response()
        if _is_workflow_replay_run(record):
            return jsonify(_workflow_replay_run_payload()), 409

        try:
            conversation_id = conversation_id or record.get('conversation_id')
            request_cancellation(
                run_id, user_id, conversation_id,
                lambda: _authorize_context_conversation(conversation_id, user_id),
            )
        except Exception as exc:
            log_event(f"[ORCHESTRATION] Could not record a cancellation: {exc}",
                      level=logging.ERROR)
            return jsonify({'error': 'The run could not be cancelled.'}), 500

        return jsonify({'success': True, 'run_id': run_id}), 200

    @bp.route("/api/v2/orchestration/questions", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def orchestration_questions():
        if not _orchestration_enabled(get_settings()):
            return jsonify({"questions": [], "csrf_token": get_interaction_csrf_token()}), 200, {"Cache-Control": "no-store"}
        conversation_id = _text(request.args.get("conversation_id"))
        user_id = get_current_user_id()
        try:
            _authorize_context_conversation(conversation_id, user_id)
            questions = list_pending_questions(user_id, conversation_id)
            return jsonify({"questions": questions, "csrf_token": get_interaction_csrf_token()}), 200, {"Cache-Control": "no-store"}
        except ConversationContextError:
            return jsonify({"error": "Conversation not found."}), 404, {"Cache-Control": "no-store"}
        except Exception as error:
            log_event("[ORCHESTRATION_RUNS] Pending questions could not be loaded.",
                      extra={"error_type": type(error).__name__}, level=logging.ERROR)
            return jsonify({"error": "Pending questions could not be loaded."}), 503, {"Cache-Control": "no-store"}

    @bp.route("/api/v2/orchestration/questions/cancel", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def orchestration_cancel_question():
        if request.content_length is None or request.content_length > 8192:
            return jsonify({"error": "Invalid cancellation."}), 400
        body = request.get_json(silent=True)
        if type(body) is not dict or set(body) != {"conversation_id", "turn_id", "elicitation_id", "revision", "csrf_token"}:
            return jsonify({"error": "Invalid cancellation."}), 400
        if type(body["revision"]) is not int:
            return jsonify({"error": "Invalid cancellation."}), 400
        token = session.get("action_credentials_csrf_token") or ""
        if not token or not isinstance(body["csrf_token"], str) or not hmac.compare_digest(token, body["csrf_token"]):
            return jsonify({"error": "Refresh the conversation before cancelling."}), 403
        try:
            user_id = get_current_user_id()
            _authorize_context_conversation(body["conversation_id"], user_id)
            cancel_pending_question(user_id, body["conversation_id"], body["turn_id"], body["elicitation_id"], body["revision"])
            return jsonify({"cancelled": True})
        except ConversationContextError:
            return jsonify({"error": "Conversation not found."}), 404
        except ElicitationStateError as error:
            return jsonify({"error": error.message, "code": error.code}), error.status_code
        except Exception as error:
            log_event("[ORCHESTRATION_RUNS] Question cancellation could not be saved.",
                      extra={"error_type": type(error).__name__}, level=logging.ERROR)
            return jsonify({"error": "The cancellation could not be confirmed. Refresh this conversation."}), 503

    @bp.route("/api/v2/orchestration/runs", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def orchestration_runs():
        """Every run in a conversation, oldest first, for the drawer's map view.

        Lean by default: a row is projected through ``_run_summary_row``, because the map
        draws one line per run and the stored record carries the whole plan. ``include_plan``
        adds the plan back for a caller that genuinely wants it, but still through a
        projection, so neither shape can leak a field the record happens to gain later.
        Runs from the removed legacy plan contract are omitted; their messages remain.
        """
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        conversation_id = _text(request.args.get('conversation_id'))
        if not conversation_id:
            return jsonify({'error': 'A conversation id is required.'}), 400

        try:
            limit = max(1, min(int(request.args.get('limit') or 25), 100))
        except (TypeError, ValueError):
            limit = 25

        include_plan = _text(request.args.get('include_plan')).lower() in ('1', 'true', 'yes')

        try:
            _authorize_context_conversation(conversation_id, user_id)
            runs = list_conversation_runs(conversation_id, user_id, limit=limit, strict=True)
            authorize = lambda: _authorize_context_conversation(conversation_id, user_id)

            def reconciled(run):
                # One run whose saved progress cannot be verified is listed as it is saved,
                # and says so in the log. Before 0.261.514 it failed the whole list.
                try:
                    return reconcile_for_reading(run, authorize)
                except CheckpointError as exc:
                    log_event(
                        '[ORCHESTRATION_RUNS] A listed run could not be reconciled with its saved progress.',
                        level=logging.WARNING, extra={
                            **workflow_log_context(run_id=run.get('id'), conversation_id=conversation_id),
                            'stage': 'run_list', 'validation_code': exc.code,
                            'validation_rule': exc.validation_rule, 'checkpoint_stage': exc.stage,
                            'attempt_index': run.get('attempt_index'),
                            'inherited_checkpoint_count': len(run.get('inherited_checkpoints') or {}),
                        },
                    )
                    return {**run, 'recovery_blocked_code': exc.code}

            runs = [reconciled(run) for run in runs]
            project = _run_detail_row if include_plan else _run_summary_row
            rows = [project(run) for run in runs]
        except ConversationContextError:
            return jsonify({'error': 'Conversation not found.'}), 404
        except (
            OutputError, OutputStorageError, AzureError, ResultContractError,
            ExternalIdentityServiceError, ExternalConfigurationServiceError, ScreeningError,
        ) as exc:
            log_event(
                '[ORCHESTRATION_RUNS] Current output status could not be loaded.',
                level=logging.ERROR,
                extra={
                    **workflow_log_context(conversation_id=conversation_id),
                    'stage': 'run_list', 'error_type': type(exc).__name__,
                    'output_code': exc.code if isinstance(exc, (OutputError, OutputStorageError)) else None,
                },
            )
            return jsonify({'error': 'Current file status is unavailable.', 'code': 'output_status_unavailable'}), 503
        except Exception as exc:
            log_event(
                '[ORCHESTRATION] Could not list runs.', level=logging.ERROR, extra={
                    **workflow_log_context(conversation_id=conversation_id),
                    'stage': 'run_list', 'error_type': type(exc).__name__,
                    'output_code': exc.code if isinstance(exc, OutputUnavailableError) else None,
                },
            )
            return jsonify({'error': 'The run history could not be loaded.'}), 500

        # Both paths go through a projection, so no caller can reach a raw record. The
        # allowlist already excludes the conversation context, the request resolution and the
        # message fingerprint that this route used to strip by name, and it will keep
        # excluding whatever a future field adds to the record until it is named there.
        return jsonify({'runs': rows}), 200

    @bp.route("/api/v2/orchestration/runs/<run_id>", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def orchestration_run_detail(run_id):
        """One stored run in full, so an earlier turn's plan can be reopened.

        This is what makes the map view's rows more than labels: the listing is deliberately
        too lean to render a plan, and the plan is fetched here for the one run the user
        actually opened. Ownership is enforced inside ``get_orchestration_run``, which
        compares ``user_id`` on both the point read and the cross-partition fallback, so a
        guessed run id belonging to somebody else is indistinguishable from a missing one.
        """
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        conversation_id = _text(request.args.get('conversation_id'))
        # Where this read spends its time (from 0.261.546). In one test run it took 20 to 39
        # seconds while files were pending, longer than the page waits, and nothing said
        # which part: the page then never saw the run finish.
        read_started = time.monotonic()
        phases = {}

        def timed(name, started):
            phases[f'{name}_ms'] = int((time.monotonic() - started) * 1000)
            return time.monotonic()

        def log_slow_read(run_record):
            total_ms = int((time.monotonic() - read_started) * 1000)
            if total_ms < RUN_READ_SLOW_MS:
                return
            log_event(
                '[ORCHESTRATION_RUNS] A run read was slow.', level=logging.WARNING, extra={
                    **workflow_log_context(run_id=run_id, conversation_id=run_record.get('conversation_id')),
                    'stage': 'run_detail', 'total_ms': total_ms, **phases,
                    'task_status': run_record.get('status'),
                    'output_count': len(run_record.get('render_output_ids') or []),
                    'failure_count': len(run_record.get('failures') or []),
                    'step_count': len(run_record.get('execution_steps') or []),
                },
            )

        try:
            record = get_orchestration_run(
                run_id, user_id, conversation_id=conversation_id or None, strict=True,
            )
        except Exception as exc:
            log_event(
                '[ORCHESTRATION] Could not read a saved run.', level=logging.ERROR, extra={
                    **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                    'stage': 'run_read', 'error_type': type(exc).__name__,
                },
            )
            return jsonify({'error': 'The run could not be loaded.'}), 500

        if not record:
            return jsonify({'error': 'Run not found.'}), 404

        try:
            mark = timed('read', read_started)
            _authorize_context_conversation(record['conversation_id'], user_id)
            mark = timed('authorize', mark)
            if is_legacy_plan(record.get('plan')):
                return _legacy_plan_response()
            record = reconcile_for_reading(
                record, lambda: _authorize_context_conversation(record['conversation_id'], user_id),
            )
            mark = timed('reconcile', mark)
            public = _run_detail_row(record)
            mark = timed('project', mark)
            decision, reason = _automatic_continuation(
                record, public.get('recovery'), user_id, get_settings(),
            )
            log_continuation_offer(decision, reason, record, public.get('recovery'), path=OFFER_PATH_RUN_READ)
            if decision is not None and not record.get('server_continuation_ended_at'):
                public['recovery'] = {**public['recovery'], 'auto_continue': {'kind': decision['kind']}}
            continuation = _turn_continuation(record, decision, user_id, get_settings())
            timed('continuation', mark)
            log_slow_read(record)
            if continuation is not None:
                # The turn goes on past this failed attempt, so it is not shown as the turn's end.
                public['turn_continues'] = continuation
            if _page_continuation_due(record):
                # Paused for this session with nothing advancing it: the page continues it
                # through the continue route (from 1.0.19). ``since`` is the run's last write, so
                # a page asks once for each quiet spell.
                public['session_continuation'] = {'due': True, 'since': record.get('updated_at')}
        except (ConversationContextError, PermissionError) as exc:
            log_event(
                '[ORCHESTRATION_RUNS] Current access did not permit a saved run projection.',
                level=logging.WARNING, extra={
                    **workflow_log_context(run_id=run_id, conversation_id=record['conversation_id']),
                    'stage': 'run_detail', 'error_type': type(exc).__name__,
                    'output_code': exc.code if isinstance(exc, OutputUnavailableError) else None,
                },
            )
            return jsonify({'error': 'Run not found.'}), 404
        except CheckpointError as exc:
            log_event(
                '[ORCHESTRATION_RUNS] A run could not be reconciled with its saved progress.',
                level=logging.WARNING, extra={
                    **workflow_log_context(run_id=run_id, conversation_id=record['conversation_id']),
                    'stage': 'run_detail', 'validation_code': exc.code,
                    'validation_rule': exc.validation_rule, 'checkpoint_stage': exc.stage,
                },
            )
            return jsonify({'error': 'Saved progress could not be verified.', 'code': 'recovery_unavailable'}), 503
        except (
            OutputError, OutputStorageError, AzureError, ResultContractError,
            ExternalIdentityServiceError, ExternalConfigurationServiceError, ScreeningError,
        ) as exc:
            log_event(
                '[ORCHESTRATION_RUNS] Current output status could not be loaded.',
                level=logging.ERROR, extra={
                    **workflow_log_context(run_id=run_id, conversation_id=record['conversation_id']),
                    'stage': 'run_detail', 'error_type': type(exc).__name__,
                    'output_code': exc.code if isinstance(exc, (OutputError, OutputStorageError)) else None,
                },
            )
            return jsonify({'error': 'Current file status is unavailable.', 'code': 'output_status_unavailable'}), 503
        return jsonify({'run': public}), 200

    @bp.route("/api/v2/orchestration/runs/<run_id>/steps", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def orchestration_run_steps(run_id):
        """One run's steps, for expanding a row in the map view."""
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        conversation_id = _text(request.args.get('conversation_id'))
        try:
            record = get_orchestration_run(run_id, user_id, conversation_id=conversation_id, strict=True)
            if not record:
                return jsonify({'error': 'Run not found.'}), 404
            _authorize_context_conversation(record['conversation_id'], user_id)
            if is_legacy_plan(record.get('plan')):
                return _legacy_plan_response()
            steps = list_run_steps(run_id, user_id=user_id, conversation_id=conversation_id, strict=True)
            reconciled = reconcile_for_reading(record, lambda: _authorize_context_conversation(record['conversation_id'], user_id))
            committed = {
                step['step_id']: step for step in reconciled.get('execution_steps') or []
                if step.get('status') == 'completed' and step.get('checkpoint_available')
            }
            steps = [public_step_record(committed[step['step_id']]) if step.get('step_id') in committed else step for step in steps]
            listed = {step.get('step_id') for step in steps}
            steps.extend(
                public_step_record({**step, 'run_id': run_id})
                for step_id, step in committed.items() if step_id not in listed
            )
            steps.sort(key=lambda step: step.get('step_index', 0))
            if _run_response_removed(reconciled):
                steps = _hide_removed_step_summaries(steps)
        except ConversationContextError:
            return jsonify({'error': 'Run not found.'}), 404
        except Exception as exc:
            log_event(
                '[ORCHESTRATION] Could not list run steps.', level=logging.ERROR, extra={
                    **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                    'stage': 'run_steps', 'error_type': type(exc).__name__,
                },
            )
            return jsonify({'error': 'The run steps could not be loaded.'}), 500

        return jsonify({'run_id': run_id, 'steps': steps}), 200

    @bp.route("/api/v2/orchestration/runs/<run_id>/results/<step_id>", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def orchestration_run_completed_result(run_id, step_id):
        """One completed step's result, listed under a reply that has no answer (from 1.0.255).

        Serves only a step that reply lists as readable: a client names no output and no saved
        reference, so this is not a general reader of results. The run's owner, the conversation
        and every source the result came from are confirmed again on each read, a reply that was
        removed serves nothing, and text checked under other content settings is checked again.
        """
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401

        conversation_id = _text(request.args.get('conversation_id'))

        def unavailable(exc, status, message):
            log_event(
                '[ORCHESTRATION_RUNS] A completed result could not be opened.',
                level=logging.WARNING if status < 500 else logging.ERROR, extra={
                    **workflow_log_context(run_id=run_id, conversation_id=conversation_id, step_id=step_id),
                    'stage': 'completed_result', 'error_type': type(exc).__name__, 'status_code': status,
                },
            )
            return jsonify({'error': message}), status

        try:
            record = get_orchestration_run(run_id, user_id, conversation_id=conversation_id or None, strict=True)
            if not record:
                return jsonify({'error': 'Result not found.'}), 404
            _authorize_context_conversation(record['conversation_id'], user_id)
            if is_legacy_plan(record.get('plan')):
                return _legacy_plan_response()
            # Beside a form the server wrote, a draft it concerns opens the same way (from 1.0.268).
            listed = listed_result(record, step_id) or listed_result(
                {'completed_results': [form_draft(record, step_id) or {}]}, step_id,
            )
            # The reply is always read: one an administrator removed, or that was deleted, serves nothing.
            if listed is None or _run_response_removed({**record, 'chat_content_checked_output': True}):
                return jsonify({'error': 'Result not found.'}), 404
            entry, reference = listed
            settings = get_settings()
            services = _orchestration_services(user_id, record['conversation_id'], settings=settings)
            text, truncated = open_listed_result(entry, reference, services.results, read=read_complete_input)
            decision = check_display_text(
                'step_result', {'text': text}, user_id=user_id, settings=settings,
                stamp=entry.get('display_check'),
            )
        except ConversationContextError:
            return jsonify({'error': 'Result not found.'}), 404
        except (PermissionError, DocumentHeldError) as exc:
            return unavailable(exc, 403, 'Access to this result could not be confirmed.')
        except (ResultContractError, ValueError) as exc:
            return unavailable(exc, 409, 'This result has changed or is no longer complete.')
        except Exception as exc:
            return unavailable(exc, 503, 'This result is temporarily unavailable. Try again.')
        withheld = decision.state == 'withheld'
        response = jsonify({
            'run_id': run_id, 'step_id': step_id, 'title': entry['title'], 'form': entry['form'],
            'state': decision.state if withheld else STATE_SHOWN,
            'text': None if withheld else text, 'truncated': truncated and not withheld,
            **({'notice': decision.notice} if withheld else {}),
        })
        response.headers['Cache-Control'] = 'no-store'
        return response, 200

    def _workflow_proposal_response(run_id, conversation_id, decide):
        """Authorize a workflow proposal request's conversation and run, then answer it with ``decide``.

        A conversation or run the requester cannot open is indistinguishable from a missing one.
        Logs carry hashed ids and the error type only.
        """
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401
        proposals = _workflow_proposals()
        if not conversation_id:
            return jsonify(proposals.error_payload('invalid_request')), 400
        try:
            conversation = _authorize_context_conversation(conversation_id, user_id)
            record = get_orchestration_run(run_id, user_id, conversation_id=conversation_id, strict=True)
            if not record or record.get('conversation_id') != conversation_id:
                return jsonify(proposals.error_payload('run_not_found')), 404
            if is_legacy_plan(record.get('plan')):
                return _legacy_plan_response()
            status, payload = decide(proposals, record, conversation, _proposal_identity(user_id), get_settings())
        except ConversationContextError:
            return jsonify(proposals.error_payload('run_not_found')), 404
        except proposals.ProposalError as exc:
            return jsonify(exc.payload()), exc.status
        except Exception as exc:
            log_event(
                '[ORCHESTRATION] A workflow proposal request could not be completed.', level=logging.ERROR,
                extra={
                    **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                    'stage': 'workflow_proposal', 'error_type': type(exc).__name__,
                },
            )
            return jsonify(proposals.error_payload(proposals.SERVICE_UNAVAILABLE_CODE)), 503
        return jsonify(payload), status

    def _proposal_body():
        body = request.get_json(silent=True)
        return body if isinstance(body, dict) else None

    @bp.route("/api/v2/orchestration/runs/<run_id>/workflow-proposals", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def orchestration_workflow_proposals(run_id):
        """The workflow proposals a run shows, with each one's state and the actions its card offers.

        Only the requester can read them. The full description, every task's instructions
        included, is returned only while the requester may still act on proposals in this
        private conversation.
        """
        def status(proposals, record, conversation, identity, settings):
            return 200, proposals.proposal_status(
                record, conversation, identity=identity, settings=settings,
                response_removed=lambda: _run_response_removed(record),
            )

        return _workflow_proposal_response(run_id, _text(request.args.get('conversation_id')), status)

    @bp.route("/api/v2/orchestration/runs/<run_id>/workflow-proposals/<proposal_id>/accept", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def orchestration_accept_workflow_proposal(run_id, proposal_id):
        """Create a proposal's personal workflow once, paused or enabled, as proposed or as edited."""
        body = _proposal_body()

        def accept(proposals, record, conversation, identity, settings):
            status, payload, created = proposals.accept_proposal(
                record, conversation, proposal_id, body, identity=identity, settings=settings,
                response_removed=lambda: _run_response_removed(record),
            )
            if created is not None and payload.get('state') == 'applied':
                # A revision changed the workflow this conversation created (from 1.0.326).
                log_workflow_update(
                    user_id=identity['user_id'],
                    workflow_id=created.get('id', ''),
                    workflow_name=created.get('name', ''),
                    runner_type=created.get('runner_type'),
                    trigger_type=created.get('trigger_type'),
                )
            elif created is not None:
                log_workflow_creation(
                    user_id=identity['user_id'],
                    workflow_id=created.get('id', ''),
                    workflow_name=created.get('name', ''),
                    runner_type=created.get('runner_type'),
                    trigger_type=created.get('trigger_type'),
                )
            return status, payload

        conversation_id = _text(body.get('conversation_id')) if body is not None else ''
        return _workflow_proposal_response(run_id, conversation_id, accept)

    @bp.route("/api/v2/orchestration/runs/<run_id>/workflow-proposals/<proposal_id>/deny", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def orchestration_deny_workflow_proposal(run_id, proposal_id):
        """Record that the requester declined a proposal. Nothing is created."""
        body = _proposal_body()

        def deny(proposals, record, conversation, identity, settings):
            return proposals.deny_proposal(
                record, conversation, proposal_id, body, identity=identity, settings=settings,
            )

        conversation_id = _text(body.get('conversation_id')) if body is not None else ''
        return _workflow_proposal_response(run_id, conversation_id, deny)

    @bp.route("/api/v2/orchestration/runs/<run_id>/workflow-proposals/<proposal_id>/draft", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def orchestration_workflow_proposal_draft(run_id, proposal_id):
        """A pending proposal as a workflow editor draft, for Edit before accepting. Writes nothing."""
        def draft(proposals, record, conversation, identity, settings):
            return proposals.proposal_draft(
                record, conversation, proposal_id, identity=identity, settings=settings,
                response_removed=lambda: _run_response_removed(record),
            )

        return _workflow_proposal_response(run_id, _text(request.args.get('conversation_id')), draft)

    def _workflow_handoff_response(run_id, conversation_id, decide):
        """Authorize a workflow hand-off request's conversation and run, then answer it with ``decide``.

        A conversation or run the requester cannot open is indistinguishable from a missing one.
        Logs carry hashed ids and the error type only.
        """
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401
        handoffs = _workflow_handoffs()
        if not conversation_id:
            body, code = handoffs.error_payload('invalid_request')
            return jsonify(body), code
        try:
            conversation = _authorize_context_conversation(conversation_id, user_id)
            record = get_orchestration_run(run_id, user_id, conversation_id=conversation_id, strict=True)
            if not record or record.get('conversation_id') != conversation_id:
                body, code = handoffs.error_payload('run_not_found')
                return jsonify(body), code
            if is_legacy_plan(record.get('plan')):
                return _legacy_plan_response()
            status, payload = decide(handoffs, record, conversation, _proposal_identity(user_id), get_settings())
        except ConversationContextError:
            body, code = handoffs.error_payload('run_not_found')
            return jsonify(body), code
        except handoffs.HandoffError as exc:
            return jsonify(exc.payload()), exc.status
        except Exception as exc:
            log_event(
                '[ORCHESTRATION] A workflow hand-off request could not be completed.', level=logging.ERROR,
                extra={
                    **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                    'stage': 'workflow_handoff', 'error_type': type(exc).__name__,
                },
            )
            body, code = handoffs.error_payload(handoffs.SERVICE_UNAVAILABLE_CODE)
            return jsonify(body), code
        return jsonify(payload), status

    @bp.route("/api/v2/orchestration/runs/<run_id>/workflow-handoffs", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def orchestration_workflow_handoffs(run_id):
        """The workflow hand-offs a run shows, with each one's state and the actions its card offers.

        Only the requester can read them. The summary and the document disclosure are returned
        only while the requester may still hand work off in this private conversation.
        """
        def status(handoffs, record, conversation, identity, settings):
            return 200, handoffs.handoff_status(
                record, conversation, identity=identity, settings=settings,
                response_removed=lambda: _run_response_removed(record),
            )

        return _workflow_handoff_response(run_id, _text(request.args.get('conversation_id')), status)

    @bp.route("/api/v2/orchestration/runs/<run_id>/workflow-handoffs/<handoff_id>/accept", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def orchestration_accept_workflow_handoff(run_id, handoff_id):
        """Create a hand-off's one-time workflow disabled, as proposed or as edited, and queue its one run."""
        body = _proposal_body()

        def accept(handoffs, record, conversation, identity, settings):
            status, payload, created = handoffs.accept_handoff(
                record, conversation, handoff_id, body, identity=identity, settings=settings,
                response_removed=lambda: _run_response_removed(record),
            )
            if created is not None:
                log_workflow_creation(
                    user_id=identity['user_id'],
                    workflow_id=created.get('id', ''),
                    workflow_name=created.get('name', ''),
                    runner_type=created.get('runner_type'),
                    trigger_type=created.get('trigger_type'),
                )
            return status, payload

        conversation_id = _text(body.get('conversation_id')) if body is not None else ''
        return _workflow_handoff_response(run_id, conversation_id, accept)

    @bp.route("/api/v2/orchestration/runs/<run_id>/workflow-handoffs/<handoff_id>/deny", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def orchestration_deny_workflow_handoff(run_id, handoff_id):
        """Record that the requester declined a hand-off. Nothing is created or queued."""
        body = _proposal_body()

        def deny(handoffs, record, conversation, identity, settings):
            return handoffs.deny_handoff(
                record, conversation, handoff_id, body, identity=identity, settings=settings,
            )

        conversation_id = _text(body.get('conversation_id')) if body is not None else ''
        return _workflow_handoff_response(run_id, conversation_id, deny)

    @bp.route("/api/v2/orchestration/runs/<run_id>/workflow-handoffs/<handoff_id>/draft", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def orchestration_workflow_handoff_draft(run_id, handoff_id):
        """A pending hand-off as a workflow editor draft, for Edit before accepting. Writes nothing."""
        def draft(handoffs, record, conversation, identity, settings):
            return 200, handoffs.handoff_draft(
                record, conversation, handoff_id, identity=identity, settings=settings,
                response_removed=lambda: _run_response_removed(record),
            )

        return _workflow_handoff_response(run_id, _text(request.args.get('conversation_id')), draft)

    def _plan_replay_response(run_id, conversation_id, decide):
        """Authorize a saved-plan request's settings, conversation and run, then answer it with ``decide``.

        A conversation or run the requester cannot open is indistinguishable from a missing one.
        Every error text is fixed server text. Logs carry hashed ids and the error type only.
        """
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401
        replay = _plan_replay()
        if not conversation_id:
            body, code = replay.plan_replay_error_response('invalid_request')
            return jsonify(body), code
        settings = get_settings()
        try:
            replay.authorize_plan_replay_settings(settings)
            conversation = _authorize_context_conversation(conversation_id, user_id)
            record = get_orchestration_run(run_id, user_id, conversation_id=conversation_id, strict=True)
            if not record or record.get('conversation_id') != conversation_id:
                body, code = replay.plan_replay_error_response('run_not_found')
                return jsonify(body), code
            if is_legacy_plan(record.get('plan')):
                return _legacy_plan_response()
            status, payload = decide(replay, user_id, record, conversation, settings)
        except ConversationContextError:
            body, code = replay.plan_replay_error_response('run_not_found')
            return jsonify(body), code
        except (replay.PlanReplayRefused, replay.PlanReplaySaveError) as exc:
            body, code = replay.plan_replay_error_response(exc.code, exc.public_message, exc.refusals)
            return jsonify(body), code
        except WorkflowPublicValidationError as exc:
            # A reviewed, data-free settings error, such as a schedule below the shared minimum.
            return jsonify({'error': exc.public_message, 'code': exc.code}), 422
        except ValueError as exc:
            log_event(
                '[ORCHESTRATION] A saved-plan workflow request was not valid.', level=logging.WARNING,
                extra={
                    **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                    'stage': 'workflow_plan_replay', 'error_type': type(exc).__name__,
                },
            )
            body, code = replay.plan_replay_error_response('invalid_request')
            return jsonify(body), code
        except Exception as exc:
            log_event(
                '[ORCHESTRATION] A saved-plan workflow request could not be completed.', level=logging.ERROR,
                extra={
                    **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                    'stage': 'workflow_plan_replay', 'error_type': type(exc).__name__,
                },
            )
            body, code = replay.plan_replay_error_response('service_unavailable')
            return jsonify(body), code
        return jsonify(payload), status

    @bp.route("/api/v2/orchestration/runs/<run_id>/plan-replay", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def orchestration_plan_replay_preview(run_id):
        """Every step a completed plan would repeat as a saved workflow, with any refusals. Writes nothing."""
        def preview(replay, user_id, record, conversation, settings):
            freeze = replay.freeze_source_run(record, conversation, user_id, settings)
            return 200, replay.build_plan_replay_preview(freeze, settings)

        return _plan_replay_response(run_id, _text(request.args.get('conversation_id')), preview)

    @bp.route("/api/v2/orchestration/runs/<run_id>/plan-replay", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def orchestration_create_plan_replay(run_id):
        """Save a completed plan, frozen as previewed, as a personal workflow that repeats it.

        The workflow is created paused unless the requester turned it on in the dialog.
        """
        body = _proposal_body()

        def create(replay, user_id, record, conversation, settings):
            result = replay.create_plan_replay_workflow(
                user_id, run_id, body, settings,
                read_run=lambda *_args: record,
                read_conversation=lambda _conversation_id: conversation,
            )
            workflow = result.get('workflow') or {}
            if result.get('created'):
                log_workflow_creation(
                    user_id=user_id,
                    workflow_id=workflow.get('id', ''),
                    workflow_name=workflow.get('name', ''),
                    runner_type=workflow.get('runner_type'),
                    trigger_type=workflow.get('trigger_type'),
                )
            return (201 if result.get('created') else 200), result

        conversation_id = _text(body.get('conversation_id')) if body is not None else ''
        return _plan_replay_response(run_id, conversation_id, create)

    @bp.route("/api/v2/orchestration/runs/<run_id>/workflow-runs", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def orchestration_workflow_run_links(run_id):
        """The saved workflow runs a run's plan started, each with its status when read.

        Only the requester can read them, and only in a private conversation while they may still
        start workflows from chat; otherwise every link is unavailable, with no name and no ids.
        A conversation or run the requester cannot open is indistinguishable from a missing one.
        Nothing is written. Logs carry hashed ids and the error type only.
        """
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401
        links = _workflow_run_links()
        conversation_id = _text(request.args.get('conversation_id'))
        if not conversation_id:
            return jsonify(links.error_payload('invalid_request')), 400
        try:
            conversation = _authorize_context_conversation(conversation_id, user_id)
            record = get_orchestration_run(run_id, user_id, conversation_id=conversation_id, strict=True)
            if not record or record.get('conversation_id') != conversation_id:
                return jsonify(links.error_payload('run_not_found')), 404
            if is_legacy_plan(record.get('plan')):
                return _legacy_plan_response()
            payload = links.workflow_run_links(
                record, conversation, identity=_proposal_identity(user_id), settings=get_settings(),
                response_removed=lambda: _run_response_removed(record),
            )
        except ConversationContextError:
            return jsonify(links.error_payload('run_not_found')), 404
        except Exception as exc:
            log_event(
                '[ORCHESTRATION] The workflow run links could not be loaded.', level=logging.ERROR,
                extra={
                    **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                    'stage': 'workflow_run_links', 'error_type': type(exc).__name__,
                },
            )
            return jsonify(links.error_payload(links.SERVICE_UNAVAILABLE_CODE)), 503
        return jsonify(payload), 200

    @bp.route("/api/v2/orchestration/workflow-runs/status", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required('allow_user_workflows')
    @workflow_user_required
    def orchestration_workflow_run_status():
        """Status rows for the saved workflow runs the requester's chats started.

        With one ``conversation_id``, the rows are that chat's runs, newest request first. Without
        one, they are the requester's runs still in flight, still waiting to post back, or posted
        in the last ten minutes. Each row reads only the requester's own runs and carries fixed
        codes and labels, never a run's output or error text. Nothing is written.
        """
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated'}), 401
        status = _workflow_run_status()
        conversation_values = request.args.getlist('conversation_id')
        try:
            payload = status.workflow_run_status_payload(user_id, conversation_values)
        except status.WorkflowRunStatusError as exc:
            body, code = exc.payload()
            return jsonify(body), code
        except Exception as exc:
            conversation_id = conversation_values[0] if len(conversation_values) == 1 else None
            log_event(
                '[ORCHESTRATION] The workflow run status could not be loaded.', level=logging.ERROR,
                extra={
                    **workflow_log_context(conversation_id=conversation_id),
                    'stage': 'workflow_run_status', 'error_type': type(exc).__name__,
                },
            )
            body, code = status.WorkflowRunStatusError(status.STATUS_UNAVAILABLE_CODE).payload()
            return jsonify(body), code
        return jsonify(payload), 200
