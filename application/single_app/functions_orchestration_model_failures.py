# functions_orchestration_model_failures.py
"""A model request that met a provider condition that passes, as a typed failure.

Version: 1.0.128
Implemented in: 1.0.89; the streamed wait in 1.0.98; the wait budget in 1.0.128

A rate limit (HTTP 429), a provider outage (5xx), a timeout or a lost connection on a model
call is not a judgment of the request: the same request may succeed a minute later. Before
1.0.89 such a failure on the answer model ended the turn as ``model_failed``, and the step
that made the call was left ``running``, so its recovery read "result commit unconfirmed" and
nothing followed (run 18: FDA-11). The planner's own call ended planning the same way.

Here such a failure is typed once, from the error's types and structured status only, never
from its text:

- ``provider_rate_limited`` for a 429,
- ``provider_http_error`` with the status for a 5xx,
- ``provider_timeout`` and ``connection_failed`` for the rest,

each with the provider's Retry-After in whole seconds when it gave one.

``ModelProviderUnavailableError`` carries that failure. It is an invocation control error, so
the code between the model call and the step that made it passes it on unchanged; the
executor settles the step as failed with it, and the step's retry in place waits what the
provider asked, or a minute for a limit (``transient_retry_wait_seconds``).

``call_after_provider_wait`` is the rule for a model call. Where the provider said to come
back later (a limit or an outage, ``PROVIDER_WAIT_CODES``) it waits what the provider asked,
or a minute for a limit, and makes the call again, as often as the waits fit in one budget
per call site (``ProviderWaitBudget``, ``PROVIDER_WAIT_BUDGET_SECONDS``; from 1.0.128, before
which it waited once: run 20 lost a plan, a check and an attempt to one burst of limits). A
timeout or a lost connection is raised as it came: the SDK's own retry already made that
request again at once, and a planner call that timed out has used its whole time budget.
Its caller may give a ``notice`` and a ``cancel_requested`` probe, as planning does.

``call_after_provider_wait_with_notice`` is the same rule for a caller that streams to the
page, such as classic chat's answer (from 1.0.98; run 19 WEB-01): it yields a notice before
each wait, so the page can say it is waiting, and stops the wait when the person cancels.

A step's own model request is typed here and settled by the executor, whose retry in place
spends the same kind of budget (``ProviderWaitBudget``) between runs of the step.

The SDK's own retry (``model_call_max_retries``, default 1) already waits the provider's
Retry-After, when it is at most 60 seconds, before its one retry. The wait here comes after
that retry failed too, so the two never retry back to back.
"""

import logging
import time

from openai import APITimeoutError

from functions_appinsights import log_event
from functions_model_endpoint_diagnostics import SanitizedModelEndpointError, retry_after_seconds_of
from functions_orchestration_invocation_capture import OrchestrationInvocationControlError
from functions_orchestration_timing import OrchestrationExecutionStopped
from functions_orchestration_schema import (
    RATE_LIMIT_RETRY_WAIT_SECONDS, build_failure, failure_is_transient, transient_retry_wait_seconds,
)

_LOG_PREFIX = '[ORCHESTRATION_MODEL]'
# A model request that timed out or lost its connection is made again after this wait, as a
# read-only step's retry in place is.
TRANSIENT_MODEL_RETRY_WAIT_SECONDS = 1.5
# The failures in which the provider said to come back later: a caller with no step around
# it waits these out once. A timeout or a lost connection is not one of them.
PROVIDER_WAIT_CODES = frozenset({'provider_rate_limited', 'provider_http_error'})
# How long one call site waits for the provider in all (from 1.0.128; ``ProviderWaitBudget``).
# Three minutes: a provider's request and token limits are counted per minute, so this
# outlasts three of its windows -- three waits of the minute a limit asks without a
# Retry-After, or more of the shorter waits a Retry-After names. Run 20's burst lasted two
# minutes. Longer would leave the person looking at a waiting notice for longer than a
# limit usually lasts, and would use most of a step's own time budget.
PROVIDER_WAIT_BUDGET_SECONDS = 180
_TIMEOUT_ERROR_TYPES = frozenset({'APITimeoutError', 'ConnectTimeout', 'ReadTimeout', 'WriteTimeout', 'PoolTimeout'})


