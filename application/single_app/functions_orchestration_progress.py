# functions_orchestration_progress.py

"""
The progress ledger: what a running plan observed, and the typed recoveries it applied.

The approved plan is a ledger of intent and is never changed while it runs; every durable
fence (plan binding, step fingerprints, checkpoints) depends on that. What can change is how
a step is attempted. When a required step fails with a typed failure, the executor consults
this module instead of failing the run at once:

- ``RECOVERIES`` maps a failure code to the recoveries the server defines for it. A recovery
  is admitted by policy read from the capability registry, never from request wording.
- A recovery is applied only when it is the single one admitted for that failure, and only
  within the approved plan: it adds no capability, source or effect.
- The ledger bounds the loop. The same failure observed again after a recovery is a stall and
  ends the loop; so does the round limit (``chat_orchestration_max_recovery_rounds``).

Everything recorded here is server vocabulary (step and capability identifiers, failure and
recovery codes), so entries are safe to log and to keep with the run. Each is also entered in
the turn's ledger (functions_orchestration_turn_ledger), which records every attempt of the
turn in one place.

The loop is off unless ``enable_chat_orchestration_reactive_loop`` is set.

Version: 1.0.189
Implemented in: 0.261.457
"""

import logging
from datetime import datetime, timezone

from functions_appinsights import log_event, workflow_log_context
from functions_claim_check import GAP_INFORMATION, GAP_PERSON
from functions_orchestration_failures import (
    M365_STEP_FAILURE_CODES, SIGNATURE_COMPARED_ON_THE_STEP, failure_signature,
)
from functions_orchestration_registry import (
    DEPENDENCY_PLAN_CONTRACT_VERSION, ROLE_GATHER, approval_floor_capability_ids,
    external_effect_capability_ids, get_capability,
)
from functions_orchestration_schema import ANSWER_STATES_GAP_CODE, failure_is_transient
from functions_orchestration_turn_ledger import ledger_of
from functions_task_completeness import CORRECTION_REPEATED

REACTIVE_LOOP_SETTING = 'enable_chat_orchestration_reactive_loop'
# A failed attempt the server goes on from is presented as part of one turn, not as its end.
ONE_TURN_SETTING = 'enable_chat_orchestration_one_turn'
ROUND_LIMIT_SETTING = 'chat_orchestration_max_recovery_rounds'
DEFAULT_ROUND_LIMIT = 2
MAX_ROUND_LIMIT = 5

RECOVERY_ACCEPT_PARTIAL_INPUT = 'accept_partial_input'
RECOVERY_RECHECK_ANSWER = 'recheck_answer'
RECOVERY_CONTINUE_ATTEMPT = 'continue_attempt'
RECOVERY_CONTINUE_AVAILABLE = 'continue_available_information'
RECOVERY_REVISE_PLAN = 'revise_plan'
# The planner may be asked for the plan that follows a failed attempt (from 0.261.552).
PLAN_REVISION_SETTING = 'enable_chat_orchestration_plan_revision'
# An answer that states a gap in what was gathered is held, and the planner is asked for a
# plan that gathers more (from 0.261.555). Off unless an administrator turns it on.
GATHER_AGAIN_SETTING = 'enable_chat_orchestration_gather_again'
# Why an attempt may not hold an answer that states a gap, one code for each condition of
# ``gather_again_decision`` (from 1.0.96). Before, every one was recorded as
# ``attempt_not_admitted``, and run 19 could not tell a plan with nothing that gathers from a
# later attempt.
GATHER_AGAIN_SETTING_OFF = 'setting_off'
GATHER_AGAIN_NOT_FOLLOWED = 'not_followed'
GATHER_AGAIN_NOT_FIRST_ATTEMPT = 'not_first_attempt'
GATHER_AGAIN_NO_ROUNDS = 'no_rounds'
GATHER_AGAIN_ACTING_STEP = 'acting_step'
GATHER_AGAIN_NO_GATHER_STEP = 'no_gather_step'
# A step runs after the answer step without reading what it writes (from 1.0.145). The planner
# is asked while the answer step runs, so what the attempt completes must be known then.
GATHER_AGAIN_STEP_AFTER_ANSWER = 'step_after_answer'
# The attempt delivers the answer an earlier attempt held, because the attempts after the hold
# ended without one (from 1.0.223). It is the hold's end, so it holds nothing again.
GATHER_AGAIN_HOLD_ENDED = 'hold_ended'
# How an answer's report records that it was delivered and not held.
GATHER_AGAIN_DELIVERED = 'delivered'

