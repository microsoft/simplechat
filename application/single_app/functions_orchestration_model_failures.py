# functions_orchestration_model_failures.py
"""A model request that met a provider condition that passes, as a typed failure.

Version: 1.0.162
Implemented in: 1.0.89; the streamed wait in 1.0.98; the wait budget in 1.0.128; the one
provider-condition policy in 1.0.162

A rate limit (HTTP 429), a provider outage (5xx), a timeout or a lost connection on a model
call is not a judgment of the request: the same request may succeed a minute later. Before
1.0.89 such a failure on the answer model ended the turn as ``model_failed``, and the step
that made the call was left ``running``, so its recovery read "result commit unconfirmed" and
nothing followed (run 18: FDA-11). The planner's own call ended planning the same way.

From 1.0.162 the condition, the wait and the cause a call reports are decided in one place
for every outside call, ``functions_provider_conditions``: a model request, a Foundry agent
invocation, a web search and an agent's own model request share its rule. This module is
what a model request adds to it:

- ``model_provider_failure`` says which model errors are a provider condition at all (the
  model endpoint's own rule, ``is_transient_model_error``) and gives their typed facts to
  ``provider_condition``: ``provider_rate_limited`` for a 429, ``provider_http_error`` with
  the status for a 5xx, ``provider_timeout`` and ``connection_failed`` for the rest, each
  with the provider's Retry-After in whole seconds when it gave one. Never from its text.
- ``ModelProviderUnavailableError`` carries that failure. It is an invocation control error,
  so the code between the model call and the step that made it passes it on unchanged; the
  executor settles the step as failed with it, and the step's retry in place waits by the
  one rule (``ProviderWaitBudget``).
- ``call_after_provider_wait`` and ``call_after_provider_wait_with_notice`` are the policy's
  loops for a model call. Where the provider said to come back later (a limit or an outage,
  ``PROVIDER_WAIT_CODES``) the call waits and is made again, as often as the waits fit in
  one budget per call site (from 1.0.128, before which it waited once: run 20 lost a plan,
  a check and an attempt to one burst of limits). A timeout or a lost connection is raised
  as it came: the SDK's own retry already made that request again at once, and a planner
  call that timed out has used its whole time budget. The second is for a caller that
  streams to the page, such as classic chat's answer (from 1.0.98; run 19 WEB-01): it
  yields a notice before each wait and stops the wait when the person cancels.
- ``call_after_provider_wait_async`` is the same loop for an agent's own model request,
  which runs on an event loop (from 1.0.162): before, an agent whose model request met a
  limit ended its reply at once.

The SDK's own retry (``model_call_max_retries``, default 1) already waits the provider's
Retry-After, when it is at most 60 seconds, before its one retry. The wait here comes after
that retry failed too, so the two never retry back to back.
"""

import logging

from openai import APITimeoutError, RateLimitError

from functions_appinsights import log_event
from functions_model_endpoint_diagnostics import (
    SanitizedModelEndpointError, retry_after_seconds_of, token_quota_exceeded_from_response,
    token_quota_exceeded_of,
)
from functions_orchestration_failures import RATE_LIMIT_RETRY_WAIT_SECONDS, build_failure, failure_is_transient
from functions_orchestration_invocation_capture import OrchestrationInvocationControlError
from model_endpoint_profiles import GenAIMilRequestError
# The policy's own loops keep a policy_ prefix here: this module wraps each one under its name.
from functions_provider_conditions import (
    PROVIDER_RATE_LIMIT_CODES, PROVIDER_WAIT_BUDGET_SECONDS, PROVIDER_WAIT_CANCELLED, PROVIDER_WAIT_CODES, TRANSIENT_RETRY_WAIT_SECONDS,
    ProviderWaitBudget, ProviderWaitStopped, is_rate_limit_condition, provider_condition, provider_facts,
    provider_wait_seconds,
    call_after_provider_wait as policy_call_after_provider_wait,
    call_after_provider_wait_async as policy_call_after_provider_wait_async,
    call_after_provider_wait_with_notice as policy_call_after_provider_wait_with_notice,
)

_LOG_PREFIX = '[ORCHESTRATION_MODEL]'
# A model request that timed out or lost its connection is made again after this wait, as a
# read-only step's retry in place is.
TRANSIENT_MODEL_RETRY_WAIT_SECONDS = TRANSIENT_RETRY_WAIT_SECONDS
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
    """The typed failure of a model request that met a provider condition, or None.

    Which errors pass is the model endpoint's own rule (``is_transient_model_error``): a 429,
    a 5xx, a timeout or a lost connection. A refusal, an authorization failure or a request
    the provider rejected is not one, and is left to the caller as before. A token quota that a
    gateway says is used up (from 1.0.277) does not pass, but it is typed here too, so the step
    says so; it is not in ``PROVIDER_WAIT_CODES``, so no caller waits for it.
    """
    # The endpoint client loads the provider SDKs; only a caller that met an error needs it.
    from model_endpoint_clients import is_transient_model_error

    if error is None:
        return None
    status = _status_of(error)
    if status == 403 and token_quota_exceeded_of(error):
        return provider_condition(provider_facts(status=status, quota_exceeded=True))
    if not is_transient_model_error(error):
        return None
    timed_out = status is None and _timed_out(error)
    return provider_condition(provider_facts(
        status=status, retry_after_seconds=retry_after_seconds_of(error),
        timeout=timed_out, connection=status is None and not timed_out,
    ))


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


