#!/usr/bin/env python3
# test_orchestration_follow_without_a_person.py
"""
Functional test for how an ended attempt is followed when nobody is there to act on it.
Version: 1.0.417
Implemented in: 1.0.413

This test ensures, through the real task runtime, scheduler tick and planner checks, that an answer
held to gather again is never lost: a plan that needs approval does not hold it where nobody can
approve, and it is delivered when the next attempt is refused or cannot be prepared, and when the
attempt that delivers it is refused, cannot be prepared or fails as well. It ensures that a prepared
attempt is not started after its window or beside a newer turn, and leaves the person their retry. It ensures
that an attempt is decided once whoever asks, that one the server closed is not followed, that a
refused start ends a task at once, that the scheduler leaves a run's next attempt to a later
selection, that a driver without what the next attempt needs records why, and that a task which may
have acted outside the conversation is not tried again by the server. From 1.0.417 it ensures that a
turn ends with its held answer or a retry that works, whichever write storage failed at.
"""

import importlib
import json
import sys
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from azure.core.exceptions import ServiceRequestError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "application" / "single_app"))

# Application imports follow the worktree module path setup.
from agent_execution_context import workflow_scope_check
from functions_workflow_chat_execution import (
    WorkflowChatExecutionError, child_execution_id, execute_workflow_chat_task, workflow_chat_identity,
)
from functions_workflow_execution import DurableWorkflowExecution
from functions_workflow_execution_context import workflow_execution_scope
from functions_workflow_policy_errors import workflow_policy_failure
from test_orchestration_attempt_follow_drivers import (  # noqa: F401 (fixtures)
    CONVERSATION, SAVED_SEARCH_TASK, UNREADABLE_CHECK, attempts, follow, plan_reply, run_task, workflow_harness,
)
from test_orchestration_gather_again import _revision_reply
from test_orchestration_harness_execution import harness, initialized_application  # noqa: F401 (fixtures)
from test_support.orchestration_harness_execution import compose_step, input_binding, native_step, render_step
from test_workflow_chat_execution import CONFIGURATION, WORKFLOW, ChildRuntime

GAP = "No updates were found."
LOOK = {
    "step_id": "look", "capability_id": "document_search", "title": "Look for the notice elsewhere",
    "rationale": "The site did not list one.", "arguments": {"query": "new notice"},
}
FIRST = child_execution_id("parent-run", "events")


def facts_and_answer():
    facts = compose_step("facts")
    facts["arguments"] = {
        "instruction": "State what the site lists.", "knowledge_basis": "general_knowledge", "semantic_review": "off",
    }
    return facts, compose_step(inputs={"facts": {"binding": input_binding("facts"), "allow_partial": False}})


@pytest.fixture
def gathers(monkeypatch):
    """The scripted plans have no step that gathers; every other condition is the real one."""
    def admit():
        progress = importlib.import_module("functions_orchestration_progress")
        real = progress.gather_again_decision
        monkeypatch.setattr(
            importlib.import_module("functions_orchestration_executor"), "gather_again_decision",
            lambda settings, steps, **facts: real(settings, [SAVED_SEARCH_TASK["steps"][0], *steps], **facts),
        )
    return admit


def plan_that_gathers(harness):  # noqa: F811
    """The planner's decision to gather again, which is saved on the attempt before the answer is held."""
    accepted = {"status": "accepted", "written_by": "planner", "plan": {"steps": []}, "plan_digest": "changed"}

    def decide(run_id, conversation_id, user_id, *args, **facts):
        harness.run_store.update_orchestration_run(
            run_id, user_id, {"plan_revision": deepcopy(accepted)}, conversation_id=conversation_id,
        )
        return {"outcome": "gather", "gather_step_ids": ["look"]}

    return decide


@pytest.fixture
def held(workflow_harness, follow, gathers, monkeypatch):  # noqa: F811
    """A task whose first attempt holds its answer to gather again, as WF-09's did."""
    gathers()
    monkeypatch.setattr(follow, "_decide_gap", plan_that_gathers(workflow_harness))
    workflow_harness.claim_gaps = {GAP: "information_missing"}
    workflow_harness.replies = [plan_reply(), GAP]
    return workflow_harness


def refuse(follow, monkeypatch, *, times=None, code="recovery_unavailable"):  # noqa: F811
    """Admission refuses the next attempts, ``times`` of them or all. Returns what was asked."""
    inputs = importlib.import_module("functions_orchestration_attempt_inputs")
    real, asked = follow._admit_attempt, []

    def admit(data, *args):
        asked.append(data["run_id"])
        # A driver that asks again and again must fail here and not hang its run.
        assert len(asked) <= 10, "The next attempt was asked for without end."
        if times is None or len(asked) <= times:
            raise inputs.AttemptRefused({"error": "Refused.", "code": code, "reason_code": "not_now"}, 409)
        return real(data, *args)

    monkeypatch.setattr(follow, "_admit_attempt", admit)
    return asked


# --- an answer is held only for a plan its driver can get started -----------------------------------


def test_a_tasks_answer_is_not_held_for_a_plan_nobody_can_approve(workflow_harness, gathers):  # noqa: F811
    harness = workflow_harness  # noqa: F811
    gathers()
    harness.claim_gaps = {GAP: "information_missing"}
    # Told once that the search adds to the approved plan, the planner keeps it.
    harness.replies = [
        plan_reply(*facts_and_answer()), "The site lists no notice.", GAP, _revision_reply(LOOK), _revision_reply(LOOK),
    ]
    result = run_task(harness)
    [only] = attempts(harness, FIRST)
    [report] = [row["task_completeness"] for row in only["execution_steps"] if row["step_id"] == "prepare"]
    assert report["gather_again"] == "delivered"
    assert report["gap_decision"] == {"outcome": "no_plan_accepted", "round": 1, "code": "approval_required"}
    assert result["reply"].startswith(GAP) and harness.replies == [] and "plan_revision" not in only


def test_the_held_answer_is_the_tasks_when_the_next_attempt_is_refused(held, follow, monkeypatch):  # noqa: F811
    asked = refuse(follow, monkeypatch, times=1)
    result = run_task(held)
    first, refused, delivery = attempts(held, FIRST)
    assert first["failure"]["code"] == "answer_states_gap"
    assert (refused["status"], refused["closed_for"], refused["started_at"]) == ("failed", "start_refused", None)
    assert refused["start_refusal_code"] == "recovery_unavailable"
    assert delivery["status"] == "completed" and delivery["hold_delivery"] == {"held_run_id": first["id"]}
    assert result["reply"].startswith(GAP) and asked == [refused["id"], delivery["id"]]
    # The plan and the answer: delivering it asks no model.
    assert len(held.model_calls) == 2


@pytest.mark.parametrize("fault", ["storage", "refused"])
def test_the_held_answer_is_the_tasks_when_the_follower_cannot_prepare_an_attempt(
    held, follow, monkeypatch, fault,  # noqa: F811
):
    recovery = importlib.import_module("functions_orchestration_recovery")
    real, tried = follow.prepare_retry, []

    def prepare(run_id, *args, **options):
        tried.append(run_id)
        if len(tried) == 1:
            # The planner's plan is saved on the attempt when this is reached.
            raise RuntimeError("storage") if fault == "storage" else recovery.RecoveryError("No.", code="not_retryable")
        return real(run_id, *args, **options)

    monkeypatch.setattr(follow, "prepare_retry", prepare)
    result = run_task(held)
    first, delivery = attempts(held, FIRST)
    assert first["plan_revision"]["status"] == "not_accepted" and len(tried) == 2
    assert delivery["status"] == "completed" and result["reply"].startswith(GAP)


def reply_of(harness, record):  # noqa: F811
    return harness.messages.read_item(record["assistant_message_id"], partition_key=CONVERSATION)


def shown(harness, first_id):  # noqa: F811
    """The replies of this turn a reader still shows, by the one rule the page and the history go by."""
    readers = importlib.import_module("functions_orchestration_attempts")
    messages = list(harness.messages.query_items(
        query="SELECT * FROM c WHERE c.conversation_id = @conversation_id ORDER BY c.timestamp DESC",
        parameters=[{"name": "@conversation_id", "value": CONVERSATION}], partition_key=CONVERSATION,
    ))
    own = {record["id"] for record in attempts(harness, first_id)}
    return [
        message["id"] for message in readers.exclude_superseded_orchestration_attempts(messages)
        if ((message.get("metadata") or {}).get("orchestration") or {}).get("run_id") in own
    ]


def published_unrun(harness, record):  # noqa: F811
    """The attempt was never admitted, and the held answer is its saved reply."""
    [answer] = [row for row in record["execution_steps"] if row["step_id"] == "prepare"]
    assert (record["status"], record["outcome"], record["message_saved"]) == ("completed", "completed", True)
    assert answer["task_completeness"]["gather_again"] == "delivered" and "held_result" not in answer
    return reply_of(harness, record)


@pytest.mark.parametrize("code", ["recovery_unavailable", "plan_changed", "capability_context_unavailable"])
def test_the_held_answer_is_the_tasks_when_its_own_delivery_is_refused_too(held, follow, monkeypatch, code):  # noqa: F811
    asked = refuse(follow, monkeypatch, code=code)
    result = run_task(held)
    first, refused, delivery = attempts(held, FIRST)
    assert (refused["status"], refused["closed_for"], refused["started_at"]) == ("failed", "start_refused", None)
    assert delivery["hold_delivery"] == {"held_run_id": first["id"]} and asked == [refused["id"], delivery["id"]]
    message = published_unrun(held, delivery)
    assert result["reply"].startswith(GAP) and result["orchestration_run_id"] == delivery["id"]
    assert importlib.import_module("functions_orchestration_deliverables").HELD_ANSWER_NOTE in message["content"]
    # The plan and the answer.
    assert len(held.model_calls) == 2


def test_the_held_answer_is_the_tasks_when_no_attempt_can_be_prepared(held, follow, monkeypatch):  # noqa: F811
    monkeypatch.setattr(follow, "prepare_retry", lambda *args, **options: (_ for _ in ()).throw(RuntimeError("storage")))
    result = run_task(held)
    holder, delivery = attempts(held, FIRST)
    published_unrun(held, delivery)
    assert result["reply"].startswith(GAP) and result["orchestration_run_id"] == delivery["id"]
    assert shown(held, FIRST) == [delivery["assistant_message_id"]] and holder["status"] == "failed"


@pytest.mark.parametrize("other_plan", [False, True])
def test_the_held_answer_is_the_tasks_when_its_delivery_cannot_be_prepared(
    held, follow, monkeypatch, other_plan,  # noqa: F811
):
    """It goes on the last attempt when that has the holder's plan, and otherwise on one saved as ended."""
    recovery = importlib.import_module("functions_orchestration_recovery")
    real = follow.prepare_held_answer

    def prepare(*args, **options):
        if options.get("ended_code") is None:
            last = held.runs.read_item(attempts(held, FIRST)[-1]["id"], partition_key=CONVERSATION)
            if other_plan:
                last["plan"]["steps"][0]["arguments"]["instruction"] = "Look somewhere else."
                held.runs.upsert_item(last)
            raise recovery.RecoveryError("The saved steps changed.", code="recovery_unavailable")
        return real(*args, **options)

    monkeypatch.setattr(follow, "prepare_held_answer", prepare)
    asked = refuse(follow, monkeypatch, times=1)
    result = run_task(held)
    line = attempts(held, FIRST)
    published_unrun(held, line[-1])
    assert len(line) == (3 if other_plan else 2) and bool(line[-1].get("hold_delivery")) is other_plan
    assert result["reply"].startswith(GAP) and asked == [line[1]["id"]]


