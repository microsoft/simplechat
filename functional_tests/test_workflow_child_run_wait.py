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
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from test_orchestration_continuation import harness, initialized_continuation  # noqa: F401 (fixtures)
from test_workflow_chat_execution import ChildRuntime, execute
from test_workflow_runtime_integration import ServiceContainer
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
from functions_workflow_runtime_store import WorkflowRuntimeStore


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
        super().__init__()
        self.pending, self.run, self.ended, self.stops, self.advances = True, run, False, [], 0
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
        assert exports._read_run("owner", job_id)["status"] == "canceled"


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
