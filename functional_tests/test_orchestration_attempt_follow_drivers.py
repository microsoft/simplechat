#!/usr/bin/env python3
# test_orchestration_attempt_follow_drivers.py
"""
Functional test for one follower of a failed attempt, whoever runs the attempt.
Version: 1.0.426
Implemented in: 1.0.426

This test ensures that a chat run ended by the scheduler or by a workflow's task is followed as
one a signed-in request ended: a failed attempt by its next one, and an answer that states a gap
by the planner's decision. It ensures that each driver starts only an attempt it holds enough to
run, that a workflow's attempts run under the workflow's own principal on whatever thread they
run, that the task returns the last attempt's outcome, and that ``retry_count`` is a new run with
a new plan. The saved plans are real runs' plans, with every id, name and question replaced.
"""

import importlib
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "application" / "single_app"))

# Application imports follow the worktree module path setup.
from functions_orchestration_waits import (
    HOLDS_NOTHING, HOLDS_SESSION, HOLDS_WORKFLOW_PRINCIPAL, NEEDS_NOTHING, NEEDS_PERSON_SESSION, NEEDS_ROLES,
    can_continue,
)
from functions_workflow_chat_execution import (
    WorkflowChatExecutionError, child_execution_id, execute_workflow_chat_task, workflow_chat_identity,
)
from test_orchestration_harness_execution import harness, initialized_application  # noqa: F401 (fixtures)
from test_support.orchestration_harness_execution import compose_step, input_binding, native_step
from test_workflow_chat_execution import CONFIGURATION, WORKFLOW, ChildRuntime

ON = {
    "enable_chat_orchestration_reactive_loop": True, "enable_chat_orchestration_plan_revision": True,
    "enable_chat_orchestration_gather_again": True, "enable_chat_orchestration_completeness_check": True,
}
ANY_TASK = {"version": 1, "mode": "orchestration", "required_capabilities": [], "visual_requirements": []}
CONVERSATION = "conversation-1"

# Run 27: a scheduled task that searches a site for new notices. Its search returned nothing, its
# answer said so, and the check recorded ``not_followed``.
SAVED_SEARCH_TASK = {"steps": [
    {"step_id": "search_updates", "capability_id": "web_search", "role": "gather", "enabled": True, "depends_on": []},
    {"step_id": "write_alert", "capability_id": "compose", "role": "reason", "enabled": True,
     "depends_on": ["search_updates"]},
]}
# Run 27: a "run it now" turn, which also recorded ``not_followed``.
SAVED_RUN_NOW = {"steps": [
    {"step_id": "run_workflow", "capability_id": "workflow_run", "role": "gather", "enabled": True, "depends_on": []},
    {"step_id": "present_findings", "capability_id": "compose", "role": "reason", "enabled": True,
     "depends_on": ["run_workflow"]},
]}
# Run 27's stuck workflow, its agent step complete, with an action step in place of its last one.
ACTION_LEFT = {"steps": [
    {"step_id": "read", "capability_id": "tabular_analyze", "role": "reason", "enabled": True},
    {"step_id": "ask", "capability_id": "agent_invoke", "role": "gather", "enabled": True},
    {"step_id": "act", "capability_id": "action_invoke", "role": "gather", "enabled": True},
]}


@pytest.fixture
def follow(harness):  # noqa: F811
    return importlib.import_module("functions_orchestration_attempt_follow")


@pytest.fixture
def workflow_harness(harness, follow, monkeypatch):  # noqa: F811
    """The real runtime of a workflow's task, on the harness's storage and scripted model."""
    harness.conversations.upsert_item({
        **harness.conversation, "workflow_id": "workflow-1", "chat_type": "workflow",
    })
    harness.settings.update({**ON, "allow_user_workflows": True, "chat_orchestration_max_recovery_rounds": 1})
    inputs = importlib.import_module("functions_orchestration_attempt_inputs")
    for module in (follow, inputs):
        for name, container in (
            ("cosmos_messages_container", harness.messages), ("cosmos_conversations_container", harness.conversations),
            ("cosmos_orchestration_runs_container", harness.runs),
        ):
            if hasattr(module, name):
                monkeypatch.setattr(module, name, container)
        monkeypatch.setattr(module, "get_settings", lambda: pytest.fail("A workflow's settings are its task's own."))
    return harness


