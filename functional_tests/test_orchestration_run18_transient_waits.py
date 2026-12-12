#!/usr/bin/env python3
# test_orchestration_run18_transient_waits.py
"""
Functional test for run 18's model rate limits, repeated answer corrections and web searches that stayed unavailable.
Version: 1.0.128
Implemented in: 1.0.89

This test ensures that:

- a rate limit or other passing provider condition on a step's model request settles the
  step as failed with a typed transient code, never leaves it running, and is retried in
  place after the provider's Retry-After, or a minute for a limit (the wait is injected);
- the planner waits the same way and makes its call once more;
- the SDK's own retry reads the same Retry-After, so the two layers never retry back to back;
- an answer whose check returned a finding its correction was already given continues as a
  plan revision that carries the findings, not as another check of the same answer;
- a failed web search records the provider run's status, its incomplete reason, whether a
  run was read, and the type names along its cause chain, all as closed names; and
- a web search that stayed unavailable on two attempts is followed by the approved plan
  answered without it, which says the search was not available.
"""

import importlib
import json
import os
import sys
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401
from test_support.documents_ready import documents_ready_settings  # noqa: E402
from test_support.orchestration_harness_execution import compose_step, input_binding  # noqa: E402


def _rate_limit(retry_after=None, status=429):
    """An SDK error as the provider returns it: a status and, maybe, a Retry-After."""
    openai = importlib.import_module("openai")
    headers = {"retry-after": retry_after} if retry_after is not None else {}
    response = httpx.Response(status, headers=headers, request=httpx.Request("POST", "https://offline.invalid/x"))
    error_type = openai.RateLimitError if status == 429 else openai.InternalServerError
    return error_type("Provider detail that is never recorded.", response=response, body=None)


def test_the_providers_retry_after_is_read_as_the_sdk_reads_it():
    diagnostics = importlib.import_module("functions_model_endpoint_diagnostics")
    read = diagnostics.retry_after_seconds_from_headers
    assert read(httpx.Headers({"retry-after": "12"})) == 12
    assert read(httpx.Headers({"retry-after-ms": "1500"})) == 2
    assert read(httpx.Headers({"retry-after": "0"})) is None
    assert read(httpx.Headers({"retry-after": "900"})) is None
    assert read(httpx.Headers({"retry-after": "soon"})) is None
    assert read(None) is None
    assert diagnostics.retry_after_seconds_of(_rate_limit("20")) == 20
    # A sanitized error keeps the number, and only the number.
    sanitized = diagnostics.SanitizedModelEndpointError("Model request failed.", status_code=429, retry_after_seconds=20)
    assert sanitized.retry_after_seconds == 20
    assert diagnostics.SanitizedModelEndpointError("x", retry_after_seconds=9000).retry_after_seconds is None

    # The SDK's one retry waits the same header, so the server's wait always comes after it.
    openai = importlib.import_module("openai")
    from openai._models import FinalRequestOptions

    client = openai.OpenAI(api_key="offline-fixture-not-a-credential", base_url="https://offline.invalid")
    options = FinalRequestOptions(method="post", url="/x")
    assert client._calculate_retry_timeout(1, options, httpx.Headers({"retry-after": "7"})) == 7
    assert client._calculate_retry_timeout(1, options, httpx.Headers({"retry-after-ms": "2500"})) == 2.5
    assert client._calculate_retry_timeout(1, options, httpx.Headers({})) <= 8