def model_limit_failure(error):
    """The limit that ended a piece of work, read from the error it ended with, or None (from 1.0.278).

    A used-up token quota a gateway marked, or a model's request limit, on the error or on any
    error it was raised from. Only a model's own error counts as a request limit: a 429 from
    another service, such as the database, is not one. Never read from the error's text.
    """
    seen = set()
    current = error
    while current is not None and id(current) not in seen and len(seen) < 10:
        seen.add(id(current))
        if isinstance(current, ModelProviderUnavailableError) and is_rate_limit_condition(current.failure):
            return current.failure
        if (
            getattr(current, 'token_quota_exceeded', None) is True
            or token_quota_exceeded_from_response(getattr(current, 'response', None))
        ):
            return provider_condition(provider_facts(status=403, quota_exceeded=True))
        if isinstance(current, (RateLimitError, SanitizedModelEndpointError, GenAIMilRequestError)) and (
            getattr(current, 'status_code', None) == 429
        ):
            return provider_condition(provider_facts(
                status=429, retry_after_seconds=retry_after_seconds_of(current),
            ))
        run_error = getattr(current, 'provider_run_error', None)
        if isinstance(run_error, dict) and run_error.get('code') in PROVIDER_RATE_LIMIT_CODES:
            return provider_condition(provider_facts(provider_code=run_error['code']))
        current = current.__cause__ or (None if current.__suppress_context__ else current.__context__)
    return None


def model_limit_stop(error, settings, stopped):
    """The message and fields for work a model limit stopped, or None (from 1.0.278).

    ``stopped`` begins the sentence, such as "Your request was not planned". The planner keeps
    the model's error as the cause of its own, so the limit is read from that and not from any
    text; the caller keeps its own message for every other failure.
    """
    failure = model_limit_failure(error)
    if failure is None:
        return None
    from functions_model_endpoint_diagnostics import rate_limit_fields
    from functions_rate_limit import build_limit_stop_message

    code = failure['code']
    return {
        'message': build_limit_stop_message(settings, code, stopped),
        'code': code,
        'limit': rate_limit_fields(error, code),
    }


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


def call_after_provider_wait(
    call, *, stage, sleep=None, extra=None, notice=None, cancel_requested=None, budget=None, clock=None,
):
    """Make a model call; where the provider said to come back later, wait and make it again.

    The policy's loop (``functions_provider_conditions.call_after_provider_wait``) with a
    model request's own typing: only a limit or an outage waits (``provider_wait_failure``).
    Any other failure, and the failure that outlasts the budget, is raised as it came.
    """
    return policy_call_after_provider_wait(
        call, failure_of=provider_wait_failure, stage=stage, sleep=sleep, extra=extra, notice=notice,
        cancel_requested=cancel_requested, budget=budget, clock=clock, log=log_model_provider_failure,
    )


def call_after_provider_wait_with_notice(
    call, *, notice, cancel_requested, stage, extra=None, clock=None, sleep=None, budget=None,
):
    """``call_after_provider_wait`` for a caller that streams to the page (from 1.0.98).

    A generator, used with ``yield from``. It returns the call's result, or
    ``PROVIDER_WAIT_CANCELLED`` when ``cancel_requested()`` turned true during a wait.
    """
    return (yield from policy_call_after_provider_wait_with_notice(
        call, failure_of=provider_wait_failure, notice=notice, cancel_requested=cancel_requested,
        stage=stage, extra=extra, clock=clock, sleep=sleep, budget=budget, log=log_model_provider_failure,
    ))


async def call_after_provider_wait_async(
    call, *, stage, extra=None, notice=None, cancel_requested=None, budget=None, sleep=None,
):
    """``call_after_provider_wait`` for a model request made on an event loop (from 1.0.162).

    An agent's own model request: ``call`` is awaited, and the wait is awaited in slices so
    the loop keeps running. The same typing and the same budget as every model call.
    """
    return await policy_call_after_provider_wait_async(
        call, failure_of=provider_wait_failure, stage=stage, extra=extra, notice=notice,
        cancel_requested=cancel_requested, budget=budget, sleep=sleep, log=log_model_provider_failure,
    )


__all__ = [
    'ModelProviderUnavailableError', 'PROVIDER_WAIT_BUDGET_SECONDS', 'PROVIDER_WAIT_CANCELLED',
    'PROVIDER_WAIT_CODES', 'ProviderWaitBudget', 'ProviderWaitStopped',
    'RATE_LIMIT_RETRY_WAIT_SECONDS', 'TRANSIENT_MODEL_RETRY_WAIT_SECONDS',
    'call_after_provider_wait', 'call_after_provider_wait_async', 'call_after_provider_wait_with_notice',
    'log_model_provider_failure', 'model_limit_failure', 'model_limit_stop', 'model_provider_failure', 'provider_wait_failure', 'provider_wait_seconds',
]
