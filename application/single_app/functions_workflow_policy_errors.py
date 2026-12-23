# functions_workflow_policy_errors.py
"""Bootstrap-free, non-retryable workflow policy failures shared by the runner and journal."""

import re
from collections.abc import Mapping

from functions_model_capabilities import ModelTokenBudgetError


# A request's sizes, in the units of its estimator, under the names telemetry keeps. The
# telemetry filter replaces the value of any key containing "token" with a present flag, as
# it would a credential, so the audit's own names never reach the log.
_CONTEXT_BUDGET_LOG_COUNTS = (
    ("input_tokens", "input_size"), ("input_budget_tokens", "input_budget"),
    ("context_window_tokens", "context_window"),
    ("effective_context_window_tokens", "effective_context_window"),
    ("max_input_tokens", "max_input"), ("max_output_tokens", "max_output"),
    ("output_reserve_tokens", "output_reserve"), ("safety_tokens", "safety_margin"),
)
# Closed codes. The estimator says whether the sizes are tokens or a byte upper bound.
_CONTEXT_BUDGET_LOG_CODES = (
    ("limit_source", "limit_source"), ("limit_status", "limit_status"),
    ("output_reservation", "output_reservation"), ("decision", "budget_decision"),
    ("token_estimator", "size_estimator"), ("token_estimator_source", "size_estimator_source"),
)
_CONTEXT_BUDGET_CODE_RE = re.compile(r"[a-z][a-z0-9_]{0,39}(?:\+[a-z][a-z0-9_]{0,39})?")
_MODEL_BUDGET_MESSAGES = {
    "model_context_invalid": "The selected model's token configuration is invalid. Review its token limits and response length.",
    "model_context_unavailable": "Configure verified token limits and a response length for the selected text-generation model.",
    "model_generation_unbounded": "The selected model needs a verified total-generation token allowance, including reasoning.",
}

_DEFINITIVE_PROVIDER_STATUS_CODES = {400, 401, 403, 404, 405, 415, 422}
WORKFLOW_FAILURE_FIELDS = (
    "error", "error_code", "failure_phase", "effect_certainty", "terminal_failure",
    "correlation_reference", "provider_status", "provider_error_type",
    "model_protocol", "request_stage", "missing_capability", "request_outcome",
    "exception_type",
)
# The code of a task failure no application family names (from 1.0.207). Until then such a
# failure was recorded with no facts at all (run 23, TRIB-10).
WORKFLOW_TASK_EXCEPTION_CODE = "workflow_task_exception"
WORKFLOW_TASK_EXCEPTION_MESSAGE = (
    "The task stopped on an unexpected error before it finished. The run's activity log records it."
)
_CLOSED_CODE_RE = re.compile(r"[a-z][a-z0-9_]{0,79}")
_EXCEPTION_TYPE_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,79}")


def safe_workflow_failure_summary(value):
    """Public history accepts a typed allowlist, not exception objects or arbitrary details."""
    if not isinstance(value, Mapping):
        return {}
    summary = {}
    for key in WORKFLOW_FAILURE_FIELDS:
        item = value.get(key)
        if key == "error" and isinstance(item, str):
            summary[key] = item[:2000]
        elif key == "provider_status" and type(item) is int and 100 <= item <= 599:
            summary[key] = item
        elif key == "terminal_failure" and type(item) is bool:
            summary[key] = item
        elif key == "effect_certainty" and item in ("none", "possible", "committed"):
            summary[key] = item
        elif key not in ("error", "provider_status", "terminal_failure", "effect_certainty") and (
            isinstance(item, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,120}", item)
        ):
            summary[key] = item
    return summary


def workflow_result_availability(record, *, legacy=False):
    """Absence of a committed artifact never proves absence of generated content."""
    summary = record.get("workflow_result") or {}
    if isinstance(summary.get("result_ref"), Mapping):
        return {"available": True, "reason": "committed"}
    completeness = summary.get("task_completeness") or {}
    if completeness.get("status") in ("incomplete", "invalid", "checking", "correcting"):
        return {"available": False, "reason": "candidate_unverified"}
    if legacy and "workflow_result" not in record and "workflow_validation" not in record:
        return {"available": False, "reason": "legacy_preview_only"}
    return {"available": False, "reason": "not_committed"}