def test_a_model_request_that_met_a_passing_condition_is_typed_from_its_status():
    failures = importlib.import_module("functions_orchestration_model_failures")
    schema = importlib.import_module("functions_orchestration_schema")
    capture = importlib.import_module("functions_orchestration_invocation_capture")
    openai = importlib.import_module("openai")

    limited = failures.model_provider_failure(_rate_limit("20"))
    assert limited["code"] == "provider_rate_limited" and limited["provider_status"] == 429
    assert limited["retry_after_seconds"] == 20 and schema.failure_is_transient(limited)
    assert schema.transient_retry_wait_seconds(limited, 1.5) == 20
    # Without a Retry-After a limit waits a minute.
    bare = failures.model_provider_failure(_rate_limit())
    assert "retry_after_seconds" not in bare
    assert schema.transient_retry_wait_seconds(bare, 1.5) == schema.RATE_LIMIT_RETRY_WAIT_SECONDS == 60
    outage = failures.model_provider_failure(_rate_limit(status=503))
    assert outage["code"] == "provider_http_error" and outage["provider_status"] == 503
    timeout = failures.model_provider_failure(openai.APITimeoutError(request=httpx.Request("POST", "https://offline.invalid")))
    assert timeout["code"] == "provider_timeout" and schema.failure_is_transient(timeout)
    # A request the provider judged is not one: it is left to the caller as before.
    refused = openai.BadRequestError(
        "x", response=httpx.Response(400, request=httpx.Request("POST", "https://offline.invalid")), body=None,
    )
    assert failures.model_provider_failure(refused) is None
    assert failures.model_provider_failure(ValueError("x")) is None
    # The wait is a number the failure carries, never text; a saved failure keeps it.
    assert schema.safe_failure(limited)["retry_after_seconds"] == 20
    assert "retry_after_seconds" not in schema.build_failure("model_failed", retry_after_seconds=20)
    error = failures.ModelProviderUnavailableError.from_failure(limited, stage="compose")
    assert isinstance(error, capture.OrchestrationInvocationControlError)
    assert error.code == "provider_rate_limited" and error.failure["retry_after_seconds"] == 20


def _settled(harness):
    saved = harness.read()
    return saved, {step["step_id"]: step for step in saved["execution_steps"]}


def test_a_rate_limited_answer_step_is_retried_after_the_providers_wait(harness, monkeypatch):
    executor = importlib.import_module("functions_orchestration_executor")
    waits = []
    monkeypatch.setattr(executor, "_pause_before_retry", lambda cancel, delay=None: waits.append(delay) or True)
    harness.create([compose_step("prepare")], replies=[_rate_limit("20"), "The answer, written."])
    harness.prepare().execute()
    saved, steps = _settled(harness)
    assert saved["status"] == "completed", saved.get("failure")
    assert steps["prepare"]["status"] == "completed"
    # One wait, the provider's, then the same request once more.
    assert waits == [20] and len(harness.model_calls) == 2


def test_a_rate_limit_that_stays_settles_the_step_failed_and_transient(harness, monkeypatch):
    executor = importlib.import_module("functions_orchestration_executor")
    schema = importlib.import_module("functions_orchestration_schema")
    waits = []
    monkeypatch.setattr(executor, "_pause_before_retry", lambda cancel, delay=None: waits.append(delay) or True)
    # From 1.0.128 the step waits again while the waits fit in its budget: three minutes,
    # three waits of a minute, and four requests in all.
    harness.create([compose_step("prepare")], replies=[_rate_limit()] * 4)
    harness.prepare().execute()
    saved, steps = _settled(harness)
    assert saved["status"] == "failed"
    step = steps["prepare"]
    # Settled, never left running, with the typed transient code.
    assert step["status"] == "failed"
    assert step["failure"]["code"] == "provider_rate_limited" and schema.failure_is_transient(step["failure"])
    assert waits == [60, 60, 60] and len(harness.model_calls) == 4
    assert "model_request_failed" not in json.dumps(saved)
    # Before 1.0.89 the step stayed running and recovery read "result commit unconfirmed".
    projection = harness.recovery.recovery_projection(saved)
    assert projection["reason_code"] is None and projection["eligible"] is True


