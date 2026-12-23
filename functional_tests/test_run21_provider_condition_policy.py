#!/usr/bin/env python3
# test_run21_provider_condition_policy.py
"""
Functional test for run 21's class 3: one provider-condition policy for every outside call.
Version: 1.0.162
Implemented in: 1.0.162

This test ensures that a rate limit, an outage, a timeout or a lost connection on any outside
call is read from typed facts, waited out by one rule within a budget, and reported by its
typed cause (``functions_provider_conditions``):

- the condition is typed from facts only: an HTTP status, the provider run's own code, the
  wait the provider asked for, a timeout, a lost connection. No error text is read;
- one wait rule: the provider's wait, a minute for a limit, a doubling wait for an outage,
  one short wait for the rest, while the waits fit in the budget and the caller's time;
- a web search classic chat makes directly keeps its thread, so the failed run's code is
  read. Replayed from run 21 (2026-12-09, 14:38 to 14:41 UTC): the provider's run failed with
  ``rate_limit_exceeded``; the four classic searches read no code (their run read was
  ``unknown``), tried again after a fixed 3 and 10 seconds, and the reply said the search
  "encountered an error". Here the real SDK runs against that failed run: the code is read,
  the search waits a minute at a time, and it either returns once the limit has passed or
  gives up with the typed cause the reply states;
- the searches of one turn share one wait budget, and a cancel ends a wait;
- Web IQ, an agent's own model request, a Foundry HTTP failure and a step's exception are
  typed by the same policy; the fixed waits each path had are gone.

Real web search adapters, the shared Foundry wrapper and the pinned Semantic Kernel SDK run
against fake Azure operations and a virtual clock. No live service is accessed.
"""

import asyncio
import importlib
import os
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from azure.ai.agents.models import ThreadRun
from semantic_kernel.agents import AzureAIAgent as SdkAzureAIAgent
from semantic_kernel.contents import ChatMessageContent

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.chat_sources import CHAT_SOURCES
from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from test_foundry_orchestration_polling_budget import polling_runtime  # noqa: E402,F401
from test_orchestration_external_configuration_capture import (  # noqa: E402,F401
    capture_runtime, gather_modules, run_gather,
)

# How the search provider ended a run in the window: failed, with its own code. The sentence
# is the provider's and names a wait; it is never read: only the code is.
PROVIDER_SENTENCE = "Rate limit is exceeded. Try again in 26 seconds."
RATE_LIMITED = {"status": "failed", "last_error": {"code": "rate_limit_exceeded", "message": PROVIDER_SENTENCE}}
# What telemetry recorded of the four classic searches (their `sc_` fields): an
# AgentInvokeException with no status, no provider code and a run read that could not say.
CLASSIC_FACTS_BEFORE = {
    "error_type": "AgentInvokeException", "provider_status": None, "provider_code": None,
    "provider_timeout": False, "provider_connection": False, "provider_run_read": "unknown",
}
# How long each failed attempt took in the window, and how long the limit lasted after the
# first of them (the last limited search was recorded 162 seconds after the first).
ATTEMPT_SECONDS = 6
WINDOW_SECONDS = 162


def _conditions():
    return importlib.import_module("functions_provider_conditions")


def _provider_error(status=429, retry_after=None):
    """An SDK error as a model provider returns it: a status and, maybe, a Retry-After."""
    openai = importlib.import_module("openai")
    headers = {"retry-after": retry_after} if retry_after is not None else {}
    response = httpx.Response(status, headers=headers, request=httpx.Request("POST", "https://offline.invalid/x"))
    error_type = {429: openai.RateLimitError, 503: openai.InternalServerError, 400: openai.BadRequestError}[status]
    return error_type("Provider detail that is never recorded.", response=response, body=None)


# --------------------------------------------------------------------------------------
# The policy: typed facts, one wait rule, typed causes
# --------------------------------------------------------------------------------------

