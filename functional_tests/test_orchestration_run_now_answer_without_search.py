#!/usr/bin/env python3
# test_orchestration_run_now_answer_without_search.py
"""
Functional test for a "run it now" answer whose only search stayed unavailable (run 26, WF-09).
Version: 1.0.328
Implemented in: 1.0.328

This test ensures that:
- a plan that started a saved workflow still answers when the web search its answer read failed on
  every attempt: the search is left out, the answer step is kept, and it is told the search was
  not available;
- that answer is given ``started_workflows`` on the later attempt, the workflow is not started a
  second time, and the turn completes;
- a search the provider refused to run is left out the same way in such a plan;
- without a completed ``workflow_run`` step nothing changes: an answer left with nothing to read
  has no such plan, and a refused search is left to the planner.

The plan has the shape of the run 26 plan; its names, query and instructions are made up.
"""

import importlib
import json
import os
import sys
from copy import copy, deepcopy

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_harness_routes import modules  # noqa: F401,E402
from test_orchestration_workflow_run_adapter import (  # noqa: F401,E402
    CONVERSATION,
    _harness,
    _run_to_end,
    _signed_in,
    world,
    wr,
)
from test_orchestration_workflow_run_capability import _handle, _run, planning  # noqa: F401,E402
from test_orchestration_workflow_run_planning_context import OWNER, RUN_SETTINGS, wf  # noqa: F401,E402
from test_support.orchestration_harness_execution import compose_step, input_binding  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402


REPLY = "The saved workflow was started. The web search was not available."
INSTRUCTION = "Report the update from the pages found."
UNAVAILABLE = "provider_failed"
REFUSED = "provider_request_refused"


def _require(condition, message):
    if not condition:
        raise AssertionError(message)


def test_version_is_at_least_the_implementation():
    assert_app_version_at_least("1.0.328")


def _failure(code):
    """The failure the provider-condition policy gives a search, as the search step records it."""
    conditions = importlib.import_module("functions_provider_conditions")
    failure = conditions.provider_condition({"provider_code": "invalid_prompt"} if code == REFUSED else {})
    _require(failure["code"] == code, f"Unexpected failure {failure!r}.")
    return failure


def _search():
    return {
        "step_id": "search_pages", "capability_id": "web_search",
        "arguments": {"query": "The approved external question."},
    }


def _answer():
    answer = compose_step("answer", inputs={
        "pages": {"binding": input_binding("search_pages", "prepared"), "allow_partial": False},
    })
    answer["arguments"] = {"instruction": INSTRUCTION, "knowledge_basis": "sources"}
    return answer


@pytest.fixture
def run_now(world, wr, planning, monkeypatch):
    """The plan of the finding: start the workflow, search the web, answer from the search."""
    # The harness offers web search only when the setting is on.
    monkeypatch.setitem(RUN_SETTINGS, "enable_web_search", True)

    def build():
        return _harness(
            monkeypatch, planning, [_run(_handle(planning, "Weekly digest")), _search(), _answer()], [],
        )

    return build


def _failed_attempt(harness, *, code=UNAVAILABLE, run_status="completed"):
    record = harness.read()
    record.update({
        "status": "failed", "started_at": "2026-12-18T10:00:00+00:00",
        "checkpoint_version": harness.recovery.CHECKPOINT_VERSION, "execution_binding": "binding-1",
        "execution_steps": [
            {"step_id": "run_digest", "capability_id": "workflow_run", "status": run_status,
             "checkpoint_available": run_status == "completed"},
            {"step_id": "search_pages", "capability_id": "web_search", "status": "failed",
             "failure": _failure(code)},
            {"step_id": "answer", "capability_id": "compose", "status": "skipped",
             "failure": {"code": "dependency_unavailable"}},
        ],
    })
    return record


@pytest.mark.parametrize("code", [UNAVAILABLE, REFUSED])
def test_the_answer_is_kept_when_the_plan_started_a_workflow(run_now, code):
    harness = run_now()
    record = _failed_attempt(harness, code=code)
    plan = harness.recovery._unavailable_gather_continuation_plan(record)
    _require(plan is not None, "The attempt should have a plan that answers without the search.")
    steps = {step["step_id"]: step for step in plan["steps"]}
    _require(list(steps) == ["run_digest", "answer"], f"Unexpected steps {list(steps)}.")
    approved = {step["step_id"]: step for step in record["plan"]["steps"]}
    _require(steps["run_digest"] == approved["run_digest"], "The completed step must not change.")
    answer = steps["answer"]
    _require(not answer.get("inputs") and not answer.get("depends_on"), f"Unexpected bindings {answer!r}.")
    instruction = answer["arguments"]["instruction"]
    _require(instruction.startswith(INSTRUCTION) and "Search the web" in instruction,
             f"The answer should be told what was not available, got {instruction!r}.")
    _require(harness.recovery.recovery_projection(record).get("can_use_available_information") is True,
             "The attempt should offer that plan.")


