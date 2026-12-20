#!/usr/bin/env python3
# test_orchestration_workflow_run_answer_facts.py
"""
Functional test for what a chat plan's answer and planner are told about saved workflow runs.
Version: 1.0.306
Implemented in: 1.0.306

This test ensures that:
- every answer step of a plan that starts a saved workflow is given ``started_workflows``: the
  workflow is saved, whether it is on, its schedule, whether it started and where its result is,
  so an answer cannot say the workflow is only proposed, not yet created, or that its result is
  missing (run 26: WF-02, WF-05, WF-06, WF-10);
- a plan runs its workflow_run steps before any answer step, so the facts exist by then;
- the planner's catalog marks a workflow a proposal in this conversation saved, and is told what
  "run it now" means only when such an entry exists (run 26: WF-07, where "Run it now" right after
  saving was answered by an agent call and the saved workflow never ran);
- the planner is told that a plan starting a saved workflow never also does that workflow's work
  (run 26: WF-02 and WF-05 redid the work inline).
"""

import importlib
import json
import os
import sys
from copy import deepcopy

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_harness_routes import modules  # noqa: F401,E402
from test_orchestration_workflow_run_capability import (  # noqa: F401,E402
    RUN_ONLY,
    _handle,
    _plan_request,
    _raw_plan,
    _record,
    _run,
    planner,
    runs,
    schema,
)
from test_orchestration_workflow_run_planning_context import (  # noqa: F401,E402
    DIGEST_ID,
    PRIVATE,
    RUN_SETTINGS,
    _build,
    _workflows,
    wf,
)
from test_support.versioning import assert_app_version_at_least  # noqa: E402


def _require(condition, message):
    if not condition:
        raise AssertionError(message)


def test_version_is_at_least_the_implementation():
    assert_app_version_at_least("1.0.306")


# ---------------------------------------------------------------------------
# What the answer is told about each run step
# ---------------------------------------------------------------------------

def _planning(wf):
    return _build(wf, [], RUN_SETTINGS)


def _step(handle, step_id="run_it"):
    return {"step_id": step_id, "capability_id": "workflow_run", "arguments": {"workflow": handle}}


def _sidecar(status="queued", **extra):
    return {"workflow_run": {"name": "Weekly digest", "status": status, **extra}}


def test_a_started_run_without_a_wait_posts_its_result_later(wf, runs):
    planning = _planning(wf)
    handle = _handle(planning, "Weekly digest")
    fact = runs.workflow_run_answer_fact(
        _step(handle), "completed", _sidecar(chat_delivery=True), planning,
    )
    _require(fact == {
        "workflow": "Weekly digest", "saved": True, "enabled": False,
        "schedule": fact.get("schedule"), "started": True,
        "result": runs.WORKFLOW_RUN_RESULT_POSTED_LATER,
    }, f"Unexpected fact {fact!r}.")
    _require(isinstance(fact["schedule"], str) and fact["schedule"], "The schedule should be stated.")


def test_a_started_run_without_chat_delivery_is_on_its_run_page(wf, runs):
    planning = _planning(wf)
    fact = runs.workflow_run_answer_fact(
        _step(_handle(planning, "Weekly digest")), "completed", _sidecar(status="running"), planning,
    )
    _require(fact["result"] == runs.WORKFLOW_RUN_RESULT_RUN_PAGE, f"Unexpected result {fact['result']!r}.")


@pytest.mark.parametrize("wait, expected", [
    ({"outcome": "consumed", "run_status": "completed"}, "in_this_answer"),
    ({"outcome": "consumed", "run_status": "failed"}, "run_failed"),
    ({"outcome": "consumed", "run_status": "cancelled"}, "run_cancelled"),
    ({"outcome": "posted", "posts_to_chat": True}, "posted_to_this_chat"),
    ({"outcome": "timeout", "posts_to_chat": True}, "posted_to_this_chat_when_it_finishes"),
    ({"outcome": "ended", "posts_to_chat": False}, "on_its_run_page_in_workflows"),
])
def test_a_waited_run_says_where_its_result_is(wf, runs, wait, expected):
    planning = _planning(wf)
    fact = runs.workflow_run_answer_fact(
        _step(_handle(planning, "Weekly digest")), "completed", _sidecar(wait=wait, chat_delivery=True), planning,
    )
    _require(fact["started"] is True and fact["result"] == expected, f"Unexpected fact {fact!r}.")


def test_a_run_that_did_not_start_says_why(wf, runs):
    planning = _planning(wf)
    fact = runs.workflow_run_answer_fact(
        _step(_handle(planning, "Weekly digest")), "completed",
        _sidecar(status="unavailable", reason="workflow_run_paused"), planning,
    )
    _require(fact["started"] is False and fact["result"] == "none", f"Unexpected fact {fact!r}.")
    _require(isinstance(fact["not_started"], str) and fact["not_started"], "The reason should be stated.")
    failed = runs.workflow_run_answer_fact(_step(_handle(planning, "Weekly digest")), "failed", {}, planning)
    _require(failed["started"] is False and failed["not_started"], f"Unexpected fact {failed!r}.")


def test_the_fact_names_no_id_or_handle(wf, runs):
    planning = _planning(wf)
    handle = _handle(planning, "Weekly digest")
    fact = runs.workflow_run_answer_fact(
        _step(handle), "completed", _sidecar(run_id="run-123", workflow_id=DIGEST_ID, chat_delivery=True), planning,
    )
    text = json.dumps(fact)
    _require(handle not in text and DIGEST_ID not in text and "run-123" not in text, f"Leaked an id: {text}")


def test_other_steps_have_no_fact(runs):
    _require(runs.workflow_run_answer_fact({"capability_id": "compose"}, "completed", {}, {}) is None,
             "Only a workflow_run step has a fact.")


