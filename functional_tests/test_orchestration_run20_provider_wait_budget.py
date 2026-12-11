#!/usr/bin/env python3
# test_orchestration_run20_provider_wait_budget.py
"""
Functional test for run 20's provider throttle burst: one wait policy for every model call.
Version: 1.0.128
Implemented in: 1.0.128

This test ensures that:

- a model call the provider said to make again later (a limit or an outage) waits what the
  provider asked, or a minute for a limit, and is made again while the waits fit in one
  budget per call site (``ProviderWaitBudget``, three minutes), not once;
- planning that met a limit twice still plans, and tells the page each wait;
- the budget is honoured: a wait that would not fit, in the budget or in the time a step
  has left, is not started, and the failure is the caller's as it came;
- a failure the provider judged is not made again, and a timeout is made again at most once;
- a cancellation during a wait stops it, through the caller's own probe;
- a step's retry in place and the answer check's model calls spend the same kind of budget.
"""

import importlib
import json
import os
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401
from test_support.documents_ready import documents_ready_settings  # noqa: E402
from test_support.orchestration_harness_execution import compose_step  # noqa: E402


def _provider_error(status=429, retry_after=None):
    """An SDK error as the provider returns it: a status and, maybe, a Retry-After."""
    openai = importlib.import_module("openai")
    headers = {"retry-after": retry_after} if retry_after is not None else {}
    response = httpx.Response(status, headers=headers, request=httpx.Request("POST", "https://offline.invalid/x"))
    error_type = {429: openai.RateLimitError, 503: openai.InternalServerError, 400: openai.BadRequestError}[status]
    return error_type("Provider detail that is never recorded.", response=response, body=None)


def _failures():
    return importlib.import_module("functions_orchestration_model_failures")


class _Clock:
    """A clock the wait reads; each sleep moves it on."""

    def __init__(self):
        self.now = 0.0
        self.slept = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def test_the_budget_is_three_minutes_of_the_providers_waits():
    failures = _failures()
    assert failures.PROVIDER_WAIT_BUDGET_SECONDS == 180
    limited = {"code": "provider_rate_limited", "provider_status": 429}
    budget = failures.ProviderWaitBudget()
    # A minute for a limit without a Retry-After: three fit, the fourth does not.
    assert [budget.next_wait(limited) for _ in range(4)] == [60, 60, 60, None]
    assert budget.spent == 180 and budget.waits == 3
    # The provider's own wait is spent instead where it gave one.
    budget = failures.ProviderWaitBudget()
    asked = {**limited, "retry_after_seconds": 50}
    assert [budget.next_wait(asked) for _ in range(4)] == [50, 50, 50, None]
    # A wait longer than the time left is not started, and the budget says the time left
    # ended it, so the caller settles it with its own deadline.
    budget = failures.ProviderWaitBudget()
    assert budget.next_wait(limited, available=30) is None and budget.outlasts_available
    assert budget.next_wait(limited, available=90) == 60 and not budget.outlasts_available
    # A timeout or a lost connection is made again once, after the short wait.
    budget = failures.ProviderWaitBudget()
    assert [budget.next_wait({"code": "provider_timeout"}) for _ in range(2)] == [1.5, None]
    # A failure that does not pass is never waited on.
    assert failures.ProviderWaitBudget().next_wait({"code": "model_failed"}) is None


def test_a_limit_twice_then_success_returns_and_tells_each_wait():
    failures = _failures()
    outcomes = [_provider_error(429, "5"), _provider_error(503, "7"), "done"]
    call = Mock(side_effect=outcomes)
    notices, slept = [], []
    assert failures.call_after_provider_wait(
        call, stage="test", sleep=slept.append, notice=notices.append,
    ) == "done"
    assert call.call_count == 3 and slept == [5, 7] and notices == [5, 7]


def test_the_budget_is_honoured_and_the_last_failure_raised_as_it_came():
    failures = _failures()
    last = _provider_error(429)
    call = Mock(side_effect=[_provider_error(429)] * 3 + [last])
    slept = []
    with pytest.raises(type(last)) as raised:
        failures.call_after_provider_wait(call, stage="test", sleep=slept.append)
    assert raised.value is last and call.call_count == 4 and slept == [60, 60, 60]
    # A smaller budget holds fewer waits.
    call = Mock(side_effect=[_provider_error(429, "20")] * 3)
    slept = []
    with pytest.raises(type(last)):
        failures.call_after_provider_wait(
            call, stage="test", sleep=slept.append, budget=failures.ProviderWaitBudget(45),
        )
    assert call.call_count == 3 and slept == [20, 20]


def test_a_failure_the_provider_judged_and_a_timeout_are_not_waited_on():
    failures = _failures()
    refused = _provider_error(400)
    call = Mock(side_effect=[refused])
    with pytest.raises(type(refused)):
        failures.call_after_provider_wait(call, stage="test", sleep=lambda s: pytest.fail("no wait"))
    assert call.call_count == 1
    openai = importlib.import_module("openai")
    timed_out = openai.APITimeoutError(request=httpx.Request("POST", "https://offline.invalid"))
    call = Mock(side_effect=[timed_out])
    with pytest.raises(type(timed_out)):
        failures.call_after_provider_wait(call, stage="test", sleep=lambda s: pytest.fail("no wait"))
    assert call.call_count == 1