class WorkflowStatedFailure(ValueError):
    """A task failure whose cause is known by a closed code and its application-owned sentence.

    From 1.0.381. The code goes with the failure to the task, the run and the chat. It says
    nothing of what the task did before it failed, and nothing against trying the task again,
    unless ``retryable`` is False: another try cannot change the cause, or could repeat what this one
    did outside the run (from 1.0.426). ``effect_certainty`` says the second, when it is known.
    """

    def __init__(self, public_message, *, code=None, retryable=True, effect_certainty=None):
        self.code = code if isinstance(code, str) and _CLOSED_CODE_RE.fullmatch(code) else None
        self.public_message = public_message
        self.retryable = retryable is not False
        self.effect_certainty = effect_certainty
        super().__init__(public_message)


class WorkflowPolicyError(ValueError):
    """An application refusal that must finish the attempt, not replay its operations."""

    def __init__(self, code, public_message):
        self.code = code
        self.public_message = public_message
        super().__init__(public_message)


class WorkflowTaskPolicyError(RuntimeError):
    """Keep the task runner's RuntimeError contract while preserving a reviewed policy reason."""

    def __init__(self, code, public_message, **details):
        self.code = code
        self.public_message = public_message
        self.details = dict(details)
        super().__init__(public_message)


class WorkflowContextBudgetError(WorkflowPolicyError):
    """Required input remains durable but cannot fit the selected request."""

    def __init__(self, audit):
        self.audit = audit
        budget_name = (
            "the compatibility input budget (model limits are unverified)"
            if audit.get("limit_source") == "compatibility_policy"
            else "the selected model's input budget"
        )
        super().__init__(
            "workflow_context_budget_exceeded",
            f"The complete workflow input exceeds {budget_name} "
            f"({audit['input_tokens']} estimated tokens; {audit['input_budget_tokens']} available). "
            "The upstream result is retained without truncation. Configure verified model limits, "
            "select a larger context window, or process the input in explicit batches.",
        )


def context_budget_log_fields(audit):
    """What a budget audit may say in telemetry: counts and closed codes, never content.

    A limit drawn from two origins is joined with "+" in the audit and with "_and_" here,
    because telemetry keeps a code only when it is one lowercase word.
    """
    if not isinstance(audit, dict):
        return {}
    fields = {name: audit[key] for key, name in _CONTEXT_BUDGET_LOG_COUNTS if type(audit.get(key)) is int}
    for key, name in _CONTEXT_BUDGET_LOG_CODES:
        value = audit.get(key)
        if type(value) is str and _CONTEXT_BUDGET_CODE_RE.fullmatch(value):
            fields[name] = value.replace("+", "_and_")
    return fields