def plan_reply(*steps, final="prepare"):
    return json.dumps({"steps": list(steps) or [compose_step()], "final_response": input_binding(final)})


def run_task(harness, *, task_try=1, run_id="parent-run", configuration=ANY_TASK, **kwargs):  # noqa: F811
    return execute_workflow_chat_task(
        {**WORKFLOW, "task_prompt": "Write the scheduled outcome.", "_task_try": task_try}, harness.settings,
        conversation_id=CONVERSATION, run_id=run_id, configuration=configuration, check_cancelled=lambda: None,
        **kwargs,
    )


def attempts(harness, first_id):  # noqa: F811
    found, run_id = [], first_id
    while run_id:
        found.append(harness.run_store.get_orchestration_run(run_id, "owner", CONVERSATION, strict=True))
        run_id = found[-1].get("latest_attempt_run_id")
    return found


UNREADABLE_CHECK = ["Not a report"] * 2  # The check's call and its one repair: the check is unavailable.


# --- what a driver has to hold ---------------------------------------------------------------------


@pytest.mark.parametrize("plan, run_step_ids, needed", [
    (SAVED_SEARCH_TASK, None, NEEDS_ROLES),
    # The search is complete and is not run again: its kept result is still opened by role.
    (SAVED_SEARCH_TASK, {"write_alert"}, NEEDS_ROLES),
    (ACTION_LEFT, None, NEEDS_PERSON_SESSION),
    (ACTION_LEFT, {"act"}, NEEDS_PERSON_SESSION),
    (ACTION_LEFT, {"ask"}, NEEDS_ROLES),
    (SAVED_RUN_NOW, None, NEEDS_NOTHING),
    ({"steps": [{"step_id": "act", "capability_id": "action_invoke", "enabled": False}]}, None, NEEDS_NOTHING),
])
def test_what_an_attempt_needs_is_read_from_its_plan(follow, plan, run_step_ids, needed):
    assert follow.attempt_needs(plan, {}, run_step_ids=run_step_ids) == needed


def test_a_deployment_that_asks_for_a_role_is_never_followed_without_one(follow):
    need = follow.attempt_needs(SAVED_RUN_NOW, {"require_member_of_orchestration_user": True})
    assert need == NEEDS_ROLES and not can_continue(HOLDS_NOTHING, need)


@pytest.mark.parametrize("holder, plan, before, after", [
    # The scheduled search task: its planner is now asked whether to search again.
    (HOLDS_WORKFLOW_PRINCIPAL, SAVED_SEARCH_TASK, "not_followed", None),
    (HOLDS_NOTHING, SAVED_SEARCH_TASK, "not_followed", "not_followed"),
    # "Run it now" is followed too, and the entry rule still keeps it out: its step acts.
    (HOLDS_NOTHING, SAVED_RUN_NOW, "not_followed", "acting_step"),
    (HOLDS_SESSION, SAVED_RUN_NOW, "not_followed", "acting_step"),
    (HOLDS_WORKFLOW_PRINCIPAL, ACTION_LEFT, "not_followed", "not_followed"),
])
def test_whether_a_saved_answers_gap_reaches_the_planner(follow, holder, plan, before, after):
    progress = importlib.import_module("functions_orchestration_progress")

    def decision(followed):
        return progress.gather_again_decision(
            ON, plan["steps"], attempt_index=1, followed=followed, final_step_id=plan["steps"][-1]["step_id"],
        )

    assert decision(False) == before
    # What the attempt is given by the code that attaches it to its driver.
    execution = SimpleNamespace(context=SimpleNamespace(), record={"plan": plan})
    follow._follow_attempt(
        execution, run_id="run-1", conversation_id=CONVERSATION, user_id="owner", settings=ON, followed=True,
        driver=follow.AttemptDriver(holder, lambda: ON, lambda function: function),
    )
    assert decision(execution.context.failure_followed) == after
    assert (execution.context.gap_decider is not None) is execution.context.failure_followed