def test_the_planner_waits_out_a_rate_limit_once_and_calls_again(harness, monkeypatch):
    planner = harness.planner
    importlib.import_module("functions_orchestration_model_failures")  # loaded before the patches below
    waits = []
    monkeypatch.setattr(importlib.import_module("functions_provider_conditions"), "_wait", waits.append)
    monkeypatch.setattr(planner, "resolve_planner_client", lambda *args, **kwargs: (object(), "planner"))
    plan = {
        "kind": "plan", "revised_request": "Say hello.",
        "steps": [{
            "step_id": "answer", "capability_id": "compose",
            "arguments": {"instruction": "Say hello.", "knowledge_basis": "general_knowledge"},
            "outputs": [{"name": "answer", "kind": "markdown-v1"}],
        }],
    }
    usage = SimpleNamespace(prompt_tokens=7, completion_tokens=3, total_tokens=10)
    edit = {
        "current_plan": {"planner_contract_version": 2, "steps": []},
        "current_request": "Say hello.", "instruction": "Say hello.", "chat": [],
    }

    def plan_request():
        return planner.plan_request(
            "Say hello.", {"message": "Say hello."}, "conversation", "owner",
            settings=documents_ready_settings(), approval_mode="manual", edit_context=edit,
        )

    calls = Mock(side_effect=[_rate_limit("20"), (json.dumps(plan), usage)])
    monkeypatch.setattr(planner, "_call_planner", calls)
    plan_request()
    assert calls.call_count == 2 and waits == [20]
    # A limit that outlasts the wait budget ends planning (from 1.0.128: three waits of a
    # minute; before, one).
    calls = Mock(side_effect=[_rate_limit()] * 4)
    monkeypatch.setattr(planner, "_call_planner", calls)
    with pytest.raises(planner.PlannerError):
        plan_request()
    assert calls.call_count == 4 and waits == [20, 60, 60, 60]
    # A request the provider judged is not waited on.
    openai = importlib.import_module("openai")
    refused = openai.BadRequestError(
        "x", response=httpx.Response(400, request=httpx.Request("POST", "https://offline.invalid")), body=None,
    )
    calls = Mock(side_effect=[refused])
    monkeypatch.setattr(planner, "_call_planner", calls)
    with pytest.raises(planner.PlannerError):
        plan_request()
    assert calls.call_count == 1 and waits == [20, 60, 60, 60]
    # Nor is a timeout: the SDK's own retry already made it again, and the planner's call
    # used its whole time budget. Only a limit or an outage is waited out.
    timed_out = openai.APITimeoutError(request=httpx.Request("POST", "https://offline.invalid"))
    calls = Mock(side_effect=[timed_out])
    monkeypatch.setattr(planner, "_call_planner", calls)
    with pytest.raises(planner.PlannerError):
        plan_request()
    assert calls.call_count == 1 and waits == [20, 60, 60, 60]
    outage = Mock(side_effect=[_rate_limit(status=503), (json.dumps(plan), usage)])
    monkeypatch.setattr(planner, "_call_planner", outage)
    plan_request()
    # An outage that named no wait waits two seconds first (the one policy, 1.0.162; 1.5 before).
    assert outage.call_count == 2 and waits == [20, 60, 60, 60, 2]


def test_the_wait_helper_takes_an_injected_clock():
    failures = importlib.import_module("functions_orchestration_model_failures")
    slept = []
    calls = Mock(side_effect=[_rate_limit("3"), "done"])
    assert failures.call_after_provider_wait(calls, stage="test", sleep=slept.append) == "done"
    assert slept == [3]
    calls = Mock(side_effect=[ValueError("not a provider condition")])
    with pytest.raises(ValueError):
        failures.call_after_provider_wait(calls, stage="test", sleep=slept.append)
    assert slept == [3] and calls.call_count == 1


def _corrected_answer(run_id="run-1", attempt_index=1, retry_of=None):
    progress = importlib.import_module("functions_orchestration_progress")
    return {
        "id": run_id, "status": "failed", "attempt_index": attempt_index,
        **({"retry_of_run_id": retry_of} if retry_of else {}),
        "plan": {"steps": [{"step_id": "answer", "capability_id": "compose"}]},
        "execution_steps": [{
            "step_id": "answer", "capability_id": "compose", "status": "failed",
            "failure": {"code": "completeness_incomplete"},
            "task_completeness": {
                "status": "incomplete", "reason_code": progress.CORRECTION_REPEATED,
                "preparation_status": "prepared",
                "requirements": [
                    {"requirement": "State the filing deadline.", "status": "missing", "reason": "No deadline is stated."},
                    {"requirement": "Name the agency.", "status": "satisfied", "reason": "Named."},
                ],
            },
        }],
    }