def test_run_steps_run_before_answer_steps(schema):
    steps = [
        {"step_id": "gather", "capability_id": "agent_invoke"},
        {"step_id": "answer", "capability_id": "compose"},
        {"step_id": "run_it", "capability_id": "workflow_run"},
        {"step_id": "propose", "capability_id": "workflow_propose"},
    ]
    ordered = [step["step_id"] for step in schema._workflow_proposals_first(deepcopy(steps))]
    _require(ordered == ["propose", "run_it", "gather", "answer"], f"Unexpected order {ordered!r}.")


def test_only_compose_steps_are_given_the_facts(modules):
    composition = importlib.import_module("functions_orchestration_composition")
    fact = {"workflow": "Weekly digest", "saved": True, "started": True, "result": "in_this_answer"}

    class Context:
        workflow_run_outcomes = {"run_it": fact}

    given = composition._started_workflows({"capability_id": "compose"}, Context())
    _require(given == [fact], f"Unexpected facts {given!r}.")
    given[0]["workflow"] = "changed"
    _require(fact["workflow"] == "Weekly digest", "The answer gets a copy of each fact.")
    _require(composition._started_workflows({"capability_id": "render_file"}, Context()) == [],
             "Only an answer step is given the facts.")
    _require(composition._started_workflows({"capability_id": "compose"}, object()) == [],
             "A context without run facts gives none.")
    policy = composition.STARTED_WORKFLOWS_POLICY
    for code in ("in_this_answer", "posted_to_this_chat", "posted_to_this_chat_when_it_finishes",
                 "on_its_run_page_in_workflows", "run_failed", "run_cancelled"):
        _require(f'"{code}"' in policy, f"The policy should explain {code!r}.")


def test_the_executor_records_a_fact_for_each_ended_run_step(modules):
    executor = importlib.import_module("functions_orchestration_executor")
    with open(executor.__file__, encoding="utf-8") as handle:
        source = handle.read()
    _require("context.workflow_run_outcomes[step_id] = fact" in source,
             "The executor should record each run step's fact.")
    _require("context.workflow_run_outcomes = {}" in source, "Each execution should start with no facts.")


# ---------------------------------------------------------------------------
# What the planner is told
# ---------------------------------------------------------------------------

def _saved_here_reader(conversation_id):
    def read(user_id=None):
        rows = _workflows(user_id)
        for row in rows:
            if row["id"] == DIGEST_ID:
                row["origin_conversation_id"] = conversation_id
        return rows
    return read


def test_the_catalog_marks_only_a_workflow_saved_in_this_conversation(wf):
    planning = _build(wf, [], RUN_SETTINGS, workflows=_saved_here_reader(PRIVATE["id"]))
    marked = [entry["name"] for entry in planning["catalog"]["workflows"] if entry.get("saved_in_this_conversation")]
    _require(marked == ["Weekly digest"], f"Unexpected marks {marked!r}.")

    elsewhere = _build(wf, [], RUN_SETTINGS, workflows=_saved_here_reader("another-conversation"))
    _require(not any("saved_in_this_conversation" in entry for entry in elsewhere["catalog"]["workflows"]),
             "A workflow saved from another conversation is not marked.")
    plain = _build(wf, [], RUN_SETTINGS)
    _require(not any("saved_in_this_conversation" in entry for entry in plain["catalog"]["workflows"]),
             "Without an origin nothing is marked, so the catalog is unchanged.")
    _require(PRIVATE["id"] not in json.dumps(planning["catalog"]), "The catalog never shows the conversation id.")


def test_a_workflow_saved_here_ranks_before_other_unnamed_ones(wf):
    planning = _build(
        wf, [], RUN_SETTINGS, request_text="Run it now.", workflows=_saved_here_reader(PRIVATE["id"]),
    )
    _require(planning["catalog"]["workflows"][0]["name"] == "Weekly digest",
             "The workflow saved here should come first when the request names none.")


def test_the_planner_is_told_what_run_it_now_means_only_when_a_workflow_was_saved_here(monkeypatch, wf, planner):
    saved_here = planner.WORKFLOW_RUN_SAVED_HERE_INSTRUCTIONS
    planning = _build(wf, [], RUN_SETTINGS, workflows=_saved_here_reader(PRIVATE["id"]))
    handle = _handle(planning, "Weekly digest")
    record = _record()
    kind, _plan = _plan_request(monkeypatch, planning, [_raw_plan([_run(handle)], final=None)], record, settings=RUN_ONLY)
    _require(kind == "plan", f"Expected a plan, got {kind!r}.")
    system = record.calls[0][0]["content"]
    _require(saved_here in system, "The saved-here instructions should be offered.")
    _require("never also does that workflow's own work" in system,
             "The planner should be told not to redo a started workflow's work.")

    plain = _build(wf, [], RUN_SETTINGS)
    record = _record()
    _plan_request(monkeypatch, plain, [_raw_plan([_run(_handle(plain, "Weekly digest"))], final=None)], record, settings=RUN_ONLY)
    _require(saved_here not in record.calls[0][0]["content"],
             "Without a workflow saved here the prompt has no saved-here instructions.")


def test_projection_saved_here(planner):
    _require(planner.projection_saved_here({"catalog": {"workflows": [{"saved_in_this_conversation": True}]}}) is True,
             "A marked entry is found.")
    for projection in (None, {}, {"catalog": {"workflows": [{"name": "x"}]}},
                       {"catalog": {"workflows": [{"saved_in_this_conversation": "true"}]}}):
        _require(planner.projection_saved_here(projection) is False, f"Nothing marked in {projection!r}.")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
