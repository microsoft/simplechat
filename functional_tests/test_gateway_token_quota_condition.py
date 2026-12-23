#!/usr/bin/env python3
# test_gateway_token_quota_condition.py
"""
Functional test for a used-up token quota reported by a gateway.
Version: 1.0.277
Implemented in: 1.0.277

This test ensures that a 403 an API Management policy marks with the fixed header is typed as a
used-up token quota, shows the administrator's rate limit message, and is never waited for, and
that an ordinary access-denied 403 is treated as it was before.
"""

import os
import sys

import httpx
import openai
import pytest
import requests

sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "application", "single_app"))

import model_endpoint_clients as clients  # noqa: E402
from functions_model_endpoint_diagnostics import (  # noqa: E402
    GATEWAY_LIMIT_HEADER, GATEWAY_TOKEN_QUOTA, build_sanitized_model_endpoint_error,
    token_quota_exceeded_from_response,
)
from functions_orchestration_model_failures import (  # noqa: E402
    ModelProviderUnavailableError, model_provider_failure, provider_wait_failure,
)
from functions_provider_conditions import (  # noqa: E402
    SERVICE_MODEL, ProviderWaitBudget, is_rate_limit_condition, provider_cause, provider_condition_of,
)

MARKED = {GATEWAY_LIMIT_HEADER: GATEWAY_TOKEN_QUOTA}


def _sdk_error(status=403, headers=None, message="Forbidden"):
    """The error the OpenAI SDK itself raises for this answer of the gateway."""
    transport = httpx.MockTransport(
        lambda request: httpx.Response(status, headers=headers, json={"error": {"message": message}})
    )
    client = openai.OpenAI(
        api_key="test", base_url="https://gateway.example/v1", max_retries=0,
        http_client=httpx.Client(transport=transport),
    )
    with pytest.raises(openai.APIStatusError) as raised:
        client.chat.completions.create(model="m", messages=[{"role": "user", "content": "hi"}])
    return raised.value


def _sanitized(error):
    return build_sanitized_model_endpoint_error("Custom model request failed.", error, api_type="openai")


def _wrapped(error):
    try:
        raise RuntimeError("service failed") from error
    except RuntimeError as outer:
        return outer


@pytest.mark.parametrize("shape", [lambda error: error, _sanitized, _wrapped])
def test_marked_403_is_a_used_up_quota(shape):
    error = shape(_sdk_error(headers=MARKED))
    condition = provider_condition_of(error)
    assert condition["code"] == "provider_quota_exceeded"
    assert condition["provider_status"] == 403
    assert is_rate_limit_condition(condition)
    assert provider_cause(SERVICE_MODEL, condition)["code"] == "provider_quota_exceeded"


@pytest.mark.parametrize("shape", [lambda error: error, _sanitized, _wrapped])
@pytest.mark.parametrize("headers", [{}, {GATEWAY_LIMIT_HEADER: "other"}, {"retry-after": "30"}])
def test_ordinary_403_is_unchanged(shape, headers):
    # The words of a quota in the body are not read.
    error = shape(_sdk_error(headers=headers, message="Token quota is exceeded."))
    condition = provider_condition_of(error)
    assert condition["code"] == "provider_http_error" and condition["provider_status"] == 403
    assert not is_rate_limit_condition(condition)
    assert provider_cause(SERVICE_MODEL, condition)["message"] == "The model service refused the request (HTTP 403)."
    assert model_provider_failure(error) is None


def test_header_means_a_quota_only_on_a_403():
    for status in (400, 401, 429, 500):
        condition = provider_condition_of(_sdk_error(status=status, headers=MARKED))
        assert condition["code"] != "provider_quota_exceeded", status


def test_used_up_quota_is_never_waited_for():
    error = _sdk_error(headers=MARKED)
    budget = ProviderWaitBudget()
    wait = budget.next_wait(provider_condition_of(error))
    assert wait is None and budget.waits == 0
    assert provider_wait_failure(error) is None


def test_orchestration_step_names_the_quota():
    failure = model_provider_failure(_sanitized(_sdk_error(headers=MARKED)))
    assert failure["code"] == "provider_quota_exceeded"
    raised = ModelProviderUnavailableError.from_failure(failure, stage="answer")
    assert raised.failure["code"] == "provider_quota_exceeded"
    assert "quota" in raised.failure["message"]


@pytest.mark.parametrize("headers, quota", [(MARKED, True), ({}, False)])
def test_anthropic_response_keeps_the_mark(headers, quota):
    response = requests.Response()
    response.status_code = 403
    response.headers.update(headers)
    assert token_quota_exceeded_from_response(response) is quota
    client = object.__new__(clients.AnthropicChatCompletionClient)
    with pytest.raises(clients.SanitizedModelEndpointError) as raised:
        client._raise_response_error(response)
    assert is_rate_limit_condition(provider_condition_of(raised.value)) is quota


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