def test_the_held_answer_is_the_tasks_when_its_delivery_starts_and_fails(held, follow, monkeypatch):  # noqa: F811
    real, started = follow._start_next_attempt, []
    refuse(follow, monkeypatch, times=1)

    def start(child, *args):
        if not child.get("hold_delivery"):
            return real(child, *args)
        started.append(child["id"])
        held.run_store.update_orchestration_run(child["id"], "owner", {
            "status": "failed", "outcome": "failed", "started_at": "2026-12-23T00:00:00+00:00",
            "server_continuation": False, "closed_for": "run_timeout",
            "failure": {"code": "run_timeout", "message": "It ran out of time."},
        }, conversation_id=CONVERSATION)
        return None

    monkeypatch.setattr(follow, "_start_next_attempt", start)
    result = run_task(held)
    delivery = attempts(held, FIRST)[-1]
    published_unrun(held, delivery)
    assert started == [delivery["id"]] and result["reply"].startswith(GAP)


def test_a_held_answer_the_person_may_no_longer_read_is_not_published(held, follow, monkeypatch):  # noqa: F811
    results = importlib.import_module("functions_orchestration_results")
    refuse(follow, monkeypatch)

    def denied(*args, **options):
        raise results.ResultUnavailableError("result_external_source_unavailable")

    monkeypatch.setattr(held.execution, "read_result_document_citations", denied)
    with pytest.raises(WorkflowChatExecutionError):
        run_task(held)
    last = attempts(held, FIRST)[-1]
    assert last["status"] == "failed" and GAP not in reply_of(held, last)["content"]


class WorkerLost(BaseException):
    """The process ends here: nothing after it runs."""


def publication_fails(harness, monkeypatch, times):  # noqa: F811
    """The next publications fail, ``times`` of them. Returns what was asked."""
    real, asked = harness.execution.refresh_harness_delivery, []

    def refresh(record, **options):
        asked.append(record["id"])
        if len(asked) <= times:
            raise TimeoutError("storage")
        return real(record, **options)

    monkeypatch.setattr(harness.execution, "refresh_harness_delivery", refresh)
    return asked


@pytest.mark.parametrize("fails, task_try", [(3, 1), (4, 1), (4, 2)])
def test_a_later_pass_makes_the_publication_a_task_could_not(held, follow, monkeypatch, fails, task_try):  # noqa: F811
    """The follower tries three times. The task's pass, a later one or the next try makes it."""
    refuse(follow, monkeypatch)
    monkeypatch.setattr(follow, "_PREPARE_NEXT_PAUSE_SECONDS", 0)
    published = publication_fails(held, monkeypatch, fails)
    if fails > 3:
        with pytest.raises(Exception):
            run_task(held)
        pending = attempts(held, FIRST)[-1]
        assert (pending["status"], pending["finalization_status"]) == ("completed", "pending")
    result = run_task(held, task_try=task_try)
    line = attempts(held, FIRST)
    assert result["reply"].startswith(GAP) and result["orchestration_run_id"] == line[-1]["id"]
    assert published == [line[-1]["id"]] * (fails + 1) and len(held.model_calls) == 2


@pytest.mark.parametrize("answer", ["held", "ordinary"])
def test_a_later_pass_writes_the_reply_of_a_worker_that_was_lost(
    workflow_harness, follow, gathers, monkeypatch, answer,  # noqa: F811
):
    """Its answer was saved and not yet written. Its lease still stands, so the next pass waits for that."""
    harness = workflow_harness  # noqa: F811
    recovery = importlib.import_module("functions_orchestration_recovery")
    if answer == "held":
        gathers()
        monkeypatch.setattr(follow, "_decide_gap", plan_that_gathers(harness))
        harness.claim_gaps = {GAP: "information_missing"}
        refuse(follow, monkeypatch)
    harness.replies = [plan_reply(), GAP]
    real, lost = recovery.ExecutionLease.publish_message, []

    def publish(lease, document):
        saved = lease.read()
        if saved["status"] == "completed" and not lost:
            lost.append(saved["id"])
            lease.stopped.set()
            raise WorkerLost()
        return real(lease, document)

    monkeypatch.setattr(recovery.ExecutionLease, "publish_message", publish)
    with pytest.raises(WorkerLost):
        run_task(harness)
    # Whatever the lost process still had open is gone; its lease ends by itself.
    saved = harness.runs.read_item(lost[0], partition_key=CONVERSATION)
    assert (saved["status"], saved["finalization_status"]) == ("completed", "pending")
    live = (datetime.now().astimezone() + timedelta(seconds=60)).isoformat()
    lease = saved.get("execution_lease") or {"token": "lost", "claim_id": "lost"}
    harness.runs.upsert_item({**saved, "execution_lease": {**lease, "expires_at": live}})
    waits = []

    def sleep(seconds):
        waits.append(seconds)
        assert len(waits) < 5, "The pass must go on once the lease has ended."
        current = harness.runs.read_item(lost[0], partition_key=CONVERSATION)
        harness.runs.upsert_item({**current, "execution_lease": None})

    calls = len(harness.model_calls)
    result = run_task(harness, sleep=sleep)
    assert result["reply"].startswith(GAP) and result["orchestration_run_id"] == lost[0]
    assert len(waits) == 1 and len(harness.model_calls) == calls


def test_an_answer_held_before_it_was_retained_ends_as_before(held, follow, monkeypatch):  # noqa: F811
    asked = refuse(follow, monkeypatch)
    monkeypatch.setattr(follow, "held_result", lambda record: (None, None))
    with pytest.raises(WorkflowChatExecutionError) as failure:
        run_task(held)
    assert len(asked) == 2 and failure.value.code == "recovery_unavailable"


def test_the_held_answer_follows_an_attempt_nobody_can_approve_or_start(follow, monkeypatch):  # noqa: F811
    """The attempt after a hold fails, and what would follow it needs a person."""
    progress = importlib.import_module("functions_orchestration_progress")
    settings = {
        "enable_chat_orchestration_reactive_loop": True, "enable_chat_orchestration_plan_revision": True,
        "enable_chat_orchestration_gather_again": True,
    }
    holder = {
        "id": "run-1", "turn_id": "turn-1", "status": "failed", "latest_attempt_run_id": "run-2", "plan": {"steps": []},
        "execution_steps": [{"step_id": "write", "status": "failed", "failure": {"code": "answer_states_gap"}}],
    }
    assert progress.answer_held(holder)
    record = {"id": "run-2", "turn_id": "turn-1", "status": "failed", "retry_of_run_id": "run-1", "attempt_index": 2}
    monkeypatch.setattr(follow, "_answer_holder", lambda *args: holder)
    for reason in ("needs_approval", "driver_without_session"):
        monkeypatch.setattr(follow, "_automatic_continuation", lambda *args, reason=reason: (None, reason))
        for driver, kind in (
            (follow.scheduler_driver(settings), "held_answer"), (follow.request_driver(), None),
        ):
            decision, why = follow._driver_continuation(record, {}, "owner", settings, driver)
            assert ((decision or {}).get("kind"), why) == (kind, None if kind else reason)


# --- a refused start ends at once ------------------------------------------------------------------------


def test_a_refused_start_ends_the_task_at_once_with_its_own_code(workflow_harness, follow, monkeypatch):  # noqa: F811
    harness = workflow_harness  # noqa: F811
    harness.replies = [plan_reply(), "The scheduled outcome."]
    harness.claim_replies = UNREADABLE_CHECK * 2

    class Lost(BaseException):
        pass

    # The worker is lost after it prepared the next attempt and before it started it.
    real = follow._start_next_attempt
    monkeypatch.setattr(follow, "_start_next_attempt", lambda *args: (_ for _ in ()).throw(Lost()))
    with pytest.raises(Lost):
        run_task(harness)
    monkeypatch.setattr(follow, "_start_next_attempt", real)
    asked, slept = refuse(follow, monkeypatch), []

    def sleep(seconds):
        slept.append(seconds)
        assert len(slept) <= 10, "The task waited for a refused start without end."

    with pytest.raises(WorkflowChatExecutionError) as failure:
        run_task(harness, sleep=sleep)
    _first, second = attempts(harness, FIRST)
    assert failure.value.code == "recovery_unavailable" and second["closed_for"] == "start_refused"
    assert asked == [second["id"]] and slept == []


# --- one decision for an ended attempt ---------------------------------------------------------------


def failed_run(harness, **settings):  # noqa: F811
    harness.settings.update({
        "enable_chat_orchestration_reactive_loop": True, "enable_chat_orchestration_completeness_check": True,
        "chat_orchestration_max_recovery_rounds": 1, "enable_tabular_generation_plan": False,
        "enable_tabular_completion_driven_checkpointing": False, "tabular_generated_output_inline_max_rows": 1,
        **settings,
    })


def paused_run_the_tick_fails(
    harness, follow, monkeypatch, *, claim_replies=UNREADABLE_CHECK * 4, more_steps=(), **settings,  # noqa: F811
):
    """A run paused on a calculation, whose answer's check is then unavailable, ended by a real tick."""
    from test_orchestration_harness_scheduler import tick

    failed_run(harness, **settings)
    native = harness.native_io()
    engine = native.__enter__()
    harness.create(
        [native_step(), compose_step(inputs={"rows": {
            "binding": input_binding("compute", "records"), "allow_partial": False,
        }}), *more_steps],
        replies=["All 37 rows were prepared."], final_response=input_binding("prepare"),
        claim_replies=claim_replies,
        seeds={"document_ids": ["document-1"], "doc_scope": "personal"},
        original_seeds={"document_ids": ["document-1"], "doc_scope": "personal"},
    )
    harness.prepare().execute()
    job_id = harness.read()["pending_results"]["compute"]["handle"]["job_id"]
    engine.engine.process_tabular_generated_output_run(job_id, "owner")
    result, _, _ = tick(harness, max_outputs=0)
    assert not result["errors"], result["errors"]
    return native, lambda: tick(harness, max_outputs=0)


def test_a_tick_without_the_roles_prepares_nothing_and_says_why(harness, follow, monkeypatch):  # noqa: F811
    native, _tick = paused_run_the_tick_fails(
        harness, follow, monkeypatch, require_member_of_orchestration_user=True,
    )
    try:
        [only] = attempts(harness, "run-1")
        assert only["status"] == "failed" and not only.get("latest_attempt_run_id")
        assert only["server_continuation_end_reason"] == "driver_without_roles"
        # The next attempt stays the person's: their retry is offered.
        assert harness.recovery.recovery_projection(only)["eligible"] is True
    finally:
        native.__exit__(None, None, None)