# What follows the last attempt of a turn whose answer was held to gather again, when no later
# attempt completed (from 1.0.223): an attempt that delivers the held answer from its saved check.
HELD_ANSWER_KIND = 'held_answer'
RECOVERY_DELIVER_HELD_ANSWER = 'deliver_held_answer'
# The server's reasons for not following a failed attempt that end the turn's attempts. When one
# of them ends the attempts after a hold, the held answer is the turn's answer (from 1.0.223).
# Not among them: the person's cancel (``not_failed``), a setting that is off (``disabled``), and
# a plan that waits for the person's approval (``needs_approval``): those turns have not ended on
# the server's side, or ended on the person's.
HOLD_ENDING_REASONS = frozenset({
    'not_eligible', 'confirmation_required', 'external_effect', 'repeats', 'turn_call_budget',
    'round_limit', 'stalled', 'closed',
})
# The server ended the attempt itself: its time or its wait was over, or it could not start
# (``closed_for`` on the attempt names which). No attempt follows one that ended so, whoever asks
# (from 1.0.426).
OUTCOME_CLOSED = 'closed'
# The attempt was given the answer its turn held, so nothing follows it (from 1.0.426).
OUTCOME_ANSWER_GIVEN = 'held_answer_given'
CLOSED_START_REFUSED = 'start_refused'
CLOSED_NOT_FOLLOWED = 'next_attempt_unavailable'
# A prepared attempt left to a later selection, which came to it past its start-by time, or once a
# newer turn of the conversation had begun.
CLOSED_START_LATE = 'start_late'
CLOSED_NEWER_TURN = 'newer_turn'

# How long the server may take to start an attempt it has prepared, or to prepare one it has decided
# on. Readers count the turn as going on for that long, and an attempt left to a later selection is
# not started after it (from 1.0.426).
SERVER_START_WINDOW_SECONDS = 600


def within_start_window(timestamp, now=None):
    """Whether the server may still start what it prepared or decided at this moment.

    A moment ahead of this worker's clock was saved by a worker whose clock is ahead: it is not late.
    One further ahead than the window itself is not a moment anybody can wait for.
    """
    try:
        moment = datetime.fromisoformat(str(timestamp))
    except (TypeError, ValueError):
        return False
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return abs(((now or datetime.now(timezone.utc)) - moment).total_seconds()) <= SERVER_START_WINDOW_SECONDS

OUTCOME_APPLIED = 'applied'
OUTCOME_RECOVERED = 'recovered'
OUTCOME_NOT_RECOVERED = 'not_recovered'
OUTCOME_STALLED = 'stalled'
OUTCOME_ROUND_LIMIT = 'round_limit'
# The planner's plan adds to the approved one: it is the person's to start (from 1.0.3).
OUTCOME_NEEDS_APPROVAL = 'needs_approval'
OUTCOME_AMBIGUOUS = 'ambiguous'

OUTCOME_OFFERED = 'offered'
STAGE_CONTINUATION = 'automatic_continuation'
STAGE_CONTINUATION_OFFER = 'automatic_continuation_offer'

# Which path recorded an offer of a run's next attempt (from 1.0.19), so duplicates can be
# counted (item 23). The end of the failed attempt's stream is where the server decides; a
# read of the run, including one when the conversation is opened again, only reports that
# decision; a retry request is the page asking for the next attempt.
OFFER_PATH_STREAM_END = 'stream_end'
OFFER_PATH_RUN_READ = 'run_read'
OFFER_PATH_RETRY_REQUEST = 'retry_request'

_LOG_PREFIX = '[ORCHESTRATION_PROGRESS]'
_OFFERS_LOGGED = set()
_OFFERS_LOGGED_LIMIT = 2048
_RECOVERED_STATUSES = ('completed', 'partial', 'waiting')


def _partial_input_admitted(step, observation):
    """The consumer's capability reads partial results, and the partial producer is known."""
    capability = get_capability(step.get('capability_id'), contract_version=DEPENDENCY_PLAN_CONTRACT_VERSION)
    return (
        bool(capability) and capability.get('partial_inputs_supported') is True
        and isinstance(observation.get('producer_step_id'), str) and bool(observation['producer_step_id'])
    )


def _accept_partial_input(step, observation, context):
    """Let this step read that producer's partial result; it must disclose the limitations."""
    accepted = getattr(context, 'accepted_partial_inputs', None)
    if not isinstance(accepted, set):
        accepted = context.accepted_partial_inputs = set()
    accepted.add((step['step_id'], observation['producer_step_id']))


def _answer_recheck_admitted(step, observation):
    """The answer itself was prepared; only its check did not pass or could not finish."""
    return observation.get('preparation_status') == 'prepared'


def _recheck_answer(step, observation, context):
    """Give this step's prepared answer one more check, with a new allowance of corrections."""
    admitted = getattr(context, 'completeness_recheck_step_ids', None)
    if not isinstance(admitted, set):
        admitted = context.completeness_recheck_step_ids = set()
    admitted.add(step['step_id'])


_RECHECK_ANSWER = ((
    RECOVERY_RECHECK_ANSWER, _answer_recheck_admitted, _recheck_answer,
    'Checking the answer once more and adjusting it where needed.',
),)

# failure code -> ((recovery id, admission policy, application, progress summary), ...)
RECOVERIES = {
    'input_partial_not_accepted': ((
        RECOVERY_ACCEPT_PARTIAL_INPUT, _partial_input_admitted, _accept_partial_input,
        'Earlier work finished with limitations. Continuing with what it produced and stating the limits.',
    ),),
    'completeness_incomplete': _RECHECK_ANSWER,
    'completeness_unavailable': _RECHECK_ANSWER,
}


def reactive_loop_enabled(settings):
    return (settings or {}).get(REACTIVE_LOOP_SETTING) is True