@pytest.mark.parametrize("holder, retried, started, reason", [
    (HOLDS_SESSION, "act", True, None),
    (HOLDS_WORKFLOW_PRINCIPAL, "act", False, "driver_without_session"),
    (HOLDS_WORKFLOW_PRINCIPAL, "ask", True, None),
    (HOLDS_NOTHING, "ask", False, "driver_without_roles"),
])
def test_a_next_attempt_is_started_only_by_a_driver_that_can_run_it(
    follow, monkeypatch, holder, retried, started, reason,
):
    decision = {"kind": "retry", "recovery": "continue_attempt", "round": 1, "round_limit": 2}
    monkeypatch.setattr(follow, "_automatic_continuation", lambda *args: (decision, None))
    driver = follow.AttemptDriver(holder, dict, lambda function: function)
    found = follow._driver_continuation({"plan": ACTION_LEFT}, {"retry_step_ids": [retried]}, "owner", {}, driver)
    assert found == ((decision, None) if started else (None, reason))


# --- the identity an attempt runs with ---------------------------------------------------------------


def test_a_workflows_attempt_has_its_principals_roles_on_every_thread(workflow_harness, follow):
    inputs = importlib.import_module("functions_orchestration_attempt_inputs")
    workflow = {
        **WORKFLOW, "url_access_authorized": True, "url_access_authorized_by": "owner",
        "url_access_authorized_at": "2026-12-22T00:00:00Z",
    }

    def roles(conversation_id=CONVERSATION):
        return inputs._request_identity("owner", conversation_id=conversation_id)["user_roles"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        with workflow_chat_identity(workflow, CONVERSATION):
            driver = follow.workflow_driver("owner", CONVERSATION, {})
            assert roles() == ["User", "UrlAccessUser"]
            # Another conversation is not this task's: its principal says nothing there.
            assert roles("conversation-2") == []
            carried = driver.carry(roles)
            # The gap decision is asked from the step's own thread, two at a time when steps overlap.
            assert [item.result(10) for item in [pool.submit(carried), pool.submit(carried)]] == [
                ["User", "UrlAccessUser"]] * 2
            assert pool.submit(roles).result(10) == []
        assert roles() == []
        with pytest.raises(PermissionError):
            follow.workflow_driver("owner", CONVERSATION, {})


# --- a workflow's task --------------------------------------------------------------------------------


def test_a_tasks_failed_run_is_followed_and_the_task_returns_the_last_attempt(workflow_harness, monkeypatch):
    harness = workflow_harness  # noqa: F811
    harness.replies = [plan_reply(), "The scheduled outcome."]
    # Unavailable at first and in the one round inside the run; the next attempt's check passes.
    harness.claim_replies = UNREADABLE_CHECK * 2
    prepared = []
    real = harness.execution.prepare_harness_execution
    monkeypatch.setattr(
        harness.execution, "prepare_harness_execution",
        lambda record, **options: prepared.append(options.get("execution_identity")) or real(record, **options),
    )
    result = run_task(harness)
    first, second = attempts(harness, child_execution_id("parent-run", "events"))
    assert (first["status"], first["failure"]["code"]) == ("failed", "completeness_unavailable")
    assert second["status"] == "completed" and second["attempt_index"] == 2
    assert result["reply"].startswith("The scheduled outcome.")
    assert result["orchestration_run_id"] == second["id"]
    # The attempt stays the task's own, so a cancel, a resume and the scheduler find it as such.
    assert second["workflow_execution"] == first["workflow_execution"]
    assert prepared[-1].roles == ("User",) and prepared[-1].conversation_id == CONVERSATION
    # The answer was written once, and a worker that resumes the finished task runs nothing.
    assert len(harness.model_calls) == 2
    assert run_task(harness) == result and len(harness.model_calls) == 2


def test_a_task_whose_loop_is_off_ends_with_its_first_failure(workflow_harness):
    harness = workflow_harness  # noqa: F811
    harness.settings["enable_chat_orchestration_reactive_loop"] = False
    harness.replies = [plan_reply(), "The scheduled outcome."]
    harness.claim_replies = UNREADABLE_CHECK * 4
    with pytest.raises(WorkflowChatExecutionError):
        run_task(harness)
    [only] = attempts(harness, child_execution_id("parent-run", "events"))
    assert only["status"] == "failed"


def test_a_tasks_answer_with_a_gap_is_put_to_the_planner_once(workflow_harness, monkeypatch):
    harness = workflow_harness  # noqa: F811
    progress = importlib.import_module("functions_orchestration_progress")
    real = progress.gather_again_decision
    # The scripted plan has no step that gathers; every other condition is the real one.
    monkeypatch.setattr(
        importlib.import_module("functions_orchestration_executor"), "gather_again_decision",
        lambda settings, steps, **facts: real(settings, [SAVED_SEARCH_TASK["steps"][0], *steps], **facts),
    )
    gap = "No updates were found."
    harness.claim_gaps = {gap: "information_missing"}
    harness.replies = [
        plan_reply(), gap, json.dumps({"kind": "cannot_be_filled", "reason": "sources_read_in_full"}),
    ]
    result = run_task(harness)
    [only] = attempts(harness, child_execution_id("parent-run", "events"))
    [report] = [row["task_completeness"] for row in only["execution_steps"] if row.get("task_completeness")]
    assert report["gap_decision"]["outcome"] == "cannot_be_filled", report
    assert report["gather_again_skipped"] == "cannot_be_filled"
    assert result["reply"].startswith(gap) and harness.replies == []


def test_a_tasks_next_plan_keeps_what_the_task_requires(follow):
    inputs = importlib.import_module("functions_orchestration_attempt_inputs")
    asked = []

    def check_plan(plan):
        asked.append(plan)
        raise inputs.AttemptRefused({"error": "Missing.", "code": "task_requirement_missing"}, 409)

    driver = follow.AttemptDriver(
        HOLDS_WORKFLOW_PRINCIPAL, lambda: {"enable_chat_orchestration": True}, lambda function: function,
        None, check_plan,
    )
    with pytest.raises(inputs.AttemptRefused) as refused:
        follow._start_next_attempt({"id": "run-2", "plan": SAVED_SEARCH_TASK}, CONVERSATION, "owner", driver)
    assert refused.value.code == "task_requirement_missing" and asked == [SAVED_SEARCH_TASK]


# --- retry_count: a whole new try ----------------------------------------------------------------------


def test_a_new_try_of_a_task_is_a_new_run_with_a_new_plan(workflow_harness):
    harness = workflow_harness  # noqa: F811
    # Nothing follows a failed run here, so the task itself fails and is tried again.
    harness.settings["enable_chat_orchestration_reactive_loop"] = False
    harness.replies = [plan_reply(), "The first outcome."]
    harness.claim_replies = UNREADABLE_CHECK * 4
    with pytest.raises(WorkflowChatExecutionError):
        run_task(harness)
    first = attempts(harness, child_execution_id("parent-run", "events"))
    assert [item["status"] for item in first] == ["failed"]
    harness.replies = [plan_reply(), "The second outcome."]
    harness.claim_replies = []
    result = run_task(harness, task_try=2)
    assert result["reply"].startswith("The second outcome.")
    [second] = attempts(harness, child_execution_id("parent-run", "events", 2))
    assert result["orchestration_run_id"] == second["id"] and second["turn_id"] != first[0]["turn_id"]
    # A worker that resumes the second try takes up its run.
    assert run_task(harness, task_try=2) == result and harness.replies == []


def simulated(runtime, task_try):
    return execute_workflow_chat_task(
        {**deepcopy(WORKFLOW), "_task_try": task_try}, {"enable_chat_orchestration": True},
        conversation_id="conversation", run_id="workflow-run", configuration=deepcopy(CONFIGURATION),
        check_cancelled=lambda: None, runtime=runtime.runtime,
    )


def test_a_try_after_a_lost_read_takes_up_the_run_that_is_still_working():
    runtime = ChildRuntime()
    runtime.pending = True

    class Lost(BaseException):
        pass

    # The first try starts the run, and the worker then loses sight of it.
    object.__setattr__(runtime.runtime, "verdict", lambda _record: (_ for _ in ()).throw(Lost()))
    with pytest.raises(Lost):
        simulated(runtime, 1)
    from functions_orchestration_waits import READY, WaitVerdict

    object.__setattr__(runtime.runtime, "verdict", lambda _record: WaitVerdict(READY))
    assert simulated(runtime, 2)["orchestration_run_id"] == child_execution_id("workflow-run", "events")
    assert runtime.plan_calls == 1 and runtime.search_calls == 1


def test_the_first_try_keeps_the_id_saved_runs_have():
    assert child_execution_id("run-a", "task-a") == child_execution_id("run-a", "task-a", 1)
    assert len({child_execution_id("run-a", "task-a", number) for number in (1, 2, 3)}) == 3


# --- the scheduler -----------------------------------------------------------------------------------


@pytest.mark.parametrize("loop", [True, False])
def test_a_run_the_scheduler_ends_is_followed_as_one_a_request_ended(
    harness, follow, monkeypatch, loop,  # noqa: F811
):
    from test_orchestration_harness_scheduler import tick

    harness.settings.update({
        "enable_chat_orchestration_reactive_loop": loop, "enable_chat_orchestration_completeness_check": True,
        "chat_orchestration_max_recovery_rounds": 1, "enable_tabular_generation_plan": False,
        "enable_tabular_completion_driven_checkpointing": False, "tabular_generated_output_inline_max_rows": 1,
    })
    inputs = importlib.import_module("functions_orchestration_attempt_inputs")
    for module in (follow, inputs):
        for name, container in (
            ("cosmos_messages_container", harness.messages), ("cosmos_conversations_container", harness.conversations),
            ("cosmos_orchestration_runs_container", harness.runs),
        ):
            if hasattr(module, name):
                monkeypatch.setattr(module, name, container)
    with harness.native_io() as native:
        harness.create(
            [native_step(), compose_step(inputs={"rows": {
                "binding": input_binding("compute", "records"), "allow_partial": False,
            }})],
            replies=["All 37 rows were prepared."], final_response=input_binding("prepare"),
            claim_replies=UNREADABLE_CHECK * (2 if loop else 4),
            seeds={"document_ids": ["document-1"], "doc_scope": "personal"},
            original_seeds={"document_ids": ["document-1"], "doc_scope": "personal"},
        )
        harness.prepare().execute()
        assert harness.read()["status"] == "waiting"
        job_id = harness.read()["pending_results"]["compute"]["handle"]["job_id"]
        native.engine.process_tabular_generated_output_run(job_id, "owner")
        result, _, _ = tick(harness, max_outputs=0)
        assert not result["errors"], result["errors"]
        found = attempts(harness, "run-1")
        if loop:
            # The tick prepared the next attempt and left it to a later selection, so that a
            # run's further attempts never keep the other paused runs waiting.
            assert [item["status"] for item in found] == ["failed", "approved"]
            assert found[1]["scheduler_starts"] is True and found[1]["started_at"] is None
            result, _, _ = tick(harness, max_outputs=0)
            assert not result["errors"], result["errors"]
            found = attempts(harness, "run-1")
    assert found[0]["status"] == "failed"
    assert [item["status"] for item in found[1:]] == (["completed"] if loop else [])
    # The calculation is kept: the next attempt neither runs it nor writes the answer again.
    assert native.jobs.created == 1 and len(harness.model_calls) == 1


# --- a unit's tries ----------------------------------------------------------------------------------


def test_a_unit_counts_a_try_only_after_its_own_failure():
    """A resumed wait and a unit whose worker is gone are the same try; a failure begins the next."""
    execution = importlib.import_module("functions_workflow_execution")
    record = {"units": {}}
    durable = SimpleNamespace(
        check=lambda: record, run_id="run", settings={}, workflow={}, lease=None, store=None,
        _approval=lambda *args: None, report_running=lambda: None, _recovery=lambda *args: None,
        _update=lambda _record, fields: record.update(deepcopy(fields)),
        invoke_unit_operation=lambda key, operation, replay_safe: operation(),
        save_result=lambda *args, **kwargs: {"sha256": "saved"},
    )

    def run(operation):
        return execution.DurableWorkflowExecution.run_unit(
            durable, "task:events", operation, inputs={"task": 1}, replay_safe=True,
        )

    def fail():
        raise RuntimeError("provider")

    def tried():
        return record["units"]["task:events"]["try"]

    with pytest.raises(RuntimeError):
        run(fail)
    assert tried() == 1
    with pytest.raises(RuntimeError):
        run(fail)
    assert tried() == 2
    for state in ("waiting_output", "running"):
        record["units"]["task:events"]["state"] = state
        record["units"]["task:events"]["attempt"] = 1
        assert run(tried) == 2, state


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