def test_a_typed_failure_and_one_raised_from_it_are_read_for_the_wait():
    failures = _failures()
    typed = failures.ModelProviderUnavailableError("provider_rate_limited", provider_status=429, retry_after_seconds=6)
    assert failures.provider_wait_failure(typed)["retry_after_seconds"] == 6
    try:
        try:
            raise _provider_error(429, "4")
        except Exception as cause:
            raise RuntimeError("the caller's own error") from cause
    except RuntimeError as wrapped:
        assert failures.provider_wait_failure(wrapped)["retry_after_seconds"] == 4


def test_a_cancellation_during_the_wait_stops_it():
    failures = _failures()
    call = Mock(side_effect=[_provider_error(429, "30"), "never"])
    clock = _Clock()
    with pytest.raises(failures.ProviderWaitStopped):
        failures.call_after_provider_wait(
            call, stage="test", cancel_requested=lambda: clock.now >= 3, clock=clock, sleep=clock.sleep,
        )
    assert call.call_count == 1 and clock.now == 3 and max(clock.slept) <= 1.0
    # A stop is the executor's own control flow, settled with the reason its probe knows.
    timing = importlib.import_module("functions_orchestration_timing")
    assert issubclass(failures.ProviderWaitStopped, timing.OrchestrationExecutionStopped)

    # A probe may raise its own stop, as planning's does; it passes unchanged.
    class Fenced(Exception):
        pass

    def probe():
        raise Fenced()

    call = Mock(side_effect=[_provider_error(429, "30"), "never"])
    with pytest.raises(Fenced):
        failures.call_after_provider_wait(call, stage="test", cancel_requested=probe, clock=clock, sleep=clock.sleep)
    assert call.call_count == 1

    # The streamed helper keeps its sentinel.
    call = Mock(side_effect=[_provider_error(429, "30"), "never"])
    clock = _Clock()
    generator = failures.call_after_provider_wait_with_notice(
        call, notice=lambda seconds: seconds, cancel_requested=lambda: clock.now >= 2,
        stage="test", clock=clock, sleep=clock.sleep,
    )
    assert next(generator) == 30
    with pytest.raises(StopIteration) as stopped:
        next(generator)
    assert stopped.value.value is failures.PROVIDER_WAIT_CANCELLED and call.call_count == 1


def _plan():
    return {
        "kind": "plan", "revised_request": "Say hello.",
        "steps": [{
            "step_id": "answer", "capability_id": "compose",
            "arguments": {"instruction": "Say hello.", "knowledge_basis": "general_knowledge"},
            "outputs": [{"name": "answer", "kind": "markdown-v1"}],
        }],
    }


def _plan_request(planner, **options):
    edit = {
        "current_plan": {"planner_contract_version": 2, "steps": []},
        "current_request": "Say hello.", "instruction": "Say hello.", "chat": [],
    }
    return planner.plan_request(
        "Say hello.", {"message": "Say hello."}, "conversation", "owner",
        settings=documents_ready_settings(), approval_mode="manual", edit_context=edit, **options,
    )


def test_planning_that_met_a_limit_twice_still_plans_and_says_it_is_waiting(harness, monkeypatch):
    planner = harness.planner
    _failures()  # the model-failure helpers are loaded before the patches below
    waits = []
    monkeypatch.setattr(importlib.import_module("functions_provider_conditions"), "_wait", waits.append)
    monkeypatch.setattr(planner, "resolve_planner_client", lambda *args, **kwargs: (object(), "planner"))
    usage = SimpleNamespace(prompt_tokens=7, completion_tokens=3, total_tokens=10)
    calls = Mock(side_effect=[_provider_error(429, "5"), _provider_error(429, "6"), (json.dumps(_plan()), usage)])
    monkeypatch.setattr(planner, "_call_planner", calls)
    notices = []
    kind, _document = _plan_request(planner, provider_wait_notice=notices.append)
    assert kind == "plan" and calls.call_count == 3
    assert waits == [5, 6] and notices == [5, 6]


def test_planning_stops_when_the_person_cancels_during_the_wait(harness, monkeypatch):
    planner = harness.planner
    monkeypatch.setattr(planner, "resolve_planner_client", lambda *args, **kwargs: (object(), "planner"))
    _failures()  # the model-failure helpers are loaded before the patches below
    monkeypatch.setattr(importlib.import_module("functions_provider_conditions"), "_wait", lambda seconds: pytest.fail("a probed wait sleeps in slices"))
    calls = Mock(side_effect=[_provider_error(429, "30"), "never"])
    monkeypatch.setattr(planner, "_call_planner", calls)
    planning = importlib.import_module("functions_orchestration_planning")

    def cancelled():
        raise planning.PlanningStateError("Planning was cancelled.", code="planning_cancelled")

    with pytest.raises(planning.PlanningStateError):
        _plan_request(planner, provider_wait_cancelled=cancelled)
    assert calls.call_count == 1


