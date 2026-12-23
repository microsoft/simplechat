# functions_model_endpoint_diagnostics.py
"""Correlated, user-safe Custom endpoint failures with server-side stack context.

A sanitized failure keeps the provider's Retry-After as a number of seconds (from 1.0.89), so
the caller that waits before trying again can wait what the provider asked.
"""

import email.utils
import logging
import math
import re
import time
import traceback
import uuid
from typing import Any
from urllib.parse import urlsplit, urlunsplit
import httpx
import requests
from openai import APIError
from azure.core.exceptions import HttpResponseError, ServiceRequestError, ServiceResponseError

from functions_appinsights import log_event
from model_endpoint_profiles import GenAIMilRequestError


CORRELATION_ID_LENGTH = 8
MAX_LOGGED_DETAIL_LENGTH = 2000
MODEL_INVOCATION_ERRORS = (
    APIError, httpx.HTTPError, requests.RequestException,
    HttpResponseError, ServiceRequestError, ServiceResponseError,
)
# The longest wait a provider's Retry-After is read as. A longer one is not a wait a request
# can make, so it is not kept.
MAX_RETRY_AFTER_SECONDS = 300
# How a gateway in front of a model says that its 403 is a used-up token quota and not a denied
# permission (from 1.0.277). An API Management policy sets this header; the body is never read.
GATEWAY_LIMIT_HEADER = "x-simplechat-limit"
GATEWAY_TOKEN_QUOTA = "token-quota"
# The longest Retry-After kept for a used-up token quota: the longest quota period is a year. It is
# only told to the person, never waited (from 1.0.291).
MAX_TOKEN_QUOTA_RETRY_SECONDS = 366 * 24 * 60 * 60


def retry_after_seconds_from_headers(headers):
    """The provider's Retry-After as whole seconds, or None.

    Read the way the OpenAI SDK reads it: ``retry-after-ms`` first, then ``retry-after`` as a
    number of seconds or an HTTP date. Only a wait above zero and at most
    ``MAX_RETRY_AFTER_SECONDS`` is kept, rounded up to the next whole second.
    """
    if headers is None or not callable(getattr(headers, "get", None)):
        return None
    seconds = None
    try:
        seconds = float(headers.get("retry-after-ms")) / 1000
    except (TypeError, ValueError):
        raw = headers.get("retry-after")
        try:
            seconds = float(raw)
        except (TypeError, ValueError):
            parsed = email.utils.parsedate_tz(raw) if isinstance(raw, str) else None
            if parsed is not None:
                seconds = float(email.utils.mktime_tz(parsed) - time.time())
    if seconds is None or not math.isfinite(seconds) or seconds <= 0 or seconds > MAX_RETRY_AFTER_SECONDS:
        return None
    return int(math.ceil(seconds))


def retry_after_seconds_of(error):
    """The Retry-After of a provider error or of a cause it was raised from, or None."""
    seen = set()
    current = error
    while current is not None and id(current) not in seen and len(seen) < 4:
        seen.add(id(current))
        kept = getattr(current, "retry_after_seconds", None)
        if type(kept) is int and 0 < kept <= MAX_RETRY_AFTER_SECONDS:
            return kept
        if isinstance(current, GenAIMilRequestError):
            value = current.retry_after
            if type(value) is int and 0 < value <= MAX_RETRY_AFTER_SECONDS:
                return value
        seconds = retry_after_seconds_from_headers(getattr(getattr(current, "response", None), "headers", None))
        if seconds is not None:
            return seconds
        current = current.__cause__
    return None


def token_quota_exceeded_from_response(response):
    """Whether a response is a gateway's 403 marked as a used-up token quota."""
    headers = getattr(response, "headers", None)
    if getattr(response, "status_code", None) != 403 or not callable(getattr(headers, "get", None)):
        return False
    value = headers.get(GATEWAY_LIMIT_HEADER)
    return isinstance(value, str) and value.strip().lower() == GATEWAY_TOKEN_QUOTA


def token_quota_exceeded_of(error):
    """Whether a provider error, or a cause it was raised from, is a used-up token quota."""
    seen = set()
    current = error
    while current is not None and id(current) not in seen and len(seen) < 6:
        seen.add(id(current))
        if getattr(current, "token_quota_exceeded", None) is True:
            return True
        if token_quota_exceeded_from_response(getattr(current, "response", None)):
            return True
        current = current.__cause__ or current.__context__
    return False