def one_turn_enabled(settings):
    """Whether a turn's attempts are presented as one turn. It needs the loop that makes them."""
    return reactive_loop_enabled(settings) and (settings or {}).get(ONE_TURN_SETTING) is True


def plan_revision_enabled(settings):
    """Whether the planner may be asked to revise a plan after a failed attempt."""
    return (settings or {}).get(PLAN_REVISION_SETTING) is True


def gather_again_enabled(settings):
    """Whether a turn may go back to gather. It needs the loop and the planner's revision."""
    return (
        reactive_loop_enabled(settings) and plan_revision_enabled(settings)
        and (settings or {}).get(GATHER_AGAIN_SETTING) is True
    )


def _reads(step_id, by_id, seen=None):
    """The steps one step reads, directly or through the steps it reads."""
    seen = set() if seen is None else seen
    for dependency in (by_id.get(step_id) or {}).get('depends_on') or ():
        if isinstance(dependency, str) and dependency not in seen:
            seen.add(dependency)
            _reads(dependency, by_id, seen)
    return seen


def gather_again_decision(
    settings, steps, *, attempt_index, followed, final_step_id=None, gap_round=None, hold_delivery=False,
):
    """Why this attempt may not hold an answer that states a gap, or None when it may.

    Every condition is a fact the server holds before the answer step runs, and each has its
    own code, in the order they are read (from 1.0.96):

    - ``setting_off``: the setting is off, or the loop or the planner's revision it needs.
    - ``not_followed``: whoever runs this attempt could not run its next one: the loop is off, or
      the plan needs the person's session or their roles and its driver does not hold them
      (functions_orchestration_attempt_follow.attempt_needs). Until 1.0.426 it was every attempt a
      page's request did not run.
    - ``not_first_attempt``: a later attempt that does not run a round of the gap loop
      (``gap_round``; from 1.0.145), such as a retry after another failure. Before 1.0.145 the
      planner was asked once per turn, and every later attempt delivered its answer.
    - ``no_rounds``: no further attempt is allowed (``chat_orchestration_max_recovery_rounds``):
      the attempt that would follow this one is past the round limit.
    - ``acting_step``: a step of the plan acts outside the conversation or needs the person to
      start it. The server never starts such a step again by itself, and an attempt it could
      not follow would leave the held answer undelivered.
    - ``no_gather_step``: the plan has no step that gathers, so a revised plan has nothing it
      may gather with. A plan whose only reads are analyses is one.
    - ``step_after_answer``: a step after the answer step (``final_step_id``) does not read it
      (from 1.0.145). The planner decides while the answer step runs, so every step the attempt
      completes has to have run by then.
    - ``hold_ended``: the attempt delivers an answer an earlier attempt held (``hold_delivery``;
      from 1.0.223). The hold has ended, so its answer is never held again.
    """
    if hold_delivery is True:
        return GATHER_AGAIN_HOLD_ENDED
    if not gather_again_enabled(settings):
        return GATHER_AGAIN_SETTING_OFF
    if followed is not True:
        return GATHER_AGAIN_NOT_FOLLOWED
    if attempt_index != 1 and not isinstance(gap_round, dict):
        return GATHER_AGAIN_NOT_FIRST_ATTEMPT
    if int(attempt_index or 1) > round_limit(settings):
        return GATHER_AGAIN_NO_ROUNDS
    enabled = [step for step in steps or () if isinstance(step, dict) and step.get('enabled', True)]
    acting = external_effect_capability_ids() | approval_floor_capability_ids()
    if any(step.get('capability_id') in acting for step in enabled):
        return GATHER_AGAIN_ACTING_STEP
    if not any(step.get('role') == ROLE_GATHER for step in enabled):
        return GATHER_AGAIN_NO_GATHER_STEP
    order = [step.get('step_id') for step in enabled]
    if final_step_id in order:
        by_id = {step.get('step_id'): step for step in enabled}
        if any(
            final_step_id not in _reads(step_id, by_id)
            for step_id in order[order.index(final_step_id) + 1:]
        ):
            return GATHER_AGAIN_STEP_AFTER_ANSWER
    return None


def answer_is_held(context, step):
    """Whether this answer step holds an answer whose check says it states a gap."""
    return (
        getattr(context, 'gather_again_admitted', False) is True
        and step.get('step_id') == getattr(context, 'completeness_final_step', None)
    )


# Why an answer that states a gap is delivered without asking the planner, from what would fill
# each gap it states (``gap_kinds``; from 1.0.132):
# - ``person_only``: only the person can supply what is missing, such as their own location.
# - ``deliverable_made_by_its_step``: what is missing is a chart, diagram, image or file. The
#   step that makes it does: a render step runs once the answer is delivered (holding the answer
#   skipped it). A chart the answer step was told it owed and still did not show is delivered
#   as the app's note, and nothing runs again for it (from 1.0.189).
# A gap another gather could fill is the planner's to decide (functions_gap_loop; from 1.0.145).
# From 1.0.132 until 1.0.145 the server decided it instead: ``nothing_new_to_gather`` when the
# attempt had left no selected document and no web capability unused.
GAP_NOT_HELD_PERSON_ONLY = 'person_only'
GAP_NOT_HELD_DELIVERABLE = 'deliverable_made_by_its_step'


