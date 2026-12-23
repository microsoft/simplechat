# functions_provider_conditions.py
"""One policy for a provider condition met on any outside call.

Version: 1.0.320
Implemented in: 1.0.162

An outside call is a request this application makes to a service it does not run: a model
request, a Foundry agent invocation, a web search, an agent's own model request. Such a call
can meet a condition of the provider that says nothing about the request: a request limit, a
busy or failing service, a timeout, a lost connection. Before 1.0.162 each path read and
waited out that condition its own way. Run 21 showed the cost: four classic chat web searches
met the search provider's limit, could not read it (a direct search kept no thread, so the
failed run and its code were never read), tried again after a fixed 3 and 10 seconds against a
limit that lasted about three minutes, and told the person only that the search "encountered
an error", while orchestrated searches in the same minutes read ``rate_limit_exceeded`` and
waited a minute.

This module is the one place that decides, from typed facts only:

1. **What the condition is.** ``provider_facts`` are the facts a failed call carries: its
   HTTP status, the provider's own code for why its run ended, the wait the provider asked
   for, and whether it timed out or lost its connection. ``provider_condition`` types them
   as one application-owned failure (``build_failure``): ``provider_rate_limited``,
   ``provider_http_error``, ``provider_timeout``, ``connection_failed``,
   ``provider_request_refused``, ``provider_quota_exceeded`` or ``provider_failed``. No error
   text is read, ever.
2. **Whether to wait, and how long.** ``ProviderWaitBudget`` is the rule every caller
   shares: the wait the provider asked for; a minute for a limit that named none; a wait
   that doubles from two seconds to a minute for an outage that named none; one short wait
   for a timeout, a lost connection or a failure the provider did not explain. Waits are
   started only while they fit in the budget of the call site (three minutes) and in the
   time its caller has left.
3. **What to say when it gives up.** ``provider_cause`` names the condition for the person
   in application-owned words chosen by code, by the service and the condition's code:
   "The web search service is busy right now", never "encountered an error" for a
   condition that was read.

``call_after_provider_wait`` and its two variants (one that yields a notice for a caller that
streams, one that awaits for a caller on an event loop) are the loop every path runs. Each is
given ``failure_of``, which types that path's errors with ``provider_condition``.

Who uses it: orchestration's planning, checks and step retries and classic chat's answer
(through ``functions_orchestration_model_failures``, which types a model request's errors);
a web search made directly by classic chat and one made inside an orchestration step
(``functions_chat_web_search.perform_web_search``, ``functions_orchestration_adapters``); Web IQ
(``functions_web_iq``); an agent's own model requests (``model_tool_chat_completion``); and
classic chat's reply to a stream that ended on a limit.
"""

import asyncio
import logging
import re
import time

from functions_appinsights import log_event
from functions_model_endpoint_diagnostics import retry_after_seconds_of, token_quota_exceeded_of
from functions_orchestration_failures import (
    MAX_PROVIDER_RETRY_AFTER_SECONDS, RATE_LIMIT_RETRY_WAIT_SECONDS, build_failure, failure_is_transient,
    transient_retry_wait_seconds,
)
from functions_orchestration_timing import OrchestrationExecutionStopped
from functions_web_search_results import describe_web_search_exception

_LOG_PREFIX = '[PROVIDER_CONDITION]'

# The run error codes the agent service documents: a limit that passes, and a request it
# will not run. Read as names; no message is read.
PROVIDER_RATE_LIMIT_CODES = frozenset({'rate_limit_exceeded'})
PROVIDER_REQUEST_REFUSED_CODES = frozenset({'invalid_prompt'})
# Why a provider's run ended incomplete, as the provider names it (``incomplete_details.reason``),
# when the same request would end the same way: its content filter stopped it (from 1.0.320).
# Before, such a run read as a failure the provider did not explain, was made again, and the
# plan was told the service failed (run 26, WF-09: eight searches for one query).
PROVIDER_REFUSED_INCOMPLETE_REASONS = frozenset({'content_filter'})