def _workflow_policy_failure(error):
    """Project only application-owned policy failures, never arbitrary provider exception text."""
    if isinstance(error, (WorkflowPolicyError, WorkflowTaskPolicyError)):
        failure = {
            "error_code": error.code,
            "error": error.public_message,
            "effect_certainty": "none",
            "terminal_failure": True,
        }
        if isinstance(error, WorkflowTaskPolicyError):
            failure.update(safe_workflow_failure_summary(error.details))
        return failure
    # A refusal of another try stands whether or not the failure has a code of its own.
    if isinstance(error, WorkflowStatedFailure) and (error.code or not error.retryable):
        return {
            "error_code": error.code or WORKFLOW_TASK_EXCEPTION_CODE,
            "error": error.public_message,
            "failure_phase": "execution",
            **({"effect_certainty": error.effect_certainty} if error.effect_certainty else {}),
            "terminal_failure": not error.retryable,
        }
    if isinstance(error, ModelTokenBudgetError):
        code = error.code if error.code in _MODEL_BUDGET_MESSAGES else "model_context_invalid"
        return {
            "error_code": code,
            "error": _MODEL_BUDGET_MESSAGES[code],
            "effect_certainty": "none",
            "terminal_failure": True,
        }

    from functions_ai_connections import AIConnectionError
    from functions_model_endpoint_diagnostics import SanitizedModelEndpointError
    from functions_model_endpoint_validation import ModelEndpointValidationError
    from model_endpoint_profiles import GenAIMilRequestError

    if isinstance(error, AIConnectionError):
        return {
            "error_code": error.code or "invalid_model_selection",
            "error": error.public_message,
            "failure_phase": "request",
            "effect_certainty": "none",
            "terminal_failure": True,
        }
    if isinstance(error, ModelEndpointValidationError):
        return {
            "error_code": "model_endpoint_configuration_invalid",
            "error": error.public_message,
            "failure_phase": "request",
            "effect_certainty": "none",
            "terminal_failure": True,
        }
    if isinstance(error, GenAIMilRequestError):
        definitive = error.status_code in _DEFINITIVE_PROVIDER_STATUS_CODES
        failure = {
            "error_code": error.code,
            "error": error.public_message,
            "failure_phase": "provider",
            "effect_certainty": "none",
            "terminal_failure": definitive,
        }
        if error.reference:
            failure["correlation_reference"] = error.reference
        return failure
    if isinstance(error, SanitizedModelEndpointError) and isinstance(error.status_code, int):
        definitive = error.status_code in _DEFINITIVE_PROVIDER_STATUS_CODES
        failure = {
            "error_code": "model_provider_request_failed",
            "error": error.public_message,
            "failure_phase": "provider",
            "effect_certainty": "none",
            "terminal_failure": definitive,
        }
        if error.correlation_reference:
            failure["correlation_reference"] = error.correlation_reference
        return failure
    return None


# What a task says when a limit stopped its model request (from 1.0.291).
_LIMIT_MESSAGES = {
    "provider_quota_exceeded": "The token quota for the model this task uses is used up for now.",
    "provider_rate_limited": "The model this task uses is over its request limit for the moment.",
}


def _workflow_limit_failure(error):
    """The typed facts of a model limit that ended a task, or {} (from 1.0.291).

    Before, a used-up token quota was recorded as any refused request. It repeats until the quota
    resets, so the runner does not try it again at once, but it is not terminal: a run resumed
    after the reset makes the request again.
    """
    if isinstance(error, (WorkflowPolicyError, WorkflowTaskPolicyError, ModelTokenBudgetError)):
        return {}
    from functions_orchestration_model_failures import model_limit_failure

    limit = model_limit_failure(error)
    if limit is None:
        return {}
    code = limit["code"]
    return {
        "error_code": code, "error": _LIMIT_MESSAGES[code], "failure_phase": "provider",
        "terminal_failure": False,
        **({"provider_status": limit["provider_status"]} if limit.get("provider_status") else {}),
    }


def workflow_policy_failure(error):
    failure = _workflow_policy_failure(error)
    limit = _workflow_limit_failure(error)
    if failure is None and not limit:
        return None
    # The service answered a request it refused, so that request did nothing. What the task did
    # before it is the error's own to say, below, or the runtime's.
    failure = failure or {}
    failure.update(workflow_failure_diagnostics(error))
    failure.update(limit)
    if getattr(error, "operation_effect_certainty", None) in ("possible", "committed"):
        failure.update(effect_certainty=error.operation_effect_certainty, terminal_failure=False)
    return safe_workflow_failure_summary(failure)


def _repeats_on_same_inputs(error):
    """Whether an exception no policy names says the same task meets it again on the same inputs.

    The exception's own class states it (``repeats_on_same_inputs``): a runtime-store refusal of
    the record itself, an unavailable analysis source. Anything else may pass.
    """
    return getattr(error, "repeats_on_same_inputs", None) is True


