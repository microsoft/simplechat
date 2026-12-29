# functions_orchestration_attempt_follow.py
"""Following an orchestration attempt, whoever drives it.

Version: 1.0.413
Implemented in: 1.0.413

An attempt that pauses is continued, an attempt that fails is followed by the next one, and an
answer that states a gap may be held while the planner decides whether to gather again. Until
1.0.413 this lived in ``route_backend_orchestration`` and only a signed-in request did it: a run
the scheduler resumed, a run a form's answer continued and a workflow's task ended with their
first failure.

Every driver now ends its attempt here (``follow_ended_attempt``) and says what it holds
(``AttemptDriver``). What may follow a failed attempt is decided where it was
(``automatic_continuation``); a driver only leaves alone an attempt it does not hold enough to
run (``attempt_needs``), which then stays the person's to start.
"""

import logging
import os
import time
import uuid
from collections.abc import Callable
from contextvars import Context, copy_context
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import partial, wraps
from types import MappingProxyType

from azure.core import MatchConditions
from azure.core.exceptions import AzureError
from azure.cosmos import exceptions
from flask import copy_current_request_context, has_request_context

import config
from action_credential_deadline import execution_deadline, form_waits_over
from agent_execution_context import (
    capture_execution_identity, current_workflow_identity, workflow_scope_check,
)
from functions_appinsights import exception_log_fields, log_event, workflow_log_context
from functions_gap_loop import (
    GAP_CANNOT_BE_FILLED, gap_decision, GAP_DECISION_UNAVAILABLE, GAP_GATHER, GAP_NO_PLAN_ACCEPTED,
    gap_round_facts, gap_statements, GAP_TURN_CALL_BUDGET, NOT_ATTRIBUTED, turn_rounds,
)
from functions_orchestration_attempt_inputs import (
    _admit_attempt, _prepare_attempt, AttemptRefused,
    _authorize_context_conversation, _confirming_conversation_reads, _conversation_context_for_run,
    _conversation_source_scopes,
    _is_workflow_replay_run, _load_ledger, _messages_the_person_typed, _plan_result_options,
    _request_identity, _result_alias_facts, _revision_workflow_planning, _validate_retry_context,
    _workflow_replay_run_message, WORKFLOW_REPLAY_RUN_MANAGED_CODE,
)
from functions_orchestration_checkpoint_errors import CheckpointError
from functions_orchestration_checkpoints import HOLDING_FAILURE_CODES, orchestration_answer_message_id
from functions_orchestration_collaboration import (
    is_orchestration_backing, log_mirror_failure, mirror_orchestration_answer,
)
from functions_orchestration_confirmation import Confirmation
from functions_orchestration_context import ConversationContextError, build_run_ledger
from functions_orchestration_correction import turn_call_budget
from functions_orchestration_external_sources import EXTERNAL_SOURCE_CAPABILITIES
from functions_orchestration_failures import AUTHOR_STATEMENT_STANDS
from functions_orchestration_field_requests import PERSON_CAPABILITIES
from functions_orchestration_plan_editing import build_plan_edit_outcome
from functions_orchestration_plan_revisions import PlanRevisionError
from functions_orchestration_plan_successor import (
    ATTEMPT_OUTCOME_OBSERVATION, PLAN_REVISION_ACCEPTED, PlanRevision, refused_content_producers, RENDER_CONTENT_REFUSED,
)
from functions_orchestration_planner_client import PlannerError
from functions_orchestration_progress import (
    answer_held, ANSWER_STATES_GAP_CODE, automatic_continuation, CLOSED_NEWER_TURN, CLOSED_NOT_FOLLOWED,
    CLOSED_START_LATE, CLOSED_START_REFUSED, gather_again_enabled, held_answer_continuation, HELD_ANSWER_KIND,
    held_result,
    HOLD_ENDING_REASONS, is_hold_delivery, log_automatic_continuation, log_continuation_offer,
    OFFER_PATH_STREAM_END, one_turn_enabled, OUTCOME_CLOSED, OUTCOME_NEEDS_APPROVAL, reactive_loop_enabled,
    repeated_correction_finding, round_limit, within_start_window,
)
from functions_orchestration_recovery import (
    accepted_plan_revision, checkpoint_store, close_server_continuation, hand_back_server_continuation,
    prepare_held_answer, prepare_retry, reconcile_for_reading, recovery_projection, RecoveryError,
    refused_plan_revision, return_unstarted_retry, revision_basis, runs_plan_of, settle_held_answer,
    successor_reused_step_ids,
)
from functions_orchestration_runs import (
    claim_run_follow, claim_turn_record, FOLLOW_BUSY, FOLLOW_CLAIMED, follow_tries_left, get_latest_turn_run,
    get_orchestration_run, leave_run_follow, release_run_follow, update_orchestration_run,
)
from functions_orchestration_schema import (
    failed_reply_closing, PLAN_STATUS_FAILED, PLAN_STATUS_WAITING, PlanValidationError, turn_disposition,
    TURN_DISPOSITIONS, TURN_SERVER_CONTINUES,
)
from functions_orchestration_timing import initial_execution_deadline
from functions_orchestration_turn_ledger import (
    FINDING_ASKED_AGAIN, ledger_of, open_turn_ledger, read_turn_ledger, turn_ledger_enabled,
)
from functions_orchestration_waits import (
    HOLDS_NOTHING, HOLDS_SESSION, HOLDS_WORKFLOW_PRINCIPAL, NEEDS_NOTHING, NEEDS_PERSON_SESSION, NEEDS_ROLES,
    RUN_PERSON_WAIT_KINDS, can_continue,
)
from functions_settings import get_settings, is_chat_orchestration_enabled_for_user


@dataclass(frozen=True)
class AttemptDriver:
    """Who runs an attempt: what it holds, and how work it hands on keeps that.

    - ``holder``: what it holds (functions_orchestration_waits): a signed-in session, a workflow's
      principal, or nothing.
    - ``read_settings()``: the settings the next attempt runs with.
    - ``carry(function)``: the function, bound to the driver's identity. Context variables do not
      reach another thread by themselves, and the executor refuses an attempt whose identity is
      not the one bound at that moment.
    - ``authorize()``: its own check before each write of an attempt, or None for the
      conversation's.
    - ``check_plan(plan)``: raises ``AttemptRefused`` for a next plan it may not run, as a
      workflow's task whose plan has to keep what the task requires; or None.
    - ``starts_next``: it runs the next attempt it prepares, or leaves it saved for its own next
      selection.
    - ``returns``: it asks about the same failed attempt again at once, so it may leave one that its
      worker still holds. The others decide with what they see. A decision that cannot be saved is
      left by every driver (``_leave_undecided``), and for a chat run the scheduler comes back to it.
    """

    holder: str
    read_settings: Callable
    carry: Callable
    authorize: Callable | None = None
    check_plan: Callable | None = None
    starts_next: bool = True
    returns: bool = False

    @property
    def person(self):
        """Whether a person is there to approve a wider plan, or to start an attempt again."""
        return self.holder == HOLDS_SESSION


def _current_settings():
    """The settings at the moment a driver reads them."""
    return get_settings()