# The conditions in which the provider said to come back later: a call waits these out as
# often as the waits fit in its budget. A timeout, a lost connection or an unexplained
# failure is made again once.
PROVIDER_WAIT_CODES = frozenset({'provider_rate_limited', 'provider_http_error'})
# How long one call site waits for the provider in all (``ProviderWaitBudget``). Three
# minutes: a provider's request and token limits are counted per minute, so this outlasts
# three of its windows. Run 20's burst lasted two minutes and run 21's about three. Longer
# would leave the person looking at a waiting notice for longer than a limit usually lasts.
PROVIDER_WAIT_BUDGET_SECONDS = 180
# A request that timed out, lost its connection or failed unexplained is made again after
# this wait, once.
TRANSIENT_RETRY_WAIT_SECONDS = 1.5
# An outage (a 5xx or a 408) whose provider named no wait: the first wait, and the longest.
# Each wait doubles the one before, so a service that is down is asked seven times in two
# minutes instead of once every second and a half.
OUTAGE_FIRST_WAIT_SECONDS = 2
OUTAGE_MAX_WAIT_SECONDS = 60

_PROVIDER_CODE = re.compile(r'[a-z][a-z0-9_]{0,63}')
_CAUSE_DEPTH = 6
_NO_FACTS = object()


# --------------------------------------------------------------------------------------
# 1. The condition, from typed facts
# --------------------------------------------------------------------------------------

def provider_facts(
    *, status=None, provider_code=None, retry_after_seconds=None, timeout=False, connection=False,
    quota_exceeded=False, incomplete_reason=None,
):
    """The typed facts of one failed outside call, each kept only in its closed form.

    ``status`` is an HTTP status from 400 to 599; ``provider_code`` is the provider's own
    short name for why its run ended; ``retry_after_seconds`` is the wait it asked for, in
    whole seconds; ``timeout`` and ``connection`` say the call timed out or never connected;
    ``quota_exceeded`` says a gateway marked its 403 as a used-up token quota (from 1.0.277);
    ``incomplete_reason`` is the provider's own short name for why its run ended incomplete
    (from 1.0.320).
    """
    return {
        'status': status if type(status) is int and 400 <= status <= 599 else None,
        'provider_code': (
            provider_code if isinstance(provider_code, str) and _PROVIDER_CODE.fullmatch(provider_code) else None
        ),
        'retry_after_seconds': (
            retry_after_seconds
            if type(retry_after_seconds) is int and 0 < retry_after_seconds <= MAX_PROVIDER_RETRY_AFTER_SECONDS
            else None
        ),
        'timeout': bool(timeout),
        'connection': bool(connection),
        'quota_exceeded': quota_exceeded is True,
        'incomplete_reason': (
            incomplete_reason
            if isinstance(incomplete_reason, str) and _PROVIDER_CODE.fullmatch(incomplete_reason) else None
        ),
    }


def _stated_facts(error):
    """The facts an error's own raiser stated (``provider_condition_facts``), or ``_NO_FACTS``.

    Code that raises its own error for a provider's answer knows the facts better than a
    reader of the error can: Web IQ sets a dict of them, or None for a failure that is not
    the provider's (a configuration the search cannot run with).
    """
    seen = set()
    current = error
    for _depth in range(_CAUSE_DEPTH):
        if current is None or id(current) in seen:
            break
        seen.add(id(current))
        stated = getattr(current, 'provider_condition_facts', _NO_FACTS)
        if stated is None or isinstance(stated, dict):
            return stated
        current = current.__cause__ or current.__context__
    return _NO_FACTS


def provider_facts_of(error):
    """The typed facts of a failed outside call, read from its error: types and structured values.

    The HTTP status the error or a cause carries, the provider run's code a Foundry
    invocation attached (``provider_run_error``), the provider's Retry-After, and whether a
    timeout or a connection error is in the cause chain. Never the error's text.
    """
    stated = _stated_facts(error)
    if isinstance(stated, dict):
        return provider_facts(**{
            name: stated.get(name)
            for name in (
                'status', 'provider_code', 'retry_after_seconds', 'timeout', 'connection', 'quota_exceeded',
                'incomplete_reason',
            )
            if stated.get(name) is not None
        })
    described = describe_web_search_exception(error)
    return provider_facts(
        status=described['provider_status'], provider_code=described['provider_code'],
        retry_after_seconds=retry_after_seconds_of(error),
        timeout=described['provider_timeout'], connection=described['provider_connection'],
        quota_exceeded=token_quota_exceeded_of(error),
        incomplete_reason=described['provider_incomplete_reason'],
    )


def provider_condition_of_run(run):
    """The condition of a failed web search, from the structured facts its run record kept."""
    run = run if isinstance(run, dict) else {}
    if run.get('status') == 'agent_not_configured':
        return build_failure('provider_not_configured')
    return provider_condition(provider_facts_of_run(run))


