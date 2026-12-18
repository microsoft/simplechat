#!/usr/bin/env python3
# test_workflow_token_quota_message.py
"""
Functional test for what a workflow run says when a model limit stops it.
Version: 1.0.291
Implemented in: 1.0.291

This test ensures that a run stopped by a used-up token quota keeps its own reason, shows the
administrator's rate limit message with the task it stopped at and the results it saved, is not
tried again at once, and can be resumed after the quota resets. It also ensures that an ordinary
access-denied 403 ends a run as it did before.
"""

import sys

import httpx
import pytest
from openai import PermissionDeniedError, RateLimitError

from test_workflow_runtime_integration import integration  # noqa: F401
from test_workflow_policy_failures import MODEL, prepare, run_once
import functions_workflow_runtime as runtime
import functions_workflow_runtime_worker as runtime_worker
from functions_model_endpoint_diagnostics import GATEWAY_LIMIT_HEADER, GATEWAY_TOKEN_QUOTA
from functions_rate_limit import build_rate_limit_message, plain_limit_text
from functions_workflow_context import WorkflowModelClient
from functions_workflow_policy_errors import (
    WorkflowTaskPolicyError, workflow_policy_failure, workflow_run_error_text, workflow_task_failure,
)
from types import SimpleNamespace

QUOTA = {GATEWAY_LIMIT_HEADER: GATEWAY_TOKEN_QUOTA}
ADMIN_SETTINGS = {
    "enable_custom_rate_limit_message": True,
    "rate_limit_message": "**Out of tokens.** See [the policy](https://example.com/policy).",
}


def provider_error(status=403, headers=None):
    error_type = {403: PermissionDeniedError, 429: RateLimitError}[status]
    return error_type(
        "PRIVATE provider text", body={"error": {"message": "PRIVATE"}},
        response=httpx.Response(status, headers=headers, request=httpx.Request("POST", "https://offline.invalid")),
    )


def dispatch_with(provider):
    def dispatch(*args, **kwargs):
        client = WorkflowModelClient(
            SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=provider))), MODEL, "aoai",
        )
        completion = client.chat.completions.create(model="model", messages=[{"role": "user", "content": "Check."}])
        return {"reply": completion.choices[0].message.content}
    return dispatch


@pytest.mark.parametrize("structured", [False, True])
def test_quota_stops_the_run_once_and_a_resume_finishes_it(integration, monkeypatch, structured):  # noqa: F811
    workflow, runner, services, make_store = prepare(integration, monkeypatch, structured=structured, retries=3)
    calls, reset = [], []

    def provider(**kwargs):
        calls.append(1)
        if reset:
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="Done."))])
        raise provider_error(headers=QUOTA)

    runner["_execute_workflow_dispatch"] = dispatch_with(provider)
    run_id, record = run_once(workflow, services)
    control = make_store(workflow, run_id).read()

    requests_sent = len(calls)
    assert requests_sent == 1, "a used-up quota must not be tried again at once"
    assert record["status"] == control["state"] == "failed"
    assert record["error_code"] == "provider_quota_exceeded"
    assert "because the token quota is used up." in record["error"]
    assert '"Check records"' in record["error"]
    assert "You can resume this run once the quota resets." in record["error"]
    record_text = str(record)
    assert "PRIVATE" not in record_text

    reset.append(True)
    store = make_store(workflow, run_id)
    resumed = store.resume(expected_version=control["version"], actor_user_id="owner", request_id="resume")
    runtime._bind_active_run(services, workflow, run_id, runtime_version=resumed["version"])
    runtime_worker.continue_durable_workflow_run(workflow, run_id)
    record = services["runs"].read_item(item=run_id, partition_key=services["partition"])
    assert record["status"] == "completed", record
    requests_sent = len(calls)
    assert requests_sent == 2
    assert "error_code" not in record or not record["error_code"]


def test_ordinary_403_is_unchanged(integration, monkeypatch):  # noqa: F811
    workflow, runner, services, make_store = prepare(integration, monkeypatch, retries=0)

    def provider(**kwargs):
        raise provider_error()

    runner["_execute_workflow_dispatch"] = dispatch_with(provider)
    _run_id, record = run_once(workflow, services)
    assert record["error_code"] == "model_provider_request_failed"
    assert "quota" not in record["error"]


@pytest.mark.parametrize("status, headers, code", [
    (403, QUOTA, "provider_quota_exceeded"), (429, {}, "provider_rate_limited"),
])
def test_limit_is_read_from_a_cause_and_a_database_429_is_not_one(status, headers, code):
    def wrapped(cause):
        try:
            try:
                raise cause
            except type(cause) as exc:
                raise RuntimeError("The analysis step failed.") from exc
        except RuntimeError as outer:
            return outer

    failure = workflow_policy_failure(wrapped(provider_error(status, headers)))
    assert failure["error_code"] == code and failure["terminal_failure"] is False
    task = workflow_task_failure(wrapped(provider_error(status, headers)), task_effect="possible")
    assert task["error_code"] == code and task["effect_certainty"] == "possible"

    class CosmosHttpResponseError(Exception):
        status_code = 429

    database_failure = workflow_policy_failure(wrapped(CosmosHttpResponseError("busy")))
    assert database_failure is None


def stopped_error(code="provider_quota_exceeded", **stopped):
    error = WorkflowTaskPolicyError(code, "A safe failure.", effect_certainty="none")
    error.stopped_task = stopped
    return error


def test_message_names_the_task_and_saved_results():
    text = workflow_run_error_text(
        stopped_error(order=3, name="Summarize findings", finished=["Collect", "Compare"]),
        ADMIN_SETTINGS, resumable=True,
    )
    assert text == (
        "Out of tokens. See the policy (https://example.com/policy). "
        'This workflow stopped at task 3, "Summarize findings", because the token quota is used up. '
        'Results already saved: "Collect", "Compare". You can resume this run once the quota resets.'
    )


def test_message_for_a_run_that_cannot_be_resumed_promises_nothing():
    text = workflow_run_error_text(stopped_error(order=2, name="", finished=["Collect"]), {}, resumable=False)
    admin_message = plain_limit_text(build_rate_limit_message({}))
    assert text == (
        f"{admin_message} "
        "This workflow stopped at task 2 because the token quota is used up."
    )


def test_many_saved_results_are_counted_and_other_failures_keep_their_text():
    text = workflow_run_error_text(
        stopped_error("provider_rate_limited", order=8, name="Last", finished=[f"T{n}" for n in range(7)]),
        {}, resumable=True,
    )
    assert '"T4" and 2 more.' in text and "the request limit was reached" in text
    other = workflow_run_error_text(ValueError("Plain failure."), {}, resumable=True)
    assert other == "Plain failure."


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