def test_a_repeated_correction_continues_as_a_plan_revision_with_the_findings():
    progress = importlib.import_module("functions_orchestration_progress")
    settings = {progress.REACTIVE_LOOP_SETTING: True, progress.PLAN_REVISION_SETTING: True}
    retry = {
        "eligible": True, "requires_confirmation": False, "retry_step_ids": ["answer"],
        "retry_scope": "check", "can_revise_plan": True,
    }
    record = _corrected_answer()
    decision, reason = progress.automatic_continuation(record, retry, settings)
    assert reason is None
    assert decision == {"kind": "revise_plan", "recovery": progress.RECOVERY_REVISE_PLAN, "round": 1, "round_limit": 2}
    # Where the server has a plan of its own, that follows; with neither, the turn ends.
    decision, _ = progress.automatic_continuation(
        record, {**retry, "can_revise_plan": False, "can_use_available_information": True}, settings,
    )
    assert decision["kind"] == "available_information"
    assert progress.automatic_continuation(record, {**retry, "can_revise_plan": False}, settings) == (None, "repeats")
    # Any other failed answer check is retried as before.
    other = _corrected_answer()
    other["execution_steps"][0]["task_completeness"]["reason_code"] = "completeness_incomplete"
    decision, _ = progress.automatic_continuation(other, retry, settings)
    assert decision["kind"] == "retry"

    # The planner is given what the check found, as data.
    finding = progress.repeated_correction_finding(record["execution_steps"][0])
    assert finding == {
        "author": "planner", "code": progress.CORRECTION_REPEATED,
        "detail": {"the_answer_check_returned_these_again_after_a_correction": [{
            "requirement": "State the filing deadline.", "status": "missing",
            "what_the_check_found": "No deadline is stated.",
        }]},
    }
    assert progress.repeated_correction_finding(other["execution_steps"][0]) is None
    with open(os.path.join(str(APP_ROOT), "route_backend_orchestration.py"), encoding="utf-8") as handle:
        source = handle.read()
    findings = source[source.index("def _step_findings("):]
    findings = findings[:findings.index("\ndef ")]
    assert "repeated = repeated_correction_finding(row)" in findings


def test_a_web_search_failure_records_why_with_closed_names_only():
    results = importlib.import_module("functions_web_search_results")
    adapters = importlib.import_module("functions_orchestration_adapters")

    class _RunEnded(Exception):
        pass

    cause = _RunEnded("private provider text")
    cause.provider_run_error = {
        "code": "rate_limit_exceeded", "status": "incomplete", "incomplete_reason": "max_output_tokens",
    }
    cause.provider_run_read = "run"
    try:
        try:
            raise cause
        except _RunEnded as inner:
            raise RuntimeError("wrapped provider text") from inner
    except RuntimeError as outer:
        facts = results.describe_web_search_exception(outer)
    assert facts["provider_code"] == "rate_limit_exceeded"
    assert facts["provider_run_status"] == "incomplete"
    assert facts["provider_incomplete_reason"] == "max_output_tokens"
    assert facts["provider_run_read"] == "run"
    assert facts["cause_types"] == ["RuntimeError", "_RunEnded"]
    assert "private" not in json.dumps(facts) and "wrapped" not in json.dumps(facts)
    # A value outside the closed names is not recorded.
    odd = _RunEnded()
    odd.provider_run_error = {"status": "a status with spaces and text", "incomplete_reason": 7}
    odd.provider_run_read = "something else"
    facts = results.describe_web_search_exception(odd)
    assert facts["provider_run_status"] is None and facts["provider_incomplete_reason"] is None
    assert facts["provider_run_read"] is None
    # The provider's rate limit is a rate limit, and a transient one.
    failure = adapters._web_search_failure({"success": False, "status": "unexpected_error", "provider_code": "rate_limit_exceeded"})
    assert failure["code"] == "provider_rate_limited"

    # The search run record keeps the new facts; the Foundry runtime says whether a run was read.
    with open(os.path.join(str(APP_ROOT), "route_backend_chats.py"), encoding="utf-8") as handle:
        chats = handle.read()
    record = chats[chats.index("    def record_web_search_run("):]
    record = record[:record.index('\n    enable_web_search = settings.get("enable_web_search")')]
    for name in ("provider_run_status", "provider_incomplete_reason", "provider_run_read", "cause_types"):
        assert name in record
    foundry = importlib.import_module("foundry_agent_runtime")
    assert foundry.RUN_READ_STATES == frozenset({"run", "no_run", "not_started", "unknown"})