def test_a_condition_is_typed_from_facts_and_never_from_text():
    conditions = _conditions()
    schema = importlib.import_module("functions_orchestration_schema")

    def condition(**facts):
        return conditions.provider_condition(conditions.provider_facts(**facts))

    limited = condition(provider_code="rate_limit_exceeded")
    assert limited["code"] == "provider_rate_limited" and schema.failure_is_transient(limited)
    http_limited = condition(status=429, retry_after_seconds=20)
    assert http_limited["code"] == "provider_rate_limited" and http_limited["retry_after_seconds"] == 20
    assert http_limited["provider_status"] == 429
    outage = condition(status=503)
    assert outage["code"] == "provider_http_error" and schema.failure_is_transient(outage)
    refused_status = condition(status=403)
    assert refused_status["code"] == "provider_http_error" and not schema.failure_is_transient(refused_status)
    assert condition(timeout=True)["code"] == "provider_timeout"
    assert condition(connection=True)["code"] == "connection_failed"
    refused = condition(provider_code="invalid_prompt")
    assert refused["code"] == "provider_request_refused" and refused["repeats_on_retry"] is True
    for facts in ({}, {"provider_code": "server_error"}, {"provider_code": "something_new"}):
        assert condition(**facts)["code"] == "provider_failed"

    # Facts are kept only in their closed form: a sentence is not a code, a string not a status.
    facts = conditions.provider_facts(
        status="429", provider_code="Rate limit is exceeded.", retry_after_seconds=10**6,
    )
    assert facts == {
        "status": None, "provider_code": None, "retry_after_seconds": None, "timeout": False, "connection": False,
        "quota_exceeded": False, "incomplete_reason": None,
    }
    # An error whose text talks of a limit carries no fact of one: it is not a limit.
    worded = RuntimeError("429 Too Many Requests: rate limit exceeded, throttled")
    assert conditions.provider_condition_of(worded)["code"] == "provider_failed"
    assert not conditions.is_rate_limit_condition(conditions.provider_condition_of(worded))
    # The facts an error carries are read along its cause chain.
    carried = RuntimeError(f"Run failed with status: failed with error: {PROVIDER_SENTENCE}")
    carried.provider_run_error = {"code": "rate_limit_exceeded", "status": "failed"}
    outer = RuntimeError("outer")
    outer.__cause__ = carried
    assert conditions.is_rate_limit_condition(conditions.provider_condition_of(outer))
    assert conditions.provider_run_condition_of(outer)["code"] == "provider_rate_limited"
    assert conditions.provider_run_condition_of(RuntimeError("no code")) is None
    with_status = RuntimeError("x")
    with_status.status_code = 429
    assert conditions.is_rate_limit_condition(conditions.provider_condition_of(with_status))
    # A model request's errors reach the same typing through the model binding.
    failures = importlib.import_module("functions_orchestration_model_failures")
    assert failures.model_provider_failure(_provider_error(429, "7")) == conditions.provider_condition(
        conditions.provider_facts(status=429, retry_after_seconds=7),
    )
    assert failures.model_provider_failure(_provider_error(400)) is None


def test_one_wait_rule_for_every_outside_call():
    conditions = _conditions()

    def condition(**facts):
        return conditions.provider_condition(conditions.provider_facts(**facts))

    limited = condition(provider_code="rate_limit_exceeded")
    budget = conditions.ProviderWaitBudget()
    assert [budget.next_wait(limited) for _ in range(4)] == [60, 60, 60, None]
    assert budget.spent == 180 == conditions.PROVIDER_WAIT_BUDGET_SECONDS
    # The wait the provider asked for comes first.
    budget = conditions.ProviderWaitBudget()
    assert [budget.next_wait(condition(status=429, retry_after_seconds=50)) for _ in range(4)] == [50, 50, 50, None]
    # An outage that named no wait is asked again after a wait that doubles, up to a minute:
    # seven requests in two minutes, where a fixed short wait made one every second and a half.
    budget = conditions.ProviderWaitBudget()
    assert [budget.next_wait(condition(status=503)) for _ in range(7)] == [2, 4, 8, 16, 32, 60, None]
    # A timeout, a lost connection or an unexplained failure is made again once.
    for facts in ({"timeout": True}, {"connection": True}, {}):
        budget = conditions.ProviderWaitBudget()
        assert [budget.next_wait(condition(**facts)) for _ in range(2)] == [1.5, None]
    # A request the provider refused, or a 4xx that is not a limit, is not made again.
    assert conditions.ProviderWaitBudget().next_wait(condition(provider_code="invalid_prompt")) is None
    assert conditions.ProviderWaitBudget().next_wait(condition(status=403)) is None
    # A wait the caller's own time cannot hold is not started, and the budget says why.
    budget = conditions.ProviderWaitBudget()
    assert budget.next_wait(limited, available=30) is None and budget.outlasts_available
    assert budget.next_wait(limited, available=90) == 60 and not budget.outlasts_available


