#!/usr/bin/env python3
# test_workflow_child_run_wait.py
"""
Functional test for a workflow that waits on the chat run one of its tasks started.
Version: 1.0.421
Implemented in: 1.0.421

This test ensures that a workflow whose chat run waits on a calculation looks at it and leaves it
alone, that it continues the run once the calculation ends, that a wait that never ends is closed
with its cause, and that the person reads one state and that cause. The shapes are the saved ones
of the run 27 workflow that ended with "the run stopped before it finished" after two hours: its
control record (schema 1, one ``workflow_orchestration`` reference) and its chat run (a read
waiting on a native calculation, results that need roles), with every id and name replaced.
"""

import copy
import importlib
import json
import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from test_orchestration_continuation import harness, initialized_continuation  # noqa: F401 (fixtures)
from test_workflow_chat_execution import WORKFLOW, BoundedReadContainer, ChildRuntime, execute
from test_workflow_runtime_integration import ServiceContainer, integration  # noqa: F401 (fixture)
from test_workflow_durable_execution import RuntimeContainer

import functions_orchestration_waits as waits
import functions_workflow_chat_execution as chat_execution
import functions_workflow_readiness as readiness
import functions_workflow_runtime as runtime
import functions_workflow_runtime_worker as worker
from functions_orchestration_failures import FAILURE_MESSAGES
from functions_person_wait import workflow_person_wait
from functions_workflow_chat_delivery import failure_reason_text
from functions_workflow_execution import WorkflowWaitEnded
from functions_workflow_policy_errors import workflow_policy_failure
from functions_workflow_runtime_store import RuntimeUnavailable, WorkflowRuntimeConflict, WorkflowRuntimeStore


START = datetime(2030, 1, 1, 12, tzinfo=timezone.utc)
RUN = "workflow-run"
CHILD = "child-run"
REFERENCE = {"kind": "workflow_orchestration", "run_id": CHILD, "workflow_run_id": RUN, "task_id": "task-1"}


class Moment:
    def __init__(self):
        self.now = START

    def __call__(self):
        return self.now


class CountingContainer(ServiceContainer):
    def __init__(self):
        super().__init__()
        self.writes = 0

    def _store(self, key, value):
        self.writes += 1
        return super()._store(key, value)


class CountingControls(RuntimeContainer):
    def __init__(self):
        super().__init__()
        self.writes = 0

    def _store(self, key, value):
        self.writes += 1
        return super()._store(key, value)


def chat_run(**changes):
    return {
        "id": CHILD, "user_id": "owner", "conversation_id": "conversation", "status": "waiting",
        "started_at": START.isoformat(), "continuation_requires_session": True,
        "execution_deadline_at": (START + timedelta(hours=2)).isoformat(),
        "workflow_execution": {"workflow_run_id": RUN, "task_id": "task-1"},
        "plan": {"steps": [
            {"step_id": "agent", "capability_id": "agent_invoke"},
            {"step_id": "read", "capability_id": "tabular_analyze"},
            {"step_id": "answer", "capability_id": "compose"},
        ]},
        "execution_steps": [
            {"step_id": "agent", "status": "completed"},
            {"step_id": "read", "status": "waiting"},
            {"step_id": "answer", "status": "pending"},
        ],
        "pending_results": {"read": {"kind": waits.KIND_CALCULATION, "handle": {"job_id": "job-1"}}},
        "outputs": [], **changes,
    }


