#!/usr/bin/env python3
# test_orchestration_workflow_run_wait_render_file.py
"""
Functional test for a file written from a waited workflow run's result.
Version: 1.0.409
Implemented in: 1.0.409

This test ensures that a plan which waits for a saved workflow run may also make a file of its
answer, and that the file is held to the same access as the answer.

Run 26 (WF-02): "Run it now and give me a Word file" could not wait, because no step but the
answer step was allowed to use a waited run's result. The rule is there because an answer written
from a workflow result is masked once that result is gone or its chat is no longer private, and a
file would have carried the text past that masking.
"""

import importlib
import os
import sys
from copy import deepcopy
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_harness_routes import modules  # noqa: F401,E402
from test_orchestration_workflow_run_adapter import world, wr  # noqa: F401,E402
from test_orchestration_workflow_run_as_written import POINTER, _answer, _execute, _message  # noqa: E402
from test_orchestration_workflow_run_planning_context import wf  # noqa: F401,E402
from test_support.orchestration_harness_execution import render_step  # noqa: E402


@pytest.fixture
def wait(modules):  # noqa: F811
    return importlib.import_module("functions_orchestration_workflow_run_wait")


RUN = {"step_id": "run_digest", "capability_id": "workflow_run", "inputs": {}, "arguments": {"workflow": "w"}}
FINAL = {"step_id": "answer", "output_name": "answer"}


def _file(source="answer", output="answer", step_id="file", **changes):
    return {"step_id": step_id, "capability_id": "render_file", "arguments": {},
            "inputs": {"source": {"binding": {"step_id": source, "output_name": output}}}, **changes}


def _names(step_id, capability_id, *producers):
    return {"step_id": step_id, "capability_id": capability_id, "depends_on": list(producers), "inputs": {}}


def test_a_file_of_the_answer_keeps_the_wait(wait):
    """WF-02's request without the work it did again: run it, answer, and make the file."""
    assert wait.waited_run_consumers_valid([RUN, _answer(), _file()], FINAL, "run_digest")
    ordered = _file(depends_on=["run_digest", "answer"])
    assert wait.waited_run_consumers_valid([ordered, RUN, _answer()], FINAL, "run_digest")


def test_the_saved_wf02_plan_can_wait_without_the_work_it_did_again(wait):
    """WF-02's saved run-now plan, scrubbed: a run, an agent call, an answer with a document, and its file.

    The saved workflow is quick (durable, two tasks, no Run as), so only two things kept the plan
    from waiting: the agent call, which redid the workflow's work, and the file.
    """
    def earlier(name):
        return {name: {"binding": {"step_id": None, "existing_result": f"saved_{name}", "output_name": None},
                       "allow_partial": True}}

    answer = {
        "step_id": "summary", "capability_id": "compose", "enabled": True,
        "arguments": {"instruction": "x", "knowledge_basis": "sources", "response_policy": "available_information"},
        "inputs": {**earlier("confirmation"), **earlier("template"),
                   "readings": {"binding": {"step_id": "run_digest", "output_name": "run"}}},
        "outputs": [{"name": "summary_document", "kind": "markdown-v1"}, {"name": "answer", "kind": "markdown-v1"}],
    }
    steps = [{**RUN, "enabled": True}, answer, {**_file("summary", "summary_document"), "enabled": True}]
    final = {"step_id": "summary", "output_name": "answer"}
    planning = {
        "handles": {"workflows": {"w": {"id": "workflow-1"}}},
        "catalog": {"workflows": [{"handle": "w", "name": "W", "durable": True, "waitable": True}]},
        "workflow_run_wait": {"ready": True, "headless_capability_ids": ["compose", "render_file", "workflow_run"]},
    }
    assert set(wait.compute_workflow_run_waits(steps, final, planning)) == {"run_digest"}
    agent = {"step_id": "readings", "capability_id": "agent_invoke", "enabled": True, "inputs": {}, "arguments": {}}
    assert wait.compute_workflow_run_waits([*steps, agent], final, planning) == {}


@pytest.mark.parametrize("steps", [
    [_file("run_digest", "run")],
    [_file(), _names("notes", "compose", "file")],
    [_file(), _names("second", "render_file", "file")],
    [_names("analysis", "tabular_analyze", "answer")],
    [_names("agent", "agent_invoke", "answer")],
], ids=["the run itself", "a step after the file", "a file of the file", "an analysis", "an agent"])
def test_no_other_step_takes_the_result_out_of_the_answer(wait, steps):
    assert not wait.waited_run_consumers_valid([RUN, _answer(), *steps], FINAL, "run_digest")


def test_only_a_file_of_the_runs_text_is_held_to_the_run(wait):
    other = {"step_id": "other", "capability_id": "compose", "inputs": {}}
    plan = {"steps": [RUN, _answer(), other, _file(), _file("other", step_id="other_file")],
            "workflow_run_waits": {"run_digest": {"version": 1, "workflow": "w"}}}
    assert wait.waited_run_file_sources(plan, _file()) == ["run_digest"]
    assert wait.waited_run_file_sources(plan, plan["steps"][-1]) == []
    assert wait.waited_run_file_sources(plan, _answer()) == []
    assert wait.waited_run_file_sources({**plan, "workflow_run_waits": {}}, _file()) == []