def gap_not_held_reason(stated_gaps):
    """Why an answer stating ``stated_gaps`` is delivered without asking the planner, or None to ask.

    Decided from what would fill each gap (``gap_kinds``; from 1.0.132). A gap a source could
    fill (``information_missing``) is the planner's to decide (from 1.0.145). A gap only the
    person can fill (``person_only``) and a missing chart, diagram, image or file
    (``deliverable_made_by_its_step``) never hold the answer: gathering again fills neither. A
    stated gap saved before 1.0.132 has no kinds and is read as ``information_missing``
    (``stated_gap_requirements``).
    """
    kinds = {kind for gap in stated_gaps or () for kind in gap.get('gap_kinds') or (GAP_INFORMATION,)}
    if GAP_INFORMATION in kinds:
        return None
    if GAP_PERSON in kinds:
        return GAP_NOT_HELD_PERSON_ONLY
    return GAP_NOT_HELD_DELIVERABLE


def answer_held(record):
    """Whether this attempt ended holding a prepared answer that states a gap."""
    return any(
        isinstance(step, dict) and step.get('status') == 'failed'
        and (step.get('failure') or {}).get('code') == ANSWER_STATES_GAP_CODE
        for step in (record or {}).get('execution_steps') or []
    )


def held_result(record):
    """The step that holds this attempt's answer, and that answer as it was retained, or (None, None).

    Kept on the step when the answer was held (from 1.0.426). An answer held before has none.
    """
    for step in (record or {}).get('execution_steps') or []:
        if (
            isinstance(step, dict) and step.get('status') == 'failed'
            and (step.get('failure') or {}).get('code') == ANSWER_STATES_GAP_CODE
            and isinstance(step.get('held_result'), dict)
        ):
            return step, step['held_result']
    return None, None


def round_limit(settings):
    raw = (settings or {}).get(ROUND_LIMIT_SETTING)
    if isinstance(raw, bool):
        return DEFAULT_ROUND_LIMIT
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_ROUND_LIMIT
    return value if 0 <= value <= MAX_ROUND_LIMIT else DEFAULT_ROUND_LIMIT


def partial_input_accepted(context, step_id, producer_step_id):
    """Whether a recovery let this step read that producer's partial result."""
    accepted = getattr(context, 'accepted_partial_inputs', None)
    return isinstance(accepted, set) and (step_id, producer_step_id) in accepted


def correction_repeated(step):
    """Whether this saved step's answer check ended on a finding its correction was already given.

    The check's own report says so (``completeness_correction_repeated``). The prepared answer
    is unchanged, so checking it again returns the same finding, and the check stops at once
    without a correction (run 18: USFS-03, ARMY-10, FDA-10 and TRE-10, from 1.0.89).
    """
    report = step.get('task_completeness') if isinstance(step, dict) else None
    return (
        step.get('status') == 'failed' if isinstance(step, dict) else False
    ) and isinstance(report, dict) and report.get('reason_code') == CORRECTION_REPEATED


def repeated_correction_finding(step):
    """What the planner is told about such a step: the check's findings, as the run saved them.

    Each requirement the answer did not meet, with its status and what the check found. None
    for any other step.
    """
    if not correction_repeated(step):
        return None
    unmet = [
        {
            'requirement': item.get('requirement'), 'status': item.get('status'),
            'what_the_check_found': item.get('reason'),
        }
        for item in step['task_completeness'].get('requirements') or ()
        if isinstance(item, dict) and item.get('status') != 'satisfied'
    ]
    return {
        'author': 'planner', 'code': CORRECTION_REPEATED,
        'detail': {'the_answer_check_returned_these_again_after_a_correction': unmet},
    }


def _failed_steps(record):
    return frozenset(
        (step.get('step_id'), (step.get('failure') or {}).get('code'))
        for step in (record or {}).get('execution_steps') or []
        if isinstance(step, dict) and step.get('status') == 'failed'
    )


# An answer step's check is judged again from the answer it writes on each attempt; its code
# does not say which requirement was unmet. Its failures are compared on the step, as before
# 1.0.189, so the answer check's own recovery and the gather-again loop are unchanged.
_COMPARED_ON_THE_STEP = SIGNATURE_COMPARED_ON_THE_STEP


def _failed_signatures(record):
    """What failed in an attempt, without the names of the steps that failed (from 1.0.189).

    Each failed step's ``failure_signature``: capability, code, cause, engine code and subject. A
    step that only waited on a failed one is not counted. An attempt that failed with no failed
    step, such as a file its steps did not deliver, is one signature of its own failure. Until
    1.0.189 attempts were compared by step ID and code, and a revised plan that renamed its steps
    and failed the same way was followed by the same plan again (run 23, NASA-09 t2).
    """
    capabilities = {
        step.get('step_id'): step.get('capability_id')
        for step in ((record or {}).get('plan') or {}).get('steps') or () if isinstance(step, dict)
    }
    found = set()
    for step in (record or {}).get('execution_steps') or ():
        if not isinstance(step, dict) or step.get('status') != 'failed':
            continue
        failure = step['failure'] if isinstance(step.get('failure'), dict) else {}
        if failure.get('code') == 'dependency_unavailable':
            continue
        signature = failure_signature(step.get('capability_id') or capabilities.get(step.get('step_id')), failure)
        found.add((step.get('step_id'), *signature) if failure.get('code') in _COMPARED_ON_THE_STEP else signature)
    if not found and isinstance((record or {}).get('failure'), dict):
        found.add(('attempt', *failure_signature(None, record['failure'])))
    return frozenset(found)