class ModelProviderUnavailableError(OrchestrationInvocationControlError):
    """A model request met a provider condition that passes. ``failure`` is the typed failure.

    Like every control error it can be rebuilt from its code alone; the Retry-After is then
    not kept, and the wait falls back to a minute for a limit.
    """

    def __init__(self, code='provider_failed', *, provider_status=None, retry_after_seconds=None, stage=None):
        self.failure = build_failure(
            code, provider_status=provider_status, retry_after_seconds=retry_after_seconds,
        )
        self.code = self.failure['code']
        self.message = self.failure['message']
        self.stage = stage if isinstance(stage, str) else None
        super().__init__(self.message)

    @classmethod
    def from_failure(cls, failure, *, stage=None):
        failure = failure if isinstance(failure, dict) else {}
        return cls(
            failure.get('code') or 'provider_failed', provider_status=failure.get('provider_status'),
            retry_after_seconds=failure.get('retry_after_seconds'), stage=stage,
        )


def _status_of(error):
    """The HTTP status the error or a cause it was raised from carries, or None."""
    seen = set()
    current = error
    while current is not None and id(current) not in seen and len(seen) < 4:
        seen.add(id(current))
        status = getattr(current, 'status_code', None)
        if type(status) is not int:
            status = getattr(getattr(current, 'response', None), 'status_code', None)
        if type(status) is int and 400 <= status <= 599:
            return status
        current = current.__cause__
    return None


def _timed_out(error):
    seen = set()
    current = error
    while current is not None and id(current) not in seen and len(seen) < 4:
        seen.add(id(current))
        if isinstance(current, (TimeoutError, APITimeoutError)) or type(current).__name__ in _TIMEOUT_ERROR_TYPES:
            return True
        if isinstance(current, SanitizedModelEndpointError) and current.error_type in _TIMEOUT_ERROR_TYPES:
            return True
        current = current.__cause__
    return False


def model_provider_failure(error):
    """The typed failure of a model request that met a provider condition that passes, or None.

    Which errors pass is the model endpoint's own rule (``is_transient_model_error``): a 429,
    a 5xx, a timeout or a lost connection. A refusal, an authorization failure or a request
    the provider rejected is not one, and is left to the caller as before.
    """
    # The endpoint client loads the provider SDKs; only a caller that met an error needs it.
    from model_endpoint_clients import is_transient_model_error

    if error is None or not is_transient_model_error(error):
        return None
    status = _status_of(error)
    retry_after = retry_after_seconds_of(error)
    if status == 429:
        return build_failure('provider_rate_limited', provider_status=429, retry_after_seconds=retry_after)
    if status is not None:
        return build_failure('provider_http_error', provider_status=status, retry_after_seconds=retry_after)
    if _timed_out(error):
        return build_failure('provider_timeout', retry_after_seconds=retry_after)
    return build_failure('connection_failed', retry_after_seconds=retry_after)


def provider_wait_failure(error):
    """The typed failure of a model request the provider said to make again later, or None.

    A limit or an outage (``PROVIDER_WAIT_CODES``); a timeout, a lost connection or any other
    failure is None.
    """
    failure = None
    seen = set()
    current = error
    # A request a step or a check made may already have been typed on its way here, and a
    # caller may have raised its own error from it.
    while current is not None and failure is None and id(current) not in seen and len(seen) < 4:
        seen.add(id(current))
        failure = (
            current.failure if isinstance(current, ModelProviderUnavailableError)
            else model_provider_failure(current)
        )
        current = current.__cause__
    return failure if failure is not None and failure.get('code') in PROVIDER_WAIT_CODES else None


def provider_wait_seconds(failure):
    """How long a model request waits before it is made again after ``failure``."""
    return transient_retry_wait_seconds(failure, TRANSIENT_MODEL_RETRY_WAIT_SECONDS)


