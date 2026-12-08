# functions_orchestration_model_failures.py
"""A model request that met a provider condition that passes, as a typed failure.

Version: 1.0.98
Implemented in: 1.0.89; the streamed wait in 1.0.98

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
executor settles the step as failed with it, and the step's one retry in place waits what the
provider asked, or a minute for a limit (``transient_retry_wait_seconds``).

``call_after_provider_wait`` is the rule for a caller with no step around it, such as the
planner. Where the provider said to come back later (a limit or an outage,
``PROVIDER_WAIT_CODES``) it waits once, then makes the call once more. A timeout or a lost
connection is raised as it came: the SDK's own retry already made that request again at
once, and a planner call that timed out has used its whole time budget.

``call_after_provider_wait_with_notice`` is the same rule for a caller that streams to the
page, such as classic chat's answer (from 1.0.98; run 19 WEB-01): it yields one notice
before the wait, so the page can say it is waiting, and stops the wait when the person
cancels.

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
    failure = model_provider_failure(error)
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


def call_after_provider_wait(call, *, stage, sleep=None, extra=None):
    """Make a model call; where the provider said to come back later, wait and make it once more.

    Only a limit or an outage waits (``PROVIDER_WAIT_CODES``). The wait is the provider's
    Retry-After where it gave one, a minute for a limit, and
    ``TRANSIENT_MODEL_RETRY_WAIT_SECONDS`` otherwise. Any other failure, and a second
    failure, is raised as it came. ``sleep`` is the clock the wait uses; tests pass their own.
    """
    try:
        return call()
    except Exception as error:
        failure = provider_wait_failure(error)
        if failure is None:
            raise
        seconds = provider_wait_seconds(failure)
        log_model_provider_failure(failure, stage=stage, waiting_seconds=seconds, extra=extra)
    (sleep or _wait)(seconds)
    return call()


# What ``call_after_provider_wait_with_notice`` returns when the person cancelled during the wait.
PROVIDER_WAIT_CANCELLED = object()


def call_after_provider_wait_with_notice(
    call, *, notice, cancel_requested, stage, extra=None, clock=None, sleep=None,
):
    """``call_after_provider_wait`` for a caller that streams to the page (from 1.0.98).

    A generator, used with ``yield from``. Where the provider said to come back later, it logs
    the failure, yields ``notice(seconds)`` once, waits in slices of at most a second, and
    makes the call once more. It returns the call's result, or ``PROVIDER_WAIT_CANCELLED``
    when ``cancel_requested()`` turned true during the wait. Any other failure, and a second
    failure, is raised as it came. ``clock`` and ``sleep`` are what the wait reads and waits
    on; tests pass their own.
    """
    try:
        return call()
    except Exception as error:
        failure = provider_wait_failure(error)
        if failure is None:
            raise
        seconds = provider_wait_seconds(failure)
        log_model_provider_failure(failure, stage=stage, waiting_seconds=seconds, extra=extra)
    yield notice(seconds)
    if not _wait_unless_cancelled(seconds, cancel_requested, clock=clock, sleep=sleep):
        return PROVIDER_WAIT_CANCELLED
    return call()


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
    'ModelProviderUnavailableError', 'PROVIDER_WAIT_CANCELLED', 'PROVIDER_WAIT_CODES',
    'RATE_LIMIT_RETRY_WAIT_SECONDS', 'TRANSIENT_MODEL_RETRY_WAIT_SECONDS',
    'call_after_provider_wait', 'call_after_provider_wait_with_notice', 'log_model_provider_failure',
    'model_provider_failure', 'provider_wait_failure', 'provider_wait_seconds',
]