GATHER_ANSWER_INSTRUCTION = "Combine the facts with what the web says."


def _web_plan(harness):
    harness.settings.update({"enable_web_search": True})
    facts = compose_step("facts")
    facts["arguments"] = {"instruction": "State the facts.", "knowledge_basis": "general_knowledge"}
    look = {
        "step_id": "look", "capability_id": "web_search",
        "arguments": {"query": "The approved external question."},
    }
    answer = compose_step("answer", inputs={
        "facts": {"binding": input_binding("facts"), "allow_partial": False},
        "web": {"binding": input_binding("look", "prepared"), "allow_partial": False},
    })
    answer["arguments"] = {"instruction": GATHER_ANSWER_INSTRUCTION, "knowledge_basis": "sources"}
    return harness.create([facts, look, answer])


def test_a_web_search_that_stayed_unavailable_is_left_out_of_the_answer(harness):
    schema = importlib.import_module("functions_orchestration_schema")
    checkpoints = importlib.import_module("functions_orchestration_checkpoints")
    approved = _web_plan(harness)["plan"]
    plan = schema.unavailable_gather_answer_plan(approved, retained={"facts"}, unavailable={"look"})
    assert plan is not None
    by_id = {step["step_id"]: step for step in plan["steps"]}
    original = {step["step_id"]: step for step in approved["steps"]}
    # The completed step is exactly as approved; the search is left out; the answer reads the rest.
    assert list(by_id) == ["facts", "answer"]
    assert by_id["facts"] == original["facts"]
    answer = by_id["answer"]
    assert set(answer["inputs"]) == {"facts"} and "look" not in answer.get("depends_on", [])
    assert answer["arguments"]["response_policy"] == "available_information"
    # It is told which planned step was not available, by its capability's label.
    assert answer["arguments"]["instruction"].startswith(GATHER_ANSWER_INSTRUCTION)
    assert "Search the web" in answer["arguments"]["instruction"]
    assert plan["approval"] == approved["approval"]
    # Derived from the approved plan alone, so the same attempt always gives the same plan.
    assert schema.unavailable_gather_answer_plan(approved, retained={"facts"}, unavailable={"look"}) == plan
    assert checkpoints.effective_plan(plan) != checkpoints.effective_plan(approved)
    # Not for a capability an answer may not be written without, nor for nothing left to read.
    assert schema.unavailable_gather_answer_plan(approved, retained={"facts"}, unavailable={"facts"}) is None
    assert schema.unavailable_gather_answer_plan(approved, retained={"facts"}, unavailable=set()) is None
    assert schema.unavailable_gather_answer_plan(approved, retained=set(), unavailable={"look"}) is not None
    only_web = deepcopy(approved)
    for step in only_web["steps"]:
        if step["step_id"] == "answer":
            step["inputs"].pop("facts")
            step["depends_on"] = ["look"]
    assert schema.unavailable_gather_answer_plan(only_web, retained={"facts"}, unavailable={"look"}) is None