def _failed_transiently(record):
    """Whether every step that failed, failed on a condition of its provider that passes.

    A rate limit or a provider outage met twice is not the attempt making no progress: the
    request was never judged. Such an attempt is followed until the round limit, not stopped
    as stalled (from 0.261.549). In one test run an image step was rate limited on two
    attempts and no third was made, where the run before had delivered on its third.
    Steps that only waited on a failed step are not counted.
    """
    failures = [
        step.get('failure') for step in (record or {}).get('execution_steps') or []
        if isinstance(step, dict) and step.get('status') == 'failed'
        and (step.get('failure') or {}).get('code') != 'dependency_unavailable'
    ]
    return bool(failures) and all(failure_is_transient(failure) for failure in failures)


def automatic_continuation(record, recovery, settings, *, parent=None):
    """Whether a failed attempt may be followed by the next one without the user's sign-off.

    The user approved a plan; the next attempt is admitted here only while it stays inside that
    approval. A failed attempt has one kind of successor, a plan and the completed steps it
    keeps, and this is the one place that chooses who writes that plan:

    - ``retry``: the approved plan again, from its failed step. Chosen while that can still
      make progress.
    - ``available_information``: a plan that is not the approved one and is ready now. The
      server wrote it from the failed attempt alone, or the planner wrote it for this attempt
      and the server accepted it (``revised_plan_ready``).
    - ``revise_plan``: no such plan exists yet and the approved plan again would not help, so
      the planner is asked for one (from 0.261.552, behind its own setting). The server
      writes the plan itself wherever it can, which costs no model call; the planner is the
      general case.

    None adds a source, or a capability the approved plan does not use. An attempt that would
    run an external action again, or that needs the user's confirmation, is never continued
    here.

    Returns ``(decision, reason)``: a decision dict with ``kind``, ``recovery``, ``round`` and
    ``round_limit``, or ``None`` with the server code for why not.
    """
    if not reactive_loop_enabled(settings) or not isinstance(record, dict) or not isinstance(recovery, dict):
        return None, 'disabled'
    if record.get('status') != 'failed' or record.get('cancellation_requested_at'):
        return None, 'not_failed'
    if record.get('closed_for'):
        return None, OUTCOME_CLOSED
    revised = recovery.get('revised_plan_ready') is True
    if revised and recovery.get('revised_plan_needs_approval') is True:
        # The planner's plan adds a capability or a source to the approved plan. Scope
        # growth waits for the person (decision of 18 November 2026; from 1.0.3).
        return None, OUTCOME_NEEDS_APPROVAL
    may_revise = plan_revision_enabled(settings) and recovery.get('can_revise_plan') is True
    if revised:
        # A held answer's attempt ends with the planner's plan that gathers again already
        # accepted (functions_gap_loop; from 1.0.145): the planner decided while the answer
        # step waited. An attempt that holds one without such a plan is followed as any other,
        # by the same plan again, which delivers the held answer from its saved check.
        kind, recovery_id = 'available_information', RECOVERY_REVISE_PLAN
    elif recovery.get('eligible') is True:
        kind, recovery_id = 'retry', RECOVERY_CONTINUE_ATTEMPT
    elif recovery.get('can_use_available_information') is True:
        kind, recovery_id = 'available_information', RECOVERY_CONTINUE_AVAILABLE
    elif may_revise:
        kind, recovery_id = 'revise_plan', RECOVERY_REVISE_PLAN
    else:
        return None, 'not_eligible'
    if recovery.get('requires_confirmation') is not False:
        return None, 'confirmation_required'
    limit = round_limit(settings)
    rounds = max(0, int(record.get('attempt_index') or 1) - 1)

    def answer_instead(reason):
        """The same plan again would fail the same way, so another plan follows where there
        is one: the server's answer from what the attempt completed (from 0.261.549), or
        else the planner's revision (from 0.261.552). Before, the turn ended there with no
        answer."""
        if kind == 'retry' and rounds < limit:
            if recovery.get('can_use_available_information') is True:
                return {
                    'kind': 'available_information', 'recovery': RECOVERY_CONTINUE_AVAILABLE,
                    'round': rounds + 1, 'round_limit': limit,
                }, None
            if may_revise:
                return {
                    'kind': 'revise_plan', 'recovery': RECOVERY_REVISE_PLAN,
                    'round': rounds + 1, 'round_limit': limit,
                }, None
        return None, reason

    rerun = set(recovery.get('retry_step_ids') or ())
    effects = external_effect_capability_ids()
    # A step that ran an action whose functions only read may run again: it changes nothing
    # outside the conversation (from 0.261.553). The executor records it from the action's
    # stored type. One turn ended on a telemetry read's first failed call because of this.
    read_only = {
        step.get('step_id') for step in record.get('execution_steps') or []
        if isinstance(step, dict) and step.get('action_read_only') is True
        and step.get('capability_id') == 'action_invoke'
    }
    if any(
        step.get('step_id') in rerun and step.get('capability_id') in effects
        and step.get('step_id') not in read_only
        for step in (record.get('plan') or {}).get('steps') or [] if isinstance(step, dict)
    ):
        return None, 'external_effect'
    if revised or kind == 'revise_plan':
        # A plan written for this attempt is not the approved plan again, so whether that
        # one would repeat or stall does not bear on it. The round limit does.
        if rounds >= limit:
            return None, OUTCOME_ROUND_LIMIT
        return {'kind': kind, 'recovery': recovery_id, 'round': rounds + 1, 'round_limit': limit}, None
    if any(
        isinstance(step, dict) and step.get('status') == 'failed'
        and ((step.get('failure') or {}).get('repeats_on_retry') is True or correction_repeated(step))
        for step in record.get('execution_steps') or []
    ):
        # A step said the same inputs fail the same way, such as a file refused for its content.
        # The server does not start that attempt by itself; the person may still ask for it.
        # An answer whose check returned a finding its correction was already given is the
        # same: checking that answer again returns the same finding (from 1.0.89). The plan
        # that follows is the server's own or the planner's, which is given the findings.
        return answer_instead('repeats')
    if rounds >= limit:
        return None, OUTCOME_ROUND_LIMIT
    if record.get('retry_of_run_id'):
        # The attempt before this one failed the same steps for the same reasons: another
        # attempt of the same kind would be a third. Unreadable history is treated the same.
        if not isinstance(parent, dict) or parent.get('id') != record['retry_of_run_id']:
            return None, OUTCOME_STALLED
        failed = _failed_steps(record)
        before = _failed_steps(parent)
        signatures = _failed_signatures(record)
        if signatures and signatures == _failed_signatures(parent) and not _failed_transiently(record):
            # The attempt failed the way the one before it did, whatever its steps are called
            # (from 1.0.189). The same plan does not follow a third time; another plan follows
            # where there is one.
            return answer_instead(OUTCOME_STALLED)
        if (
            kind == 'retry' and failed and _failed_transiently(record)
            and {step_id for step_id, _ in failed} == {step_id for step_id, _ in before}
            and recovery.get('can_use_available_information') is True
        ):
            # The same steps stayed unavailable on a provider condition on two attempts, each
            # after its retries in place, and the server has a plan that answers from what
            # the attempt completed: a web search left out, or a file's content written as the
            # reply. That plan follows, not the approved one a third time (from 1.0.89). In
            # run 18 one web search failed on all three attempts and the turn ended with no
            # answer although the documents had been analyzed (OWEB-02).
            return {
                'kind': 'available_information', 'recovery': RECOVERY_CONTINUE_AVAILABLE,
                'round': rounds + 1, 'round_limit': limit,
            }, None
        if (
            failed and {step_id for step_id, _ in failed} == {step_id for step_id, _ in before}
            and not _failed_transiently(record)
        ):
            # The same steps failed again for another reason. The approved plan a third time
            # is the same steps a third time, so another plan follows where there is one
            # (from 0.261.553). One turn failed a calculation on its time limit, then on its
            # program, then on its time limit: no two attempts in a row matched, the rounds
            # ran out, and the planner was never asked. Without another plan the approved
            # one is tried again, as before.
            decision, _ = answer_instead(OUTCOME_STALLED)
            if decision is not None:
                return decision, None
    return {'kind': kind, 'recovery': recovery_id, 'round': rounds + 1, 'round_limit': limit}, None