def log_model_provider_failure(failure, *, stage, waiting_seconds=None, extra=None):
    """One record of a model request that met a provider condition: codes and numbers only."""
    failure = failure if isinstance(failure, dict) else {}
    log_event(
        f'{_LOG_PREFIX} A model request met a provider condition that passes.',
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


class ProviderWaitBudget:
    """How long one call site may wait for the provider in all, and what it has spent (from 1.0.128).

    One policy for every model call: planning, a step's own request, the answer checks and
    classic chat's answer. Where the provider said to come back later (a limit or an outage,
    ``PROVIDER_WAIT_CODES``) the call is made again after the provider's wait
    (``provider_wait_seconds``), as often as the waits fit in ``PROVIDER_WAIT_BUDGET_SECONDS``.
    A wait that would not fit is not started, and the failure is the caller's as it came.
    A timeout or a lost connection is made again once, after the short wait: the SDK's own
    retry already made that request again at once, so a third try rarely differs.

    ``available`` is what else bounds the wait, such as the time a step has left; a wait
    longer than that is not started either, and ``outlasts_available`` then says that this
    bound, not the provider, ended the call: its caller settles it with its own deadline.
    """

    def __init__(self, seconds=None):
        self.seconds = PROVIDER_WAIT_BUDGET_SECONDS if seconds is None else seconds
        self.spent = 0
        self.waits = 0
        self._other_retried = False
        self.outlasts_available = False

    def next_wait(self, failure, *, available=None):
        """The seconds to wait before the call is made again after ``failure``, or None."""
        self.outlasts_available = False
        failure = failure if isinstance(failure, dict) else {}
        if not failure_is_transient(failure):
            return None
        seconds = provider_wait_seconds(failure)
        if failure.get('code') not in PROVIDER_WAIT_CODES:
            if self._other_retried:
                return None
            self._other_retried = True
        elif self.spent + seconds > self.seconds:
            return None
        if available is not None and seconds >= available:
            self.outlasts_available = True
            return None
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
        super().__init__('A wait for the model service was stopped.')


def _provider_wait(error, budget, *, stage, extra):
    """The wait before the call is made again after ``error``, logged; None when it is not made again."""
    failure = provider_wait_failure(error)
    if failure is None:
        return None
    seconds = budget.next_wait(failure)
    log_model_provider_failure(failure, stage=stage, waiting_seconds=seconds, extra={
        **(extra or {}), 'wait_number': budget.waits if seconds is not None else None,
        'wait_spent_seconds': budget.spent, 'wait_budget_seconds': budget.seconds,
    })
    return seconds


def call_after_provider_wait(
    call, *, stage, sleep=None, extra=None, notice=None, cancel_requested=None, budget=None, clock=None,
):
    """Make a model call; where the provider said to come back later, wait and make it again.

    The wait policy is ``ProviderWaitBudget``'s: only a limit or an outage waits, the
    provider's Retry-After where it gave one and a minute for a limit, as often as the waits
    fit in the budget (from 1.0.128; before, once). Any other failure, and the failure that
    outlasts the budget, is raised as it came.

    ``notice(seconds)`` is told before each wait, so a caller that streams can say it is
    waiting. ``cancel_requested()`` is asked during the wait, in slices of at most a second;
    when it turns true ``ProviderWaitStopped`` is raised. A probe may also raise its
    own stop, which passes unchanged. ``sleep`` and ``clock`` are what the wait waits on and
    reads; tests pass their own.
    """
    budget = budget or ProviderWaitBudget()
    while True:
        try:
            return call()
        except Exception as error:
            seconds = _provider_wait(error, budget, stage=stage, extra=extra)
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
    call, *, notice, cancel_requested, stage, extra=None, clock=None, sleep=None, budget=None,
):
    """``call_after_provider_wait`` for a caller that streams to the page (from 1.0.98).

    A generator, used with ``yield from``. The same policy (``ProviderWaitBudget``): before
    each wait it yields ``notice(seconds)``, waits in slices of at most a second, and makes the
    call again. It returns the call's result, or ``PROVIDER_WAIT_CANCELLED`` when
    ``cancel_requested()`` turned true during a wait. Any other failure, and the failure that
    outlasts the budget, is raised as it came.
    """
    budget = budget or ProviderWaitBudget()
    while True:
        try:
            return call()
        except Exception as error:
            seconds = _provider_wait(error, budget, stage=stage, extra=extra)
            if seconds is None:
                raise
        yield notice(seconds)
        if not _wait_unless_cancelled(seconds, cancel_requested, clock=clock, sleep=sleep):
            return PROVIDER_WAIT_CANCELLED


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
    """The clock ``call_after_provider_wait`` waits on unless its caller gives one."""
    time.sleep(seconds)


__all__ = [
    'ModelProviderUnavailableError', 'PROVIDER_WAIT_BUDGET_SECONDS', 'PROVIDER_WAIT_CANCELLED',
    'PROVIDER_WAIT_CODES', 'ProviderWaitBudget', 'ProviderWaitStopped',
    'RATE_LIMIT_RETRY_WAIT_SECONDS', 'TRANSIENT_MODEL_RETRY_WAIT_SECONDS',
    'call_after_provider_wait', 'call_after_provider_wait_with_notice', 'log_model_provider_failure',
    'model_provider_failure', 'provider_wait_failure', 'provider_wait_seconds',
]