@pytest.fixture
def waiting(monkeypatch):
    """The saved workflow run, waiting on its chat run, with the real worker, store and projection."""
    clock, controls = Moment(), CountingControls()
    definitions, runs = CountingContainer(), CountingContainer()
    workflow = {
        "id": "workflow-1", "user_id": "owner", "name": "Briefing", "status": "queued", "active_run_id": RUN,
        "active_runtime_version": 0, "tasks": [], "durable_execution": True,
    }
    definitions.create_item(workflow)
    runs.create_item({"id": RUN, "user_id": "owner", "workflow_id": "workflow-1", "conversation_id": "conversation",
                      "status": "queued"})
    store = WorkflowRuntimeStore(controls, workflow, RUN, clock=clock)
    store.initialize(
        snapshot_ref={"storage": "cosmos", "schema_version": 1, "sha256": "a" * 64, "size_bytes": 10, "chunk_count": 1},
        definition_revision="b" * 64, actor_user_id="owner", request_id="request",
    )
    token = store.claim(owner_id="worker")
    wait = waits.open_wait(
        waits.KIND_CHILD_RUN, now=START, awaited={"run_id": CHILD}, waits_on=waits.WAITS_ON_CALCULATION,
    )
    store.wait(token, state="waiting_output", gate={
        "id": "gate-1", "kind": "output", "unit_id": "task:task-1", "input_digest": "c" * 64,
        "references": [REFERENCE], "wait": wait,
    })
    services = {
        "definitions": definitions, "runs": runs, "partition": "owner",
        "load_workflow": lambda: definitions.read_item(item="workflow-1", partition_key="owner"),
        "settings": lambda: {"allow_user_workflows": True},
    }
    notices, child, calculation = [], {"run": chat_run()}, {"status": "running"}

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.now.astimezone(tz)

    def claimed(*args, **kwargs):
        raise AssertionError("claimed")

    for module in (runtime, worker, readiness):
        monkeypatch.setattr(module, "datetime", Clock)
    for module in (runtime, worker):
        monkeypatch.setattr(module, "_services", lambda _workflow: services)
        monkeypatch.setattr(module, "workflow_runtime_store", lambda *_args: store)
    monkeypatch.setattr(runtime, "alert_person_wait", lambda *args, **kwargs: notices.append(args))
    monkeypatch.setattr(readiness, "_read_child_run", lambda _workflow, _reference: child["run"])
    monkeypatch.setattr(readiness, "_child_status", lambda _workflow, _reference: calculation)
    monkeypatch.setattr(worker, "WorkflowRuntimeLease", claimed)
    monkeypatch.setitem(sys.modules, "functions_workflow_runner", SimpleNamespace(run_personal_workflow=claimed))
    return SimpleNamespace(
        clock=clock, controls=controls, definitions=definitions, runs=runs, store=store, notices=notices,
        child=child, calculation=calculation, services=services,
        workflow=lambda: services["load_workflow"](),
        run=lambda: runs.read_item(item=RUN, partition_key="owner"),
        look=lambda: worker.continue_durable_workflow_run(services["load_workflow"](), RUN),
    )