def is_hold_delivery(record):
    """Whether this attempt delivers an answer an earlier attempt of its turn held (from 1.0.223)."""
    held = (record or {}).get('hold_delivery') if isinstance(record, dict) else None
    return isinstance(held, dict) and isinstance(held.get('held_run_id'), str) and bool(held['held_run_id'])


def held_answer_continuation(record, reason, held, settings, *, ending=HOLD_ENDING_REASONS):
    """The hold's end: the attempt that delivers a held answer, or None (from 1.0.223).

    An attempt that held an answer to gather again kept it as the turn's answer unless a later
    attempt completed. ``record`` is a failed attempt after that hold, ``reason`` the server's
    code for not following it, and ``held`` the nearest earlier attempt of the turn that holds an
    answer (``answer_held``), read by the caller from the attempt's lineage. When the attempts
    after the hold ended without an answer (``HOLD_ENDING_REASONS``), the held answer is
    delivered by one more attempt that runs the holder's plan from its saved steps and saved
    check, with no model call. Before 1.0.223 nothing followed, and the turn ended with no answer
    though one was prepared (run 24, OWEB-08).

    It is one decision, never two: an attempt that is itself such a delivery, or that holds an
    answer of its own, is never followed this way. The person's cancel, a plan waiting for their
    approval, and a setting turned off are not ends the server reached, so nothing is delivered
    for them. The delivery is not a round of the turn and makes no model call, so neither the
    round limit nor the call budget stops it.

    ``ending`` is the reasons that end the hold for whoever asks: a driver with nobody to approve a
    plan or to start an attempt adds those reasons to the server's own (from 1.0.426).
    """
    if (
        reason not in ending or not gather_again_enabled(settings)
        or not isinstance(record, dict) or not isinstance(held, dict)
        or record.get('status') != 'failed' or record.get('cancellation_requested_at')
        or is_hold_delivery(record) or answer_held(record)
        or held.get('id') in (None, record.get('id')) or held.get('status') != 'failed'
        or not answer_held(held) or held.get('turn_id') != record.get('turn_id')
    ):
        return None
    rounds = max(0, int(record.get('attempt_index') or 1) - 1)
    return {
        'kind': HELD_ANSWER_KIND, 'recovery': RECOVERY_DELIVER_HELD_ANSWER, 'held_run_id': held['id'],
        'round': rounds + 1, 'round_limit': round_limit(settings),
    }