def test_the_plan_stream_gives_planning_its_notice_and_cancellation():
    source = (APP_ROOT / "route_backend_orchestration.py").read_text(encoding="utf-8")
    start = source.index("def _stream_planning(")
    stream = source[start:source.index("def renew():", start)]
    assert "holder['provider_wait_notice'] = planning_wait_notice" in stream
    assert "holder['provider_wait_cancelled'] = planning_wait_cancelled" in stream
    # The cancellation is the planning fence's own, read at most every few seconds.
    assert "_require_planning_owner(holder)" in stream
    assert source.count("provider_wait_notice=planning_holder.get('provider_wait_notice')") == 2
    assert source.count("provider_wait_cancelled=planning_holder.get('provider_wait_cancelled')") == 2


def test_a_steps_model_request_waits_under_the_same_budget(harness, monkeypatch):
    executor = importlib.import_module("functions_orchestration_executor")
    waits = []
    monkeypatch.setattr(executor, "_pause_before_retry", lambda cancel, delay=None: waits.append(delay) or True)
    harness.create(
        [compose_step("prepare")],
        replies=[_provider_error(429, "5"), _provider_error(429, "6"), "The answer, written."],
    )
    harness.prepare().execute()
    saved = harness.read()
    steps = {step["step_id"]: step for step in saved["execution_steps"]}
    assert saved["status"] == "completed", saved.get("failure")
    assert steps["prepare"]["status"] == "completed"
    assert waits == [5, 6] and len(harness.model_calls) == 3


def test_a_cancelled_step_wait_makes_no_further_request(harness, monkeypatch):
    executor = importlib.import_module("functions_orchestration_executor")
    waits = []
    monkeypatch.setattr(executor, "_pause_before_retry", lambda cancel, delay=None: waits.append(delay) and False)
    harness.create([compose_step("prepare")], replies=[_provider_error(429, "5"), "never"])
    harness.prepare().execute()
    assert waits == [5] and len(harness.model_calls) == 1


def test_a_step_wait_the_time_left_cannot_hold_ends_the_step_at_its_deadline(harness, monkeypatch):
    # The provider asked for a minute and the step has less left: the wait is not started,
    # and the step's own deadline ends it (step_timeout), not the provider's failure.
    executor = importlib.import_module("functions_orchestration_executor")
    waits = []
    monkeypatch.setattr(executor, "_pause_before_retry", lambda cancel, delay=None: waits.append(delay) or True)
    harness.settings["chat_orchestration_step_timeout_seconds"] = 30
    harness.create([compose_step("prepare")], replies=[_provider_error(429, "60"), "never"])
    harness.prepare().execute()
    saved = harness.read()
    steps = {step["step_id"]: step for step in saved["execution_steps"]}
    assert waits == [] and len(harness.model_calls) == 1
    assert steps["prepare"]["failure"]["code"] == "step_timeout"


def test_the_answer_checks_model_calls_wait_under_the_same_budget(monkeypatch):
    _failures()  # the model-failure helpers are loaded before the patches below
    completeness = importlib.import_module("functions_task_completeness")
    waits = []
    monkeypatch.setattr(importlib.import_module("functions_provider_conditions"), "_wait", waits.append)
    satisfied = json.dumps({"requirements": [{
        "id": "r1", "requirement": "Include the status.", "status": "satisfied", "reason": "",
        "evidence_refs": ["record"], "answer_quote": "Evaluation", "aspect": "content",
    }]})
    replies = iter([_provider_error(429, "6"), _provider_error(429, "6"), satisfied])
    calls = []

    def invoke(messages, stage, *, response_format=None):
        calls.append(stage)
        value = next(replies)
        if isinstance(value, Exception):
            raise value
        return value

    _result, state = completeness.check_and_correct(
        '{"status":"Evaluation"}', instruction="Include the status.",
        contract={"kind": "json", "schema": {"required": ["status"]}},
        evidence={"record": {"status": "Evaluation"}},
        policy={"enabled": True, "max_corrections": 0},
        invoke=invoke, validate=lambda candidate: [], checkpoint=lambda value: None,
    )
    # Before 1.0.128 the first limit ended the check as unavailable (run 20: TRE-08).
    assert state["status"] == "complete"
    assert calls == ["completeness_check"] * 3 and waits == [6, 6]
    # Both of the executor's answer checks give the step's own cancellation to the waits.
    source = (APP_ROOT / "functions_orchestration_composition.py").read_text(encoding="utf-8")
    assert source.count("cancel_requested=cancel_requested,") >= 2


def test_the_executor_retries_in_place_under_the_budget():
    source = (APP_ROOT / "functions_orchestration_executor.py").read_text(encoding="utf-8")
    assert "waits = ProviderWaitBudget()" in source
    assert "available=execution_control.remaining_seconds()" in source
    assert "if waits.outlasts_available:" in source


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