def test_the_wait_loop_waits_notifies_and_stops():
    conditions = _conditions()
    limited = RuntimeError("limited")
    limited.provider_run_error = {"code": "rate_limit_exceeded"}
    slept, told = [], []
    call = Mock(side_effect=[limited, limited, "done"])
    assert conditions.call_after_provider_wait(
        call, failure_of=conditions.provider_condition_of, stage="test", sleep=slept.append, notice=told.append,
    ) == "done"
    assert slept == told == [60, 60] and call.call_count == 3
    # The failure that outlasts the budget is raised as it came.
    call = Mock(side_effect=[limited] * 5)
    with pytest.raises(RuntimeError) as raised:
        conditions.call_after_provider_wait(
            call, failure_of=conditions.provider_condition_of, stage="test", sleep=lambda seconds: None,
        )
    assert raised.value is limited and call.call_count == 4
    # An error its raiser says is not the provider's is raised at once.
    local = RuntimeError("local")
    local.provider_condition_facts = None
    call = Mock(side_effect=[local])
    with pytest.raises(RuntimeError):
        conditions.call_after_provider_wait(
            call, failure_of=conditions.provider_condition_of, stage="test",
            sleep=lambda seconds: pytest.fail("no wait"),
        )
    assert call.call_count == 1
    # A probe that turns true during a wait stops it.
    call = Mock(side_effect=[limited, "never"])
    with pytest.raises(conditions.ProviderWaitStopped):
        conditions.call_after_provider_wait(
            call, failure_of=conditions.provider_condition_of, stage="test", cancel_requested=lambda: True,
        )
    assert call.call_count == 1


def test_the_cause_is_this_applications_sentence_for_the_condition():
    conditions = _conditions()

    def cause(service=None, **facts):
        return conditions.provider_cause(
            service or conditions.SERVICE_WEB_SEARCH,
            conditions.provider_condition(conditions.provider_facts(**facts)),
        )

    busy = cause(provider_code="rate_limit_exceeded")
    assert busy == {
        "service": "web_search", "code": "provider_rate_limited",
        "message": "The web search service is busy right now. Try again in a minute.",
    }
    assert cause(status=429)["message"] == busy["message"]
    assert cause(status=503)["code"] == "provider_outage"
    assert cause(status=503)["message"] == "The web search service is not available right now. Try again in a few minutes."
    assert cause(timeout=True)["message"] == "The web search service did not answer in time. Try again in a minute."
    assert cause(connection=True)["message"] == "The web search service could not be reached. Try again in a minute."
    assert cause(provider_code="invalid_prompt")["message"] == "The web search service would not run this request."
    assert cause(status=403)["message"] == "The web search service refused the request (HTTP 403)."
    assert cause()["code"] == "provider_failed"
    assert cause(conditions.SERVICE_MODEL, status=503)["message"].startswith("The model service is not available")
    not_configured = conditions.provider_cause(
        conditions.SERVICE_WEB_SEARCH, conditions.provider_condition_of_run({"status": "agent_not_configured"}),
    )
    assert not_configured["message"] == "The web search service is not set up for this deployment."
    # No cause says "encountered an error", and none carries what a provider wrote.
    for facts in ({}, {"status": 429}, {"status": 500}, {"timeout": True}, {"provider_code": "invalid_prompt"}):
        assert "encountered an error" not in cause(**facts)["message"]
    assert conditions.provider_wait_notice(conditions.SERVICE_WEB_SEARCH, 60) == (
        "The web search service asked to wait; trying again in 60 seconds."
    )