def pass_scans(case, seconds):
    """The scheduler's scans over a stretch of time: one every 5 seconds, as in production."""
    states = set()
    for _ in range(seconds // 5):
        due = case.workflow().get("runtime_not_before")
        if due is None or datetime.fromisoformat(due) <= case.clock.now:
            case.look()
        states.add((case.workflow()["status"], case.run()["status"]))
        case.clock.now += timedelta(seconds=5)
    return states


def test_a_running_calculation_costs_one_small_write_a_look_and_no_notice(waiting):
    waiting.look()
    controls, runs, definitions = waiting.controls.writes, waiting.runs.writes, waiting.definitions.writes
    states = pass_scans(waiting, 3600)
    assert waiting.controls.writes == controls and waiting.runs.writes == runs
    # 5, 10 and 20 seconds, then every 30: about 120 looks an hour, each writing its next look.
    assert 115 <= waiting.definitions.writes - definitions <= 125
    assert waiting.notices == [] and waiting.store.read()["gate"]["id"] == "gate-1"
    # Fixture C: read again and again during the wait, the run has one state.
    assert states == {("waiting_output", "waiting_output")}


def test_the_run_is_continued_once_its_calculation_ends(waiting):
    waiting.look()
    pass_scans(waiting, 60)
    waiting.calculation["status"] = "completed"
    waiting.clock.now += timedelta(seconds=30)
    with pytest.raises(AssertionError, match="claimed"):
        waiting.look()
    assert waiting.store.read()["state"] == "queued"


def test_two_workers_that_see_the_run_due_take_one_look(waiting, monkeypatch):
    waiting.look()
    waiting.clock.now += timedelta(seconds=30)
    looks, control = [], waiting.store.read()
    seen = waiting.workflow()
    for _ in range(2):
        looks.append(runtime.claim_output_look(waiting.services, seen, RUN, control, waiting.clock.now))
    assert looks == [True, False]


def test_a_wait_past_its_end_goes_back_to_its_task_whatever_the_calculation_does(waiting):
    waiting.look()
    waiting.clock.now += timedelta(hours=24, seconds=1)
    waiting.child["run"] = chat_run(execution_deadline_at=(START + timedelta(days=9)).isoformat())
    with pytest.raises(AssertionError, match="claimed"):
        waiting.look()


def test_the_scan_skips_a_waiting_run_until_its_next_look(waiting):
    waiting.look()
    due = datetime.fromisoformat(waiting.workflow()["runtime_not_before"])
    assert due == START + timedelta(seconds=5)


def await_person(case):
    """Put the run on its person, as an approval does, and show it."""
    control = case.store.read()
    case.store.requeue_output(expected_version=control["version"], gate_id=control["gate"]["id"])
    token = case.store.claim(owner_id="worker")
    case.store.wait(token, state="waiting_approval", gate={
        "id": "gate-2", "kind": "approval", "unit_id": "task:task-1", "input_digest": "c" * 64,
        "choices": ["approve", "reject"],
    })
    case.look()


def test_a_wait_on_the_person_is_looked_at_slowly_and_each_look_writes_only_the_next(waiting):
    await_person(waiting)
    controls, runs, definitions = waiting.controls.writes, waiting.runs.writes, waiting.definitions.writes
    states = pass_scans(waiting, 3600)
    assert waiting.controls.writes == controls and waiting.runs.writes == runs
    assert waiting.definitions.writes - definitions == 5
    assert states == {("waiting_approval", "waiting_approval")}


def test_an_approval_whose_workflow_record_was_not_written_is_put_right_by_the_next_look(waiting):
    """The control says queued and the workflow's record still says waiting, with its look ahead."""
    await_person(waiting)
    control = waiting.store.read()
    waiting.store.decide(
        expected_version=control["version"], gate_id="gate-2", choice="approve", actor_user_id="owner",
        request_id="00000000-0000-4000-8000-000000000001", prepare_repeat_grant=lambda *_args, **_kwargs: None,
    )
    assert waiting.store.read()["state"] == "queued" and waiting.workflow()["status"] == "waiting_approval"
    pass_scans(waiting, waits.PERSON_LOOK_SECONDS - 5)
    waiting.clock.now += timedelta(seconds=10)
    with pytest.raises(AssertionError, match="claimed"):
        waiting.look()


def test_the_slow_look_is_never_later_than_the_runs_deadline():
    control = {"state": "waiting_approval", "deadline_at": (START + timedelta(minutes=4)).isoformat()}
    assert runtime.runtime_not_before(control, START) == control["deadline_at"]
    control["deadline_at"] = (START + timedelta(days=1)).isoformat()
    assert runtime.runtime_not_before(control, START) == (
        START + timedelta(seconds=waits.PERSON_LOOK_SECONDS)
    ).isoformat()


@pytest.mark.parametrize("error", [RuntimeUnavailable, WorkflowRuntimeConflict])
def test_a_run_goes_on_when_it_cannot_be_shown_as_running(waiting, monkeypatch, error):
    """A throttled read of the control record is not a failure of the work that had just started."""
    def refused():
        raise error("throttled")

    monkeypatch.setattr(waiting.store, "read", refused)
    worker._report_running(waiting.services, waiting.services["load_workflow"](), RUN, waiting.store)


@pytest.mark.parametrize("ahead", [0, 40, 1000])
def test_a_queued_run_is_taken_in_the_first_pass_however_many_runs_wait(monkeypatch, ahead):
    """A look leaves ``updated_at`` alone, so one scan ordered by it would never reach the queued run."""
    old, new = "2020-01-01T00:00:00+00:00", "2020-01-02T00:00:00+00:00"
    documents = [
        {"id": f"w{index}", "active_run_id": f"waits-{index}", "status": "waiting_output", "updated_at": old,
         "runtime_not_before": old} for index in range(ahead)
    ] + [{"id": "q", "active_run_id": "queued-run", "status": "queued", "updated_at": new, "runtime_not_before": None}]

    class Workflows:
        def query_items(self, query, parameters, enable_cross_partition_query):
            values = {entry["name"]: entry["value"] for entry in parameters}
            waiting = "AND IS_STRING(c.runtime_not_before)" in query
            assert ("ORDER BY c.runtime_not_before ASC" in query) is waiting
            rows = [row for row in documents if (row["status"] == "waiting_output") is waiting and (
                not waiting or row["runtime_not_before"] <= values["@now"]
            )]
            return sorted(rows, key=lambda row: row["runtime_not_before" if waiting else "updated_at"])[:values["@limit"]]

    empty = SimpleNamespace(query_items=lambda **_kwargs: [])
    monkeypatch.setitem(sys.modules, "config", SimpleNamespace(
        cosmos_personal_workflows_container=empty, cosmos_group_workflows_container=Workflows(),
    ))
    monkeypatch.setattr(worker, "_active_workers", {})
    monkeypatch.setattr(worker, "_workers", SimpleNamespace(submit=lambda *_args: SimpleNamespace(done=lambda: False)))
    taken = worker.check_durable_workflows_once()
    assert taken[0] == "queued-run" and len(taken) == min(2, ahead + 1)


def test_a_wait_on_the_runs_own_work_is_no_wait_on_the_person():
    gate = {"id": "gate-1", "wait": waits.open_wait(waits.KIND_CHILD_RUN, now=START, awaited={"run_id": CHILD})}
    assert workflow_person_wait("waiting_output", run_id=RUN, gate=gate) is None
    review = {"id": "gate-1", "publication": {"state": "waiting_approval"}}
    assert workflow_person_wait("waiting_output", run_id=RUN, gate=review)["kind"] == "output_review"


# --- the task that owns the chat run ------------------------------------------------------


class WaitingChild(ChildRuntime):
    """A chat run that waits, with the real verdict over the record it saved."""

    def __init__(self, *, failure="run_timeout", **run):
        super().__init__(pending=True)
        self.run, self.ended, self.stops, self.advances = run, False, [], 0
        for name, function in (("verdict", self.verdict), ("stop", self.stop)):
            object.__setattr__(self.runtime, name, function)

    def start(self, record):
        saved = chat_run(**self.run)
        record = super().start(record)
        for key in ("plan", "execution_steps", "pending_results", "continuation_requires_session"):
            record[key] = saved[key]
        self.records[record["id"]] = copy.deepcopy(record)
        return record

    def advance(self, record):
        self.advances += 1
        return super().advance(record)

    def verdict(self, record):
        return readiness.workflow_child_verdict(
            {"user_id": "owner"}, record,
            get_status=lambda *_args: {"status": "completed" if self.ended else "running"},
        )

    def stop(self, record, code):
        self.stops.append(code)
        record.update(status="failed", failure={"code": code, "message": FAILURE_MESSAGES[code]})
        self.records[record["id"]] = copy.deepcopy(record)
        return record


class Suspended(BaseException):
    pass


def waiting_execution(error=Suspended):
    calls = []

    def wait_for_output(key, references, **wait):
        calls.append(wait)
        raise error()

    return SimpleNamespace(wait_for_output=wait_for_output, calls=calls)


def test_the_task_waits_on_the_calculation_and_then_returns_the_answer():
    child, execution = WaitingChild(), waiting_execution()
    for _ in range(3):
        with pytest.raises(Suspended):
            execute(child, execution=execution)
    assert child.advances == 0 and child.search_calls == 1
    assert {call["waits_on"] for call in execution.calls} == {waits.WAITS_ON_CALCULATION}
    assert execution.calls[0]["awaited"] == execution.calls[2]["awaited"]
    child.ended = True
    assert execute(child, execution=execution)["reply"] == "Sourced upcoming events."
    assert child.advances == 1 and child.stops == []


def test_a_chat_run_that_ended_at_its_deadline_fails_the_task_with_that_cause():
    child = WaitingChild()
    with pytest.raises(Suspended):
        execute(child, execution=waiting_execution())
    record = next(iter(child.records.values()))
    record.update(status="failed", failure={"code": "run_timeout", "message": FAILURE_MESSAGES["run_timeout"]})
    with pytest.raises(chat_execution.WorkflowChatExecutionError) as caught:
        execute(child, execution=waiting_execution())
    failure = workflow_policy_failure(caught.value)
    assert failure["error_code"] == "run_timeout" and failure["error"] == FAILURE_MESSAGES["run_timeout"]
    text = failure_reason_text("run_timeout")
    assert text != failure_reason_text("failed") and not text.endswith(".") and text[0].islower()


def test_a_wait_that_ended_closes_the_chat_run_and_names_the_wait():
    child = WaitingChild()
    with pytest.raises(chat_execution.WorkflowChatExecutionError) as caught:
        execute(child, execution=waiting_execution(WorkflowWaitEnded))
    assert child.stops == [waits.WAIT_LIMIT_CODE]
    assert workflow_policy_failure(caught.value)["error_code"] == waits.WAIT_LIMIT_CODE


def test_a_workflow_without_saved_checkpoints_ends_its_wait_after_ten_minutes():
    child, now = WaitingChild(), {"seconds": 0.0}
    slept = []

    def sleep(seconds):
        slept.append(seconds)
        now["seconds"] += seconds

    with pytest.raises(chat_execution.WorkflowChatExecutionError):
        execute(child, clock=lambda: now["seconds"], sleep=sleep)
    assert child.stops == [waits.WAIT_LIMIT_CODE] and [round(value) for value in slept[:4]] == [5, 10, 20, 30]
    assert now["seconds"] <= chat_execution.UNSAVED_WAIT_SECONDS + 30


def test_the_looks_start_when_the_run_starts_to_wait_not_when_it_starts_to_work():
    """The run works for four minutes before it waits. Its first look is still five seconds later."""
    child, now, slept = WaitingChild(), {"seconds": 0.0}, []
    start = child.start

    def works_first(record):
        now["seconds"] += 240
        return start(record)

    def sleep(seconds):
        slept.append(round(seconds))
        now["seconds"] += seconds

    object.__setattr__(child.runtime, "start", works_first)
    with pytest.raises(chat_execution.WorkflowChatExecutionError):
        execute(child, clock=lambda: now["seconds"], sleep=sleep)
    assert slept[:4] == [5, 10, 20, 30]
    # The worker is still held no longer than before.
    assert now["seconds"] <= chat_execution.UNSAVED_WAIT_SECONDS + 30


def test_a_step_that_acts_as_the_person_is_never_continued_by_the_workflow():
    """Fixture G: the comparison does not bypass the guard."""
    steps = [{"step_id": "read", "capability_id": "tabular_analyze"}, {"step_id": "send", "capability_id": "action_invoke"}]
    child = WaitingChild(plan={"steps": steps}, execution_steps=[
        {"step_id": "read", "status": "waiting"}, {"step_id": "send", "status": "pending"},
    ])
    child.ended = True
    with pytest.raises(chat_execution.WorkflowChatExecutionError) as caught:
        execute(child, execution=waiting_execution())
    assert child.advances == 0 and child.stops == [waits.PERSON_NEEDED_CODE]
    assert workflow_policy_failure(caught.value)["error_code"] == waits.PERSON_NEEDED_CODE


def test_a_background_output_that_never_ends_fails_its_task_with_the_waits_own_cause(integration):  # noqa: F811
    """From 1.0.421. The save handler took the ended wait for a result it could not save."""
    workflow, runner, services, make_store, clock, requests = integration
    build = runner["build_workflow_task_result"]

    def unfinished(*args, **kwargs):
        envelope = build(*args, **kwargs)
        envelope["execution"]["status"] = "pending"
        return envelope

    runner.update({
        "build_workflow_task_result": unfinished,
        "reconcile_workflow_pending_output": lambda *_args, **_kwargs: None,
        "pending_workflow_output_references": lambda _result: [{"kind": "tabular", "run_id": "native-run"}],
    })
    saved_items, save_item = [], runner["_save_workflow_run_item_record"]
    runner["_save_workflow_run_item_record"] = lambda wf, item: (saved_items.append(copy.deepcopy(item)), save_item(wf, item))[1]
    run_id = runtime.queue_durable_workflow_run(workflow, actor_user_id="owner")["run"]["id"]
    worker.continue_durable_workflow_run(workflow, run_id)
    waiting = make_store(workflow, run_id).read()
    assert waiting["state"] == "waiting_output" and len(requests) == 1

    clock.now = datetime.fromisoformat(waiting["gate"]["wait"]["ends_at"]) + timedelta(seconds=1)
    make_store(workflow, run_id).requeue_output(expected_version=waiting["version"], gate_id=waiting["gate"]["id"])
    worker.continue_durable_workflow_run(services["load_workflow"](), run_id)
    record = services["runs"].read_item(item=run_id, partition_key="owner")
    assert (record["status"], record["error_code"]) == ("failed", "wait_limit")
    assert record["error"] == FAILURE_MESSAGES["wait_limit"]
    item = saved_items[-1]
    assert (item["status"], item["error_code"], item["error"]) == ("failed", "wait_limit", FAILURE_MESSAGES["wait_limit"])
    assert len(requests) == 1
    assert services["load_workflow"]()["active_run_id"] == ""


@pytest.mark.parametrize("status,code", [
    (None, "background_output_unreadable"),
    ({"run_id": "native-run", "status": "completed", "conversation_id": "conversation-inventory"},
     "background_output_unreadable"),
    ({"run_id": "native-run", "status": "failed"}, "background_output_failed"),
])
def test_a_background_output_that_gives_no_result_fails_its_task_and_says_why(  # noqa: F811
    integration, monkeypatch, status, code,
):
    """From 1.0.421. Gone, without a final result, or failed: it paused with only cancel to choose."""
    workflow, runner, services, make_store, clock, requests = integration
    build, output, saved_items = runner["build_workflow_task_result"], {"status": {
        "run_id": "native-run", "status": "running",
    }}, []

    def unfinished(result, **kwargs):
        result["generated_tabular_outputs"] = [{"export_run_id": "native-run"}]
        envelope = build(result, **kwargs)
        envelope["execution"]["status"] = "pending"
        return envelope

    save_item = runner["_save_workflow_run_item_record"]
    runner.update({
        "build_workflow_task_result": unfinished,
        "_save_workflow_run_item_record": lambda wf, item: (
            saved_items.append(copy.deepcopy(item)), save_item(wf, item),
        )[1],
    })
    monkeypatch.setitem(sys.modules, "functions_tabular_generated_exports", SimpleNamespace(
        get_tabular_generated_output_run_status=lambda _user_id, _run_id: output["status"],
    ))
    run_id = runtime.queue_durable_workflow_run(workflow, actor_user_id="owner")["run"]["id"]
    worker.continue_durable_workflow_run(workflow, run_id)
    waiting = make_store(workflow, run_id).read()
    assert waiting["state"] == "waiting_output" and len(requests) == 1

    output["status"] = status
    make_store(workflow, run_id).requeue_output(expected_version=waiting["version"], gate_id=waiting["gate"]["id"])
    worker.continue_durable_workflow_run(services["load_workflow"](), run_id)
    record = services["runs"].read_item(item=run_id, partition_key="owner")
    assert (record["status"], record["error_code"], record["error"]) == ("failed", code, FAILURE_MESSAGES[code])
    item = saved_items[-1]
    assert (item["status"], item["error_code"], item["error"]) == ("failed", code, FAILURE_MESSAGES[code])
    assert len(requests) == 1 and services["load_workflow"]()["active_run_id"] == ""
    # The chat's line is the same cause.
    assert failure_reason_text(code) != failure_reason_text("failed")


# --- the tick that continues the chat run -------------------------------------------------


@pytest.mark.parametrize("ends", ["calculation", "wait"])
def test_the_workflows_principal_continues_a_run_that_needs_roles(harness, ends):  # noqa: F811
    """Fixture A on the real runtime: the chat scheduler still defers it, its workflow completes it."""
    from test_orchestration_harness_scheduler import replace_record, resources, tick

    harness.settings.update({
        "enable_tabular_generation_plan": False, "enable_tabular_completion_driven_checkpointing": False,
        "tabular_generated_output_inline_max_rows": 1,
    })
    scheduler = importlib.import_module("functions_orchestration_scheduler")

    def drive(**stop):
        scheduler.continue_workflow_orchestration_once(
            dict(harness.read()), resources=resources(harness)[0], authorize=lambda: None, **stop,
        )
        return harness.read()

    with harness.native_io() as native:
        harness.create(
            [harness.helpers.native_step(), harness.helpers.compose_step(inputs={"rows": {
                "binding": harness.helpers.input_binding("compute", "records"), "allow_partial": False,
            }})],
            replies=["All 37 rows were prepared."], final_response=harness.helpers.input_binding("prepare"),
            seeds={"document_ids": ["document-1"], "doc_scope": "personal"},
            original_seeds={"document_ids": ["document-1"], "doc_scope": "personal"},
        )
        frames = harness.prepare().execute()
        assert harness.helpers.decoded_frames(frames)[-1]["status"] == "waiting"
        job_id = harness.read()["pending_results"]["compute"]["handle"]["job_id"]
        replace_record(harness.runs, "run-1", "conversation-1", continuation_requires_session=True)
        deferred, _, _ = tick(harness, max_outputs=0)
        assert [(row["action"], row["state"]) for row in deferred["runs"]] == [("deferred", "session_required")]
        binding = {"workflow_id": "workflow-1", "workflow_run_id": RUN, "task_id": "task-1"}
        replace_record(harness.runs, "run-1", "conversation-1", workflow_execution=binding)
        with pytest.raises(ValueError):
            drive(stop_code="anything")
        if ends == "calculation":
            native.engine.process_tabular_generated_output_run(job_id, "owner")
            finished = drive()
            assert finished["status"] == "completed" and finished["pending_results"] == {}
            assert harness.assistant_messages()[0]["content"] == "All 37 rows were prepared."
            assert native.jobs.created == 1 and len(harness.model_calls) == 1
            return
        closed = drive(stop_code=waits.WAIT_LIMIT_CODE)
        assert closed["status"] == "failed" and closed["failure"]["code"] == waits.WAIT_LIMIT_CODE
        # Nothing reads the calculation of a run that ended, so it does not go on.
        exports = importlib.import_module("functions_tabular_generated_exports")
        stopped = exports._read_run("owner", job_id)
        assert stopped["status"] == "canceled" and stopped["canceled_by"] == exports.CANCELED_BY_RUN_END
        assert "by the user" not in stopped["last_message"] and "ended" in stopped["last_message"]


# --- the saved case, driven by the workflow's task as the workflow -------------------------

AGENT = {
    "id": "agent-1", "name": "Tracker", "display_name": "Tracker", "agent_type": "local", "is_global": True,
    "is_group": False, "scope_type": "global", "scope_id": "global", "catalog_key": "global:global:agent-1",
}


@pytest.fixture
def saved_case(harness, monkeypatch):  # noqa: F811
    """The saved run: an agent's result kept, then a calculation. Its task drives it as the workflow.

    The plan, the store, the runtime, the identity, its reader and the source checks are the real
    ones. Only the agent's own reply, its stored record, the model and storage are doubled.
    """
    from test_orchestration_action_chart_delivery import ACTION
    from test_orchestration_step_field_form import World
    from test_support.workflow_step_preparers import workflow_step_preparers

    harness.settings.update({
        "allow_user_workflows": True, "enable_semantic_kernel": True, "enable_chat_orchestration_actions": True,
        "enable_tabular_generation_plan": False, "enable_tabular_completion_driven_checkpointing": False,
        "tabular_generated_output_inline_max_rows": 1,
    })
    conversations = BoundedReadContainer("id")
    conversations.create_item({**harness.conversation, "workflow_id": "workflow-1", "chat_type": "workflow"})
    monkeypatch.setattr(harness.config, "cosmos_conversations_container", conversations)
    harness.conversations.upsert_item({**harness.conversation, "workflow_id": "workflow-1", "chat_type": "workflow"})
    users = BoundedReadContainer("id")
    users.create_item({"id": "owner", "settings": {}})
    monkeypatch.setattr(harness.config, "cosmos_user_settings_container", users)
    catalog = importlib.import_module("functions_agent_catalog")
    delegation = importlib.import_module("functions_agent_delegation")
    agents = importlib.import_module("agent_delegation_runtime")
    monkeypatch.setattr(catalog, "build_accessible_agent_catalog", lambda *_args, **_kwargs: [copy.deepcopy(AGENT)])
    monkeypatch.setattr(delegation, "_read_agent", lambda _reference: copy.deepcopy(AGENT))
    monkeypatch.setattr(delegation, "_assert_scope_access", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(harness.execution, "resolve_action_catalog", lambda *_args, **_kwargs: [copy.deepcopy(ACTION)])
    # The offline guard refuses the loopback sockets of a Windows event loop; nothing here waits.
    monkeypatch.setattr("asyncio.run", World.run_without_a_loop)
    asked = []

    async def reply(_agent, task, **_kwargs):
        asked.append(task)
        return {"response": "The tracker lists 37 items.", "citations": [], "usage": {}}

    monkeypatch.setattr(agents, "invoke_scoped_agent", reply)
    workflow = {**WORKFLOW, "task_prompt": harness.turn["content"]}
    configuration = {
        "version": 1, "mode": "orchestration", "required_capabilities": [], "visual_requirements": [],
    }
    child_id = chat_execution.child_execution_id(RUN, "events")
    bind = harness.helpers.input_binding

    def open_case(native, *, acts_as_the_person=False):
        steps = [
            {"step_id": "agent", "capability_id": "agent_invoke",
             "arguments": {"agent_name": "Tracker", "task": "List the open items."}},
            harness.helpers.native_step(),
        ]
        if acts_as_the_person:
            steps.append(harness.helpers.compose_step("draft", inputs={
                "rows": {"binding": bind("compute", "records"), "allow_partial": False},
            }))
            steps.append({
                "step_id": "send", "capability_id": "action_invoke",
                "arguments": {"action_ref": ACTION["action_ref"], "task": "Compare the rows with the telemetry."},
                "inputs": {"draft": {"binding": bind("draft"), "allow_partial": False}},
            })
        inputs = {
            "tracker": {"binding": bind("agent", "prepared"), "allow_partial": False},
            "rows": {"binding": bind("compute", "records"), "allow_partial": False},
        }
        if acts_as_the_person:
            inputs["sent"] = {"binding": bind("send", "prepared"), "allow_partial": False}
        steps.append(harness.helpers.compose_step(inputs=inputs))
        seeds = {"document_ids": ["document-1"], "doc_scope": "personal"}

        def plan(run_id, _configuration):
            planned = harness.schema.normalize_plan(
                {"run_id": run_id, "plan_id": "plan-1", "turn_id": "turn-1", "steps": steps,
                 "final_response": bind("prepare")},
                "conversation-1", "owner", settings=harness.settings, contract_version=2,
                available_capability_ids=["agent_invoke", "action_invoke", "tabular_analyze", "compose"],
                agent_names=["Tracker"], actions=[ACTION], seeds=seeds,
                composition_profiles=harness.service_bindings.composition_profiles(),
                workflow_step_preparers=workflow_step_preparers(),
            )
            context = importlib.import_module("functions_orchestration_context")
            memory = importlib.import_module("functions_orchestration_memory")
            return planned, {
                "turn_id": "turn-1", "user_message": harness.turn["content"], "user_message_id": harness.turn["id"],
                "user_message_fingerprint": context.normalize_history_message(harness.turn)["fingerprint"],
                "resolved_message": harness.turn["content"], "seeds": seeds, "original_seeds": seeds,
                "answered_questions": [], "planning_token_usage": {},
                "conversation_context": context.build_conversation_snapshot([], harness.settings),
                "memory_audience": memory.validate_memory_audience(harness.conversation, "owner"),
                "memory_scope": None,
            }

        harness.replies, harness.run_id = ["All 37 rows were prepared."], child_id
        application = chat_execution._application_runtime(
            workflow, harness.settings, "conversation-1", RUN, lambda: None,
        )
        child_runtime = replace(application, plan=plan)

        def look():
            return chat_execution.execute_workflow_chat_task(
                workflow, harness.settings, conversation_id="conversation-1", run_id=RUN,
                configuration=configuration, check_cancelled=lambda: None, runtime=child_runtime,
                execution=waiting_execution(),
            )

        def finish_calculation():
            job_id = harness.read()["pending_results"]["compute"]["handle"]["job_id"]
            native.engine.process_tabular_generated_output_run(job_id, "owner")

        case = SimpleNamespace(look=look, finish_calculation=finish_calculation, asked=asked)
        if acts_as_the_person:
            return case
        with pytest.raises(Suspended):
            look()
        paused = harness.read()
        assert paused["status"] == "waiting" and len(asked) == 1
        assert {row["step_id"]: row["status"] for row in paused["execution_steps"]}["agent"] == "completed"
        # The run says so itself: the agent's kept result is one that only a session or roles can read.
        assert paused["continuation_requires_session"] is True
        return case

    return open_case


def test_the_workflow_reads_the_agents_result_as_itself_and_completes_the_run(harness, saved_case):  # noqa: F811
    """After: the task's next look continues the run, and the agent's result is opened again for the answer."""
    with harness.native_io() as native:
        case = saved_case(native)
        case.finish_calculation()
        assert case.look()["reply"] == "All 37 rows were prepared."
        done = harness.read()
        assert done["status"] == "completed" and done["pending_results"] == {}
        assert len(case.asked) == 1 and native.jobs.created == 1
        assert "The tracker lists 37 items." in json.dumps(harness.model_calls[-1]["messages"])


def test_the_old_guard_left_the_same_run_waiting_until_its_deadline(harness, saved_case, monkeypatch):  # noqa: F811
    """Before: Development's guard asked only whether the run needs a session, not what drives it."""
    from test_orchestration_harness_scheduler import resources

    scheduler = importlib.import_module("functions_orchestration_scheduler")
    monkeypatch.setattr(
        scheduler._Tick, "may_continue", lambda _tick, record: record.get("continuation_requires_session") is not True,
    )
    with harness.native_io() as native:
        case = saved_case(native)
        case.finish_calculation()
        for _ in range(3):
            with pytest.raises(Suspended):
                case.look()
        held = harness.read()
        assert held["status"] == "waiting" and held["pending_results"] and harness.model_calls == []
        late = datetime.fromisoformat(held["execution_deadline_at"]) + timedelta(seconds=1)

        class Late(datetime):
            @classmethod
            def now(cls, tz=None):
                return late.astimezone(tz) if tz is not None else late.replace(tzinfo=None)

        for module in (harness.recovery, harness.continuation, importlib.import_module("functions_orchestration_leases")):
            monkeypatch.setattr(module, "_now", lambda: late)
        monkeypatch.setattr(harness.execution, "datetime", Late)
        scheduler.continue_workflow_orchestration_once(
            dict(held), resources=resources(harness, clock=lambda: late)[0], authorize=lambda: None,
        )
        assert harness.read()["failure"]["code"] == "run_timeout"
        with pytest.raises(chat_execution.WorkflowChatExecutionError):
            case.look()


def test_without_the_workflows_identity_the_kept_result_stays_closed(harness, saved_case):  # noqa: F811
    """The guard is not what protects the result: its reader refuses a caller that holds no roles."""
    from functions_orchestration_result_contracts import TaskResult
    from functions_orchestration_results import ResultUnavailableError

    with harness.native_io() as native:
        saved_case(native)
        kept = TaskResult.from_dict(harness.read()["task_results"]["agent"]).output("prepared")

        def open_kept():
            services = harness.bootstrap.build_orchestration_services(
                "owner", "conversation-1", settings=harness.settings,
            )
            return services.results.open_result(kept).read_value()

        with pytest.raises(ResultUnavailableError):
            open_kept()
        with chat_execution.workflow_chat_identity({**WORKFLOW}, "conversation-1"):
            assert "The tracker lists 37 items." in json.dumps(open_kept())


def test_a_run_with_an_action_left_is_closed_and_the_action_never_runs(harness, saved_case):  # noqa: F811
    """The workflow holds the person's roles, not their session, so it does not act as them.

    It ends when the run first waits: no calculation's end could let the workflow go on.
    """
    with harness.native_io() as native:
        case = saved_case(native, acts_as_the_person=True)
        with pytest.raises(chat_execution.WorkflowChatExecutionError) as caught:
            case.look()
        closed = harness.read()
        assert closed["status"] == "failed" and closed["failure"]["code"] == waits.PERSON_NEEDED_CODE
        assert workflow_policy_failure(caught.value)["error_code"] == waits.PERSON_NEEDED_CODE
        statuses = {row["step_id"]: row["status"] for row in closed["execution_steps"]}
        assert statuses["agent"] == "completed" and statuses["send"] not in {"completed", "running"}
        assert len(case.asked) == 1 and harness.model_calls == []


# --- the reply's line about a run that already ended --------------------------------------


@pytest.mark.parametrize("state,said", [
    ("completed", "It has finished, and its results are posted"), ("failed", "failed. Its run in Workflows says why"),
    ("cancelled", "was cancelled before it finished"), ("running", "Started"),
])
def test_the_reply_states_a_run_that_already_ended_as_ended(monkeypatch, state, said):
    """Fixture H: the line came from the step's saved record, and nothing read the run again."""
    workflow_runs = importlib.import_module("functions_orchestration_workflow_runs")
    monkeypatch.setattr(workflow_runs, "read_run_control_summary", lambda *_args: {"state": state})
    plan = {"steps": [{"step_id": "run", "capability_id": "workflow_run"}]}
    steps = [{"step_id": "run", "capability_id": "workflow_run", "status": "completed", "workflow_run": {
        "name": "Briefing", "status": "queued", "run_id": RUN, "workflow_id": "workflow-1", "chat_delivery": True,
    }}]
    note = workflow_runs.workflow_run_note(plan, steps, ended=workflow_runs.ended_workflow_runs("owner", steps))
    assert said in note
    assert (workflow_runs.WORKFLOW_RUN_DELIVERY_FOLLOW_UP in note) is (state == "running")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