def token_quota_retry_seconds_of(error):
    """When a used-up token quota resets, in whole seconds from now, or None (from 1.0.291).

    The Retry-After of the gateway's marked 403. Unlike ``retry_after_seconds_of`` it may be days:
    nothing waits for it, it only says when trying again can work.
    """
    seen = set()
    current = error
    while current is not None and id(current) not in seen and len(seen) < 6:
        seen.add(id(current))
        kept = getattr(current, "token_quota_retry_seconds", None)
        if type(kept) is int:
            return kept
        seconds = _token_quota_retry_seconds_from_response(getattr(current, "response", None))
        if seconds is not None:
            return seconds
        current = current.__cause__ or current.__context__
    return None


def rate_limit_fields(error, code=None):
    """What an error event says of a limit, for the page's own display (from 1.0.291).

    ``rate_limited`` as before; ``token_quota`` only for a used-up quota, with when it resets if
    the gateway said.
    """
    fields = {"rate_limited": True}
    if code == "provider_quota_exceeded" or (code is None and token_quota_exceeded_of(error)):
        fields["token_quota"] = {"retry_after_seconds": token_quota_retry_seconds_of(error)}
    return fields


def _token_quota_retry_seconds_from_response(response):
    if not token_quota_exceeded_from_response(response):
        return None
    raw = response.headers.get("retry-after")
    if not isinstance(raw, str) or re.fullmatch(r"[0-9]{1,9}", raw.strip()) is None:
        return None
    seconds = int(raw)
    return seconds if 0 < seconds <= MAX_TOKEN_QUOTA_RETRY_SECONDS else None


def build_genai_mil_error(exception=None, *, status_code=None, headers=None):
    """GenAI diagnostics contain status/type only, never echoed key/error bodies."""
    status_code = status_code or getattr(exception, "status_code", None)
    headers = headers or getattr(getattr(exception, "response", None), "headers", {}) or {}
    retry_after = None
    raw_delay = headers.get("Retry-After")
    if status_code == 429 and isinstance(raw_delay, str) and re.fullmatch(r"[0-9]{1,6}", raw_delay):
        retry_after = int(raw_delay)
    correlation_id = new_model_endpoint_correlation_id()
    log_event(
        "[GENAI_MIL] Provider request failed.",
        extra={
            "status_code": status_code, "error_type": type(exception).__name__ if exception else "HTTPResponse",
            "correlation_id": correlation_id,
        },
        level=logging.ERROR,
    )
    return GenAIMilRequestError(status_code, retry_after=retry_after, reference=correlation_id)


# Credentials can appear in an upstream error body, in a repeated request URL, or
# in a header dump. Redact them before anything is written to the log.
_REDACTION_PATTERNS = (
    re.compile(r"(?i)(authorization[\"']?\s*[:=]\s*[\"']?)([^\"'\r\n,}]+)"),
    re.compile(r"(?i)([?&](?:key|api[-_]?key|access[-_]?token)=)([^&\s\"']+)"),
    re.compile(r'(?i)((?:api[-_]?key|x-goog-api-key|client[-_]?secret|access[-_]?token|refresh[-_]?token|bearer[-_]?token|password)["\']?\s*[:=]\s*["\']?)([^"\'\s,&]+)'),
    re.compile(r'(?i)(bearer\s+)([A-Za-z0-9\-._~+/]+=*)'),
    re.compile(r'(sk-[A-Za-z0-9_-]{8,})'),
)


class SanitizedModelEndpointError(RuntimeError):
    """Only stable messages and a correlation reference may cross an API boundary."""

    def __init__(
        self,
        public_message,
        *,
        correlation_reference="",
        status_code=None,
        api_type="",
        protocol="",
        error_type="",
        request_stage="request",
        operation_effect_certainty=None,
        retry_after_seconds=None,
        token_quota_exceeded=False,
        token_quota_retry_seconds=None,
    ):
        super().__init__(public_message)
        # Whether the gateway marked its 403 as a used-up token quota (from 1.0.277).
        self.token_quota_exceeded = token_quota_exceeded is True
        # When that quota resets, in whole seconds, or None (from 1.0.291).
        self.token_quota_retry_seconds = (
            token_quota_retry_seconds if self.token_quota_exceeded and type(token_quota_retry_seconds) is int
            and 0 < token_quota_retry_seconds <= MAX_TOKEN_QUOTA_RETRY_SECONDS else None
        )
        # The provider's Retry-After in whole seconds, or None (from 1.0.89).
        self.retry_after_seconds = (
            retry_after_seconds if type(retry_after_seconds) is int
            and 0 < retry_after_seconds <= MAX_RETRY_AFTER_SECONDS else None
        )
        self.public_message = public_message
        self.correlation_reference = str(correlation_reference or "")
        self.status_code = status_code if type(status_code) is int and 100 <= status_code <= 599 else None
        self.api_type = str(api_type or "")
        self.protocol = str(protocol or "")
        self.error_type = error_type if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,100}", str(error_type or "")) else ""
        self.request_stage = request_stage if request_stage in ("request", "stream", "response") else "request"
        self.operation_effect_certainty = operation_effect_certainty or (
            "none" if self.status_code is not None and self.request_stage == "request" else "possible"
        )