# --------------------------------------------------------------------------------------
# Run 21 replayed: the search provider's rate limit, 14:38 to 14:41 UTC
# --------------------------------------------------------------------------------------

def _limit_the_provider(runtime, monkeypatch, *, seconds):
    """Make the fake provider fail every run with ``rate_limit_exceeded`` for ``seconds``.

    The failed run is what the real provider returned in the window; the SDK raises its own
    ``AgentInvokeException`` for it, which holds the code only inside a sentence.
    """
    state = runtime.polling
    state.complete_after = 0
    limited_until = state.clock.elapsed + seconds
    factory = SdkAzureAIAgent.create_client
    # The run each search created, as the provider holds it: the failed run is that same run.
    created = []
    state.mutation = created.append

    def limited_factory(**kwargs):
        client = factory(**kwargs)
        runs = client.agents.runs
        completed = runs.get

        async def get_run(**arguments):
            if state.clock.elapsed < limited_until:
                state.calls.append("get-run")
                state.clock.advance(ATTEMPT_SECONDS)
                return ThreadRun({**created[-1], **RATE_LIMITED})
            return await completed(**arguments)

        def list_runs(*, thread_id, limit, order):
            state.calls.append(("list-runs", thread_id, limit, order))

            async def items():
                yield ThreadRun({**created[-1], **RATE_LIMITED})
            return items()

        monkeypatch.setattr(runs, "get", get_run)
        monkeypatch.setattr(runs, "list", list_runs)
        return client

    monkeypatch.setattr(SdkAzureAIAgent, "create_client", staticmethod(limited_factory))
    return state


def _virtual_waits(runtime, monkeypatch):
    """The policy's waits move the virtual clock; returns the list of waits made."""
    waits = []

    def wait(seconds):
        waits.append(seconds)
        runtime.polling.clock.advance(seconds)

    monkeypatch.setattr(_conditions(), "_wait", wait)
    return waits


def _classic_search(runtime, *, provider_wait=None, runs=None, messages=None):
    """One web search made directly, as classic chat makes it: no capture and no execution control."""
    runs = [] if runs is None else runs
    messages = [] if messages is None else messages
    ok = runtime.modules.web.perform_web_search(
        settings=runtime.settings, conversation_id="conversation-1", user_id="owner",
        user_message="public question", user_message_id="message-1", chat_type="personal",
        document_scope="all", active_group_id=None, active_public_workspace_id=None,
        web_search_query_text="public question", system_messages_for_augmentation=messages,
        agent_citations_list=[], web_search_citations_list=[], web_search_runs_list=runs,
        provider_wait=provider_wait,
    )
    return ok, runs, messages


def test_a_direct_search_keeps_its_thread_and_reads_the_failed_runs_code(polling_runtime, monkeypatch):
    """The root cause: a search with no thread could not read the run that failed."""
    runtime = polling_runtime
    state = _limit_the_provider(runtime, monkeypatch, seconds=10**6)
    results = importlib.import_module("functions_web_search_results")
    foundry_settings = runtime.settings["web_search_agent"]["other_settings"]["azure_ai_foundry"]
    with pytest.raises(Exception) as raised:
        asyncio.run(runtime.modules.foundry.execute_foundry_agent(
            foundry_settings=foundry_settings, global_settings=runtime.settings,
            message_history=[ChatMessageContent(role="user", content="public question")], metadata={},
        ))
    error = raised.value
    # The SDK's error holds the provider's code only in a sentence, as it did in the window.
    assert type(error).__name__ == CLASSIC_FACTS_BEFORE["error_type"] and PROVIDER_SENTENCE in str(error)
    # Before: no thread was kept, so nothing below was attached (provider_run_read 'unknown').
    assert error.provider_run_error == {"code": "rate_limit_exceeded", "status": "failed"}
    assert error.provider_run_read == "run" != CLASSIC_FACTS_BEFORE["provider_run_read"]
    assert ("list-runs", "actual-thread", 1, "desc") in state.calls
    facts = results.describe_web_search_exception(error)
    assert facts["provider_code"] == "rate_limit_exceeded" and facts["provider_run_status"] == "failed"
    assert {key: facts[key] for key in ("provider_status", "provider_timeout", "provider_connection")} == {
        key: CLASSIC_FACTS_BEFORE[key] for key in ("provider_status", "provider_timeout", "provider_connection")
    }
    conditions = _conditions()
    assert conditions.provider_condition_of(error)["code"] == "provider_rate_limited"
    # The thread the search made is deleted; before, the SDK's own thread was left behind.
    assert state.calls.count("thread") == 1 and state.calls.count("delete-thread") == 1