def test_an_ended_attempt_is_decided_and_recorded_once_whoever_asks(harness, follow, monkeypatch):  # noqa: F811
    logged = []
    ledgers = importlib.import_module("functions_orchestration_turn_ledger")
    monkeypatch.setattr(ledgers.TurnLedger, "log_summary", lambda self, outcome=None: logged.append(outcome))
    native, _tick = paused_run_the_tick_fails(
        harness, follow, monkeypatch, require_member_of_orchestration_user=True,
        enable_chat_orchestration_turn_ledger=True,
    )
    try:
        [before] = attempts(harness, "run-1")
        ended = logged.count("failed")
        assert ended == 1 and before["turn_recorded_at"]
        # The decision has since changed: a signed-in request holds the roles. It was made already.
        for driver in (follow.scheduler_driver(harness.settings), follow.request_driver()):
            follow.follow_ended_attempt("run-1", CONVERSATION, "owner", driver)
        assert attempts(harness, "run-1") == [before] and logged.count("failed") == ended
    finally:
        native.__exit__(None, None, None)


def test_only_one_worker_decides_what_follows(harness, follow, monkeypatch):  # noqa: F811
    failed_run(harness)
    harness.create([compose_step()], final_response=input_binding("prepare"))
    harness.run_store.update_orchestration_run("run-1", "owner", {"status": "failed"}, conversation_id=CONVERSATION)
    claim = harness.run_store.claim_run_follow
    assert claim("run-1", "owner", CONVERSATION) == "claimed"
    assert claim("run-1", "owner", CONVERSATION) == "busy"
    # A workflow's worker is the only one that drives its run: the claim it finds is a lost worker's.
    assert claim("run-1", "owner", CONVERSATION, sole_driver=True) == "claimed"
    assert claim("run-1", "someone-else", CONVERSATION) is None
    harness.run_store.update_orchestration_run(
        "run-1", "owner", {"follow_claimed_until": "2020-01-01T00:00:00+00:00"}, conversation_id=CONVERSATION,
    )
    assert claim("run-1", "owner", CONVERSATION) == "claimed"
    harness.run_store.update_orchestration_run(
        "run-1", "owner", {"server_continuation_ended_at": "2026-12-23T00:00:00+00:00"}, conversation_id=CONVERSATION,
    )
    assert claim("run-1", "owner", CONVERSATION, sole_driver=True) == "decided"


@pytest.mark.parametrize("code", ["run_timeout", "wait_limit", "person_needed_in_workflow", "start_refused"])
def test_an_attempt_the_server_closed_is_not_followed_by_anyone(follow, code):  # noqa: F811
    settings = {"enable_chat_orchestration_reactive_loop": True}
    record = {"id": "run-1", "status": "failed", "plan": {"steps": []}, "execution_steps": []}
    recovery = {"eligible": True, "requires_confirmation": False, "retry_step_ids": []}
    for driver in (follow.request_driver(), follow.scheduler_driver(settings)):
        assert follow._driver_continuation(record, recovery, "owner", settings, driver)[0]["kind"] == "retry"
        closed = {**record, "closed_for": code}
        assert follow._driver_continuation(closed, recovery, "owner", settings, driver) == (None, "closed")


def test_a_run_closed_at_its_deadline_is_not_followed(harness, follow, monkeypatch):  # noqa: F811
    from datetime import datetime, timedelta, timezone
    from test_orchestration_harness_scheduler import tick

    failed_run(harness)
    with harness.native_io():
        harness.create(
            [native_step(), compose_step(inputs={"rows": {
                "binding": input_binding("compute", "records"), "allow_partial": False,
            }})],
            final_response=input_binding("prepare"),
            seeds={"document_ids": ["document-1"], "doc_scope": "personal"},
            original_seeds={"document_ids": ["document-1"], "doc_scope": "personal"},
        )
        harness.prepare().execute()
        assert harness.read()["status"] == "waiting"
        late = datetime.fromisoformat(harness.read()["execution_deadline_at"]) + timedelta(seconds=1)

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return late.astimezone(tz) if tz is not None else late.replace(tzinfo=None)

        for name in ("recovery", "leases", "continuation"):
            monkeypatch.setattr(importlib.import_module(f"functions_orchestration_{name}"), "_now", lambda: late)
        monkeypatch.setattr(harness.execution, "datetime", Clock)
        tick(harness, max_outputs=0, clock=lambda: late)
    [only] = attempts(harness, "run-1")
    assert (only["status"], only["failure"]["code"], only["closed_for"]) == ("failed", "run_timeout", "run_timeout")
    assert only["server_continuation_end_reason"] == "closed"


def test_an_attempt_its_preparation_closed_is_followed_too(workflow_harness, follow, monkeypatch):  # noqa: F811
    harness = workflow_harness  # noqa: F811
    harness.settings["chat_orchestration_max_recovery_rounds"] = 2
    harness.replies = [plan_reply(), "The scheduled outcome."]
    harness.claim_replies = UNREADABLE_CHECK * 2
    real, closed = follow._start_next_attempt, []

    def start(child, *args):
        if closed:
            return real(child, *args)
        # As preparation leaves an attempt it could not build: ended, with no execution to run.
        closed.append(child["id"])
        harness.run_store.update_orchestration_run(child["id"], "owner", {
            "status": "failed", "outcome": "failed", "started_at": child["prepared_at"] if "prepared_at" in child
            else "2026-12-23T00:00:00+00:00", "server_continuation": False,
            "failure": {"code": "provider_timeout", "message": "It failed."},
        }, conversation_id=CONVERSATION)
        return None

    monkeypatch.setattr(follow, "_start_next_attempt", start)
    with pytest.raises(WorkflowChatExecutionError):
        run_task(harness)
    _first, second = attempts(harness, FIRST)[:2]
    # It was decided about, which before 1.0.413 it was not.
    assert closed == [second["id"]] and (second.get("latest_attempt_run_id") or second["server_continuation_ended_at"])


def test_the_attempt_a_tick_prepares_waits_behind_the_other_runs(harness, follow, monkeypatch):  # noqa: F811
    native, tick = paused_run_the_tick_fails(harness, follow, monkeypatch)
    try:
        failed, prepared = attempts(harness, "run-1")
        assert (prepared["status"], prepared["started_at"], prepared["scheduler_starts"]) == ("approved", None, True)
        # Its place in the selection is by when it was prepared, not by its parent's last write.
        assert prepared["updated_at"] >= failed["completed_at"]
        result, _, _ = tick()
        assert [row["action"] for row in result["runs"]] == ["start"] and not result["errors"], result
        assert attempts(harness, "run-1")[1]["started_at"]
    finally:
        native.__exit__(None, None, None)


def age(harness, record, minutes):  # noqa: F811
    saved = harness.runs.read_item(record["id"], partition_key=CONVERSATION)
    created = datetime.fromisoformat(saved["created_at"]) - timedelta(minutes=minutes)
    harness.runs.upsert_item({**saved, "created_at": created.isoformat()})