def test_the_server_answers_by_itself_after_the_search_stayed_unavailable(run_now):
    progress = importlib.import_module("functions_orchestration_progress")
    harness = run_now()
    settings = {progress.REACTIVE_LOOP_SETTING: True}

    def decide(record, parent=None):
        return progress.automatic_continuation(
            record, harness.recovery.recovery_projection(record), settings, parent=parent,
        )

    # A refused search is refused again, so the answer follows the first attempt.
    decision, reason = decide(_failed_attempt(harness, code=REFUSED))
    _require(reason is None and decision["kind"] == "available_information", f"Unexpected {decision!r}, {reason!r}.")
    # An unavailable one is tried once more first.
    first = _failed_attempt(harness)
    decision, reason = decide(first)
    _require(reason is None and decision["kind"] == "retry", f"Unexpected {decision!r}, {reason!r}.")
    second = {**_failed_attempt(harness), "id": "run-2", "run_id": "run-2", "attempt_index": 2,
              "retry_of_run_id": first["id"]}
    decision, reason = decide(second, parent=first)
    _require(reason is None and decision["kind"] == "available_information", f"Unexpected {decision!r}, {reason!r}.")


def test_without_a_completed_start_nothing_changes(run_now):
    harness = run_now()
    record = _failed_attempt(harness, run_status="failed")
    _require(harness.recovery._unavailable_gather_continuation_plan(record) is None,
             "A start that did not complete gives the answer nothing to say.")
    # The same plan with no workflow in it.
    record = _failed_attempt(harness)
    record["plan"] = deepcopy(record["plan"])
    record["plan"]["steps"] = [step for step in record["plan"]["steps"] if step["step_id"] != "run_digest"]
    record["execution_steps"] = record["execution_steps"][1:]
    _require(harness.recovery._unavailable_gather_continuation_plan(record) is None,
             "An answer with nothing left to read has no such plan.")


def _instructed(harness):
    """The payload of each answer the plan wrote, from what the model was sent."""
    return [
        payload for call in harness.model_calls for message in call["messages"]
        if message["role"] == "user" and message["content"].startswith("{")
        for payload in [json.loads(message["content"])] if "instruction" in payload
    ]


@pytest.mark.parametrize("code", [UNAVAILABLE, REFUSED])
def test_run_it_now_answers_after_its_search_stayed_unavailable(run_now, world, monkeypatch, code):
    executor = importlib.import_module("functions_orchestration_executor")
    schema = importlib.import_module("functions_orchestration_schema")
    real = executor._dependency_adapter

    def failed_search(*args, **kwargs):
        failure = _failure(code)
        return schema.build_step_result(status="failed", summary=failure["message"], error=failure["message"],
                                        failure=failure)

    monkeypatch.setattr(
        executor, "_dependency_adapter",
        lambda capability_id: failed_search if capability_id == "web_search" else real(capability_id),
    )
    harness = run_now()
    execution = _signed_in(harness.prepare())
    execution.execute()
    parent = harness.read()
    statuses = {step["step_id"]: step["status"] for step in parent["execution_steps"]}
    _require(parent["status"] == "failed" and statuses == {
        "run_digest": "completed", "search_pages": "failed", "answer": "skipped",
    }, f"Unexpected first attempt {parent['status']} {statuses}.")
    _require(len(world.queued) == 1, "The workflow should have started once.")

    def authorize():
        return harness.bootstrap.read_owned_conversation(OWNER, CONVERSATION)

    probe = copy(execution.context)
    probe.result_service = harness.services().results
    child = harness.recovery.prepare_retry(
        "run-1", OWNER, {
            "conversation_id": CONVERSATION, "submission_id": "answer-without-the-search",
            "expected_version": parent["recovery_version"], "use_available_information": True,
        }, authorize=authorize, message_container=harness.messages,
        validate=lambda record: harness.recovery.validate_resume(
            record, probe, harness.settings, authorize, source_run_id=record["id"],
        ),
    )
    _require(child["retry_reused_step_ids"] == ["run_digest"], f"Unexpected reuse {child['retry_reused_step_ids']}.")
    services = harness.services()
    claimed = harness.revisions.claim_plan_run(
        child["id"], OWNER, CONVERSATION, expected_version=child["edit_version"],
        result_alias_resolver=lambda current: harness.service_bindings.admitted_result_aliases(
            current, services.results,
        ),
    )
    lease = harness.recovery.ExecutionLease(claimed, authorize, message_container=harness.messages)
    harness.replies = [REPLY]
    _signed_in(harness.execution.prepare_harness_execution(
        claimed, settings=harness.settings, lease=lease,
    )).execute()
    saved = harness.recovery._owned(child["id"], OWNER, CONVERSATION, authorize)
    _require(saved["status"] == "completed", f"The turn should complete, got {saved.get('failure')!r}.")
    _require(saved["message"].startswith(REPLY), f"Unexpected reply {saved['message']!r}.")
    _require(len(world.queued) == 1, "The workflow must not start again.")
    payloads = _instructed(harness)
    _require(len(payloads) == 1, f"One answer should be written, got {len(payloads)}.")
    facts = payloads[0].get("started_workflows")
    _require(facts and facts[0]["workflow"] == "Weekly digest" and facts[0]["started"] is True,
             f"The answer should be told about the run, got {facts!r}.")
    _require("Search the web" in payloads[0]["instruction"], "The answer should be told the search was not available.")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