def test_the_window_replayed_the_classic_search_waits_and_returns(polling_runtime, monkeypatch):
    """A limit that lasts as long as run 21's: the search returns once it has passed."""
    runtime = polling_runtime
    state = _limit_the_provider(runtime, monkeypatch, seconds=WINDOW_SECONDS)
    waits = _virtual_waits(runtime, monkeypatch)
    log = Mock()
    monkeypatch.setattr(runtime.modules.web, "log_event", log)
    told = []
    conditions = _conditions()
    started = state.clock.elapsed
    ok, runs, messages = _classic_search(runtime, provider_wait=conditions.TurnProviderWait(notice=told.append))
    # Before: two waits of 3 and 10 seconds, all inside the limit, and no results.
    assert waits == told == [60, 60, 60]
    assert ok is True and runs[-1]["success"] is True and runs[-1]["status"] != "unexpected_error"
    assert state.clock.elapsed - started > WINDOW_SECONDS
    assert state.calls.count("create-run") == 4
    assert "Budgeted SDK answer." in "\n".join(message["content"] for message in messages)
    assert not any("WEB_SEARCH_UNAVAILABLE" in message["content"] for message in messages)
    # Each wait is recorded with the provider's code and the condition the policy typed.
    made_again = [
        call.kwargs["extra"] for call in log.call_args_list
        if call.args and call.args[0] == "[WEB_SEARCH] A web search failed and is being made again."
    ]
    assert [(extra["search_attempt"], extra["wait_seconds"]) for extra in made_again] == [(1, 60), (2, 60), (3, 60)]
    assert {extra["provider_code"] for extra in made_again} == {"rate_limit_exceeded"}
    assert {extra["failure_code"] for extra in made_again} == {"provider_rate_limited"}
    assert {extra["provider_run_read"] for extra in made_again} == {"run"}
    # Every thread the search made was deleted.
    assert state.calls.count("thread") == state.calls.count("delete-thread") == 4


