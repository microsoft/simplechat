#!/usr/bin/env python3
# test_orchestration_workflow_run_answer_facts.py
"""
Functional test for what a chat plan's answer and planner are told about saved workflow runs.
Version: 1.0.313
Implemented in: 1.0.313

This test ensures that:
- what the answer is told follows the run the step started, not the step's status: a waited run
  that failed, was cancelled or was left running was started, a start nobody can confirm is said to
  be unconfirmed, and only a step that reads the run is told its result is in this answer;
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
    planning,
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
from test_orchestration_workflow_run_adapter import (  # noqa: F401,E402
    AzureError,
    _harness,
    _run_to_end,
    _signed_in,
    world,
    wr,
)
from test_orchestration_workflow_run_wait_execution import (  # noqa: F401,E402
    DEADLINE,
    STEP_ID,
    WORKFLOW_NAME,
    _waiting,
    env,
)
from test_support.orchestration_harness_execution import compose_step, input_binding  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402


def _require(condition, message):
    if not condition:
        raise AssertionError(message)


def test_version_is_at_least_the_implementation():
    assert_app_version_at_least("1.0.313")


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
    skipped = runs.workflow_run_answer_fact(_step(_handle(planning, "Weekly digest")), "skipped", {}, planning)
    _require(skipped["started"] is False and skipped["not_started"], f"Unexpected fact {skipped!r}.")


# ---------------------------------------------------------------------------
# Results of the real resume path
# ---------------------------------------------------------------------------

def _run_that(env, ending):
    """The result ``resume_workflow_run_wait`` gives a waiting step for one way its wait ends."""
    _waiting(env)
    if ending == "storage error":
        def unavailable(**_kwargs):
            raise AzureError("private storage detail")

        env.advance(seconds=60)
        env.finish()
        env.service.persist_task_result = unavailable
        return env.resume()
    if ending == "stopped":
        return env.resume(cancel=lambda: True)
    if ending == "timeout":
        env.at(DEADLINE)
    elif ending != "still running":
        env.advance(seconds=60)
        env.finish(ending)
    return env.resume()


@pytest.mark.parametrize("ending, status, started, result", [
    ("completed", "completed", True, "in_this_answer"),
    ("failed", "failed", True, "run_failed"),
    ("invalid", "failed", True, "run_failed"),
    ("incomplete", "failed", True, "run_failed"),
    ("cancelled", "failed", True, "run_cancelled"),
    ("skipped", "failed", True, "run_cancelled"),
    ("timeout", "completed", True, "posted_to_this_chat_when_it_finishes"),
    ("stopped", "cancelled", True, "posted_to_this_chat_when_it_finishes"),
    ("still running", "waiting", True, "not_given_to_this_step"),
    ("storage error", "failed", None, "unknown"),
])
def test_the_fact_follows_the_run_the_resume_path_reports(env, runs, ending, status, started, result):
    ended = _run_that(env, ending)
    _require(ended["status"] == status, f"Unexpected resume result {ended!r}.")
    fact = runs.workflow_run_answer_fact(_step("wf-1", STEP_ID), ended["status"], ended, env.context.workflow_planning)
    _require(fact["started"] is started and fact["result"] == result, f"Unexpected fact {fact!r}.")
    _require("not_started" not in fact, f"A run that started is never said not to have: {fact!r}.")
    _require(bool(fact.get("not_confirmed")) is (started is None), f"Unexpected fact {fact!r}.")


def test_a_completed_step_that_cannot_be_described_again_is_not_confirmed(env, runs, monkeypatch):
    ended = _run_that(env, "completed")
    ended.pop("workflow_run")

    def unreadable(context):
        raise AzureError("private storage detail")

    monkeypatch.setattr(runs, "require_result_service", unreadable)
    _require(runs.rebuild_workflow_run(_step("wf-1", STEP_ID), env.context, user_id="user-1", task=None) is None,
             "An unreadable result cannot describe its run.")
    fact = runs.workflow_run_answer_fact(_step("wf-1", STEP_ID), ended["status"], ended, env.context.workflow_planning)
    _require(fact["started"] is None and fact["result"] == "unknown" and "not_started" not in fact,
             f"Unexpected fact {fact!r}.")


# ---------------------------------------------------------------------------
# Through a plan's execution
# ---------------------------------------------------------------------------

def _answer_facts(harness):
    """The ``started_workflows`` each answer the plan wrote was given, from what the model was sent."""
    given = []
    for call in harness.model_calls:
        for message in call["messages"]:
            if message["role"] == "user" and message["content"].startswith("{"):
                payload = json.loads(message["content"])
                if "instruction" in payload:
                    given.append(payload.get("started_workflows"))
    return given


@pytest.mark.parametrize("ending, result, line", [
    ("failed", "run_failed", f"`{WORKFLOW_NAME}` failed, so its results couldn't be used."),
    ("cancelled", "run_cancelled", f"`{WORKFLOW_NAME}` was cancelled before it finished"),
])
def test_an_answer_that_does_not_read_a_failed_run_is_told_it_ran(
    env, world, wr, planning, monkeypatch, ending, result, line,
):
    ended = _run_that(env, ending)
    monkeypatch.setattr(wr, "adapter_workflow_run", lambda *args, **kwargs: deepcopy(ended))
    harness = _harness(monkeypatch, planning, [_run(_handle(planning, "Weekly digest")), compose_step("answer")],
                       ["Your priorities."])
    _run_to_end(harness, _signed_in(harness.prepare()))

    facts = _answer_facts(harness)
    _require(len(facts) == 1 and len(facts[0]) == 1, f"The answer should get one fact, got {facts!r}.")
    _require(facts[0][0]["started"] is True and facts[0][0]["result"] == result, f"Unexpected fact {facts!r}.")
    # The step's record keeps the run, so the reply's note and the run's link say the same.
    record = harness.steps.read_item("run-1:run_digest", "run-1")
    _require(record["status"] == "failed" and record["workflow_run"] == ended["workflow_run"],
             f"The failed step should keep its run, got {record!r}.")
    note = wr.workflow_run_note(harness.read()["plan"], [record], composed=True)
    _require(line in note, f"Unexpected note {note!r}.")


def test_a_start_that_was_never_confirmed_is_not_said_to_have_failed(world, wr, planning, monkeypatch):
    def lost_reply():
        raise AzureError("private storage detail")

    # The run is queued, but the step never hears back.
    world.after_queue = lost_reply
    harness = _harness(monkeypatch, planning, [_run(_handle(planning, "Weekly digest")), compose_step("answer")],
                       ["Your priorities."])
    _run_to_end(harness, _signed_in(harness.prepare()))
    facts = _answer_facts(harness)
    _require(len(world.runs.items) == 1, "The run was started.")
    _require(len(facts) == 1 and facts[0][0]["started"] is None and "not_started" not in facts[0][0],
             f"Unexpected facts {facts!r}.")


def test_a_start_refused_for_want_of_a_session_is_said_not_to_have_started(world, wr, planning, monkeypatch):
    harness = _harness(monkeypatch, planning, [_run(_handle(planning, "Weekly digest")), compose_step("answer")],
                       ["Your priorities."])
    _run_to_end(harness, harness.prepare())
    facts = _answer_facts(harness)
    _require(world.queued == [] and len(facts) == 1, f"Nothing should start, got {facts!r}.")
    _require(facts[0][0]["started"] is False and facts[0][0]["not_started"], f"Unexpected facts {facts!r}.")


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

    reader = compose_step("answer", inputs={"digest": {"binding": input_binding("run_it", "run")}})
    Context.plan_steps, Context.task_results = [reader], {"run_it": object()}
    given = composition._started_workflows(reader, Context())
    _require(given == [fact], f"Unexpected facts {given!r}.")
    given[0]["workflow"] = "changed"
    _require(fact["workflow"] == "Weekly digest", "The answer gets a copy of each fact.")
    _require(composition._started_workflows({"capability_id": "render_file"}, Context()) == [],
             "Only an answer step is given the facts.")
    _require(composition._started_workflows({"capability_id": "compose"}, object()) == [],
             "A context without run facts gives none.")
    policy = composition.STARTED_WORKFLOWS_POLICY
    for code in ("in_this_answer", "posted_to_this_chat", "posted_to_this_chat_when_it_finishes",
                 "on_its_run_page_in_workflows", "run_failed", "run_cancelled", "not_given_to_this_step",
                 "unknown"):
        _require(f'"{code}"' in policy, f"The policy should explain {code!r}.")


def test_only_a_step_given_the_run_is_told_its_result_is_in_this_answer(modules):
    composition = importlib.import_module("functions_orchestration_composition")
    reader = compose_step("reader", inputs={"digest": {"binding": input_binding("run_it", "run")}})
    after = compose_step("after", inputs={"notes": {"binding": input_binding("reader"), "optional": True}})
    aside = {**compose_step("aside"), "depends_on": ["run_it"]}

    class Context:
        plan_steps = [reader, after, aside]
        task_results = {"run_it": object(), "reader": object()}
        workflow_run_outcomes = {"run_it": {"workflow": "Weekly digest", "started": True, "result": "in_this_answer"}}

    def told(step, context):
        return composition._started_workflows(step, context)[0]["result"]

    context = Context()
    _require(told(reader, context) == "in_this_answer", "The step that reads the run has its result.")
    _require(told(after, context) == "in_this_answer", "So does a step given an answer written from it.")
    _require(told(aside, context) == "not_given_to_this_step", "A step with no such input does not.")
    context.task_results = {"run_it": object()}
    _require(told(after, context) == "not_given_to_this_step", "An optional input that is missing gives nothing.")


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