def provider_facts_of_run(run):
    """The typed facts a web search's run record kept of its failure."""
    run = run if isinstance(run, dict) else {}
    return provider_facts(
        status=run.get('provider_status'), provider_code=run.get('provider_code'),
        retry_after_seconds=run.get('provider_retry_after_seconds'),
        timeout=run.get('provider_timeout'), connection=run.get('provider_connection'),
        incomplete_reason=run.get('provider_incomplete_reason'),
    )


# What a provider's answer said of a request it did not carry out (from 1.0.425). Closed.
SIGNAL_REQUEST_INVALID = 'request_invalid'
SIGNAL_RESPONSE_FILTERED = 'response_filtered'
SIGNAL_QUOTA = 'quota'


def provider_signal_of_run(run):
    """Which of the closed signals a failed search's facts hold, or None.

    ``response_filtered`` is the provider stopping what the search returned, which depends on what
    it found, not only on the request: the same request is not proven to be refused again.
    """
    facts = provider_facts_of_run(run)
    if facts['incomplete_reason'] in PROVIDER_REFUSED_INCOMPLETE_REASONS:
        return SIGNAL_RESPONSE_FILTERED
    if facts['provider_code'] in PROVIDER_REQUEST_REFUSED_CODES or facts['status'] in (400, 422):
        return SIGNAL_REQUEST_INVALID
    return SIGNAL_QUOTA if facts['status'] == 403 and facts['quota_exceeded'] else None


def provider_condition(facts):
    """The one application-owned failure for the facts of a failed outside call.

    A 429 or the provider's own limit code is ``provider_rate_limited``; a 403 a gateway marked
    as a used-up token quota is ``provider_quota_exceeded``, which no wait outlasts; any other HTTP
    status is ``provider_http_error`` with the status (an outage when it is a 5xx or a 408);
    then a timeout, a lost connection, a request the provider says it will not run (its own code,
    or a run its content filter ended incomplete), and last
    ``provider_failed`` for a failure the provider did not explain. Whether the condition
    passes is ``failure_is_transient``'s to say.
    """
    facts = facts if isinstance(facts, dict) else {}
    status = facts.get('status')
    retry_after = facts.get('retry_after_seconds')
    if status == 429:
        return build_failure('provider_rate_limited', provider_status=429, retry_after_seconds=retry_after)
    if status == 403 and facts.get('quota_exceeded') is True:
        return build_failure('provider_quota_exceeded', provider_status=403, repeats_on_retry=True)
    if status is not None:
        return build_failure('provider_http_error', provider_status=status, retry_after_seconds=retry_after)
    if facts.get('timeout'):
        return build_failure('provider_timeout', retry_after_seconds=retry_after)
    if facts.get('connection'):
        return build_failure('connection_failed', retry_after_seconds=retry_after)
    provider_code = facts.get('provider_code')
    if provider_code in PROVIDER_RATE_LIMIT_CODES:
        return build_failure('provider_rate_limited', retry_after_seconds=retry_after)
    if provider_code in PROVIDER_REQUEST_REFUSED_CODES or facts.get('incomplete_reason') in (
        PROVIDER_REFUSED_INCOMPLETE_REASONS
    ):
        # The same request is refused the same way the next time.
        return build_failure('provider_request_refused', repeats_on_retry=True)
    return build_failure('provider_failed')


def provider_condition_of(error):
    """The condition of a failed outside call, or None when its raiser says it is not the provider's."""
    if _stated_facts(error) is None:
        return None
    return provider_condition(provider_facts_of(error))


def provider_run_condition_of(error):
    """The condition a provider's run code names, or None when the error carries no such code.

    For a caller that already types its errors another way (a step's exception): a failed
    Foundry run says why in the run's own record, which the error holds only in a sentence.
    """
    facts = provider_facts_of(error)
    if (
        facts['provider_code'] not in PROVIDER_RATE_LIMIT_CODES | PROVIDER_REQUEST_REFUSED_CODES
        and facts['incomplete_reason'] not in PROVIDER_REFUSED_INCOMPLETE_REASONS
    ):
        return None
    return provider_condition({**facts, 'status': None, 'timeout': False, 'connection': False})


def is_rate_limit_condition(failure):
    """Whether a typed condition is a limit: on requests for the moment, or a used-up token quota."""
    failure = failure if isinstance(failure, dict) else {}
    return failure.get('code') in ('provider_rate_limited', 'provider_quota_exceeded') or (
        failure.get('code') == 'provider_http_error' and failure.get('provider_status') == 429
    )