def stopped_without_effects(step):
    """Whether a failed step is known to have changed nothing outside the plan.

    An action step that stopped for Microsoft 365 sign-in, approval or policy ran only its
    one Microsoft 365 action. In a step that gathers, that action can only read:
    ``functions_m365_runtime.step_m365_context`` removes the send, invite and read-state
    functions. Retrying it repeats no change, so it needs no confirmation. A step that performs
    an operation keeps those functions, so it may have acted before it stopped (from 1.0.269).

    The intent is read from the step as the executor saved it. A step that saved neither intent
    is not known to have only read.
    """
    failure = step.get('failure')
    arguments = step.get('arguments')
    return (
        step.get('capability_id') == 'action_invoke'
        and isinstance(arguments, dict) and arguments.get('execution_intent') == 'gather'
        and isinstance(failure, dict) and failure.get('code') in M365_STEP_FAILURE_CODES
    )


def may_have_acted(record):
    """Whether a step of this attempt acted outside the conversation, or may have (from 1.0.426).

    Read from the saved steps, whatever the attempt came to: a step that completed did act, and
    one that was cut off may have. An action recorded as only reading did not.
    """
    effects = external_effect_capability_ids()
    return any(
        isinstance(step, dict) and step.get('capability_id') in effects
        and step.get('status') not in (None, 'pending', 'skipped')
        and step.get('action_read_only') is not True
        and (step.get('failure') or {}).get('code') != 'dependency_unavailable'
        and not stopped_without_effects(step)
        for step in (record or {}).get('execution_steps') or ()
    )


def continuation_decided(record):
    """Whether the server's own decision about this failed attempt is saved on it.

    The end of the attempt's stream saves it: the next attempt it started
    (``latest_attempt_run_id``) or that it is not going on (``server_continuation_ended_at``).
    """
    return isinstance(record, dict) and bool(
        record.get('latest_attempt_run_id') or record.get('server_continuation_ended_at')
    )


def log_continuation_offer(decision, reason, record, recovery, *, path=OFFER_PATH_RUN_READ):
    """Record what the server told the client about a failed attempt: offered, or why not.

    The end of the attempt's stream records its decision once. A read of the run records it
    only until that decision is saved on the run (from 1.0.19): before, every read recorded it
    again, two or three times for one run and again when the conversation was opened later.
    Reads are still recorded once per (run, answer) pair on each worker. An attempt that is
    still live, or a setting that is off, is not an answer and is not logged.
    """
    if reason in ('disabled', 'not_failed') or (recovery or {}).get('reason_code') == 'execution_live':
        return
    if path != OFFER_PATH_STREAM_END:
        if continuation_decided(record):
            return
        key = (record.get('id'), OUTCOME_OFFERED if decision else reason)
        if key in _OFFERS_LOGGED:
            return
        if len(_OFFERS_LOGGED) >= _OFFERS_LOGGED_LIMIT:
            _OFFERS_LOGGED.clear()
        _OFFERS_LOGGED.add(key)
    log_automatic_continuation(
        decision, reason, record, stage=STAGE_CONTINUATION_OFFER,
        outcome=OUTCOME_OFFERED if decision else reason, recovery_reason=(recovery or {}).get('reason_code'),
        path=path,
    )


def _seconds_since(value):
    """Whole seconds since a saved time, or ``None`` when it is not one."""
    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return max(0, int((datetime.now(timezone.utc) - moment).total_seconds()))


def log_automatic_continuation(
    decision, reason, record, *, successor_run_id=None, stage=STAGE_CONTINUATION, outcome=None,
    recovery_reason=None, path=None,
):
    """One ledger line per automatic successor, or per refusal of one. Server codes only.

    ``offer_path`` says which path recorded it, with the failed attempt's number and how long
    after it ended, so duplicates can be counted (from 1.0.19).
    """
    failure = record.get('failure') if isinstance(record.get('failure'), dict) else {}
    attempt = record.get('attempt_index')
    log_event(
        f'{_LOG_PREFIX} Progress recorded.',
        level=logging.INFO if decision else logging.WARNING,
        extra={
            **workflow_log_context(
                run_id=successor_run_id or record.get('id'), conversation_id=record.get('conversation_id'),
            ),
            'stage': stage, 'failure_code': failure.get('code'),
            'capability_id': failure.get('capability_id'),
            'recovery': (decision or {}).get('recovery'),
            'progress_outcome': outcome or (OUTCOME_APPLIED if decision else reason),
            'recovery_reason': recovery_reason,
            'round': (decision or {}).get('round'), 'round_limit': (decision or {}).get('round_limit'),
            'offer_path': path,
            'failed_attempt': attempt if type(attempt) is int else 1,
            'failed_attempt_age_seconds': _seconds_since(record.get('completed_at')),
        },
    )


