#!/usr/bin/env python3
# test_orchestration_token_quota_messages.py
"""
Functional test for what planning and an orchestrated reply say when a model limit stops them.
Version: 1.0.291
Implemented in: 1.0.291

This test ensures that a used-up token quota or a request limit that stops the planner is read
from the error the planner raised, at each of its model stages, and becomes the administrator's
rate limit message with what stopped. Any other failure keeps its own message, and an ordinary
403 is not a limit.
"""

import json

import httpx
import openai
import pytest

from test_orchestration_planner_failure_diagnostics import plan, planner_case  # noqa: F401
from test_orchestration_research_selection import ScriptedClient
from test_orchestration_document_planning_recovery import modules, planning, real_http_harness, source_runtime  # noqa: F401

from functions_model_endpoint_diagnostics import (
    GATEWAY_LIMIT_HEADER, GATEWAY_TOKEN_QUOTA, build_sanitized_model_endpoint_error, rate_limit_fields,
    token_quota_retry_seconds_of,
)
from functions_orchestration_events import build_error_event
from functions_orchestration_model_failures import model_limit_failure, model_limit_stop
from functions_orchestration_planner import ConversationResolutionError, PlannerError
from functions_rate_limit import build_limit_stop_message, plain_limit_text

QUOTA = {GATEWAY_LIMIT_HEADER: GATEWAY_TOKEN_QUOTA}
SETTINGS = {"enable_custom_rate_limit_message": True, "rate_limit_message": "**Tokens are used up.**"}


def sdk_error(status=403, headers=None):
    error_type = {403: openai.PermissionDeniedError, 429: openai.RateLimitError}[status]
    return error_type(
        "PRIVATE", body={"error": {"message": "Token quota exceeded"}},
        response=httpx.Response(status, headers=headers, request=httpx.Request("POST", "https://offline.invalid")),
    )


def raised_from(error, outer):
    try:
        try:
            raise error
        except Exception:
            raise outer
    except Exception as raised:
        return raised


def test_plan_call_that_meets_a_used_up_quota_is_a_limit(planner_case):  # noqa: F811
    with pytest.raises(PlannerError) as failure:
        plan(planner_case, ScriptedClient(sdk_error(headers=QUOTA), sdk_error(headers=QUOTA)))
    limit = model_limit_stop(failure.value, SETTINGS, "Your request was not planned")
    assert limit["code"] == "provider_quota_exceeded"
    assert limit["message"] == (
        "**Tokens are used up.**\n\nYour request was not planned because the token quota is used up."
    )
    assert limit["limit"] == {"rate_limited": True, "token_quota": {"retry_after_seconds": None}}
    assert "PRIVATE" not in limit["message"]


def test_plan_call_with_an_ordinary_403_keeps_its_own_message(planner_case):  # noqa: F811
    with pytest.raises(PlannerError) as failure:
        plan(planner_case, ScriptedClient(sdk_error()))
    limit = model_limit_stop(failure.value, SETTINGS, "Your request was not planned")
    assert limit is None
    assert failure.value.message == "The request could not be planned. Please retry."


@pytest.mark.parametrize("outer", [
    # Understanding the request and matching sources raise this from the model's error.
    lambda: ConversationResolutionError(reason="model_request_failed"),
    # Writing the plan raises this while the model's error is handled.
    lambda: PlannerError("The request could not be planned. Please retry.", reason="model_request_failed"),
])
@pytest.mark.parametrize("status, headers, code", [
    (403, QUOTA, "provider_quota_exceeded"), (429, {}, "provider_rate_limited"),
])
def test_each_planner_stage_keeps_the_limit(outer, status, headers, code):
    for cause in (sdk_error(status, headers), build_sanitized_model_endpoint_error(
        "Custom model request failed.", sdk_error(status, headers), api_type="openai",
    )):
        failure = model_limit_failure(raised_from(cause, outer()))
        assert failure["code"] == code


def test_a_cause_that_was_suppressed_is_not_read():
    try:
        try:
            raise sdk_error(headers=QUOTA)
        except Exception:
            raise PlannerError("Not planned.") from None
    except PlannerError as raised:
        failure = model_limit_failure(raised)
    assert failure is None


def test_another_services_429_is_not_a_model_limit():
    class HttpResponseError(Exception):
        status_code = 429

    failure = model_limit_failure(raised_from(HttpResponseError("busy"), PlannerError("x")))
    assert failure is None


def test_quota_retry_after_is_kept_for_days_and_named_on_the_event():
    error = sdk_error(headers={**QUOTA, "retry-after": str(3 * 24 * 3600)})
    sanitized = build_sanitized_model_endpoint_error("Custom model request failed.", error, api_type="openai")
    retry_seconds = token_quota_retry_seconds_of(sanitized)
    assert retry_seconds == 3 * 24 * 3600
    assert sanitized.retry_after_seconds is None, "a wait of days is never waited"
    fields = rate_limit_fields(raised_from(sanitized, PlannerError("x")))
    assert fields == {"rate_limited": True, "token_quota": {"retry_after_seconds": 259200}}
    request_limit_fields = rate_limit_fields(sdk_error(429))
    assert request_limit_fields == {"rate_limited": True}
    frame = json.loads(build_error_event("m", "c1", code="provider_quota_exceeded", limit=fields)[len("data: "):])
    assert frame["token_quota"] == {"retry_after_seconds": 259200} and frame["code"] == "provider_quota_exceeded"


def test_shared_message_builder():
    message = build_limit_stop_message({}, "provider_rate_limited", "This workflow stopped", markdown=False)
    plain = plain_limit_text("# Heading\n- **One** and [docs](https://example.com/a) `code`")
    assert message == (
        "You have reached the request limit. Too many requests were sent in a short period of time. "
        "Please wait a moment and try again. This workflow stopped because the request limit was reached."
    )
    assert plain == (
        "Heading One and docs (https://example.com/a) code"
    )


def _run_reply(runtime, reply):
    from test_orchestration_failed_reply_disposition import _frames
    from test_orchestration_one_turn import LOOP, ONE_TURN, saved_answer
    from test_support.orchestration_harness_execution import compose_step, input_binding

    harness = runtime.harness
    harness.settings.update({
        LOOP: True, ONE_TURN: True, "chat_orchestration_max_recovery_rounds": 0, **SETTINGS,
    })
    record = harness.create(steps=[compose_step()], replies=[reply], final_response=input_binding("prepare"))
    done = _frames(runtime, record)[-1]
    return done, saved_answer(harness, record["id"])


def test_a_run_that_meets_a_used_up_quota_says_so_with_the_administrators_message(real_http_harness):  # noqa: F811
    done, message = _run_reply(real_http_harness, sdk_error(headers=QUOTA))
    assert done["status"] == "failed"
    # The heading, the administrator's message, then the step's own cause.
    assert message["content"] == (
        "I couldn't complete this request.\n\n**Tokens are used up.**\n\n"
        "The token quota for the service used by this step is used up for now."
    )
    assert done["full_content"] == message["content"]
    assert done["token_quota"] == {"retry_after_seconds": None, "message": "**Tokens are used up.**"}


def test_a_run_that_meets_an_ordinary_403_is_unchanged(real_http_harness):  # noqa: F811
    done, message = _run_reply(real_http_harness, sdk_error())
    assert done["status"] == "failed"
    assert "Tokens are used up" not in message["content"]
    assert "token_quota" not in done