class Changed:
    """The result reader's answer for a context: readable until ``gone`` is set."""

    def __init__(self, error):
        self.gone, self.calls, self.error = False, 0, error

    def __call__(self, user_id, context, **options):
        self.calls += 1
        if self.gone:
            raise self.error
        return {}


@pytest.fixture
def made(world, wf, wr, monkeypatch):  # noqa: F811
    """The waited plan run to its end, with a file of its answer."""
    reader = importlib.import_module("functions_workflow_result_reader")
    access = Changed(reader.WorkflowResultUnavailable("workflow_result_changed"))
    harness, _reads = _execute(
        monkeypatch, wf, wr, authorize=access, more=[render_step("file", "md", source="answer")],
    )
    return SimpleNamespace(harness=harness, access=access, rendering=harness.services().rendering)


def test_the_plan_waits_answers_and_makes_the_file(made):
    record = made.harness.read()
    assert record["plan"]["workflow_run_waits"], "the plan should wait for the run"
    assert record["status"] == "completed", record.get("failures")
    outputs = made.rendering.list_public_outputs("run-1")
    assert [(item["state"], item["available"]) for item in outputs] == [("completed", True)]
    assert len(made.rendering.committed_artifacts("run-1")) == 1


def test_the_file_is_withheld_when_the_result_is_gone(made):
    made.access.gone = True
    outputs = made.rendering.list_public_outputs("run-1")
    assert [item["available"] for item in outputs] == [False]
    assert made.rendering.committed_artifacts("run-1") == []
    output_id = outputs[0]["output_id"]
    errors = importlib.import_module("functions_orchestration_output_store")
    with pytest.raises(errors.OutputUnavailableError) as refused:
        with made.rendering.open_download(output_id):
            pass
    assert refused.value.code == "output_source_changed"


def test_the_file_is_withheld_when_the_chat_is_not_private(made, monkeypatch):
    results = importlib.import_module("functions_orchestration_workflow_results")
    monkeypatch.setattr(results, "conversation_is_private", lambda conversation, user_id: False)
    assert [item["available"] for item in made.rendering.list_public_outputs("run-1")] == [False]


def test_a_storage_fault_does_not_call_the_file_gone(made):
    reader = importlib.import_module("functions_workflow_result_reader")
    errors = importlib.import_module("functions_orchestration_output_store")
    made.access.gone, made.access.error = True, reader.WorkflowResultUnavailable("workflow_result_storage_unavailable")
    with pytest.raises(errors.OutputStorageError):
        made.rendering.list_public_outputs("run-1")


def test_the_file_goes_with_an_answer_whose_result_changed(world, wf, wr, monkeypatch):  # noqa: F811
    reader = importlib.import_module("functions_workflow_result_reader")
    rendering = importlib.import_module("functions_orchestration_rendering")
    access = Changed(reader.WorkflowResultUnavailable("workflow_result_changed"))
    render = rendering.execute_render_file

    def rendered_then_changed(*args, **kwargs):
        result = render(*args, **kwargs)
        access.gone = True
        return result

    monkeypatch.setattr(rendering, "execute_render_file", rendered_then_changed)
    harness, _reads = _execute(
        monkeypatch, wf, wr, authorize=access, more=[render_step("file", "md", source="answer")],
    )
    assert harness.read()["status"] == "failed"
    store = harness.services().rendering.store
    records = store.list_outputs("run-1")
    assert records and all(record.get("deleted_at") for record in records), "the file should be removed"
    assert "Observed 18:53 UTC" not in _message(harness)["content"]


def test_no_file_is_made_of_an_answer_without_the_result(world, wf, wr, monkeypatch):  # noqa: F811
    harness, _reads = _execute(
        monkeypatch, wf, wr, outcome="timeout", more=[render_step("file", "md", source="answer")],
    )
    record = harness.read()
    row = next(step for step in record["execution_steps"] if step["step_id"] == "file")
    assert row["status"] == "skipped" and row["failure"]["code"] == "workflow_run_file_not_made"
    assert harness.services().rendering.list_public_outputs("run-1") == []
    assert "This file wasn't made" in _message(harness)["content"]


def test_a_later_turn_gets_no_reference_to_a_waited_runs_answer(made):
    services = importlib.import_module("functions_orchestration_services")
    run = dict(made.harness.read())
    results = made.harness.services().results
    assert services.discover_result_aliases([run], results)["aliases"] == {}
    unwaited = deepcopy(run)
    unwaited["plan"].pop("workflow_run_waits")
    assert services.discover_result_aliases([unwaited], results)["aliases"], "only the wait makes the difference"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