def redact_model_endpoint_secrets(value: Any) -> str:
    text = str(value or "")
    for pattern in _REDACTION_PATTERNS:
        text = pattern.sub(
            (lambda match: f"{match.group(1)}[REDACTED]") if pattern.groups >= 2 else "[REDACTED]",
            text,
        )
    return text[:MAX_LOGGED_DETAIL_LENGTH]


def new_model_endpoint_correlation_id() -> str:
    return uuid.uuid4().hex[:CORRELATION_ID_LENGTH]


def log_custom_model_endpoint_failure(
    summary: str,
    exception: BaseException | None = None,
    *,
    api_type: Any = "",
    protocol: Any = "",
    request_url: Any = "",
    status_code: Any = None,
    detail: Any = "",
) -> str:
    """Log the stack and transport context, never an arbitrary provider body.

    Provider bodies and exception strings may echo credentials without labels.
    A frame-only traceback keeps the failing code path without dumping those
    strings or local variables. ``detail`` is accepted for historical callers but
    intentionally not recorded.
    """
    correlation_id = new_model_endpoint_correlation_id()
    context = {"correlation_id": correlation_id, "api_type": str(api_type), "protocol": str(protocol)}
    if request_url:
        try:
            parsed = urlsplit(str(request_url))
            host = parsed.hostname or ""
            if ":" in host:
                host = f"[{host}]"
            if parsed.port:
                host = f"{host}:{parsed.port}"
            context["request_url"] = redact_model_endpoint_secrets(
                urlunsplit((parsed.scheme, host, parsed.path, "", ""))
            )
        except ValueError:
            context["request_url"] = "[invalid URL]"
    if status_code is not None:
        context["status_code"] = status_code
    if exception is not None:
        context["error_type"] = type(exception).__name__
        context["traceback"] = "\n".join(
            f"{frame.filename}:{frame.lineno} in {frame.name}"
            for frame in traceback.extract_tb(exception.__traceback__)
        )
        if exception.__cause__ is not None:
            context["cause_type"] = type(exception.__cause__).__name__
    try:
        log_event(
            "[CUSTOM_MODEL_ENDPOINT] Custom model endpoint failure",
            extra={**(context or {}), "reason": summary}, level=logging.ERROR,
        )
    except (RuntimeError, OSError, ValueError, TypeError) as logging_error:
        logging.getLogger(__name__).error(
            "[CUSTOM_MODEL_ENDPOINT] Telemetry logging failed; reference %s; logger error type %s",
            correlation_id, type(logging_error).__name__,
        )
    return correlation_id


def build_sanitized_model_endpoint_error(
    message: str,
    exception: BaseException | None = None,
    *,
    api_type: Any = "",
    protocol: Any = "",
    request_url: Any = "",
    status_code: Any = None,
    detail: Any = "",
    request_stage: str = "request",
    operation_effect_certainty: str | None = None,
    response: Any = None,
) -> SanitizedModelEndpointError:
    """The safe error for a failed call. ``response`` is for a caller that has no exception."""
    if status_code is None:
        status_code = getattr(exception, "status_code", None)
    if status_code is None:
        status_code = getattr(getattr(exception, "response", None), "status_code", None)
    reference = log_custom_model_endpoint_failure(
        message, exception, api_type=api_type, protocol=protocol,
        request_url=request_url, status_code=status_code, detail=detail,
    )
    return SanitizedModelEndpointError(
        f"{message} (reference {reference})",
        correlation_reference=reference,
        status_code=status_code,
        api_type=api_type,
        protocol=protocol,
        error_type=type(exception).__name__ if exception is not None else "HTTPResponse",
        request_stage=request_stage,
        operation_effect_certainty=operation_effect_certainty,
        retry_after_seconds=retry_after_seconds_of(exception) if exception is not None else None,
        token_quota_exceeded=token_quota_exceeded_from_response(response) or token_quota_exceeded_of(exception),
        token_quota_retry_seconds=(
            _token_quota_retry_seconds_from_response(response) or token_quota_retry_seconds_of(exception)
        ),
    )