def ask_something_else(harness):  # noqa: F811
    harness.messages.upsert_item({
        "id": "another-question", "conversation_id": CONVERSATION, "role": "user", "content": "And the other site?",
        "timestamp": (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat(), "metadata": {},
    })


@pytest.mark.parametrize("cause", ["start_late", "newer_turn", "start_refused"])
def test_a_prepared_attempt_that_is_never_started_leaves_the_person_their_retry(
    harness, follow, monkeypatch, cause,  # noqa: F811
):
    """Chat shows the turn as working for ten minutes. Past it, or beside a newer turn, nothing starts."""
    routes = importlib.import_module("route_backend_orchestration")
    native, tick = paused_run_the_tick_fails(harness, follow, monkeypatch, enable_chat_orchestration_one_turn=True)
    try:
        failed, prepared = attempts(harness, "run-1")
        read = lambda: routes._turn_continuation(attempts(harness, "run-1")[0], None, "owner", harness.settings)
        assert read() == {"run_id": prepared["id"]}
        calls = len(harness.model_calls)
        if cause == "start_late":
            age(harness, prepared, 11)
        elif cause == "newer_turn":
            ask_something_else(harness)
        else:
            inputs = importlib.import_module("functions_orchestration_attempt_inputs")
            monkeypatch.setattr(follow, "_admit_attempt", lambda *args: (_ for _ in ()).throw(inputs.AttemptRefused(
                {"error": "Changed.", "code": "recovery_unavailable", "reason_code": "recovery_changed"}, 409,
            )))
        result, _, _ = tick()
        assert not result["errors"], result["errors"]
        [last] = attempts(harness, "run-1")
        closed = harness.runs.read_item(prepared["id"], partition_key=CONVERSATION)
        assert (closed["status"], closed["closed_for"], closed["started_at"]) == ("failed", cause, None)
        assert closed["retry_of_run_id"] == last["id"] == failed["id"] and len(harness.model_calls) == calls
        # The turn has ended for every reader, and the failed attempt offers its retry.
        assert last["server_continuation_ended_at"] and last["server_continuation_end_reason"] == cause
        assert read() is None and routes._turn_in_progress(CONVERSATION, "owner", harness.settings, "another") is None
        recovery = harness.recovery.recovery_projection(last)
        assert recovery["eligible"] is True and "current_run_id" not in recovery
        # Nothing takes it up again.
        assert tick()[0]["runs"] == [] and attempts(harness, "run-1") == [last]
        retried = harness.recovery.prepare_retry(
            "run-1", "owner", {
                "conversation_id": CONVERSATION, "submission_id": "their-retry", "expected_version": last["recovery_version"],
            }, authorize=lambda: harness.conversation, message_container=harness.messages,
            validate=lambda record: follow._validate_retry_context(record, "owner", harness.settings, preparing=True),
        )
        assert retried["status"] == "awaiting_approval" and retried["retry_of_run_id"] == "run-1"
    finally:
        native.__exit__(None, None, None)


def test_a_retry_is_given_back_with_the_attempt_closed_or_not_at_all(harness, follow, monkeypatch):  # noqa: F811
    native, tick = paused_run_the_tick_fails(harness, follow, monkeypatch)
    try:
        age(harness, attempts(harness, "run-1")[1], 11)
        before = attempts(harness, "run-1")
        harness.runs.fail_batch_at = 1
        tick()
        after = attempts(harness, "run-1")
        assert [row["id"] for row in after] == [row["id"] for row in before]
        assert after[1]["status"] == before[1]["status"] and after[1]["server_continuation"] is True
        harness.runs.fail_batch_at = None
        tick()
        assert [row["id"] for row in attempts(harness, "run-1")] == ["run-1"]
    finally:
        native.__exit__(None, None, None)


@pytest.mark.parametrize("minutes", [9, -2])
def test_a_prepared_attempt_is_started_until_its_window_ends(harness, follow, monkeypatch, minutes):  # noqa: F811
    """Also when the worker that prepared it has a clock ahead of this one's."""
    native, tick = paused_run_the_tick_fails(harness, follow, monkeypatch)
    try:
        prepared = attempts(harness, "run-1")[1]
        age(harness, prepared, minutes)
        tick()
        assert attempts(harness, "run-1")[1]["started_at"]
    finally:
        native.__exit__(None, None, None)


def paused_run_the_tick_holds(harness, follow, gathers, monkeypatch, more_steps=()):  # noqa: F811
    """A paused run a tick completes, whose answer states a gap and is held for another gather."""
    gathers()
    monkeypatch.setattr(follow, "_decide_gap", plan_that_gathers(harness))
    harness.claim_gaps = {"All 37 rows were prepared.": "information_missing"}
    native, tick = paused_run_the_tick_fails(
        harness, follow, monkeypatch, claim_replies=[], more_steps=more_steps, enable_chat_orchestration_one_turn=True,
        enable_chat_orchestration_plan_revision=True, enable_chat_orchestration_gather_again=True,
    )
    holder, prepared = attempts(harness, "run-1")
    assert holder["failure"]["code"] == "answer_states_gap" and prepared["scheduler_starts"] is True
    return native, tick, holder, prepared


@pytest.mark.parametrize("cause", ["start_late", "newer_turn"])
def test_the_scheduler_gives_the_held_answer_when_the_next_attempt_is_too_late(
    harness, follow, gathers, monkeypatch, cause,  # noqa: F811
):
    native, tick, holder, prepared = paused_run_the_tick_holds(harness, follow, gathers, monkeypatch)
    try:
        age(harness, prepared, 11) if cause == "start_late" else ask_something_else(harness)
        calls = len(harness.model_calls)
        result, _, _ = tick()
        last = attempts(harness, "run-1")[-1]
        assert not result["errors"] and last["status"] == "completed", (result, last.get("failure"))
        assert "37 rows" in reply_of(harness, last)["content"] and len(harness.model_calls) == calls
        assert last["id"] == prepared["id"] and last["closed_for"] == cause
        assert shown(harness, "run-1") == [last["assistant_message_id"]]
        # It stands where the turn's reply stood, before a question asked since: the page and a later
        # turn's history both go by the time of a reply.
        assert reply_of(harness, last)["timestamp"] == reply_of(harness, holder)["timestamp"]
        if cause == "newer_turn":
            question = harness.messages.read_item("another-question", partition_key=CONVERSATION)
            page = importlib.import_module("functions_chat").sort_messages_by_thread(
                [question, reply_of(harness, last)],
            )
            assert [message["id"] for message in page] == [last["assistant_message_id"], "another-question"]
    finally:
        native.__exit__(None, None, None)


def turn_has_ended(harness, follow, last):  # noqa: F811
    """A new question is not held back, and asking again about the attempt gives nothing more."""
    routes = importlib.import_module("route_backend_orchestration")
    assert last["server_continuation_ended_at"]
    assert last["server_continuation_end_reason"] == "held_answer_given"
    assert routes._turn_in_progress(CONVERSATION, "owner", harness.settings, "another-turn") is None
    line, reply = attempts(harness, "run-1"), reply_of(harness, last)
    follow.follow_ended_attempt(last["id"], CONVERSATION, "owner", follow.scheduler_driver(harness.settings))
    assert attempts(harness, "run-1") == line and reply_of(harness, last) == reply


@pytest.mark.parametrize("left", ["file", "source"])
def test_the_turn_ends_when_the_attempt_that_held_the_answer_gives_it(
    harness, follow, gathers, monkeypatch, left,  # noqa: F811
):
    """Nothing could be prepared after the holder. The answer is an attempt of its own, which stays failed."""
    results = importlib.import_module("functions_orchestration_results")
    gathers()
    monkeypatch.setattr(follow, "_decide_gap", plan_that_gathers(harness))
    monkeypatch.setattr(follow, "_PREPARE_NEXT_PAUSE_SECONDS", 0)
    harness.claim_gaps = {"All 37 rows were prepared.": "information_missing"}

    def fail(*args, **options):
        if left == "source":
            monkeypatch.setattr(harness.execution, "read_result_document_citations", denied)
        raise RuntimeError("storage")

    def denied(*args, **options):
        raise results.ResultUnavailableError("result_external_source_unavailable")

    monkeypatch.setattr(follow, "prepare_retry", fail)
    native, _tick = paused_run_the_tick_fails(
        harness, follow, monkeypatch, claim_replies=[], more_steps=[render_step("file", "md")] if left == "file" else (),
        enable_chat_orchestration_one_turn=True, enable_chat_orchestration_plan_revision=True,
        enable_chat_orchestration_gather_again=True,
    )
    try:
        holder, last = attempts(harness, "run-1")
        assert last["status"] == "failed" and last["finalization_status"] == "saved"
        assert ("37 rows" in reply_of(harness, last)["content"]) is (left == "file")
        assert "37 rows" not in reply_of(harness, holder)["content"]
        turn_has_ended(harness, follow, last)
    finally:
        native.__exit__(None, None, None)


NEWER_ANSWER = "The other site lists nothing new."


def plan_the_newer_turn(harness):  # noqa: F811
    """The newer question's run, with the conversation as it stood when it was asked."""
    inputs = importlib.import_module("functions_orchestration_attempt_inputs")
    context = importlib.import_module("functions_orchestration_context")
    question = harness.messages.read_item("another-question", partition_key=CONVERSATION)
    snapshot = inputs._load_conversation_snapshot(
        CONVERSATION, "owner", harness.settings, before_message_id="another-question",
    )
    harness.create(
        [compose_step()], replies=[NEWER_ANSWER], final_response=input_binding("prepare"),
        run_id="run-2", plan_id="plan-2", turn_id="turn-2", user_message=question["content"],
        user_message_id=question["id"], resolved_message=question["content"], conversation_context=snapshot,
        user_message_fingerprint=context.normalize_history_message(question)["fingerprint"],
    )
    return [message["id"] for message in snapshot["messages"]]


def failed_and_not_followed(harness, follow, gathers, monkeypatch, *, held):  # noqa: F811
    """A tick failed the paused run, and its worker was lost before it asked what follows."""
    with monkeypatch.context() as lost:
        lost.setattr(follow, "follow_ended_attempt", lambda *args: None)
        if held:
            gathers()
            monkeypatch.setattr(follow, "_decide_gap", plan_that_gathers(harness))
            harness.claim_gaps = {"All 37 rows were prepared.": "information_missing"}
        native, _tick = paused_run_the_tick_fails(
            harness, follow, monkeypatch, enable_chat_orchestration_one_turn=True,
            **({"claim_replies": [], "enable_chat_orchestration_plan_revision": True,
                "enable_chat_orchestration_gather_again": True} if held else {}),
        )
    [failed] = attempts(harness, "run-1")
    assert failed["status"] == "failed" and not failed.get("follow_claimed_until")
    return native, lambda: follow.follow_ended_attempt(
        "run-1", CONVERSATION, "owner", follow.scheduler_driver(harness.settings),
    )


def late_writer(name, harness, follow, gathers, monkeypatch):  # noqa: F811
    """An earlier turn whose server still has something to do. Returns its end, the act, and if an answer is held."""
    if name in ("holder", "failed"):
        held = name == "holder"
        native, act = failed_and_not_followed(harness, follow, gathers, monkeypatch, held=held)
        return native, act, held
    if name == "prepared, nothing held":
        native, tick = paused_run_the_tick_fails(harness, follow, monkeypatch, enable_chat_orchestration_one_turn=True)
        return native, tick, False
    native, tick, _holder, prepared = paused_run_the_tick_holds(harness, follow, gathers, monkeypatch)
    if name == "ended delivery":
        saved = harness.runs.read_item(prepared["id"], partition_key=CONVERSATION)
        saved["plan"]["steps"][0]["arguments"]["instruction"] = "Look somewhere else."
        harness.runs.upsert_item(saved)
    if name == "signed in":
        monkeypatch.setattr(follow, "get_settings", lambda *args, **options: harness.settings)
        inputs = importlib.import_module("functions_orchestration_attempt_inputs")
        recovery = importlib.import_module("functions_orchestration_recovery")
        prepare = follow.prepare_held_answer

        def not_admitted(*args):
            raise inputs.AttemptRefused(
                {"error": "Refused.", "code": "recovery_unavailable", "reason_code": "recovery_changed"}, 409,
            )

        def only_ended(*args, **options):
            if options.get("ended_code") is None:
                raise recovery.RecoveryError("The saved steps changed.", code="recovery_unavailable")
            return prepare(*args, **options)

        # The newer turn's own admission is not the follower's.
        monkeypatch.setattr(follow, "_admit_attempt", not_admitted)
        monkeypatch.setattr(follow, "prepare_held_answer", only_ended)
        return native, lambda: follow.start_prepared_attempt(
            prepared, CONVERSATION, "owner", follow.request_driver(),
        ), True
    return native, tick, True


@pytest.mark.parametrize("newer", ["not_started", "running", "written_again"])
@pytest.mark.parametrize("writer", [
    "prepared", "prepared, nothing held", "ended delivery", "holder", "failed", "signed in",
])
def test_nothing_done_late_for_a_turn_changes_what_a_newer_one_read(
    harness, follow, gathers, monkeypatch, writer, newer,  # noqa: F811
):
    """The newer turn saved the conversation as it read it, and is refused when a message of it changed."""
    monkeypatch.setattr(follow, "_PREPARE_NEXT_PAUSE_SECONDS", 0)
    # Set before the runs: an attempt is bound to the settings it was planned with.
    harness.settings["conversation_history_limit"] = 10
    native, act, held = late_writer(writer, harness, follow, gathers, monkeypatch)
    try:
        earlier = attempts(harness, "run-1")
        ask_something_else(harness)
        read = plan_the_newer_turn(harness)
        assert earlier[0]["assistant_message_id"] in read
        before = {key: harness.messages.read_item(key, partition_key=CONVERSATION) for key in read}
        if newer == "running":
            harness.replies = [lambda: (act(), NEWER_ANSWER)[1]]
            harness.prepare().execute()
        elif newer == "written_again":
            harness.prepare().execute()
            act()
            saved = harness.runs.read_item("run-2", partition_key=CONVERSATION)
            harness.runs.upsert_item({**saved, "finalization_status": "pending", "message_saved": False})
            continuation = importlib.import_module("functions_orchestration_continuation")
            record, lease = continuation.claim_run_continuation(
                "run-2", "owner", CONVERSATION, authorize=lambda: harness.conversation,
                message_container=harness.messages, mode="delivery",
            )
            harness.execution.refresh_harness_delivery(record, settings=harness.settings, lease=lease)
        else:
            act()
            harness.prepare().execute()
        second = harness.runs.read_item("run-2", partition_key=CONVERSATION)
        assert (second["status"], second["finalization_status"]) == ("completed", "saved"), second.get("failure")
        assert NEWER_ANSWER in reply_of(harness, second)["content"]
        assert {key: harness.messages.read_item(key, partition_key=CONVERSATION) for key in read} == before
        # Nothing was started for the earlier turn, and it shows its answer, or its failure when it has none.
        line = attempts(harness, "run-1")
        assert len(line) == len(earlier) + (writer in ("ended delivery", "holder")) - (
            writer == "prepared, nothing held"
        )
        assert not harness.run_store.follow_claimed(line[-1])
        [message_id] = shown(harness, "run-1")
        content = harness.messages.read_item(message_id, partition_key=CONVERSATION)["content"]
        assert ("37 rows" in content) is held
        assert (message_id == line[-1]["assistant_message_id"]) if held else message_id in read
        assert line[-1]["status"] == ("completed" if held else "failed")
    finally:
        native.__exit__(None, None, None)


@pytest.mark.parametrize("state", ["writing", "written", "deciding", "decided", "ahead", "far ahead"])
def test_a_new_question_waits_while_a_reply_is_written_or_decided(harness, follow, state):  # noqa: F811
    routes = importlib.import_module("route_backend_orchestration")
    harness.settings["enable_chat_orchestration_one_turn"] = True
    harness.settings["enable_chat_orchestration_reactive_loop"] = True
    now = datetime.now(timezone.utc)
    soon = (now + timedelta(seconds=60)).isoformat()
    record = harness.create([compose_step()], replies=[], final_response=input_binding("prepare"))
    lease = {"token": "t", "claim_id": "c", "expires_at": soon}
    ahead = {"ahead": timedelta(minutes=2), "far ahead": timedelta(days=1)}
    fields = {
        "writing": {"status": "completed", "finalization_status": "pending", "execution_lease": lease},
        "written": {"status": "completed", "finalization_status": "saved", "execution_lease": None},
        "deciding": {"status": "failed", "follow_claimed_until": soon},
        "decided": {"status": "failed", "follow_claimed_until": soon, "server_continuation_ended_at": now.isoformat()},
    }.get(state) or {"status": "failed", "completed_at": (now + ahead[state]).isoformat()}
    harness.runs.upsert_item({**harness.runs.read_item(record["id"], partition_key=CONVERSATION), **fields})
    if state in ahead:
        routes_decide = lambda *args: ({"kind": "retry"}, None)  # noqa: E731
        with pytest.MonkeyPatch.context() as patched:
            patched.setattr(routes, "_automatic_continuation", routes_decide)
            busy = routes._turn_in_progress(CONVERSATION, "owner", harness.settings, "another-turn")
    else:
        busy = routes._turn_in_progress(CONVERSATION, "owner", harness.settings, "another-turn")
    assert busy == {"writing": "attempt_running", "deciding": "attempt_decided", "ahead": "attempt_decided"}.get(state)


def test_a_failed_run_is_asked_about_once_its_lost_worker_has_let_it_go(monkeypatch):
    """Asked while the lease stood, the follower recorded that nothing follows, for good."""
    task, order = FailingTask([ANSWER_FAILED]), []
    ready = task.runtime.verdict
    held = [importlib.import_module("functions_orchestration_waits").WaitVerdict("not_ready")]
    task.runtime = replace(
        task.runtime, verdict=lambda record: held.pop() if held else ready(record),
        follow=lambda record: order.append("asked"),
    )
    with pytest.raises(WorkflowChatExecutionError) as failure:
        execute_workflow_chat_task(
            {**deepcopy(WORKFLOW), "_task_try": 1}, {"enable_chat_orchestration": True},
            conversation_id="conversation", run_id="workflow-run", configuration=deepcopy(CONFIGURATION),
            check_cancelled=lambda: None, runtime=task.runtime, sleep=lambda seconds: order.append("waited"),
        )
    assert order == ["waited", "asked"] and failure.value.code == "provider_timeout"


@pytest.mark.parametrize("still_held", [1, 0])
def test_an_attempt_left_undecided_is_asked_about_again(monkeypatch, still_held):
    """A worker held it again between the task's look and the follower's, and may have let it go since."""
    task, order = FailingTask([ANSWER_FAILED]), []
    ready = task.runtime.verdict
    not_ready = importlib.import_module("functions_orchestration_waits").WaitVerdict("not_ready")
    held = []

    def ask(record):
        order.append("asked")
        if len(order) == 1:
            held.extend([not_ready] * still_held)
            return True
        return False

    task.runtime = replace(
        task.runtime, verdict=lambda record: held.pop() if held else ready(record), follow=ask,
    )
    with pytest.raises(WorkflowChatExecutionError) as failure:
        execute_workflow_chat_task(
            {**deepcopy(WORKFLOW), "_task_try": 1}, {"enable_chat_orchestration": True},
            conversation_id="conversation", run_id="workflow-run", configuration=deepcopy(CONFIGURATION),
            check_cancelled=lambda: None, runtime=task.runtime, sleep=lambda seconds: order.append("waited"),
        )
    assert order == ["asked", "waited", *["waited"] * still_held, "asked"] and failure.value.code == "provider_timeout"


def test_an_attempt_that_stays_undecided_is_asked_about_once_a_look_until_the_wait_ends():
    """Leaving it for later cannot be saved either, so the follower never says that it was decided."""
    module = importlib.import_module("functions_workflow_chat_execution")
    task, order, now = FailingTask([ANSWER_FAILED]), [], [0.0]

    def ask(_record):
        order.append("asked")
        assert len(order) < 200, "It asks without an end."
        return True

    def wait(seconds):
        order.append("waited")
        now[0] += seconds

    task.runtime = replace(task.runtime, follow=ask)
    with pytest.raises(WorkflowChatExecutionError) as failure:
        execute_workflow_chat_task(
            {**deepcopy(WORKFLOW), "_task_try": 1}, {"enable_chat_orchestration": True},
            conversation_id="conversation", run_id="workflow-run", configuration=deepcopy(CONFIGURATION),
            check_cancelled=lambda: None, runtime=task.runtime, sleep=wait, clock=lambda: now[0],
        )
    looks = order.count("waited")
    assert order == [*["asked", "waited"] * looks, "asked"] and now[0] >= module.UNSAVED_WAIT_SECONDS
    assert str(failure.value) == str(module._unsaved_outcome())


@pytest.mark.parametrize("failures", [1, 3])
def test_a_conversation_that_cannot_be_read_does_not_lose_the_held_answer(
    harness, follow, gathers, monkeypatch, failures,  # noqa: F811
):
    """The scheduler asks about a failed run once. What it cannot read must not end the turn without its answer."""
    monkeypatch.setattr(follow, "_PREPARE_NEXT_PAUSE_SECONDS", 0)
    native, ask = failed_and_not_followed(harness, follow, gathers, monkeypatch, held=True)
    try:
        # The person moved on, so nothing may be started, read or not.
        ask_something_else(harness)
        real, failed = follow._conversation_source_scopes, []

        def read(*args, **options):
            if len(failed) < failures:
                failed.append(True)
                raise RuntimeError("storage")
            return real(*args, **options)

        monkeypatch.setattr(follow, "_conversation_source_scopes", read)
        ask()
        assert len(failed) == failures
        holder, last = attempts(harness, "run-1")
        assert last["hold_delivery"] and (last["status"], last["finalization_status"]) == ("completed", "saved")
        assert "37 rows" in reply_of(harness, last)["content"]
        assert shown(harness, "run-1") == [last["assistant_message_id"]]
        line = attempts(harness, "run-1")
        ask()
        assert attempts(harness, "run-1") == line
    finally:
        native.__exit__(None, None, None)


@pytest.mark.parametrize("returns", [False, True])
def test_a_failed_attempt_still_held_is_left_undecided_only_by_a_driver_that_returns(
    harness, follow, monkeypatch, returns,  # noqa: F811
):
    """Nobody asks after the scheduler or a request, so the turn ends there and the person has their retry."""
    monkeypatch.setattr(follow, "_CONTINUATION_RELEASE_PAUSE_SECONDS", 0)
    harness.settings["enable_chat_orchestration_reactive_loop"] = True
    record = harness.create([compose_step()], replies=[], final_response=input_binding("prepare"))
    now = datetime.now(timezone.utc)
    lease = {"token": "t", "claim_id": "c", "expires_at": (now + timedelta(seconds=60)).isoformat()}
    harness.runs.upsert_item({
        **harness.runs.read_item(record["id"], partition_key=CONVERSATION), "status": "failed",
        "started_at": now.isoformat(), "completed_at": now.isoformat(), "execution_lease": lease,
        "checkpoint_version": importlib.import_module("functions_orchestration_checkpoints").CHECKPOINT_VERSION,
        "execution_binding": "a" * 64,
    })
    harness.settings["enable_chat_orchestration_turn_ledger"] = True
    driver = replace(follow.scheduler_driver(harness.settings), returns=returns)
    follow.follow_ended_attempt(record["id"], CONVERSATION, "owner", driver)
    [only] = attempts(harness, record["id"])
    # The turn's one record is written when the turn has ended, and not by a look that decided nothing.
    assert bool(only.get("server_continuation_ended_at")) is not returns
    assert bool(only.get("turn_recorded_at")) is not returns
    assert bool(only.get("follow_claimed_until")) is not returns


def test_only_a_workflows_pass_asks_about_a_failed_attempt_again(follow, monkeypatch):
    monkeypatch.setattr(follow, "current_workflow_identity", lambda *args: object())
    assert follow.workflow_driver("owner", CONVERSATION, {}).returns
    assert not follow.scheduler_driver({}).returns and not follow.request_driver().returns


def test_a_task_reports_its_runs_own_failure_and_not_an_earlier_refusal():
    execution = importlib.import_module("functions_workflow_chat_execution")
    record = {
        "failure": {"code": "steps_after_answer_not_run"}, "start_refusal_code": "recovery_unavailable",
        "started_at": "2026-12-23T00:00:00+00:00",
    }
    assert execution._chat_run_failure(record).code == "steps_after_answer_not_run"
    assert execution._chat_run_failure({**record, "started_at": None}).code == "recovery_unavailable"


def test_a_held_answer_is_given_without_the_file_that_was_to_be_made_from_it(
    harness, follow, gathers, monkeypatch,  # noqa: F811
):
    """The answer is shown, and the attempt says that its file is missing."""
    native, tick, _holder, prepared = paused_run_the_tick_holds(
        harness, follow, gathers, monkeypatch, more_steps=[render_step("file", "md")],
    )
    try:
        age(harness, prepared, 11)
        result, _, _ = tick()
        last = attempts(harness, "run-1")[-1]
        assert not result["errors"], result["errors"]
        assert (last["status"], last["outcome"], last["finalization_status"]) == ("failed", "partial", "saved")
        assert last["closed_for"] == "start_late" and last["failure"]["code"] == "steps_after_answer_not_run"
        assert "37 rows" in reply_of(harness, last)["content"]
        assert {row["step_id"]: row["status"] for row in last["execution_steps"]}["prepare"] == "completed"
        turn_has_ended(harness, follow, last)
        # The answer's step has no checkpoint to go on from, so no retry is offered that would be refused.
        assert harness.recovery.recovery_projection(last)["reason_code"] == "checkpoint_unavailable"
    finally:
        native.__exit__(None, None, None)


def test_the_scheduler_gives_the_held_answer_when_every_start_is_refused(
    harness, follow, gathers, monkeypatch,  # noqa: F811
):
    native, tick, _holder, prepared = paused_run_the_tick_holds(harness, follow, gathers, monkeypatch)
    try:
        asked = refuse(follow, monkeypatch)
        tick()
        delivery = attempts(harness, "run-1")[-1]
        assert delivery["hold_delivery"] and delivery["started_at"] is None
        tick()
        last = attempts(harness, "run-1")[-1]
        assert last["id"] == delivery["id"] and asked == [prepared["id"], delivery["id"]]
        assert last["status"] == "completed" and "37 rows" in reply_of(harness, last)["content"]
    finally:
        native.__exit__(None, None, None)


@pytest.mark.parametrize("fault", ["refused", "not_prepared"])
def test_a_signed_in_request_gives_the_held_answer_too(
    harness, follow, gathers, monkeypatch, fault,  # noqa: F811
):
    """The next attempt's saved context changed. The attempt that delivers the answer cannot run either."""
    native, _tick, holder, prepared = paused_run_the_tick_holds(harness, follow, gathers, monkeypatch)
    try:
        inputs = importlib.import_module("functions_orchestration_attempt_inputs")
        recovery = importlib.import_module("functions_orchestration_recovery")
        monkeypatch.setattr(follow, "get_settings", lambda *args, **options: harness.settings)
        monkeypatch.setattr(follow, "_PREPARE_NEXT_PAUSE_SECONDS", 0)
        asked, real, calls = [], follow.prepare_held_answer, len(harness.model_calls)

        def admit(data, *args):
            asked.append(data["run_id"])
            raise inputs.AttemptRefused({
                "error": "Refused.", "code": "recovery_unavailable",
                "reason_code": "recovery_changed" if len(asked) == 1 else "not_now",
            }, 409)

        def prepare(*args, **options):
            if fault == "not_prepared" and options.get("ended_code") is None:
                raise recovery.RecoveryError("The saved steps changed.", code="recovery_unavailable")
            return real(*args, **options)

        monkeypatch.setattr(follow, "_admit_attempt", admit)
        monkeypatch.setattr(follow, "prepare_held_answer", prepare)
        follow.start_prepared_attempt(prepared, CONVERSATION, "owner", follow.request_driver())
        last = attempts(harness, "run-1")[-1]
        assert last["status"] == "completed" and "37 rows" in reply_of(harness, last)["content"], last.get("failure")
        assert asked == [prepared["id"], last["id"]][:2 if fault == "refused" else 1]
        assert len(harness.model_calls) == calls
        assert shown(harness, "run-1") == [last["assistant_message_id"]]
    finally:
        native.__exit__(None, None, None)


def test_a_held_answer_whose_publication_was_lost_is_published_by_a_later_tick(
    harness, follow, gathers, monkeypatch,  # noqa: F811
):
    native, tick, _holder, prepared = paused_run_the_tick_holds(harness, follow, gathers, monkeypatch)
    try:
        age(harness, prepared, 11)
        monkeypatch.setattr(follow, "_PREPARE_NEXT_PAUSE_SECONDS", 0)
        with monkeypatch.context() as outage:
            outage.setattr(
                harness.execution, "refresh_harness_delivery",
                lambda *args, **options: (_ for _ in ()).throw(TimeoutError("storage")),
            )
            tick()
        pending = attempts(harness, "run-1")[-1]
        assert (pending["status"], pending["finalization_status"]) == ("completed", "pending")
        harness.runs.upsert_item({
            **harness.runs.read_item(pending["id"], partition_key=CONVERSATION), "execution_lease": None,
        })
        tick()
        assert "37 rows" in reply_of(harness, attempts(harness, "run-1")[-1])["content"]
    finally:
        native.__exit__(None, None, None)


# --- storage fails while the held answer is saved (1.0.417) -------------------------------------------------


# More than the writes that giving a held answer makes; a test below holds the count to it.
WRITES = 14


class Outage:
    """Storage that refuses every write from one of them on, while a held answer is given.

    ``saving`` keeps the outage to the writes that save the answer, so everything else is still saved.
    """

    def __init__(self, harness, follow, monkeypatch, at, *, saving=False):  # noqa: F811
        self.at, self.over, self.writes, self.refused = at, False, 0, 0
        self.saving, self.inside, self.began = saving, 0, False
        for name in ("_PREPARE_NEXT_PAUSE_SECONDS", "_CONTINUATION_RELEASE_PAUSE_SECONDS"):
            monkeypatch.setattr(follow, name, 0)
        for container in (harness.runs, harness.steps, harness.messages):
            for name in ("create_item", "replace_item", "upsert_item", "execute_item_batch"):
                monkeypatch.setattr(container, name, self.guarded(getattr(container, name)))
        for name in ("prepare_held_answer", "settle_held_answer") if saving else ("_publish_held_answer",):
            monkeypatch.setattr(follow, name, self.region(getattr(follow, name)))

    def region(self, function):
        def run(*args, **options):
            if self.saving and function.__name__ == "prepare_held_answer" and options.get("ended_code") is None:
                return function(*args, **options)
            self.inside, self.began = self.inside + 1, True
            if self.saving:
                self.writes = 0
            try:
                return function(*args, **options)
            finally:
                self.inside -= 1
        return run

    def guarded(self, write):
        def attempt(*args, **options):
            # Once down, storage is down for whatever is written next, until it is back.
            if not self.over and (self.inside or (self.refused and not self.saving)):
                self.writes += 1
                if self.writes > self.at:
                    self.refused += 1
                    raise ServiceRequestError("storage")
            return write(*args, **options)
        return attempt


def later(harness):  # noqa: F811
    """Whatever a run still waits for has passed: a lease, a claim, the wait before the next look."""
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    for key, saved in list(harness.runs.items.items()):
        moved = {name: past for name in ("follow_claimed_until", "scheduler_not_before") if saved.get(name)}
        if moved or saved.get("execution_lease"):
            harness.runs.items[key] = {**saved, **moved, "execution_lease": None}


def no_attempt_can_be_prepared(follow, monkeypatch):  # noqa: F811
    monkeypatch.setattr(
        follow, "_prepare_next_attempt", lambda *args: (_ for _ in ()).throw(follow._NotPrepared("follow_failed")),
    )


def turn_that_holds(name, harness, follow, gathers, monkeypatch):  # noqa: F811
    """A chat turn whose held answer is to be given now, by the attempt that stands last. Returns its end and the act."""
    if name == "the holder":
        turn = failed_and_not_followed(harness, follow, gathers, monkeypatch, held=True)
        no_attempt_can_be_prepared(follow, monkeypatch)
        return turn
    native, tick, _holder, prepared = paused_run_the_tick_holds(harness, follow, gathers, monkeypatch)
    if name != "never started, its delivery can run":
        no_attempt_can_be_prepared(follow, monkeypatch)
    saved = harness.runs.read_item(prepared["id"], partition_key=CONVERSATION)
    if name in ("never started, another plan", "ran and failed"):
        saved["plan"]["steps"][0]["arguments"]["instruction"] = "Look somewhere else."
    if name == "ran and failed":
        now = datetime.now(timezone.utc).isoformat()
        saved.update({
            "status": "failed", "outcome": "failed", "started_at": now, "completed_at": now,
            "assistant_message_created_at": now, "server_continuation": False, "closed_for": "run_timeout",
            "finalization_status": "saved", "message_saved": True,
        })
    harness.runs.upsert_item(saved)
    if name == "ran and failed":
        return native, lambda: follow.follow_ended_attempt(
            prepared["id"], CONVERSATION, "owner", follow.scheduler_driver(harness.settings),
        )
    age(harness, prepared, 11)
    return native, tick


TURNS = ["the holder", "never started", "never started, another plan", "ran and failed"]


def answers(harness, first_id):  # noqa: F811
    return [
        message for message in harness.messages.items.values()
        if message.get("role") == "assistant" and "37 rows" in str(message.get("content"))
    ]


@pytest.mark.parametrize("at", range(WRITES))
@pytest.mark.parametrize("turn", [*TURNS, "never started, its delivery can run"])
def test_a_chat_turn_gets_its_held_answer_whichever_write_storage_failed_at(
    harness, follow, gathers, monkeypatch, turn, at,  # noqa: F811
):
    """Storage goes down at that write and is back later. A tick then gives the answer, once."""
    from test_orchestration_harness_scheduler import tick as scheduler_tick

    native, act = turn_that_holds(turn, harness, follow, gathers, monkeypatch)
    try:
        calls = len(harness.model_calls)
        outage = Outage(harness, follow, monkeypatch, at)
        act()
        assert outage.began
        outage.over = True
        for _look in range(3):
            later(harness)
            scheduler_tick(harness, max_outputs=0)
        last = attempts(harness, "run-1")[-1]
        assert last["status"] == "completed" and last["finalization_status"] == "saved", last.get("failure")
        assert len(answers(harness, "run-1")) == 1 and "37 rows" in reply_of(harness, last)["content"]
        assert len(harness.model_calls) == calls
        if turn in TURNS:
            turn_has_ended(harness, follow, last)
        assert scheduler_tick(harness, max_outputs=0)[0]["runs"] == []
        if at == WRITES - 1:
            assert not outage.refused, "Giving a held answer makes more writes than this test fails."
    finally:
        native.__exit__(None, None, None)


@pytest.mark.parametrize("at", range(5))
@pytest.mark.parametrize("turn", TURNS[:3])
def test_a_chat_turn_whose_held_answer_is_never_saved_ends_with_a_retry_that_works(
    harness, follow, gathers, monkeypatch, turn, at,  # noqa: F811
):
    """One write of the answer is refused each time. The server comes back a few times, then gives the retry back."""
    from test_orchestration_harness_scheduler import tick as scheduler_tick

    routes = importlib.import_module("route_backend_orchestration")
    native, act = turn_that_holds(turn, harness, follow, gathers, monkeypatch)
    try:
        outage = Outage(harness, follow, monkeypatch, at, saving=True)
        act()
        if not outage.refused:
            # This way of saving it makes fewer writes.
            assert answers(harness, "run-1") and at >= 3
            return
        looks = 0
        while not attempts(harness, "run-1")[-1].get("server_continuation_ended_at"):
            assert answers(harness, "run-1") == []
            # The attempt before the last one changes only when its retry is given back.
            open_attempt = attempts(harness, "run-1")[-1]
            assert open_attempt["follow_tries"] == looks + 1
            assert open_attempt["scheduler_not_before"] > datetime.now(timezone.utc).isoformat()
            # The person's next question does not wait for it.
            assert routes._turn_in_progress(CONVERSATION, "owner", harness.settings, "another-turn") is None
            assert scheduler_tick(harness, max_outputs=0)[0]["runs"] == []
            later(harness)
            result, _, _ = scheduler_tick(harness, max_outputs=0)
            assert not result["errors"], result["errors"]
            looks += 1
            assert looks <= harness.run_store.FOLLOW_TRIES
        assert looks == harness.run_store.FOLLOW_TRIES
        [last] = attempts(harness, "run-1")
        assert last["started_at"] and harness.recovery.recovery_projection(last)["eligible"] is True
        reply = reply_of(harness, last)
        assert reply["content"].endswith("Retry delivers the answer as it stands.")
        retried = harness.recovery.prepare_retry(
            last["id"], "owner", {
                "conversation_id": CONVERSATION, "submission_id": "their-retry", "expected_version": last["recovery_version"],
            }, authorize=lambda: harness.conversation, message_container=harness.messages,
            validate=lambda record: follow._validate_retry_context(record, "owner", harness.settings, preparing=True),
        )
        assert (retried["status"], retried["retry_of_run_id"]) == ("awaiting_approval", last["id"])
        assert retried.get("follow_tries") is None and retried.get("scheduler_not_before") is None
    finally:
        native.__exit__(None, None, None)


@pytest.mark.parametrize("fails, times", [
    ("the write", 1), ("the reply to the write", 1), ("a read before it", 1), ("the write", 7), ("a read before it", 7),
])
@pytest.mark.parametrize("turn", ["never started", "never started, another plan"])
def test_a_turn_does_not_end_before_its_retry_is_given_back(
    harness, follow, gathers, monkeypatch, turn, fails, times,  # noqa: F811
):
    """The answer can no longer be given. Storage fails while the retry goes back to the attempt that ran."""
    from test_orchestration_harness_scheduler import tick as scheduler_tick

    monkeypatch.setattr(follow, "_PREPARE_NEXT_PAUSE_SECONDS", 0)
    monkeypatch.setattr(harness.run_store, "FOLLOW_TRIES", 0)
    native, act = turn_that_holds(turn, harness, follow, gathers, monkeypatch)
    recovery, failed = harness.recovery, []
    give_back, owned = follow.return_unstarted_retry, recovery._owned

    def fail(*_args, **_options):
        if len(failed) < times:
            failed.append(True)
            raise ServiceRequestError("storage")

    def returning(*args, **options):
        with monkeypatch.context() as storage:
            if fails == "a read before it":
                storage.setattr(recovery, "_owned", lambda *inner, **more: (fail(), owned(*inner, **more))[1])
            else:
                hook = "before_batch" if fails == "the write" else "after_batch"
                storage.setattr(harness.runs, hook, fail, raising=False)
            return give_back(*args, **options)

    monkeypatch.setattr(follow, "return_unstarted_retry", returning)
    for saves in ("prepare_held_answer", "settle_held_answer"):
        monkeypatch.setattr(follow, saves, lambda *args, **options: (_ for _ in ()).throw(ServiceRequestError("storage")))
    try:
        act()
        looks = 0
        while not attempts(harness, "run-1")[-1].get("server_continuation_ended_at"):
            # Open for a later look, and not before its wait is over.
            assert scheduler_tick(harness, max_outputs=0)[0]["runs"] == []
            later(harness)
            assert harness.run_store.follow_left_open(attempts(harness, "run-1")[-1])
            scheduler_tick(harness, max_outputs=0)
            looks += 1
            assert looks <= 3
        assert len(failed) == times and looks == times // 3
        [last] = attempts(harness, "run-1")
        assert last["started_at"] and recovery.recovery_projection(last)["eligible"] is True
        assert reply_of(harness, last)["content"].endswith("Retry delivers the answer as it stands.")
        assert scheduler_tick(harness, max_outputs=0)[0]["runs"] == []
    finally:
        native.__exit__(None, None, None)


def test_a_worker_lost_after_it_gave_the_retry_back_leaves_a_turn_that_is_looked_at_again(
    harness, follow, gathers, monkeypatch,  # noqa: F811
):
    from test_orchestration_harness_scheduler import tick as scheduler_tick

    native, _act = turn_that_holds("never started", harness, follow, gathers, monkeypatch)
    try:
        prepared = attempts(harness, "run-1")[-1]
        assert follow.close_server_continuation(
            prepared["id"], "owner", CONVERSATION, authorize=lambda: None, closed_for="start_late",
        ) == "closed"
        # The claim that the attempt that ran was followed under is over.
        later(harness)
        assert follow.return_unstarted_retry(prepared["id"], "owner", CONVERSATION, authorize=lambda: None) == "run-1"
        # The reply still says that the next attempt follows, so a new question waits for this claim.
        assert harness.run_store.follow_claimed(attempts(harness, "run-1")[-1])
        assert scheduler_tick(harness, max_outputs=0)[0]["runs"] == []
        later(harness)
        assert [row["action"] for row in scheduler_tick(harness, max_outputs=0)[0]["runs"]] == ["follow"]
        last = attempts(harness, "run-1")[-1]
        assert len(answers(harness, "run-1")) == 1 and last["finalization_status"] == "saved"
        turn_has_ended(harness, follow, last)
    finally:
        native.__exit__(None, None, None)


def task_with_storage_failing(held, follow, monkeypatch, at, **options):  # noqa: F811
    monkeypatch.setattr(follow, "prepare_retry", lambda *args, **options: (_ for _ in ()).throw(RuntimeError("storage")))
    return Outage(held, follow, monkeypatch, at, **options), lambda **facts: run_task(
        held, sleep=lambda seconds: later(held), **facts,
    )


@pytest.mark.parametrize("at", range(WRITES))
def test_a_task_gets_its_held_answer_whichever_write_storage_failed_at(held, follow, monkeypatch, at):  # noqa: F811
    """Its next pass gives the answer: the run was left undecided, and never ended without it."""
    outage, run = task_with_storage_failing(held, follow, monkeypatch, at)
    try:
        result = run()
    except Exception:
        assert outage.refused
        outage.over = True
        later(held)
        result = run()
    assert outage.began and result["reply"].startswith(GAP)
    assert result["orchestration_run_id"] == attempts(held, FIRST)[-1]["id"] and len(held.model_calls) == 2
    if at == WRITES - 1:
        assert not outage.refused, "Giving a held answer makes more writes than this test fails."


@pytest.mark.parametrize("at", range(3))
def test_a_task_whose_held_answer_is_never_saved_ends_and_its_next_try_works(held, follow, monkeypatch, at):  # noqa: F811
    outage, run = task_with_storage_failing(held, follow, monkeypatch, at, saving=True)
    with pytest.raises(WorkflowChatExecutionError):
        run()
    [ended] = attempts(held, FIRST)
    assert ended["follow_tries"] == held.run_store.FOLLOW_TRIES and ended["server_continuation_ended_at"]
    outage.over = True
    held.replies = [plan_reply(), GAP]
    result = run(task_try=2)
    assert result["reply"].startswith(GAP) and attempts(held, FIRST) == [ended]


def test_a_write_whose_reply_was_lost_gives_the_held_answer_once(
    harness, follow, gathers, monkeypatch,  # noqa: F811
):
    """The answer was saved and the reply to that write, and the look after it, were lost."""
    native, act = turn_that_holds("the holder", harness, follow, gathers, monkeypatch)
    try:
        monkeypatch.setattr(follow, "_PREPARE_NEXT_PAUSE_SECONDS", 0)
        recovery, lost = harness.recovery, []

        def reply_lost():
            lost.append(True)
            raise ServiceRequestError("reply lost")

        owned = recovery._owned

        def read(*args, **options):
            if len(lost) == 1:
                lost.append(True)
                raise ServiceRequestError("storage")
            return owned(*args, **options)

        # Raised once the batch is committed.
        harness.runs.after_batch = reply_lost
        monkeypatch.setattr(recovery, "_owned", read)
        act()
        _holder, last = attempts(harness, "run-1")
        assert len(lost) == 2 and last["finalization_status"] == "saved"
        assert len(answers(harness, "run-1")) == 1
        turn_has_ended(harness, follow, last)
    finally:
        native.__exit__(None, None, None)


@pytest.mark.parametrize("recovery_on", [True, False])
def test_a_decision_a_lost_worker_left_open_is_made_by_a_later_tick(
    harness, follow, gathers, monkeypatch, recovery_on,  # noqa: F811
):
    from test_orchestration_harness_scheduler import tick as scheduler_tick

    native, _act = failed_and_not_followed(harness, follow, gathers, monkeypatch, held=True)
    try:
        assert harness.run_store.claim_run_follow("run-1", "owner", CONVERSATION) == "claimed"
        # Another worker decides while the claim stands.
        assert scheduler_tick(harness, max_outputs=0)[0]["runs"] == []
        later(harness)
        ask_something_else(harness)
        harness.settings["enable_chat_orchestration_reactive_loop"] = recovery_on
        result, _, _ = scheduler_tick(harness, max_outputs=0)
        assert [row["action"] for row in result["runs"]] == ["follow"] and not result["errors"]
        last = attempts(harness, "run-1")[-1]
        assert last["server_continuation_end_reason"] == ("held_answer_given" if recovery_on else "disabled")
        assert bool(answers(harness, "run-1")) is recovery_on
        assert scheduler_tick(harness, max_outputs=0)[0]["runs"] == []
    finally:
        native.__exit__(None, None, None)


@pytest.mark.parametrize("turn", ["never started", "never started, another plan"])
def test_a_decision_left_open_ends_with_a_retry_offered_when_next_attempts_are_turned_off(
    harness, follow, gathers, monkeypatch, turn,  # noqa: F811
):
    """The worker was lost right after it ended the prepared attempt, and the setting was turned off since.

    Only that the retry is offered is checked. Preparing it is refused, as on any turn: the saved steps
    are bound to the settings they ran under, and the person asks again.
    """
    from test_orchestration_harness_scheduler import tick as scheduler_tick

    native, _act = turn_that_holds(turn, harness, follow, gathers, monkeypatch)
    try:
        [ran, prepared] = attempts(harness, "run-1")
        assert follow.close_server_continuation(
            prepared["id"], "owner", CONVERSATION, authorize=lambda: None, closed_for="start_late",
        ) == "closed"
        harness.settings["enable_chat_orchestration_reactive_loop"] = False
        result, _, _ = scheduler_tick(harness, max_outputs=0)
        assert [row["action"] for row in result["runs"]] == ["follow"] and not result["errors"]
        ended = harness.runs.read_item(ran["id"], partition_key=CONVERSATION)
        assert ended["server_continuation_ended_at"] and not ended.get("latest_attempt_run_id")
        assert harness.recovery.recovery_projection(ended)["eligible"] is True
        assert scheduler_tick(harness, max_outputs=0)[0]["runs"] == []
    finally:
        native.__exit__(None, None, None)


def test_a_reply_that_cannot_be_settled_is_not_looked_at_sooner_or_more_often_with_next_attempts_off(
    harness, follow, gathers, monkeypatch,  # noqa: F811
):
    from test_orchestration_harness_scheduler import tick as scheduler_tick

    native, _act = failed_and_not_followed(harness, follow, gathers, monkeypatch, held=False)
    try:
        assert harness.run_store.claim_run_follow("run-1", "owner", CONVERSATION) == "claimed"
        later(harness)
        harness.settings["enable_chat_orchestration_reactive_loop"] = False
        monkeypatch.setattr(
            follow, "_settle_attempt_reply", lambda *args, **options: (_ for _ in ()).throw(RuntimeError("storage")),
        )
        looks = 0
        while scheduler_tick(harness, max_outputs=0)[0]["runs"]:
            looks += 1
            assert looks <= harness.run_store.FOLLOW_TRIES + 1
            # Not before its wait is over.
            assert scheduler_tick(harness, max_outputs=0)[0]["runs"] == []
            later(harness)
        [ended] = attempts(harness, "run-1")
        assert looks == harness.run_store.FOLLOW_TRIES + 1
        assert ended["server_continuation_end_reason"] == "disabled"
    finally:
        native.__exit__(None, None, None)


def test_a_reply_that_could_not_say_who_acts_next_is_settled_by_a_later_tick(
    harness, follow, gathers, monkeypatch,  # noqa: F811
):
    """Nothing is held and the conversation cannot be read, so the reply still said that the next attempt follows."""
    from test_orchestration_harness_scheduler import tick as scheduler_tick

    monkeypatch.setattr(follow, "_PREPARE_NEXT_PAUSE_SECONDS", 0)
    native, act = failed_and_not_followed(harness, follow, gathers, monkeypatch, held=False)
    try:
        [failed] = attempts(harness, "run-1")
        harness.runs.items[(CONVERSATION, "run-1")]["completed_at"] = (
            datetime.fromisoformat(failed["completed_at"]) - timedelta(minutes=11)
        ).isoformat()
        before = reply_of(harness, failed)["content"]
        with monkeypatch.context() as outage:
            outage.setattr(
                follow, "_conversation_source_scopes", lambda *args, **options: (_ for _ in ()).throw(RuntimeError("storage")),
            )
            act()
        [open_attempt] = attempts(harness, "run-1")
        assert not open_attempt.get("server_continuation_ended_at") and open_attempt["follow_tries"] == 1
        assert reply_of(harness, open_attempt)["content"] == before
        later(harness)
        scheduler_tick(harness, max_outputs=0)
        [last] = attempts(harness, "run-1")
        assert last["server_continuation_end_reason"] == "start_late"
        settled = reply_of(harness, last)
        assert settled["content"] != before
        assert settled["metadata"]["orchestration"]["turn_disposition"] == "person_may_act"
        assert harness.recovery.recovery_projection(last)["eligible"] is True
    finally:
        native.__exit__(None, None, None)


# --- a run with an action step, continued after the server's form ------------------------------------------


def waiting_form(harness, follow, monkeypatch, **settings):  # noqa: F811
    """A run that waits on the server's form before an email, whose answer's check then fails."""
    from test_orchestration_step_field_form import World, one_email

    harness.continuation = importlib.import_module("functions_orchestration_continuation")
    world = World(harness, monkeypatch)
    inputs = importlib.import_module("functions_orchestration_attempt_inputs")
    monkeypatch.setattr(inputs, "resolve_action_catalog", lambda *args, **facts: deepcopy(world.catalog))
    failed_run(harness, **settings)
    one_email(world)
    world.start()
    assert harness.read()["status"] == "waiting"
    harness.claim_replies = UNREADABLE_CHECK * 4
    return world


def test_a_form_the_scheduler_ends_is_followed_only_with_what_it_holds(harness, follow, monkeypatch):  # noqa: F811
    from test_orchestration_harness_scheduler import tick

    form = waiting_form(harness, follow, monkeypatch, require_member_of_orchestration_user=True)
    form.expire()
    result, _queries, _logs = tick(harness)
    [only] = attempts(harness, "run-1")
    assert result["errors"] == [] and only["status"] == "failed", (result, only.get("failure"))
    assert only["server_continuation_end_reason"] == "driver_without_roles"
    assert harness.recovery.recovery_projection(only)["eligible"] is True and form.made == []


def test_a_form_the_person_answers_is_followed_by_their_request(harness, follow, monkeypatch):  # noqa: F811
    form = waiting_form(harness, follow, monkeypatch)
    form.answer({form.named("to_recipients"): "reader@example.test"})
    form.continue_answered()
    assert harness.read()["status"] == "failed" and len(form.made) == 1
    prepared = []
    monkeypatch.setattr(follow, "get_settings", lambda: harness.settings)
    monkeypatch.setattr(follow, "_start_and_run", lambda child, *args, **facts: prepared.append(child) or False)
    follow.follow_ended_attempt("run-1", CONVERSATION, "owner", follow.request_driver())
    [first, second] = attempts(harness, "run-1")
    # The email was sent once and is kept; only the answer is written again.
    assert prepared[0]["id"] == second["id"] and len(form.made) == 1
    assert not first.get("server_continuation_end_reason")


def test_a_task_whose_next_attempt_would_act_as_the_person_is_not_followed(
    harness, workflow_harness, monkeypatch,  # noqa: F811
):
    """An action that only reads fails, so the same plan again would run it, as the person."""
    from test_orchestration_step_field_form import ACTION, World

    world = World(harness, monkeypatch)
    world.catalog = [deepcopy(ACTION)]
    contexts = importlib.import_module("functions_orchestration_context")
    monkeypatch.setattr(contexts, "resolve_action_catalog", lambda *args, **facts: deepcopy(world.catalog))

    async def invoke(action_ref, task, context, *, on_read_only, **facts):
        on_read_only()
        raise TimeoutError("The telemetry service did not answer.")

    monkeypatch.setattr(importlib.import_module("functions_orchestration_actions"), "invoke_action", invoke)
    read = {
        "step_id": "read", "capability_id": "action_invoke", "title": "Read the telemetry",
        "arguments": {"action_ref": ACTION["action_ref"], "task": "Read the latest samples."},
    }
    harness.replies = [json.dumps({"steps": [read, compose_step("answer", inputs={
        "read": {"binding": input_binding("read", "prepared"), "allow_partial": False},
    })], "final_response": input_binding("answer")})]
    with pytest.raises(WorkflowChatExecutionError):
        run_task(harness)
    [only] = attempts(harness, FIRST)
    assert only["server_continuation_end_reason"] == "driver_without_session", only.get("failure")


# --- the identity a workflow's work is given -------------------------------------------------------------


def test_work_handed_on_is_refused_once_the_task_has_ended(workflow_harness, follow):  # noqa: F811
    with workflow_chat_identity(WORKFLOW, CONVERSATION):
        carried = follow.workflow_driver("owner", CONVERSATION, {}).carry(lambda: "done")
        assert carried() == "done"
    with pytest.raises(PermissionError):
        carried()
    workflow_scope_check()()


def test_a_task_is_followed_inside_the_runners_own_request_context(workflow_harness, monkeypatch):  # noqa: F811
    """The runner pushes a request context with an assembled session for its worker."""
    from flask import has_request_context, session

    harness = workflow_harness  # noqa: F811
    runner = importlib.import_module("functions_workflow_runner")
    monkeypatch.setattr(runner, "_workflow_owner_identity", lambda user_id: ("", ""))
    # A session makes the settings read look for the person's picture, which is on the network.
    authentication = importlib.import_module("functions_authentication")
    monkeypatch.setattr(authentication, "get_user_profile_image", lambda *args, **kwargs: None)
    prepared = []
    real = harness.execution.prepare_harness_execution
    monkeypatch.setattr(
        harness.execution, "prepare_harness_execution",
        lambda record, **options: prepared.append(options.get("execution_identity")) or real(record, **options),
    )
    harness.replies = [plan_reply(), "The scheduled outcome."]
    harness.claim_replies = UNREADABLE_CHECK * 2
    with runner._ensure_execution_context("owner"):
        assert has_request_context() and session["user"]["roles"] == ["User"]
        result = run_task(harness)
    first, second = attempts(harness, FIRST)
    assert (first["status"], second["status"]) == ("failed", "completed")
    assert result["orchestration_run_id"] == second["id"]
    # The workflow's principal, not the session the runner assembled.
    assert prepared[-1].conversation_id == CONVERSATION and prepared[-1].roles == ("User",)
    assert prepared[-1].supports_user_input is False


# --- a task that may have acted is not tried again by the server ---------------------------------------------


class FailingTask(ChildRuntime):
    """A task whose chat run ends failed, with these saved steps."""

    def __init__(self, steps, code="provider_timeout"):
        super().__init__()
        self.steps, self.code = steps, code

    def start(self, record):
        record.update(
            status="failed", started_at="2026-12-22T12:00:00Z", execution_steps=deepcopy(self.steps),
            failure={"code": self.code, "message": "It failed."},
        )
        self.records[record["id"]] = deepcopy(record)
        return record


def row(capability_id, status, **fields):
    return {"step_id": capability_id, "capability_id": capability_id, "status": status, **fields}


ANSWER_FAILED = row("compose", "failed", failure={"code": "completeness_unavailable"})
ACTED = {
    "an action that completed": [row("action_invoke", "completed"), ANSWER_FAILED],
    "an agent that operates": [row("agent_invoke", "completed", arguments={"execution_intent": "operate"}), ANSWER_FAILED],
    "an action that was cut off": [row("action_invoke", "failed", failure={"code": "step_timeout"})],
}
DID_NOT_ACT = {
    "no such step": [row("web_search", "completed"), ANSWER_FAILED],
    "an action that only read": [row("action_invoke", "completed", action_read_only=True), ANSWER_FAILED],
    "an action never reached": [ANSWER_FAILED, row("action_invoke", "pending")],
    "an action whose input failed": [row("action_invoke", "failed", failure={"code": "dependency_unavailable"})],
}


def one_try(runtime, task_try=1):
    return execute_workflow_chat_task(
        {**deepcopy(WORKFLOW), "_task_try": task_try}, {"enable_chat_orchestration": True},
        conversation_id="conversation", run_id="workflow-run", configuration=deepcopy(CONFIGURATION),
        check_cancelled=lambda: None, runtime=runtime.runtime,
    )


def test_a_failed_run_whose_reply_cannot_be_written_ends_with_its_own_failure(monkeypatch):
    """What the task reports is why its run failed, and not that writing the reply failed too."""
    execution = importlib.import_module("functions_workflow_chat_execution")
    task, asked, logged = FailingTask([ANSWER_FAILED]), [], []
    start = task.start

    def start_unpublished(record):
        ended = {**start(record), "finalization_status": "pending", "message_saved": False}
        task.records[ended["id"]] = deepcopy(ended)
        return ended

    def advance(record):
        asked.append(record["id"])
        raise TimeoutError("storage")

    task.runtime = replace(task.runtime, start=start_unpublished, advance=advance)
    monkeypatch.setattr(execution, "log_event", lambda message, **facts: logged.append((message, facts)))
    with pytest.raises(WorkflowChatExecutionError) as failure:
        one_try(task)
    [record] = task.records.values()
    assert failure.value.code == "provider_timeout"
    assert asked == [record["id"]] and task.plan_calls == 1
    [(message, facts)] = logged
    assert "could not be written" in message and facts["extra"] == {"error_type": "TimeoutError"}


@pytest.mark.parametrize("steps", [*ACTED.values(), *DID_NOT_ACT.values()], ids=[*ACTED, *DID_NOT_ACT])
def test_a_saved_run_opens_the_gate_only_when_its_task_may_have_acted(steps):
    record, gates = {"units": {}}, []
    durable = SimpleNamespace(
        check=lambda: record, run_id="run", settings={}, workflow={}, lease=None, store=None,
        _approval=lambda *args: None, report_running=lambda: None, _recovery=lambda *args: gates.append(args),
        _update=lambda _record, fields: record.update(deepcopy(fields)),
        note_parent_effect=lambda *args, **facts: None,
    )
    durable.note_unit_acted = lambda key: DurableWorkflowExecution.note_unit_acted(durable, key)
    durable.invoke_unit_operation = lambda key, operation, replay_safe: (
        DurableWorkflowExecution.invoke_unit_operation(durable, key, operation, replay_safe=replay_safe)
    )
    runtime = FailingTask(steps)
    with workflow_execution_scope(durable), pytest.raises(WorkflowChatExecutionError):
        DurableWorkflowExecution.run_unit(
            durable, "task:events", lambda: one_try(runtime), inputs={"task": 1}, replay_safe=True,
        )
    unit = record["units"]["task:events"]
    acted = steps in list(ACTED.values())
    assert (len(gates), unit["replay_safe"], unit["effect_certainty"]) == (
        (1, False, "possible") if acted else (0, True, "none")
    )


@pytest.mark.parametrize("steps", [*ACTED.values(), *DID_NOT_ACT.values()], ids=[*ACTED, *DID_NOT_ACT])
def test_a_run_without_a_gate_does_not_try_a_task_that_acted_again(steps):
    with pytest.raises(WorkflowChatExecutionError) as failure:
        one_try(FailingTask(steps))
    # The runner stops at a failure that is terminal, whatever its retry count.
    assert workflow_policy_failure(failure.value)["terminal_failure"] is (steps in list(ACTED.values()))


def test_a_task_that_needs_its_person_is_not_tried_again():
    with pytest.raises(WorkflowChatExecutionError) as failure:
        one_try(FailingTask([ANSWER_FAILED], code="person_needed_in_workflow"))
    facts = workflow_policy_failure(failure.value)
    assert (facts["error_code"], facts["terminal_failure"]) == ("person_needed_in_workflow", True)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