class ProgressLedger:
    """One run's observations and recoveries, in the order they happened."""

    def __init__(self, settings, context=None):
        self.enabled = reactive_loop_enabled(settings)
        self.limit = round_limit(settings)
        self.context = context
        self.turn = ledger_of(context)
        self.entries = []
        self._observed = set()

    @property
    def rounds(self):
        return sum(1 for entry in self.entries if entry['recovery'] is not None)

    def _record(self, step, failure_code, recovery, outcome, observation):
        producer = getattr(self.context, 'task_results', {}).get(observation.get('producer_step_id'))
        entry = {
            'round': self.rounds + (1 if recovery is not None else 0),
            'step_id': step['step_id'], 'capability_id': step['capability_id'],
            'failure_code': failure_code, 'recovery': recovery, 'outcome': outcome,
        }
        producer_capability = getattr(getattr(producer, 'producer', None), 'capability_id', None)
        if producer_capability:
            entry['producer_capability_id'] = producer_capability
        self.entries.append(entry)
        self._log(entry)
        return entry

    def _log(self, entry):
        # The turn's ledger takes the entry as it stands now. A settled recovery is a second
        # entry there: nothing in that ledger is rewritten.
        self.turn.append(
            'step', 'server', 'recovery', run_id=getattr(self.context, 'run_id', None),
            step_id=entry['step_id'], capability_id=entry['capability_id'], code=entry['failure_code'],
            recovery=entry['recovery'], outcome=entry['outcome'], round=entry['round'],
            round_limit=self.limit, producer_capability_id=entry.get('producer_capability_id'),
        )
        log_event(
            f'{_LOG_PREFIX} Progress recorded.',
            level=logging.INFO if entry['outcome'] in (OUTCOME_APPLIED, OUTCOME_RECOVERED) else logging.WARNING,
            extra={
                **workflow_log_context(
                    run_id=getattr(self.context, 'run_id', None),
                    conversation_id=getattr(self.context, 'conversation_id', None),
                    step_id=entry['step_id'],
                ),
                'stage': 'progress_ledger', 'capability_id': entry['capability_id'],
                'failure_code': entry['failure_code'], 'recovery': entry['recovery'],
                'progress_outcome': entry['outcome'], 'round': entry['round'], 'round_limit': self.limit,
                'producer_capability_id': entry.get('producer_capability_id'),
            },
        )

    def recover(self, step, result, context):
        """Apply the one admitted recovery for a failed step, or return ``None`` to let it fail.

        Returns the ledger entry of an applied recovery; the caller runs the step again and
        reports the result with ``settle``.
        """
        if not self.enabled or not isinstance(result, dict):
            return None
        failure_code = (result.get('failure') or {}).get('code')
        observation = result.get('observation') if isinstance(result.get('observation'), dict) else {}
        admitted = [
            recovery for recovery in RECOVERIES.get(failure_code, ())
            if recovery[1](step, observation)
        ]
        if not admitted:
            return None
        signature = (step['step_id'], failure_code, observation.get('producer_step_id'))
        if signature in self._observed:
            # The recovery ran and the same failure came back: no progress is being made.
            self._record(step, failure_code, None, OUTCOME_STALLED, observation)
            return None
        if self.rounds >= self.limit:
            self._record(step, failure_code, None, OUTCOME_ROUND_LIMIT, observation)
            return None
        if len(admitted) != 1:
            # More than one valid recovery is a decision, and nothing here guesses one.
            self._record(step, failure_code, None, OUTCOME_AMBIGUOUS, observation)
            return None
        self._observed.add(signature)
        recovery_id, _admitted, apply, summary = admitted[0]
        apply(step, observation, context)
        entry = self._record(step, failure_code, recovery_id, OUTCOME_APPLIED, observation)
        return {**entry, 'summary': summary, 'entry': entry}

    def settle(self, applied, result):
        """Record whether the step completed after a recovery."""
        entry = applied['entry']
        status = result.get('status') if isinstance(result, dict) else None
        entry['outcome'] = OUTCOME_RECOVERED if status in _RECOVERED_STATUSES else OUTCOME_NOT_RECOVERED
        self._log(entry)

    def to_list(self):
        return [dict(entry) for entry in self.entries]

    def would_recover(self, step, result):
        """Whether ``recover`` would apply a recovery to this failed result. Changes nothing.

        The turn's last attempt asks this before it delivers an answer whose check did not
        pass: while one more check of the answer would follow, the step fails as before, and
        the answer is delivered only once nothing more follows (from 1.0.85).
        """
        if not self.enabled or not isinstance(result, dict) or not isinstance(step, dict):
            return False
        failure_code = (result.get('failure') or {}).get('code')
        observation = result.get('observation') if isinstance(result.get('observation'), dict) else {}
        admitted = [recovery for recovery in RECOVERIES.get(failure_code, ()) if recovery[1](step, observation)]
        signature = (step.get('step_id'), failure_code, observation.get('producer_step_id'))
        return len(admitted) == 1 and signature not in self._observed and self.rounds < self.limit