def test_a_limit_that_outlasts_the_budget_is_reported_by_its_typed_cause(polling_runtime, monkeypatch):
    """The search gives up after three minutes of waits, and the reply states why."""
    runtime = polling_runtime
    state = _limit_the_provider(runtime, monkeypatch, seconds=10**6)
    waits = _virtual_waits(runtime, monkeypatch)
    log = Mock()
    monkeypatch.setattr(runtime.modules.web, "log_event", log)
    results = importlib.import_module("functions_web_search_results")
    ok, runs, messages = _classic_search(runtime)
    assert ok is False and waits == [60, 60, 60] and state.calls.count("create-run") == 4
    run = runs[-1]
    assert run["success"] is False and run["status"] == "unexpected_error"
    assert run["error_type"] == "AgentInvokeException"
    assert run["provider_code"] == "rate_limit_exceeded" and run["provider_run_read"] == "run"
    assert run["failure_code"] == "provider_rate_limited"
    assert run["attempts"] == 4 and run["waited_seconds"] == 180
    busy = "The web search service is busy right now. Try again in a minute."
    assert run["cause"] == {"code": "provider_rate_limited", "message": busy}
    # The reply model is given the typed fact and this application's sentence, never the
    # provider's text and never "encountered an error".
    assert len(messages) == 1 and messages[0]["role"] == "system"
    content = messages[0]["content"]
    assert content.startswith("[WEB_SEARCH_UNAVAILABLE]\n")
    assert '"cause": "provider_rate_limited"' in content and '"waited_seconds": 180' in content
    assert busy in content
    assert "encountered an error" not in content and PROVIDER_SENTENCE not in content
    assert "actual-thread" not in content
    # The reply itself carries the cause, written by the server whatever the model wrote.
    assert results.web_search_unavailable_note(runs) == f"**Not checked: the web search for this reply was not completed.** {busy}"
    assert results.note_web_searches("I could not search the web.", runs) == (
        f"I could not search the web.\n\n**Not checked: the web search for this reply was not completed.** {busy}"
    )
    assert results.note_web_searches("An answer.", [{"success": True, "status": "completed"}]) == "An answer."
    # The record of the search that gave up carries the code, the cause and the wait.
    gave_up = [
        call.kwargs["extra"] for call in log.call_args_list
        if call.args and call.args[0] == "[WEB_SEARCH] A web search did not return results."
    ]
    assert len(gave_up) == 1
    assert gave_up[0]["provider_code"] == "rate_limit_exceeded" and gave_up[0]["cause_code"] == "provider_rate_limited"
    assert gave_up[0]["search_attempts"] == 4 and gave_up[0]["waited_seconds"] == 180


def test_the_searches_of_one_turn_share_one_wait_budget(polling_runtime, monkeypatch):
    runtime = polling_runtime
    state = _limit_the_provider(runtime, monkeypatch, seconds=10**6)
    waits = _virtual_waits(runtime, monkeypatch)
    conditions = _conditions()
    turn = conditions.TurnProviderWait()
    runs = []
    assert _classic_search(runtime, provider_wait=turn, runs=runs)[0] is False
    assert waits == [60, 60, 60] and turn.budget.spent == 180
    # A follow-up search of the same turn has no wait left: it is made once.
    before = state.calls.count("create-run")
    assert _classic_search(runtime, provider_wait=turn, runs=runs)[0] is False
    assert waits == [60, 60, 60] and state.calls.count("create-run") == before + 1
    assert runs[-1]["attempts"] == 1 and runs[-1]["waited_seconds"] == 0
    results = importlib.import_module("functions_web_search_results")
    assert results.web_search_unavailable_note(runs).startswith("**Not checked: the web search for this reply was not completed.**")
    mixed = [{"success": True, "status": "completed"}, *runs]
    assert results.web_search_unavailable_note(mixed).startswith("**Not checked: 2 of 3 web searches were not completed.**")


def test_a_cancel_during_the_wait_ends_the_search(polling_runtime, monkeypatch):
    runtime = polling_runtime
    state = _limit_the_provider(runtime, monkeypatch, seconds=10**6)
    conditions = _conditions()
    monkeypatch.setattr(conditions, "_wait", lambda seconds: pytest.fail("a stopped wait does not sleep"))
    told = []
    turn = conditions.TurnProviderWait(notice=told.append, cancel_requested=lambda: bool(told))
    ok, runs, messages = _classic_search(runtime, provider_wait=turn)
    assert ok is False and turn.stopped is True and told == [60]
    assert state.calls.count("create-run") == 1
    assert runs[-1]["status"] == "cancelled" and "cause" not in runs[-1]
    assert messages == []
    results = importlib.import_module("functions_web_search_results")
    assert results.web_search_unavailable_note(runs) is None


def test_an_orchestrated_search_reads_the_same_code_and_leaves_the_wait_to_its_step(polling_runtime, monkeypatch):
    """The orchestrated search read the limit in run 21 already; it keeps that, typed by the one policy."""
    runtime = polling_runtime
    runtime.control()
    state = _limit_the_provider(runtime, monkeypatch, seconds=10**6)
    monkeypatch.setattr(_conditions(), "_wait", lambda seconds: pytest.fail("a step's search does not wait in place"))
    _, result = run_gather(runtime)
    schema = importlib.import_module("functions_orchestration_schema")
    assert result["status"] == "failed" and result["failure"]["code"] == "provider_rate_limited"
    assert schema.failure_is_transient(result["failure"])
    # The step's retry in place waits by the same rule.
    budget = _conditions().ProviderWaitBudget()
    assert budget.next_wait(result["failure"], available=120) == 60
    assert state.calls.count("create-run") == 1