def request_driver():
    """A signed-in request, or the worker that runs in a copy of its context."""
    return AttemptDriver(
        HOLDS_SESSION, _current_settings,
        lambda function: copy_current_request_context(function) if has_request_context() else function,
    )


def scheduler_driver(settings):
    """The scheduler of chat runs. It holds nothing: no session and no saved roles.

    It leaves the next attempt it prepares to its own selection: its tick is one thread, and a
    run's further attempts must not keep every other paused run waiting.
    """
    return AttemptDriver(HOLDS_NOTHING, lambda: settings, _in_this_context, starts_next=False)


def workflow_driver(user_id, conversation_id, settings, authorize=None, check_plan=None):
    """A workflow's worker, under the principal bound for its task's conversation."""
    if current_workflow_identity(user_id, conversation_id) is None:
        raise PermissionError('The workflow execution identity is unavailable.')
    return AttemptDriver(
        HOLDS_WORKFLOW_PRINCIPAL, lambda: settings, _in_this_context, authorize, check_plan, returns=True,
    )


def _in_this_context(function):
    """The function, run with what is bound here now (the principal), on whatever thread calls it.

    What is bound here is the driver's, from when the attempt was attached: what a step binds
    for its own work later is not seen. A workflow's principal is valid for its task's scope only,
    so a call made after that scope ended is refused with ``PermissionError``.
    """
    bound = copy_context()
    still_open = workflow_scope_check()

    @wraps(function)
    def carried(*args, **kwargs):
        still_open()
        # A copy for each call: one context cannot be entered twice at once.
        return bound.copy().run(function, *args, **kwargs)

    return carried


def attempt_needs(plan, settings, *, run_step_ids=None):
    """What whoever runs an attempt of this plan has to hold (from 1.0.413).

    Read from the plan, before anything runs. A step that acts as the person needs their session
    when it is among ``run_step_ids``, or anywhere in the plan when they are not known. A step that
    reads an external source needs the caller's roles even when it is not run again, because its
    kept result is authorized again when it is read. So does a deployment that asks for a role.
    """
    enabled = [
        step for step in (plan or {}).get('steps') or () if isinstance(step, dict) and step.get('enabled', True)
    ]
    if any(
        step.get('capability_id') in PERSON_CAPABILITIES
        and (run_step_ids is None or step.get('step_id') in run_step_ids)
        for step in enabled
    ):
        return NEEDS_PERSON_SESSION
    if (settings or {}).get('require_member_of_orchestration_user') or any(
        step.get('capability_id') in EXTERNAL_SOURCE_CAPABILITIES for step in enabled
    ):
        return NEEDS_ROLES
    return NEEDS_NOTHING


# Why a driver does not start an attempt the server would: what the attempt needs and it lacks.
NOT_HELD_CODES = MappingProxyType({
    NEEDS_ROLES: 'driver_without_roles', NEEDS_PERSON_SESSION: 'driver_without_session',
})


_ENDS_A_HOLD_WITHOUT_A_PERSON = frozenset({OUTCOME_NEEDS_APPROVAL, *NOT_HELD_CODES.values()})


def _driver_continuation(record, recovery, user_id, settings, driver):
    """``_automatic_continuation`` for this driver: a next attempt it cannot run is not its to start.

    The same plan again runs the steps recovery names. Any other plan may use whatever the approved
    plan used, so all of its steps count. What is not started stays the person's, as a failed
    attempt with its retry controls.

    A driver without a person has nobody to approve a wider plan or to start what it cannot. Where
    an earlier attempt of the turn holds a prepared answer, that ends the hold: the held answer
    is delivered, not kept for an attempt that never comes.
    """
    decision, reason = _automatic_continuation(record, recovery, user_id, settings)
    if decision is not None:
        if decision['kind'] == 'retry':
            run_step_ids = set(recovery.get('retry_step_ids') or ())
        elif decision['kind'] == HELD_ANSWER_KIND:
            run_step_ids = set()
        else:
            run_step_ids = None
        need = attempt_needs(record.get('plan'), settings, run_step_ids=run_step_ids)
        if can_continue(driver.holder, need):
            return decision, None
        reason = NOT_HELD_CODES[need]
    if not driver.person and reason in _ENDS_A_HOLD_WITHOUT_A_PERSON:
        holder = _answer_holder(record, user_id)
        delivery = held_answer_continuation(
            record, reason, holder, settings, ending=_ENDS_A_HOLD_WITHOUT_A_PERSON,
        )
        if delivery is not None and can_continue(
            driver.holder, attempt_needs(holder.get('plan'), settings, run_step_ids=set()),
        ):
            return delivery, None
    return None, reason