# --------------------------------------------------------------------------------------
# 2. The wait
# --------------------------------------------------------------------------------------

def provider_wait_seconds(failure, earlier_outage_waits=0):
    """How long a call waits before it is made again after ``failure``.

    The wait the provider asked for, where it gave one; a minute for a limit; for an outage
    that named no wait, two seconds doubled for each outage wait already made, up to a
    minute; and the short wait for anything else that passes.
    """
    failure = failure if isinstance(failure, dict) else {}
    seconds = transient_retry_wait_seconds(failure, None)
    if seconds is not None:
        return seconds
    if failure.get('code') == 'provider_http_error':
        doubled = OUTAGE_FIRST_WAIT_SECONDS * 2 ** min(max(int(earlier_outage_waits), 0), 8)
        return min(OUTAGE_MAX_WAIT_SECONDS, doubled)
    return TRANSIENT_RETRY_WAIT_SECONDS


class ProviderWaitBudget:
    """How long one call site may wait for the provider in all, and what it has spent.

    One rule for every outside call. Where the provider said to come back later (a limit or
    an outage, ``PROVIDER_WAIT_CODES``) the call is made again after the provider's wait
    (``provider_wait_seconds``), as often as the waits fit in ``PROVIDER_WAIT_BUDGET_SECONDS``.
    A wait that would not fit is not started, and the failure is the caller's as it came.
    A timeout, a lost connection or an unexplained failure is made again once, after the
    short wait.

    ``available`` is what else bounds the wait, such as the time a step has left; a wait
    longer than that is not started either, and ``outlasts_available`` then says that this
    bound, not the provider, ended the call: its caller settles it with its own deadline.

    One budget may be shared by several calls of one turn (classic chat's web searches
    share one), so a turn waits three minutes in all, not three minutes for each call.
    """

    def __init__(self, seconds=None):
        self.seconds = PROVIDER_WAIT_BUDGET_SECONDS if seconds is None else seconds
        self.spent = 0
        self.waits = 0
        self._outage_waits = 0
        self._other_retried = False
        self.outlasts_available = False

    def next_wait(self, failure, *, available=None):
        """The seconds to wait before the call is made again after ``failure``, or None."""
        self.outlasts_available = False
        failure = failure if isinstance(failure, dict) else {}
        if not failure_is_transient(failure):
            return None
        seconds = provider_wait_seconds(failure, self._outage_waits)
        waits_for_provider = failure.get('code') in PROVIDER_WAIT_CODES
        if not waits_for_provider:
            if self._other_retried:
                return None
        elif self.spent + seconds > self.seconds:
            return None
        if available is not None and seconds >= available:
            self.outlasts_available = True
            return None
        if not waits_for_provider:
            self._other_retried = True
        elif failure.get('retry_after_seconds') is None and not is_rate_limit_condition(failure):
            self._outage_waits += 1
        self.spent += seconds
        self.waits += 1
        return seconds


class ProviderWaitStopped(OrchestrationExecutionStopped):
    """A wait for the provider was stopped by its caller's probe: a cancellation or a deadline.

    It is execution control flow, as every stop is: the code that owns the probe knows why
    it stopped, and settles the step or the turn with that reason.
    """

    def __init__(self, stage=None):
        self.stage = stage if isinstance(stage, str) else None
        super().__init__('A wait for an outside service was stopped.')


def log_provider_condition(failure, *, stage, waiting_seconds=None, extra=None):
    """One record of a call that met a provider condition: codes and numbers only."""
    failure = failure if isinstance(failure, dict) else {}
    log_event(
        f'{_LOG_PREFIX} An outside call met a provider condition.',
        level=logging.WARNING,
        extra={
            **(extra or {}),
            'stage': stage, 'failure_code': failure.get('code'),
            'provider_status': failure.get('provider_status'),
            'retry_after_seconds': failure.get('retry_after_seconds'),
            'transient': failure_is_transient(failure),
            'wait_seconds': waiting_seconds,
        },
    )


def _next_wait(error, budget, *, failure_of, stage, extra, available, log):
    """The wait before the call is made again after ``error``, logged; None when it is not made again."""
    failure = failure_of(error)
    if failure is None:
        return None
    seconds = budget.next_wait(failure, available=available() if callable(available) else available)
    log(failure, stage=stage, waiting_seconds=seconds, extra={
        **(extra or {}), 'wait_number': budget.waits if seconds is not None else None,
        'wait_spent_seconds': budget.spent, 'wait_budget_seconds': budget.seconds,
    })
    return seconds