def _failed_web_attempt(harness):
    recovery = harness.recovery
    record = _web_plan(harness)
    record.update({
        "status": "failed", "started_at": "2026-12-07T10:00:00+00:00",
        "checkpoint_version": recovery.CHECKPOINT_VERSION, "execution_binding": "binding-1",
        "execution_steps": [
            {"step_id": "facts", "capability_id": "compose", "status": "completed", "checkpoint_available": True},
            {
                "step_id": "look", "capability_id": "web_search", "status": "failed",
                "failure": {"code": "provider_failed", "message": "The web search did not respond."},
            },
            {
                "step_id": "answer", "capability_id": "compose", "status": "skipped",
                "failure": {"code": "dependency_unavailable"},
            },
        ],
    })
    return record


def test_a_failed_attempt_whose_web_search_stayed_unavailable_can_answer_without_it(harness):
    recovery = harness.recovery
    record = _failed_web_attempt(harness)
    plan = recovery._unavailable_gather_continuation_plan(record)
    assert plan is not None and [step["step_id"] for step in plan["steps"]] == ["facts", "answer"]
    # It is the plan the continuation runs, and it passes the check every successor passes.
    assert recovery._available_information_continuation_plan(record) == plan
    projection = recovery.recovery_projection(record)
    assert projection["eligible"] is True and projection["can_use_available_information"] is True
    # Never for a failure that is not a provider condition, nor for a continuation of its own kind.
    judged = deepcopy(record)
    judged["execution_steps"][1]["failure"] = {"code": "web_search_failed"}
    assert recovery._unavailable_gather_continuation_plan(judged) is None
    assert recovery._unavailable_gather_continuation_plan({**record, "available_information_continuation": True}) is None
    assert recovery._unavailable_gather_continuation_plan({**record, "status": "completed"}) is None


def _web_attempt(run_id, attempt_index, retry_of=None, code="provider_failed"):
    return {
        "id": run_id, "status": "failed", "attempt_index": attempt_index,
        **({"retry_of_run_id": retry_of} if retry_of else {}),
        "plan": {"steps": [
            {"step_id": "facts", "capability_id": "compose"},
            {"step_id": "look", "capability_id": "web_search"},
            {"step_id": "answer", "capability_id": "compose"},
        ]},
        "execution_steps": [
            {"step_id": "facts", "status": "completed"},
            {"step_id": "look", "status": "failed", "failure": {"code": code}},
            {"step_id": "answer", "status": "skipped", "failure": {"code": "dependency_unavailable"}},
        ],
    }


def test_the_server_answers_without_a_search_that_stayed_unavailable_on_two_attempts():
    progress = importlib.import_module("functions_orchestration_progress")
    settings = {progress.REACTIVE_LOOP_SETTING: True}
    retry = {
        "eligible": True, "requires_confirmation": False, "retry_step_ids": ["look", "answer"],
        "can_use_available_information": True,
    }
    first = _web_attempt("run-1", 1)
    second = _web_attempt("run-2", 2, retry_of="run-1", code="provider_rate_limited")
    # The first time the approved plan is tried again: the provider may answer now.
    decision, reason = progress.automatic_continuation(first, retry, settings)
    assert reason is None and decision["kind"] == "retry"
    # The same search unavailable again: the answer is written without it, not a third try.
    decision, reason = progress.automatic_continuation(second, retry, settings, parent=first)
    assert reason is None
    assert decision == {
        "kind": "available_information", "recovery": progress.RECOVERY_CONTINUE_AVAILABLE,
        "round": 2, "round_limit": 2,
    }
    # With no such plan, the approved one is tried again as before.
    decision, _ = progress.automatic_continuation(
        second, {**retry, "can_use_available_information": False}, settings, parent=first,
    )
    assert decision["kind"] == "retry"
    # The round limit still ends the turn.
    third = _web_attempt("run-3", 3, retry_of="run-2")
    assert progress.automatic_continuation(third, retry, settings, parent=second) == (None, progress.OUTCOME_ROUND_LIMIT)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