def _earlier_runs(record, user_id, settings):
    """The conversation's earlier runs, as the planner is told them for a revision of ``record``.

    A workflow's task was planned from its own request alone. The other runs of its conversation
    are the workflow's other tasks, so its next plan is not told them either.
    """
    if record.get('workflow_execution'):
        return build_run_ledger([], settings=settings)
    return _load_ledger(record['conversation_id'], user_id, settings)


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
            config.cosmos_orchestration_runs_container, record['conversation_id'], user_id, record['turn_id'],
        )
    except Exception:
        return 0
    return sum(1 for entry in (ledger or {}).get('entries') or () if entry.get('kind') == 'call')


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
            identity=_request_identity(user_id, seeded_agent=(record.get('seeds') or {}).get('agent'), conversation_id=conversation_id),
            conversation_context=_conversation_context_for_run(record, user_id, settings),
            conversation=authorize(), ledger=_earlier_runs(record, user_id, settings),
            successor=successor, turn_ledger=turn_ledger,
            result_alias_facts=_result_alias_facts(conversation_id, user_id),
            person_messages=_messages_the_person_typed(conversation_id, user_id),
            **_plan_result_options(record, user_id, settings),
        )
        plan = successor.check(outcome['document'])
        update_orchestration_run(
            run_id, user_id, {
                'plan_revision': accepted_plan_revision(plan, wider=successor.wider),
                **_revision_workflow_planning(outcome),
            },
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


def _follow_attempt(execution, *, run_id, conversation_id, user_id, settings, followed, driver):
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

    From 1.0.413 every driver calls this, and ``driver`` says what it holds. An answer is held
    only for a driver that holds what any next attempt of this plan needs (``attempt_needs``),
    because an answer held for an attempt nobody can start would never be delivered. For the same
    reason a driver without a person does not hold one for a plan that needs approval.
    """
    # A signed-in request holds whatever a plan may need, so its plan is not read.
    execution.context.failure_followed = followed and (
        driver.holder == HOLDS_SESSION
        or can_continue(driver.holder, attempt_needs(execution.record.get('plan'), settings))
    )
    if not followed:
        execution.context.gap_decider = None
        execution.continuation_decider = None
        return
    context = execution.context
    execution.continuation_decider = (
        lambda record, recovery: _driver_continuation(record, recovery, user_id, settings, driver)[0]
    )

    def decide(request_facts):
        return _decide_gap(
            run_id, conversation_id, user_id, settings, context, request_facts,
            person_approves=driver.person, check_plan=driver.check_plan,
        )

    context.gap_decider = driver.carry(decide) if execution.context.failure_followed else None


@_confirming_conversation_reads
def _decide_gap(run_id, conversation_id, user_id, settings, context, facts, *, person_approves, check_plan=None):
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
                identity=_request_identity(user_id, seeded_agent=(record.get('seeds') or {}).get('agent'), conversation_id=conversation_id),
                conversation_context=_conversation_context_for_run(record, user_id, settings),
                conversation=authorize(), ledger=_earlier_runs(record, user_id, settings),
                successor=successor, turn_ledger=turn_ledger,
                result_alias_facts=_result_alias_facts(conversation_id, user_id),
                person_messages=_messages_the_person_typed(conversation_id, user_id),
                **_plan_result_options(record, user_id, settings),
            )
            if outcome.get('kind') == GAP_CANNOT_BE_FILLED:
                decision = gap_decision(GAP_CANNOT_BE_FILLED, reason=outcome.get('reason'))
            else:
                plan = successor.check(outcome['document'])
                if successor.wider and not person_approves:
                    # Only a signed-in person approves a plan that adds to the approved one. With
                    # none to ask, the answer is delivered now with the gap it states.
                    raise AttemptRefused({
                        'error': 'The plan adds to the approved plan, and nobody is here to approve it.',
                        'code': 'approval_required',
                    }, 409)
                if check_plan is not None:
                    # Asked now: an answer held for a plan that is refused later would be lost.
                    check_plan(plan)
                update_orchestration_run(
                    run_id, user_id, {'plan_revision': accepted_plan_revision(
                        plan, wider=successor.wider, gap=gap_round_facts(
                            round_number, successor.new_gather, gaps, gathered, earlier=facts.get('earlier'),
                            anchors=facts.get('anchors'), rounds=rounds, statements=statements,
                            # The answer step whose answer the round revises (gap round speed).
                            held_step_id=facts.get('step_id'),
                        ),
                    ), **_revision_workflow_planning(outcome)},
                    conversation_id=conversation_id,
                )
                decision = gap_decision(
                    GAP_GATHER, gather_step_ids=list(successor.new_gather or ()),
                    needs_approval=True if successor.wider else None,
                )
        except (PlanRevisionError, PlannerError, PlanValidationError, AttemptRefused) as exc:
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
ADMISSION_REFUSALS_THAT_END_AN_ATTEMPT = frozenset({
    ('recovery_unavailable', 'recovery_changed'),
    *(('recovery_unavailable', code) for code in HOLDING_FAILURE_CODES.values()),
})


def _release_server_continuation(
    record, user_id, conversation_id, refusal_code, reason_code=None, *, driver, settings,
    closed_for=CLOSED_START_REFUSED,
):
    """Hand an attempt the server prepared and could not start back to the person.

    It becomes what a prepared retry always was: saved, not started, and theirs to start.
    The mark that the server is about to start it is taken off, so no reader counts the turn
    as going on through it, and so is the server's approval of it (from 1.0.50): it waits for
    the person's. Only an attempt that has not started changes. A failure here changes nothing
    else: the mark lapses by itself after the start grace, and a person who runs the attempt
    is recorded as its approver.

    An attempt admission refused because its saved context changed is never handed back:
    running it would be refused again, so it ends as a failed attempt (from 1.0.61).

    From 1.0.413 so does one with nobody to be handed to: a workflow's, and one that a driver
    without a person prepared while the turn holds a prepared answer, which is then delivered. The
    attempt that delivers a held answer always ends, and that answer is published on it. An attempt
    left to a later selection that ends with nothing to deliver gives the person back the retry of
    the attempt it was to follow: nobody is at the page to be told why it could not start.
    Returns whether the attempt was ended here and is to be followed.
    """
    if not isinstance(record, dict) or record.get('started_at') or not record.get('id'):
        return False
    # Admission refused the attempt because its saved context no longer matches it. Running
    # it again is refused the same way, so it ends instead of waiting for a person (1.0.61).
    holds = is_hold_delivery(record) or (
        not driver.person and gather_again_enabled(settings) and _answer_holder(record, user_id) is not None
    )
    closes = (
        (refusal_code, reason_code) in ADMISSION_REFUSALS_THAT_END_AN_ATTEMPT
        or driver.holder == HOLDS_WORKFLOW_PRINCIPAL or holds or closed_for != CLOSED_START_REFUSED
    )
    returns = closes and not holds and not driver.starts_next
    try:
        outcome = (
            partial(
                close_server_continuation, refusal_code=refusal_code, closed_for=closed_for, return_retry=returns,
            ) if closes else hand_back_server_continuation
        )(
            record['id'], user_id, conversation_id,
            authorize=lambda: _authorize_context_conversation(conversation_id, user_id),
        )
    except Exception as exc:
        outcome = type(exc).__name__
    if closes:
        message = '[ORCHESTRATION_RUNS] An attempt the server could not start was ended.'
    else:
        message = '[ORCHESTRATION_RUNS] An attempt the server could not start was left for the person.'
    log_event(
        message,
        level=logging.WARNING, extra={
            **workflow_log_context(
                run_id=record['id'], conversation_id=conversation_id, turn_id=record.get('turn_id'),
            ),
            'stage': 'automatic_continuation',
            'validation_code': refusal_code if isinstance(refusal_code, str) else None,
            'validation_rule': reason_code if isinstance(reason_code, str) else None,
            'release_outcome': outcome, 'closed_for': closed_for if closes else None, 'retry_returned': returns,
        },
    )
    if returns and outcome == 'closed':
        parent_id = record['retry_of_run_id']
        if not _mark_turn_not_continued(parent_id, user_id, conversation_id, closed_for):
            _leave_undecided(parent_id, conversation_id, user_id)
        _log_turn_summary(parent_id, conversation_id, user_id, settings)
        return False
    return closes and outcome == 'closed'


def _restated_reply(content, old_closing, new_closing):
    """The reply with its closing paragraph replaced, or None when it does not end with it."""
    if not isinstance(content, str):
        return None
    if old_closing:
        if not content.endswith('\n\n' + old_closing):
            return None
        content = content[:-(len(old_closing) + 2)]
    return content + ('\n\n' + new_closing if new_closing else '')


def _asked_since(message, conversation_id, user_id):
    """Whether the person asked something after this reply, whose turn may have read it."""
    replied = _moment(message.get('timestamp'))
    return replied is not None and any(
        (asked := _moment(question.get('timestamp'))) is not None and asked > replied
        for question in _conversation_source_scopes(conversation_id, user_id)
    )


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

    Once a newer turn has begun the message stays as it is (from 1.0.413): that turn saved the
    conversation as it read it, and its answer is refused when a message of it changed. The next
    attempt's own message names this one, so readers leave it out all the same.
    """
    message_id = orchestration_answer_message_id(run_id)
    for _try in range(4):
        try:
            message = config.cosmos_messages_container.read_item(item=message_id, partition_key=conversation_id)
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
        if _asked_since(message, conversation_id, user_id):
            return False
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
            config.cosmos_messages_container.replace_item(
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
        conversation = config.cosmos_conversations_container.read_item(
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
        row.get('status') == 'waiting' and (row.get('wait') or {}).get('kind') in RUN_PERSON_WAIT_KINDS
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
                message_container=config.cosmos_messages_container,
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
            followed=reactive_loop_enabled(settings), driver=request_driver(),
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


def _start_next_attempt(child, conversation_id, user_id, driver):
    """Admit and prepare the attempt the server just saved, by the checks every saved plan passes.

    Returns its execution, or ``None`` when its preparation already closed it. Raises
    ``AttemptRefused``.
    """
    settings = driver.read_settings()
    if not _orchestration_allowed(settings, user_id, driver):
        raise AttemptRefused({'error': 'Chat orchestration is not enabled.'}, 403)
    if driver.check_plan is not None:
        driver.check_plan(child.get('plan') or {})
    data = {
        'run_id': child['id'], 'conversation_id': conversation_id,
        'plan_id': (child.get('plan') or {}).get('plan_id'),
        'expected_version': child.get('edit_version'),
    }
    admitted = _admit_attempt(data, user_id, settings)
    execution = _prepare_attempt(
        admitted.record, data, user_id, settings, admitted.snapshot, admitted.identity,
        admitted.execution_identity, admitted.services,
        server_continuation=True, authorize=driver.authorize,
    ).execution
    if execution is not None:
        _follow_attempt(
            execution, run_id=child['id'], conversation_id=conversation_id, user_id=user_id,
            settings=settings, followed=reactive_loop_enabled(settings), driver=driver,
        )
    return execution


def _orchestration_allowed(settings, user_id, driver):
    """Whether the caller may still start an attempt.

    A request's roles are asked, as for the attempt before. A workflow's task was authorized by its
    owner's access when it started and is again before every write of the attempt. The scheduler
    holds no roles, and never gets here where the deployment asks for one (``attempt_needs``).
    """
    if driver.holder == HOLDS_SESSION:
        return is_chat_orchestration_enabled_for_user(
            settings, user_roles=_request_identity(user_id)['user_roles'],
        )
    return bool((settings or {}).get('enable_chat_orchestration'))


def _run_attempt(execution, run_id, conversation_id, driver):
    """Run an attempt the server started to its end. Its frames have no reader.

    A request's attempt runs outside the request's context, as its first one does on the worker of
    its stream. Any other driver's runs where its identity is bound.
    """
    try:
        if driver.holder == HOLDS_SESSION:
            Context().run(lambda: list(execution.execute()))
        else:
            list(execution.execute())
    except Exception as exc:
        # The attempt keeps the state it saved, and is followed by what that says.
        log_event(
            '[ORCHESTRATION_RUNS] Headless execution could not return its saved outcome.',
            level=logging.ERROR, extra={
                **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                'stage': 'execution_next', **exception_log_fields(exc),
            },
        )


def start_prepared_attempt(child, conversation_id, user_id, driver):
    """Run an attempt the server prepared and nothing has started, then follow it.

    For a driver that comes to it after it was prepared: the scheduler, at its own selection, and a
    workflow that finds what a worker that is gone prepared.

    One left to a later selection has a start-by time: the end of the window in which readers count
    the turn as going on. Past it, or once a newer turn of the conversation has begun, it is ended
    and never started. A held answer of its turn is then published, and otherwise the person has
    their retry.
    """
    settings = driver.read_settings()
    if not driver.starts_next:
        too_late = _too_late(child, 'created_at', conversation_id, user_id)
        if too_late is not None:
            if not _release_server_continuation(
                child, user_id, conversation_id, too_late, driver=driver, settings=settings, closed_for=too_late,
            ):
                return
            try:
                given = _publish_held_answer(child['id'], conversation_id, user_id, driver, settings)
            except _AnswerNotSaved:
                # Asked about like every ended attempt: the follower gives it, or leaves it to a later look.
                given = False
            if given:
                _log_turn_summary(child['id'], conversation_id, user_id, settings)
            else:
                follow_ended_attempt(child['id'], conversation_id, user_id, driver)
            return
    turn_ledger = open_turn_ledger(
        settings, config.cosmos_orchestration_runs_container, conversation_id, user_id, child.get('turn_id'),
    )
    if _start_and_run(child, conversation_id, user_id, driver, settings, turn_ledger):
        follow_ended_attempt(child['id'], conversation_id, user_id, driver)


def _too_late(attempt, since, conversation_id, user_id):
    """The closed code for why a prepared attempt is not started, or a failed one not followed, or None.

    From 1.0.413. ``since`` names when the attempt was prepared, or ended.
    A newer turn is a question the person asked after this turn began, whichever way it was
    answered. A conversation that cannot be read raises: the attempt is looked at again.
    """
    if not within_start_window(attempt.get(since)):
        return CLOSED_START_LATE
    began = _moment(attempt.get('turn_started_at'))
    questions = _conversation_source_scopes(
        conversation_id, user_id, exclude_message_id=attempt.get('user_message_id'),
    )
    if began is not None and any(
        (asked := _moment(question.get('timestamp'))) is not None and asked > began for question in questions
    ):
        return CLOSED_NEWER_TURN
    return None


def _moment(value):
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=timezone.utc)


def follow_ended_attempt(run_id, conversation_id, user_id, driver):
    """What the server does once an attempt has ended, for every driver (from 1.0.413).

    A run that paused on results needing this request's session is continued first. Then a failed
    attempt is followed by its next one, which is also how a run that fails after its pause is.
    The turn's one summary record is written by its last attempt (from 0.261.514).

    Any driver may ask about any attempt, any number of times. Whether it is one the server
    follows, and whether that was decided already, is read from the attempt (``claim_run_follow``,
    ``closed_for``), so asking again changes nothing. A failure here is logged and leaves the
    attempt as it saved itself. Returns whether this attempt is left undecided, to be asked about
    again (from 1.0.417).
    """
    if driver.holder == HOLDS_SESSION:
        # Any other driver looks at a paused run again on its own next pass.
        try:
            _continue_waiting_run(run_id, conversation_id, user_id)
        except Exception as exc:
            # The run keeps whatever state it saved; a failed attempt is still followed.
            log_event(
                '[ORCHESTRATION_RUNS] A paused run could not be continued by its request.',
                level=logging.ERROR, extra={
                    **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                    'stage': 'session_continuation', **exception_log_fields(exc),
                },
            )
    try:
        settings = driver.read_settings()
        followed = False
        if reactive_loop_enabled(settings):
            followed = _continue_failed_run(run_id, conversation_id, user_id, driver)
        if not followed:
            _log_turn_summary(run_id, conversation_id, user_id, settings)
        return followed == _UNDECIDED
    except Exception as exc:
        log_event(
            '[ORCHESTRATION_RUNS] An ended attempt could not be followed.',
            level=logging.ERROR, extra={
                **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                'stage': 'automatic_continuation', **exception_log_fields(exc),
            },
        )
        return False


def follow_open_attempt(run_id, conversation_id, user_id, driver):
    """Decide about a failed attempt whose decision was left open (``follow_left_open``; from 1.0.417).

    With next attempts turned off since, nothing follows it and no held answer is given. The turn
    ends as every turn does (``_end_turn``): with a retry the person can use, and looked at again as
    often as any other when that cannot be saved.
    """
    settings = driver.read_settings()
    if reactive_loop_enabled(settings):
        follow_ended_attempt(run_id, conversation_id, user_id, driver)
    elif claim_run_follow(run_id, user_id, conversation_id) == FOLLOW_CLAIMED:
        _end_turn(run_id, conversation_id, user_id, driver, settings, 'disabled', False)


# What following an attempt came to when nothing about it could be decided, or saved.
_UNDECIDED = 'undecided'


def _continue_failed_run(run_id, conversation_id, user_id, driver):
    """Follow a failed attempt with its next one, on the server.

    Called on the run's own worker after the attempt was closed, by whoever ran it (``driver``):
    a request, inside a copy of its context, the scheduler or a workflow's task. The next attempt
    does not depend on any page: the user may have moved to another conversation or closed the
    tab. The decision is the same one the retry route applies to an automatic request, the attempt
    is prepared by the same fenced code as a clicked retry, and it runs through the same execution
    admission as every run. A failure here leaves the failed attempt exactly as it was, with its
    own retry controls.

    The next attempt runs here to its end, and is itself followed the same way, unless its driver
    leaves it to its next selection (``starts_next``). Returns whether the turn goes on past this
    attempt or another worker decides that, and ``_UNDECIDED`` when it is left to a later look.

    When the attempt that should follow cannot be prepared and the driver has no person, the turn's
    held answer is what it has: the hold is ended (``_end_hold``) and the attempt asked about once
    more, which delivers that answer. Whenever a hold ends and no attempt follows, the held answer
    is published on the turn's last attempt, for every driver (``_publish_held_answer``).
    """
    settings = driver.read_settings()
    if not reactive_loop_enabled(settings):
        return False
    claim = claim_run_follow(
        run_id, user_id, conversation_id, sole_driver=driver.holder == HOLDS_WORKFLOW_PRINCIPAL,
    )
    if claim != FOLLOW_CLAIMED:
        return claim == FOLLOW_BUSY
    child_id, started, reason, prepared, undecided = None, False, None, True, False
    try:
        # Nothing is started for a turn the person has moved on from; an answer it holds is given.
        late = None if driver.starts_next else _late_to_follow(run_id, conversation_id, user_id)
        if late is not None:
            reason, prepared = late, False
        else:
            try:
                child_id, started, reason = _prepare_next_attempt(run_id, conversation_id, user_id, driver, settings)
            except _NotPrepared as exc:
                reason, prepared = exc.code, False
                if not driver.person and _end_hold(run_id, conversation_id, user_id, exc.code):
                    child_id, started, reason = _prepare_next_attempt(
                        run_id, conversation_id, user_id, driver, settings,
                    )
                    prepared = True
    except _StillHeld:
        undecided = True
        release_run_follow(run_id, user_id, conversation_id)
    except _NotPrepared as exc:
        reason, prepared = exc.code, False
    finally:
        if child_id is None and not undecided:
            # A hold ends for the reasons it always did, and when what should follow cannot be prepared.
            # The person's own stop, or a setting turned off, delivers nothing.
            ends_a_hold = not prepared or reason in (
                HOLD_ENDING_REASONS if driver.person else HOLD_ENDING_REASONS | _ENDS_A_HOLD_WITHOUT_A_PERSON
            )
            undecided = not _end_turn(run_id, conversation_id, user_id, driver, settings, reason, ends_a_hold)
    if started and driver.starts_next:
        driver.carry(follow_ended_attempt)(child_id, conversation_id, user_id, driver)
    return _UNDECIDED if undecided else started


def _end_turn(run_id, conversation_id, user_id, driver, settings, reason, ends_a_hold):
    """End a turn on an attempt that nothing follows. Returns whether that is decided and saved.

    A turn ends with its held answer, or with a retry the person can use (from 1.0.417). When the
    answer cannot be saved, the attempt is left undecided and asked about again. Once that was done
    as often as it may be, the turn ends without it, on an attempt whose retry the person can use.
    While that retry cannot be given back, the turn does not end: the attempt stays open.
    """
    try:
        if ends_a_hold and _publish_held_answer(run_id, conversation_id, user_id, driver, settings):
            return True
    except _AnswerNotSaved:
        if _leave_undecided(run_id, conversation_id, user_id):
            return False
    if driver.holder != HOLDS_WORKFLOW_PRINCIPAL:
        # A workflow's task has nobody to retry one attempt: its next try is a new run.
        try:
            run_id = _return_held_retry(run_id, conversation_id, user_id, reason) or run_id
        except _RetryNotReturned:
            return not _leave_undecided(run_id, conversation_id, user_id, until_saved=True)
    if _mark_turn_not_continued(run_id, user_id, conversation_id, reason):
        return True
    return not _leave_undecided(run_id, conversation_id, user_id)


def _leave_undecided(run_id, conversation_id, user_id, *, until_saved=False):
    """Leave what follows an attempt to a later look. Returns False when it was left often enough."""
    try:
        left = leave_run_follow(run_id, user_id, conversation_id, until_saved=until_saved)
    except Exception as exc:
        # The claim stands and lapses by itself, and the attempt is found undecided then.
        log_event(
            '[ORCHESTRATION_RUNS] A failed attempt was left undecided until its claim ends.',
            level=logging.WARNING, extra={
                **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                'stage': 'automatic_continuation', **exception_log_fields(exc),
            },
        )
        return True
    if left:
        log_event(
            '[ORCHESTRATION_RUNS] What follows a failed attempt could not be saved and is asked again.',
            level=logging.WARNING, extra={
                **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                'stage': 'automatic_continuation',
            },
        )
    return left


def _return_held_retry(run_id, conversation_id, user_id, reason):
    """The attempt that has the person's retry again, when the turn's last one never started, or None.

    Only in a turn that holds an answer, which that retry can still deliver. Another turn whose next
    attempt was refused for good ends on that attempt, which says to ask again. None too when the
    conversation or its runs are no longer the person's to open: they have nothing to retry there.

    Raises ``_RetryNotReturned`` when it is to be given back and that could not be read or saved.
    """
    for return_try in range(1, _PREPARE_NEXT_TRIES + 1):
        try:
            record = get_orchestration_run(run_id, user_id, conversation_id=conversation_id, strict=True)
            if (
                not isinstance(record, dict) or record.get('started_at')
                # Its end is saved with the retry's return: an earlier try did that, and its reply was lost.
                or (not record.get('server_continuation_ended_at') and _retained_answer_holder(record, user_id) is None)
            ):
                return None
            return return_unstarted_retry(
                run_id, user_id, conversation_id, reason=reason,
                authorize=lambda: _authorize_context_conversation(conversation_id, user_id),
            )
        except Exception as exc:
            refused = isinstance(exc, (ConversationContextError, PermissionError)) or (
                isinstance(exc, RecoveryError) and exc.status_code != 503
            )
            if refused or return_try == _PREPARE_NEXT_TRIES:
                log_event(
                    '[ORCHESTRATION_RUNS] The retry of a turn\'s last attempt that ran could not be given back.',
                    level=logging.ERROR, extra={
                        **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                        'stage': 'automatic_continuation', 'refused': refused, **exception_log_fields(exc),
                    },
                )
                if refused:
                    return None
                raise _RetryNotReturned() from exc
            time.sleep(_PREPARE_NEXT_PAUSE_SECONDS * return_try)
    return None


def _late_to_follow(run_id, conversation_id, user_id):
    """The closed code for why a failed attempt is not followed by a new one at this time, or None.

    A conversation that cannot be read is read again here, and then counts
    as an attempt that could not be prepared (``_NotPrepared``): nothing is started, and an answer
    the turn holds is given.
    """
    for read_try in range(1, _PREPARE_NEXT_TRIES + 1):
        try:
            ended = get_orchestration_run(run_id, user_id, conversation_id=conversation_id, strict=True)
            if not isinstance(ended, dict):
                return None
            late = _too_late(ended, 'completed_at', conversation_id, user_id)
            return OUTCOME_CLOSED if late is not None and ended.get('closed_for') else late
        except Exception as exc:
            if read_try == _PREPARE_NEXT_TRIES:
                log_event(
                    '[ORCHESTRATION_RUNS] Whether a failed attempt can still be followed could not be read.',
                    level=logging.ERROR, extra={
                        **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                        'stage': 'automatic_continuation', **exception_log_fields(exc),
                    },
                )
                raise _NotPrepared('follow_failed') from exc
            time.sleep(_PREPARE_NEXT_PAUSE_SECONDS * read_try)
    return None


class _RetryNotReturned(Exception):
    """The retry of the turn's last attempt that ran is to be given back, and that could not be saved."""


class _AnswerNotSaved(Exception):
    """A turn's held answer is to be given, and could not be saved as what its last attempt came to."""


# How often the publication of a held answer is tried here. One that stays unmade is saved as pending,
# which the scheduler's own selection finds, and for a workflow's task the next pass over it.
_PUBLISH_HELD_TRIES = 3


def _retained_answer_holder(record, user_id):
    """The attempt of this turn that holds an answer retained with it, or None (from 1.0.413).

    The attempt itself, or the nearest earlier one, read as ``_answer_holder`` reads it but through an
    attempt that was to deliver the answer: one that could not is not the end of the answer. None
    once an attempt has given the turn an answer.
    """
    current = record
    for _step in range(_HOLDER_LOOKBACK):
        final = ((current.get('plan') or {}).get('final_response') or {}).get('step_id')
        if final and final in (current.get('task_results') or {}):
            return None
        if held_result(current)[1] is not None:
            return current
        parent_id = current.get('retry_of_run_id')
        parent = get_orchestration_run(
            parent_id, user_id, conversation_id=record['conversation_id'], strict=True,
        ) if parent_id else None
        if (
            not isinstance(parent, dict) or parent.get('latest_attempt_run_id') != current.get('id')
            or parent.get('turn_id') != record.get('turn_id')
        ):
            return None
        current = parent
    return None


def _publish_held_answer(run_id, conversation_id, user_id, driver, settings):
    """Make a turn's held answer what its last attempt came to. Returns whether it is (from 1.0.413).

    False says there is none to give here. Raises ``_AnswerNotSaved`` when there is one and it could
    not be saved: nothing changed then (from 1.0.417).

    Asked when a hold has ended and nothing follows: the attempt that was to deliver the answer could
    not be prepared, was refused or failed, or the holder itself can be followed by nothing. The
    answer was retained when it was held, so this runs no step, asks no model and needs none of what
    an attempt is admitted with. It is published as every saved reply is published again
    (``refresh_harness_delivery``): its sources and its conversation are authorized now, and an
    answer the person may no longer read is not shown.

    The answer is always a message of its own, and no reply that exists is changed: it may be given
    after the person asked something newer, and that turn saved the conversation as it read it. The
    answer's message names the reply it takes the place of, so no mark on that reply is needed.
    """
    from functions_orchestration_continuation import claim_run_continuation
    from functions_orchestration_execution import refresh_harness_delivery

    authorize = driver.authorize or (lambda: _authorize_context_conversation(conversation_id, user_id))
    correlation = workflow_log_context(run_id=run_id, conversation_id=conversation_id)
    messages, saved, error, published = config.cosmos_messages_container, None, None, False
    # One submission for every try, so a write whose reply was lost is found and not made twice.
    submission_id = uuid.uuid4().hex
    for publish_try in range(1, _PUBLISH_HELD_TRIES + 1):
        error, owned = None, None
        try:
            if saved is None:
                record = get_orchestration_run(run_id, user_id, conversation_id=conversation_id, strict=True)
                if (
                    not gather_again_enabled(settings) or not isinstance(record, dict)
                    or record.get('status') != PLAN_STATUS_FAILED or record.get('cancellation_requested_at')
                ):
                    return False
                holder = _retained_answer_holder(record, user_id)
                # The results of a source read by role are opened by role. Without one the person's
                # retry stays. Only that is asked here: publishing starts no orchestration.
                if holder is None or not can_continue(
                    driver.holder, attempt_needs(holder.get('plan'), {}, run_step_ids=set()),
                ):
                    return False
                if record.get('assistant_message_created_at') or not runs_plan_of(record, holder):
                    # The last attempt has a reply of its own, which a newer turn may have read, or
                    # gathered again under another plan. The answer goes on an attempt of the
                    # holder's plan, which is saved as ended, with the answer, in one write: a turn
                    # is never left on an attempt that has neither (from 1.0.417).
                    saved = prepare_held_answer(
                        run_id, user_id, {
                            'conversation_id': conversation_id, 'submission_id': submission_id,
                            'expected_version': record.get('recovery_version'),
                        }, held_run_id=holder['id'], authorize=authorize, message_container=messages,
                        ended_code=CLOSED_NOT_FOLLOWED,
                        deadline_at=initial_execution_deadline(datetime.now(timezone.utc), settings),
                    )
                    run_id = saved['id']
                else:
                    saved = settle_held_answer(
                        run_id, user_id, conversation_id, held_run_id=holder['id'], authorize=authorize,
                        deadline_at=initial_execution_deadline(datetime.now(timezone.utc), settings),
                        message_container=messages,
                    )
                    if saved is None:
                        return False
            owned = claim_run_continuation(
                run_id, user_id, conversation_id, authorize=authorize, message_container=messages, mode='delivery',
            )
            if owned is not None:
                refresh_harness_delivery(owned[0], settings=settings, lease=owned[1])
                published = True
            break
        except Exception as exc:
            error = exc
            if owned is not None and not owned[1].stopped.is_set():
                # Whoever makes the publication next, here or later, does not wait for this lease.
                try:
                    owned[1].close(release=True)
                except Exception as release_error:
                    log_event(
                        '[ORCHESTRATION_RUNS] The lease of a held answer\'s publication was not released.',
                        level=logging.WARNING, extra={**correlation, **exception_log_fields(release_error)},
                    )
            if publish_try < _PUBLISH_HELD_TRIES:
                time.sleep(_PREPARE_NEXT_PAUSE_SECONDS * publish_try)
    facts = {**correlation, 'stage': 'gather_again', 'saved_status': (saved or {}).get('status')}
    if published:
        log_event(
            '[ORCHESTRATION_RUNS] A held answer was given as the answer of its turn.',
            level=logging.INFO, extra=facts,
        )
    elif error is None:
        log_event(
            '[ORCHESTRATION_RUNS] A held answer is being published by another worker.',
            level=logging.INFO, extra=facts,
        )
    else:
        log_event(
            '[ORCHESTRATION_RUNS] A held answer could not be published.',
            level=logging.ERROR, extra={**facts, **exception_log_fields(error)},
        )
        if saved is None:
            raise _AnswerNotSaved() from error
    return True


def _mark_replaced(child, conversation_id, user_id):
    """Mark the replies of the attempts before this one as replaced by it. Returns whether one was.

    An attempt that ended before it started has no reply, so the one before it is what a reader
    still shows. A mark that cannot be saved changes nothing else.
    """
    parent_id = child.get('retry_of_run_id')
    try:
        for _step in range(_HOLDER_LOOKBACK):
            if not parent_id:
                return False
            if _settle_attempt_reply(
                conversation_id, parent_id, user_id, TURN_SERVER_CONTINUES, successor_run_id=child['id'],
            ):
                return True
            parent = get_orchestration_run(parent_id, user_id, conversation_id=conversation_id, strict=True) or {}
            if parent.get('started_at'):
                return False
            parent_id = parent.get('retry_of_run_id')
    except AzureError as exc:
        log_event(
            '[ORCHESTRATION_RUNS] A replaced attempt could not be marked on its message.',
            level=logging.WARNING, extra={
                **workflow_log_context(run_id=parent_id, conversation_id=conversation_id),
                'stage': 'automatic_continuation', 'error_type': type(exc).__name__,
            },
        )
    return False


class _StillHeld(Exception):
    """The failed attempt's worker has not let it go, so what follows cannot be decided yet."""


class _NotPrepared(Exception):
    """The server decided to go on, and the next attempt could not be prepared."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _end_hold(run_id, conversation_id, user_id, code):
    """End the hold of a turn whose next attempt could not be prepared. Returns whether there was one.

    Saved on the attempt, so whoever reads it decides the same. An attempt that holds the answer
    itself loses the plan it waited for, and the same plan again delivers the answer from its
    saved check. An attempt after the hold is closed, and the held answer follows it.
    """
    record = get_orchestration_run(run_id, user_id, conversation_id=conversation_id, strict=True)
    if (
        not isinstance(record, dict) or record.get('status') != PLAN_STATUS_FAILED
        or record.get('latest_attempt_run_id') or record.get('closed_for')
    ):
        return False
    if answer_held(record):
        if (record.get('plan_revision') or {}).get('status') != PLAN_REVISION_ACCEPTED:
            return False
        ended = {'plan_revision': refused_plan_revision(code)}
    elif _answer_holder(record, user_id) is not None:
        ended = {'closed_for': CLOSED_NOT_FOLLOWED}
    else:
        return False
    update_orchestration_run(run_id, user_id, ended, conversation_id=conversation_id)
    return True


def _prepare_next_attempt(run_id, conversation_id, user_id, driver, settings):
    """Decide what follows a failed attempt, save it and start it.

    Returns ``(next attempt's id, whether the turn goes on through it, the code for why nothing
    follows)``. Raises ``_NotPrepared`` when something should and could not be prepared, and
    ``_StillHeld`` when a driver that asks again found the attempt still held by its worker.
    """
    # Every check of the hand-over that only reads accepts the conversation's authorization
    # from the last second (functions_orchestration_confirmation; from 1.0.165).
    authorize = Confirmation(lambda: _authorize_context_conversation(conversation_id, user_id))
    entered_at = time.monotonic()
    try:
        checks = 0
        while True:
            record = get_orchestration_run(run_id, user_id, conversation_id=conversation_id, strict=True)
            if not record or record.get('status') != PLAN_STATUS_FAILED:
                return None, False, None
            record = reconcile_for_reading(record, authorize)
            recovery = recovery_projection(record)
            if recovery.get('reason_code') != 'execution_live':
                break
            checks += 1
            if checks == _CONTINUATION_RELEASE_CHECKS:
                if driver.returns:
                    raise _StillHeld()
                # Nobody asks after this driver: the turn ends, and the person has their retry.
                break
            # The attempt is released just after its outcome is saved.
            time.sleep(_CONTINUATION_RELEASE_PAUSE_SECONDS)
        released_at = time.monotonic()
        decision, reason = _driver_continuation(record, recovery, user_id, settings, driver)
        turn_ledger = open_turn_ledger(
            settings, config.cosmos_orchestration_runs_container, conversation_id, user_id, record.get('turn_id'),
        )
        failure = record.get('failure') if isinstance(record.get('failure'), dict) else {}
        if decision is None:
            log_continuation_offer(None, reason, record, recovery, path=OFFER_PATH_STREAM_END)
            # Why this failed attempt is the turn's last one, in the server's code for it.
            turn_ledger.append(
                'attempt', 'server', 'recovery', run_id=run_id, outcome=reason, code=failure.get('code'),
                attempt=record.get('attempt_index') or 1,
            )
            return None, False, reason
        if decision['kind'] == 'revise_plan':
            # No plan follows this attempt yet: the planner is asked for one. Once it is
            # accepted and saved it is prepared below exactly like a server-written one.
            revised = _revise_failed_plan(record, decision, user_id, settings, turn_ledger)
            if not revised:
                raise _NotPrepared('plan_not_revised')
            record = reconcile_for_reading(
                get_orchestration_run(run_id, user_id, conversation_id=conversation_id, strict=True), authorize,
            )
            recovery = recovery_projection(record)
            if recovery.get('revised_plan_needs_approval') is True:
                # The plan adds a capability or a source to the approved plan. It is saved
                # and offered; the server stops here and the person decides (from 1.0.3). With
                # nobody to decide, an answer the turn holds is delivered (from 1.0.413).
                delivery, _why = _driver_continuation(record, recovery, user_id, settings, driver)
                if delivery is None:
                    log_automatic_continuation(None, OUTCOME_NEEDS_APPROVAL, record, path=OFFER_PATH_STREAM_END)
                    turn_ledger.append(
                        'attempt', 'server', 'recovery', run_id=run_id, outcome=OUTCOME_NEEDS_APPROVAL,
                        code=failure.get('code'), attempt=record.get('attempt_index') or 1,
                    )
                    return None, False, OUTCOME_NEEDS_APPROVAL
                decision = delivery
        use_available = decision['kind'] in ('available_information', 'revise_plan')
        expected_kind = 'available_information' if use_available else decision['kind']
        held_answer = decision['kind'] == HELD_ANSWER_KIND

        def confirm_held(current):
            # The server still decides to deliver the same held answer (from 1.0.223).
            again, _why = _driver_continuation(current, recovery_projection(current), user_id, settings, driver)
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
            again, _why = _driver_continuation(current, recovery_projection(current), user_id, settings, driver)
            if again is None or again['kind'] != expected_kind:
                raise RecoveryError(
                    'This attempt is not continued automatically.', code='automatic_continuation_unavailable',
                )
            return _validate_retry_context(current, user_id, settings, preparing=True)

        submission_id = uuid.uuid4().hex
        left_to_selection = {} if driver.starts_next else {'scheduler_starts': True}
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
                        message_container=config.cosmos_messages_container, server_continuation=True,
                        **left_to_selection,
                    )
                    break
                child = prepare_retry(
                    run_id, user_id, {
                        'conversation_id': conversation_id, 'submission_id': submission_id,
                        'expected_version': recovery.get('expected_version'),
                        **({'use_available_information': True} if use_available else {}),
                    },
                    authorize=authorize, validate=validate_retry, message_container=config.cosmos_messages_container,
                    server_continuation=True, **left_to_selection,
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
    except RecoveryError as exc:
        log_event(
            '[ORCHESTRATION_RUNS] The next attempt could not be prepared.',
            level=logging.WARNING, extra={
                **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                'stage': 'automatic_continuation', 'validation_code': exc.code,
                **_refusal_detail(exc),
            },
        )
        raise _NotPrepared(exc.code) from exc
    except (_NotPrepared, _StillHeld):
        raise
    except Exception as exc:
        # Storage that could not be read, or a fault of the server's own. Nothing was saved.
        log_event(
            '[ORCHESTRATION_RUNS] The next attempt could not be prepared.',
            level=logging.ERROR, extra={
                **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                'stage': 'automatic_continuation', **exception_log_fields(exc),
            },
        )
        raise _NotPrepared('follow_failed') from exc
    if not driver.starts_next:
        return child['id'], True, None
    return child['id'], _start_and_run(
        child, conversation_id, user_id, driver, settings, turn_ledger,
        release_wait_ms=int((released_at - entered_at) * 1000),
        prepare_ms=int((prepared_at - released_at) * 1000),
    ), None


def _start_and_run(child, conversation_id, user_id, driver, settings, turn_ledger, **timings):
    """Admit an attempt the server prepared and run it to its end.

    Returns whether the attempt has ended, so it is itself followed: it ran, its preparation closed
    it, or it was refused and ended (``_release_server_continuation``). One handed back is not.
    """
    run_id = child.get('retry_of_run_id')
    asked_at = time.monotonic()
    execution, refusal, status = None, None, 200
    try:
        execution = _start_next_attempt(child, conversation_id, user_id, driver)
    except AttemptRefused as exc:
        refusal, status = exc.payload, exc.status
    except Exception as exc:
        log_event(
            '[ORCHESTRATION_RUNS] The next attempt failed before it could start.',
            level=logging.ERROR, extra={
                **workflow_log_context(run_id=child['id'], conversation_id=conversation_id),
                'stage': 'automatic_continuation', **exception_log_fields(exc),
            },
        )
        refusal, status = {'code': 'start_failed'}, 503
    # Where the time between a failed attempt and the next one goes (from 0.261.514):
    # waiting for the failed attempt to be released, preparing the next, admitting it.
    log_event(
        '[ORCHESTRATION_RUNS] The next attempt was prepared and admitted.',
        extra={
            **workflow_log_context(run_id=child['id'], conversation_id=conversation_id),
            'stage': 'automatic_continuation', 'status_code': status,
            'attempt_index': child.get('attempt_index'), **timings,
            'admission_ms': int((time.monotonic() - asked_at) * 1000),
        },
    )
    if refusal is not None:
        log_event(
            '[ORCHESTRATION_RUNS] The next attempt was prepared but could not start.',
            level=logging.WARNING, extra={
                **workflow_log_context(run_id=child['id'], conversation_id=conversation_id),
                'stage': 'automatic_continuation', 'validation_code': refusal.get('code'),
                'status_code': status,
            },
        )
        # An attempt the server prepared and could not start is the person's to start, and no
        # reader counts the turn as going on through it. With nobody to start it, it ends.
        return _release_server_continuation(
            child, user_id, conversation_id, refusal.get('code'), refusal.get('reason_code'),
            driver=driver, settings=settings,
        )
    try:
        if one_turn_enabled(settings):
            # The next attempt is admitted, so the failed one is no longer the turn's
            # answer for any reader. A mark that cannot be saved changes nothing else.
            marked = _mark_replaced(child, conversation_id, user_id)
            turn_ledger.append(
                'attempt', 'server', 'observation', run_id=run_id,
                code='attempt_replaced', outcome='marked' if marked else 'not_marked',
                disposition=TURN_SERVER_CONTINUES,
            )
        if execution is not None:
            _run_attempt(execution, child['id'], conversation_id, driver)
    finally:
        if execution is not None:
            execution.close()
    return True


def _mark_turn_not_continued(run_id, user_id, conversation_id, reason=None):
    """Record on a failed attempt that the server is not going on from it.

    A new request is held while the server has decided to follow a failed attempt and has not
    yet prepared the next one. That decision is read from the failed attempt, so an attempt
    the server then could not prepare, or chose not to follow, kept every new request waiting
    for the whole start grace. Once this is recorded the turn is over for every reader. A
    failure to record it changes nothing else: the hold lapses by itself.

    From 1.0.190 the attempt's reply is first settled on who acts next now that the server does
    not go on (``_settle_attempt_reply``), so the reply is as the person can act on it by the
    time any reader sees the turn end. From 1.0.413 ``reason``, the code for why nothing follows, is
    saved with it.

    Returns whether the turn has ended for every reader. False when the end, or a chat reply that
    says who acts next, could not be saved: the attempt is then asked about again (from 1.0.417).
    """
    try:
        current = get_orchestration_run(run_id, user_id, conversation_id=conversation_id, strict=True)
        if (
            not isinstance(current, dict) or current.get('status') != PLAN_STATUS_FAILED
            or current.get('latest_attempt_run_id') or current.get('server_continuation_ended_at')
        ):
            return True
        if current.get('turn_disposition') in TURN_DISPOSITIONS:
            try:
                recovery = recovery_projection(current)
                disposition = turn_disposition(None, recovery, current.get('failures'))
                if disposition != current['turn_disposition']:
                    _settle_attempt_reply(conversation_id, run_id, user_id, disposition, recovery)
            except Exception as exc:
                # A later look settles it, while there is one; the end of the turn is then recorded below.
                log_event(
                    '[ORCHESTRATION_RUNS] A failed attempt\'s reply could not be settled at the end of its turn.',
                    level=logging.WARNING, extra={
                        **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                        'stage': 'turn_disposition', 'error_type': type(exc).__name__,
                    },
                )
                if not current.get('workflow_execution') and follow_tries_left(current):
                    return False
        update_orchestration_run(
            run_id, user_id, {
                'server_continuation_ended_at': datetime.now(timezone.utc).isoformat(),
                **({'server_continuation_end_reason': reason} if isinstance(reason, str) else {}),
            },
            conversation_id=conversation_id,
        )
        return True
    except Exception as exc:
        log_event(
            '[ORCHESTRATION_RUNS] The end of a turn could not be recorded on its failed attempt.',
            level=logging.WARNING, extra={
                **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                'stage': 'automatic_continuation', 'error_type': type(exc).__name__,
            },
        )
        return False


def _log_turn_summary(run_id, conversation_id, user_id, settings):
    """One record for the turn when its last attempt here has ended: counts and codes only."""
    if not turn_ledger_enabled(settings):
        return
    record = get_orchestration_run(run_id, user_id, conversation_id=conversation_id, strict=True)
    if not record or not record.get('turn_id'):
        return
    if record.get('status') in ('completed', 'failed', 'cancelled') and not claim_turn_record(
        run_id, user_id, conversation_id,
    ):
        # Another pass over the ended run, as for a file made again: the turn is recorded.
        return
    latest = get_latest_turn_run(conversation_id, user_id, record['turn_id']) or record
    open_turn_ledger(
        settings, config.cosmos_orchestration_runs_container, conversation_id, user_id, record['turn_id'],
    ).log_summary(latest.get('status'))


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