def call_after_provider_wait(
    call, *, failure_of, stage, sleep=None, extra=None, notice=None, cancel_requested=None, budget=None,
    clock=None, available=None, log=log_provider_condition,
):
    """Make an outside call; where its condition passes, wait by the one rule and make it again.

    ``failure_of(error)`` types the call's error as a condition (``provider_condition``), or
    None for an error that is not the provider's. The wait is ``ProviderWaitBudget``'s to
    decide. Any other failure, and the failure that outlasts the budget or the time
    ``available`` (seconds, or a function that returns them), is raised as it came.

    ``notice(seconds)`` is told before each wait, so a caller can say it is waiting.
    ``cancel_requested()`` is asked during the wait, in slices of at most a second; when it
    turns true ``ProviderWaitStopped`` is raised. A probe may also raise its own stop, which
    passes unchanged. ``sleep`` and ``clock`` are what the wait waits on and reads; tests
    pass their own.
    """
    budget = budget or ProviderWaitBudget()
    while True:
        try:
            return call()
        except Exception as error:
            seconds = _next_wait(
                error, budget, failure_of=failure_of, stage=stage, extra=extra, available=available, log=log,
            )
            if seconds is None:
                raise
        if notice is not None:
            notice(seconds)
        if cancel_requested is None:
            (sleep or _wait)(seconds)
        elif not _wait_unless_cancelled(seconds, cancel_requested, clock=clock, sleep=sleep):
            raise ProviderWaitStopped(stage)


# What ``call_after_provider_wait_with_notice`` returns when the person cancelled during the wait.
PROVIDER_WAIT_CANCELLED = object()


def call_after_provider_wait_with_notice(
    call, *, failure_of, notice, cancel_requested, stage, extra=None, clock=None, sleep=None, budget=None,
    available=None, log=log_provider_condition,
):
    """``call_after_provider_wait`` for a caller that streams to the page.

    A generator, used with ``yield from``. The same rule: before each wait it yields
    ``notice(seconds)``, waits in slices of at most a second, and makes the call again. It
    returns the call's result, or ``PROVIDER_WAIT_CANCELLED`` when ``cancel_requested()``
    turned true during a wait. Any other failure, and the failure that outlasts the budget,
    is raised as it came.
    """
    budget = budget or ProviderWaitBudget()
    while True:
        try:
            return call()
        except Exception as error:
            seconds = _next_wait(
                error, budget, failure_of=failure_of, stage=stage, extra=extra, available=available, log=log,
            )
            if seconds is None:
                raise
        yield notice(seconds)
        if not _wait_unless_cancelled(seconds, cancel_requested, clock=clock, sleep=sleep):
            return PROVIDER_WAIT_CANCELLED


async def call_after_provider_wait_async(
    call, *, failure_of, stage, extra=None, notice=None, cancel_requested=None, budget=None, sleep=None,
    available=None, log=log_provider_condition,
):
    """``call_after_provider_wait`` for a caller on an event loop: ``call`` is awaited.

    The same rule. The wait is awaited in slices of at most a second, so the loop keeps
    running and a cancellation of the task ends the wait at once; ``cancel_requested()``
    turning true raises ``ProviderWaitStopped``.
    """
    budget = budget or ProviderWaitBudget()
    sleep = sleep or asyncio.sleep
    while True:
        try:
            return await call()
        except Exception as error:
            seconds = _next_wait(
                error, budget, failure_of=failure_of, stage=stage, extra=extra, available=available, log=log,
            )
            if seconds is None:
                raise
        if notice is not None:
            notice(seconds)
        left = seconds
        while left > 0:
            if cancel_requested is not None and cancel_requested():
                raise ProviderWaitStopped(stage)
            step = min(1.0, left)
            await sleep(step)
            left -= step


class TurnProviderWait:
    """What one turn gives the waits of the outside calls it makes directly.

    ``budget`` is the one ``ProviderWaitBudget`` those calls share, so the turn waits for a
    provider three minutes in all. ``notice(seconds)`` tells the page a wait is starting,
    and ``cancel_requested()`` stops one. A call inside an orchestration step has none of
    this: the step's own retry waits, with the step's time as its bound.
    """

    def __init__(self, *, budget=None, notice=None, cancel_requested=None):
        self.budget = budget or ProviderWaitBudget()
        self.notice = notice
        self.cancel_requested = cancel_requested
        # True when a wait was stopped by ``cancel_requested``: the turn is being cancelled.
        self.stopped = False