# --------------------------------------------------------------------------------------
# Every other path uses the same policy
# --------------------------------------------------------------------------------------

def test_a_search_run_record_is_typed_by_the_policy():
    adapters = importlib.import_module("functions_orchestration_adapters")
    conditions = _conditions()

    def failure(**facts):
        return adapters._web_search_failure({"success": False, "status": "unexpected_error", **facts})

    assert failure(provider_code="rate_limit_exceeded")["code"] == "provider_rate_limited"
    # The wait the provider asked for reaches the step's retry.
    asked = failure(provider_status=429, provider_retry_after_seconds=25)
    assert asked["code"] == "provider_rate_limited" and asked["retry_after_seconds"] == 25
    assert conditions.ProviderWaitBudget().next_wait(asked) == 25
    assert failure(provider_status=503)["code"] == "provider_http_error"
    assert failure(provider_timeout=True)["code"] == "provider_timeout"
    assert failure(provider_connection=True)["code"] == "connection_failed"
    assert failure(provider_code="invalid_prompt")["repeats_on_retry"] is True
    assert adapters._web_search_failure({"status": "agent_not_configured"})["code"] == "provider_not_configured"
    assert adapters._web_search_failure(None)["code"] == "provider_failed"
    # A step whose exception carries the provider run's code is typed by it.
    error = RuntimeError(f"Run failed with status: failed with error: {PROVIDER_SENTENCE}")
    error.provider_run_error = {"code": "rate_limit_exceeded", "status": "failed"}
    assert adapters._failed_result("Agent failed.", error)["failure"]["code"] == "provider_rate_limited"
    assert adapters._failed_result("Agent failed.", RuntimeError("x"))["failure"]["code"] == "step_failed"


def test_web_iq_states_its_facts_and_waits_by_the_policy():
    web_iq = importlib.import_module("functions_web_iq")
    conditions = _conditions()
    limited = web_iq.WebIQError("provider_http_error", provider_status=429, retry_after_seconds=30)
    condition = conditions.provider_condition_of(limited)
    assert condition["code"] == "provider_rate_limited" and condition["retry_after_seconds"] == 30
    assert conditions.provider_condition_of(web_iq.WebIQError("provider_timeout"))["code"] == "provider_timeout"
    assert conditions.provider_condition_of(web_iq.WebIQError("connection_failed"))["code"] == "connection_failed"
    # A failure a wait cannot change (a configuration, a query) is not a provider condition.
    for code in ("v2_required", "invalid_query", "not_configured", "authentication_failed"):
        assert conditions.provider_condition_of(web_iq.WebIQError(code)) is None
    # The wait the provider asked for is honoured, where the search's own fixed rule dropped
    # any wait above two seconds.
    slept = []
    call = Mock(side_effect=[limited, {"message": "found"}])
    assert conditions.call_after_provider_wait(
        call, failure_of=conditions.provider_condition_of, stage="web_search", sleep=slept.append,
    ) == {"message": "found"}
    assert slept == [30]
    source = (APP_ROOT / "functions_web_iq.py").read_text(encoding="utf-8")
    assert "attempt == 0" not in source and "time.sleep" not in source


def _complete(coroutine):
    """Run a coroutine whose awaits never wait on an event loop, and return its result."""
    try:
        coroutine.send(None)
    except StopIteration as done:
        return done.value
    coroutine.close()
    raise AssertionError("The coroutine waited on an event loop.")