def workflow_task_failure(error, *, task_effect, recorded_effect=None):
    """Typed facts for any exception a task unit raised, never an empty record (from 1.0.207).

    A policy or model-endpoint failure keeps its own facts. Any other exception is recorded with
    its own closed code (``workflow_task_exception`` when it has none), its class name, the phase,
    whether it repeats on the same inputs, and ``task_effect`` as its effect certainty: ``none``
    for a task that cannot act outside its checkpoints, ``possible`` otherwise. Whatever the
    failure, an effect the journal recorded (``recorded_effect`` possible or committed) wins.
    """
    failure = workflow_policy_failure(error) or {}
    resolved = {**failure, **workflow_failure_diagnostics(error), **_workflow_limit_failure(error)}
    if not resolved:
        code = getattr(error, "code", None)
        public_message = getattr(error, "public_message", None)
        resolved = {
            "error_code": code if isinstance(code, str) and _CLOSED_CODE_RE.fullmatch(code) else WORKFLOW_TASK_EXCEPTION_CODE,
            "error": public_message if isinstance(public_message, str) and public_message.strip() else WORKFLOW_TASK_EXCEPTION_MESSAGE,
            "failure_phase": "execution",
            "effect_certainty": task_effect,
            "terminal_failure": _repeats_on_same_inputs(error),
        }
    # A limit read from a cause says nothing of what the task did before it.
    resolved.setdefault("effect_certainty", task_effect)
    exception_type = type(error).__name__
    if _EXCEPTION_TYPE_RE.fullmatch(exception_type):
        resolved.setdefault("exception_type", exception_type)
    if recorded_effect in ("possible", "committed") and resolved.get("effect_certainty") not in ("possible", "committed"):
        resolved.update(effect_certainty=recorded_effect, terminal_failure=False)
    return safe_workflow_failure_summary(resolved)


# How many finished tasks a stopped run's message names.
MAX_NAMED_TASKS = 5


def workflow_run_error_text(error, settings, *, resumable=False):
    """What a failed run says of its end. For a model limit, the administrator's message and where
    the run stopped (from 1.0.291).

    Plain text, because the run page, the workflow list and alerts show it as it is. ``resumable``
    is for a durable run, which keeps its finished tasks' results.
    """
    from functions_rate_limit import LIMIT_CODES, TOKEN_QUOTA_CODE, build_limit_stop_message

    failure = workflow_policy_failure(error) or {}
    code = failure.get("error_code")
    if code not in LIMIT_CODES:
        return failure.get("error") or str(error)
    stopped = getattr(error, "stopped_task", None) or {}
    order, name = stopped.get("order"), stopped.get("name")
    place = f" at task {order}" if order else ""
    if place and name:
        place = f'{place}, "{name}",'
    extra = []
    finished = [item for item in stopped.get("finished") or [] if item] if resumable else []
    if finished:
        named = ", ".join(f'"{item}"' for item in finished[:MAX_NAMED_TASKS])
        more = len(finished) - MAX_NAMED_TASKS
        extra.append(f"Results already saved: {named}{f' and {more} more' if more > 0 else ''}.")
    if resumable:
        extra.append(
            "You can resume this run once the quota resets." if code == TOKEN_QUOTA_CODE
            else "You can resume this run later."
        )
    return build_limit_stop_message(
        settings, code, f"This workflow stopped{place}", markdown=False, extra=" ".join(extra),
    )


def workflow_failure_diagnostics(error):
    """Return safe failure facts without turning an ambiguous effect into policy success."""
    from functions_model_endpoint_diagnostics import SanitizedModelEndpointError
    from functions_model_endpoint_validation import ModelEndpointValidationError
    from model_endpoint_profiles import GenAIMilRequestError

    if isinstance(error, ModelEndpointValidationError):
        return safe_workflow_failure_summary({
            "missing_capability": error.missing_capability, "request_stage": error.request_stage,
        })
    if isinstance(error, GenAIMilRequestError):
        return safe_workflow_failure_summary({
            "provider_status": error.status_code, "provider_error_type": type(error).__name__,
            "effect_certainty": "none" if type(error.status_code) is int else "possible",
            "error": error.public_message, "error_code": error.code, "failure_phase": "provider",
            "correlation_reference": error.reference,
        })

    if not isinstance(error, SanitizedModelEndpointError):
        return {}
    diagnostics = {
        "failure_phase": "provider",
        "effect_certainty": error.operation_effect_certainty,
        "error": error.public_message, "error_code": "model_provider_request_failed",
        "provider_status": error.status_code, "provider_error_type": error.error_type,
        "model_protocol": error.protocol, "request_stage": error.request_stage,
        "request_outcome": "rejected" if error.status_code is not None else "unconfirmed",
    }
    if error.correlation_reference:
        diagnostics["correlation_reference"] = error.correlation_reference
    return safe_workflow_failure_summary(diagnostics)