def provider_wait_notice(service, seconds):
    """What the page is told before a wait: this application's sentence, with the seconds."""
    name = _SERVICE_NAMES.get(service, _SERVICE_NAMES[SERVICE_MODEL])
    return f'The {name} asked to wait; trying again in {seconds:g} seconds.'


def _wait_unless_cancelled(seconds, cancel_requested, *, clock=None, sleep=None):
    """Wait ``seconds`` in slices of at most a second; False when ``cancel_requested()`` turned true."""
    clock = clock or time.monotonic
    sleep = sleep or _wait
    ends = clock() + seconds
    while clock() < ends:
        if cancel_requested():
            return False
        sleep(min(1.0, max(ends - clock(), 0)))
    return True


def _wait(seconds):
    """The clock a wait waits on unless its caller gives one."""
    time.sleep(seconds)


# --------------------------------------------------------------------------------------
# 3. The cause, when the call gives up
# --------------------------------------------------------------------------------------

SERVICE_WEB_SEARCH = 'web_search'
SERVICE_MODEL = 'model'
SERVICE_AGENT = 'agent'
# What each service is called in a sentence to the person.
_SERVICE_NAMES = {
    SERVICE_WEB_SEARCH: 'web search service',
    SERVICE_MODEL: 'model service',
    SERVICE_AGENT: 'agent service',
}
# What the person is told of each condition: ``{service}`` is the service's name. Chosen by
# the condition's code, never from what the provider wrote.
_CAUSE_SENTENCES = {
    'provider_rate_limited': 'The {service} is busy right now. Try again in a minute.',
    'provider_outage': 'The {service} is not available right now. Try again in a few minutes.',
    'provider_timeout': 'The {service} did not answer in time. Try again in a minute.',
    'connection_failed': 'The {service} could not be reached. Try again in a minute.',
    'provider_request_refused': 'The {service} would not run this request.',
    'provider_quota_exceeded': 'The token quota for the {service} is used up for now.',
    'provider_not_configured': 'The {service} is not set up for this deployment.',
    'provider_http_error': 'The {service} refused the request (HTTP {status}).',
    'provider_failed': 'The {service} failed without a cause this application can name.',
}
_OUTAGE_STATUSES = frozenset({408, 500, 502, 503, 504})


def provider_cause(service, failure):
    """What a call that gave up tells the person: ``{'service', 'code', 'message'}``.

    ``code`` is the condition's code, with ``provider_outage`` for an HTTP failure that is
    the provider's own (a 5xx or a 408). ``message`` is this application's sentence for that
    service and code. A code this module does not know is ``provider_failed``.
    """
    failure = failure if isinstance(failure, dict) else {}
    service = service if service in _SERVICE_NAMES else SERVICE_MODEL
    code = failure.get('code')
    status = failure.get('provider_status')
    if is_rate_limit_condition(failure) and code != 'provider_quota_exceeded':
        code = 'provider_rate_limited'
    elif code == 'provider_http_error' and (status in _OUTAGE_STATUSES or status is None):
        code = 'provider_outage'
    if code not in _CAUSE_SENTENCES:
        code = 'provider_failed'
    return {
        'service': service, 'code': code,
        'message': _CAUSE_SENTENCES[code].format(service=_SERVICE_NAMES[service], status=status),
    }


__all__ = [
    'OUTAGE_FIRST_WAIT_SECONDS', 'OUTAGE_MAX_WAIT_SECONDS', 'PROVIDER_RATE_LIMIT_CODES',
    'PROVIDER_REQUEST_REFUSED_CODES', 'PROVIDER_WAIT_BUDGET_SECONDS', 'PROVIDER_WAIT_CANCELLED',
    'PROVIDER_WAIT_CODES', 'ProviderWaitBudget', 'ProviderWaitStopped', 'RATE_LIMIT_RETRY_WAIT_SECONDS',
    'SERVICE_AGENT', 'SERVICE_MODEL', 'SERVICE_WEB_SEARCH', 'TRANSIENT_RETRY_WAIT_SECONDS',
    'call_after_provider_wait', 'call_after_provider_wait_async', 'call_after_provider_wait_with_notice',
    'is_rate_limit_condition', 'log_provider_condition', 'provider_cause', 'provider_condition',
    'provider_condition_of', 'provider_condition_of_run', 'provider_facts', 'provider_facts_of',
    'provider_facts_of_run', 'provider_run_condition_of', 'provider_wait_notice', 'provider_wait_seconds',
    'TurnProviderWait',
]