def test_an_agents_model_request_waits_by_the_policy(monkeypatch):
    tool_chat = importlib.import_module("model_tool_chat_completion")
    context = importlib.import_module("agent_execution_context")
    slept = []

    async def sleep(seconds, result=None):
        slept.append(seconds)
        return result

    monkeypatch.setattr(asyncio, "sleep", sleep)
    # The SDK raises its own error from the provider's: the status is on the cause.
    wrapped = RuntimeError("service failed to complete the prompt")
    wrapped.__cause__ = _provider_error(429, "7")
    outcomes = [wrapped, "completion"]

    async def request():
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    assert _complete(tool_chat._after_provider_wait(request, "model")) == "completion"
    assert sum(slept) == 7 and max(slept) <= 1
    # A request the provider judged is not made again.
    slept.clear()
    outcomes[:] = [_provider_error(400)]
    with pytest.raises(Exception) as refused:
        _complete(tool_chat._after_provider_wait(request, "model"))
    assert type(refused.value).__name__ == "BadRequestError" and slept == []
    # A turn stopped during the wait ends as a cancelled agent turn.
    monkeypatch.setattr(tool_chat, "_agent_turn_cancelled", lambda: True)
    outcomes[:] = [_provider_error(429), "never"]
    with pytest.raises(context.AgentExecutionCancelled):
        _complete(tool_chat._after_provider_wait(request, "model"))
    assert outcomes == ["never"]
    source = (APP_ROOT / "model_tool_chat_completion.py").read_text(encoding="utf-8")
    assert source.count("await _after_provider_wait(") == 3


def test_a_foundry_http_failure_carries_its_status_as_a_value():
    foundry = importlib.import_module("foundry_agent_runtime")
    conditions = _conditions()
    response = SimpleNamespace(status_code=429, headers={"retry-after": "12"})
    error = foundry._foundry_http_error("Failed new Foundry response: HTTP 429 PRIVATE provider text", response)
    assert isinstance(error, foundry.FoundryAgentInvocationError)
    assert error.status_code == 429 and error.retry_after_seconds == 12
    condition = conditions.provider_condition_of(error)
    assert condition["code"] == "provider_rate_limited" and condition["retry_after_seconds"] == 12
    # An aiohttp response names its status ``status``.
    delegated = foundry._foundry_http_error("The delegated Foundry request failed.", SimpleNamespace(status=503, headers={}))
    assert conditions.provider_condition_of(delegated)["code"] == "provider_http_error"
    assert foundry.FoundryAgentInvocationError("no HTTP answer").status_code is None
    source = (APP_ROOT / "foundry_agent_runtime.py").read_text(encoding="utf-8")
    assert source.count("raise _foundry_http_error(") == 8
    # Every invocation keeps its thread: the condition that left a direct search without one is gone.
    assert 'if metadata.get("delegation_invocation_id") or invocation_capture is not None' not in source
    assert "await invocation_thread.create()" in source


def test_the_fixed_waits_and_text_checks_are_gone_from_classic_chat():
    source = CHAT_SOURCES.read_text(encoding="utf-8")
    assert "WEB_SEARCH_RETRY_WAIT_SECONDS" not in source
    search = source[source.index("def perform_web_search("):]
    following = search.find("\ndef ", 1)
    search = search if following == -1 else search[:following]
    assert "time.sleep(" not in search
    assert "encountered an error" not in search and "Web search failed with error: {exc}" not in search
    assert "search_with_provider_wait(lambda: asyncio.run(" in search
    assert "search_with_provider_wait(lambda: search_web_iq(" in search
    # A stream that ended on a limit is recognized from typed facts, not from its text.
    limit_check = source[source.index("def is_rate_limit_error("):]
    limit_check = limit_check[:limit_check.index("\n    def ", 1)]
    assert "return exc is not None and is_rate_limit_condition(provider_condition_of(exc))" in limit_check
    assert "normalized_message" not in limit_check and "re.search" not in limit_check
    # The turn's searches share one budget, and each classic path states the cause in the reply.
    assert source.count("provider_wait=TurnProviderWait(") == 2
    assert source.count("note_web_searches(") == 2
    # The answer made without streaming waits as the streamed answer does.
    assert "call_model_after_provider_wait(\n                    create_answer, stage='chat_answer'," in source


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
