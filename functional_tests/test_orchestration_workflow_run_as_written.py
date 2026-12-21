#!/usr/bin/env python3
# test_orchestration_workflow_run_as_written.py
"""
Functional test for a chat answer that is a waited workflow run's own text.
Version: 1.0.331
Implemented in: 1.0.331

This test ensures that a plan which waits for a saved workflow run and adds nothing of its own
delivers the run's final text as the workflow wrote it, with no model call.

Run 26 (WF-04): the plan was ``workflow_run`` and ``compose``. The run's final note held each
airport's observation time; the answer step had a model write the note again, and the times were
gone. Which answers may be the run's text is decided from typed plan facts (the answer step's
inputs, outputs and arguments), and whether this one is, from the planner's ``saved_run_result``
choice. The step's instruction is never read.
"""

import importlib
import os
import sys
from copy import deepcopy

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_harness_routes import modules  # noqa: F401,E402
from test_orchestration_workflow_run_adapter import (  # noqa: F401,E402
    _harness,
    _signed_in,
    world,
    wr,
)
from test_orchestration_workflow_run_capability import _handle, _run  # noqa: E402
from test_orchestration_workflow_run_planning_context import RUN_SETTINGS, wf  # noqa: F401,E402
from test_orchestration_workflow_run_wait_planner import _ready  # noqa: E402
from test_support.orchestration_harness_execution import (  # noqa: E402
    HarnessEnvironment,
    compose_step,
    decoded_frames,
    input_binding,
)

# The WF-04 run's shape: two agent tasks, then the default model's note, which is the final output.
NOTE = (
    "## Morning weather\n\n"
    "- **Site A**: 12 kt, clear. Observed 18:53 UTC.\n"
    "- **Site B**: 8 kt, few clouds. Observed 18:54 UTC.\n"
    "- **Site C**: calm. Observed 18:53 UTC.\n"
)
POINTER = {"version": "workflow-result-v1", "workflow_id": "workflow-1", "run_id": "saved-run-1",
           "result_sha256": "a" * 64}


def _excerpt(text, **changes):
    return {"label": "Task", "kind": "text", "final": False, "text": text, "truncated": False, "note": None, **changes}


def _result(**changes):
    return {
        "descriptor": {**POINTER, "workflow_name": "Weekly digest", "status": "completed",
                       "completed_at": "2026-12-19T19:28:37+00:00"},
        "partial": False, "output_count": 3, "saved_inputs": [], "truncated": True, "omitted_outputs": 0,
        "skipped_reports": 0, "analysis_only": False, "analysis_excerpted": 3,
        "excerpts": [_excerpt(NOTE, final=True), _excerpt("Observations.", truncated=True), _excerpt("Forecasts.")],
        **changes,
    }


# An earlier turn's retained result, bound as the saved plans bind it.
EARLIER = "saved_" + "0" * 24


def _earlier_input():
    return {"binding": {**input_binding(None, None), "existing_result": EARLIER}, "allow_partial": True}


def _answer(**changes):
    step = compose_step("answer", inputs={"digest": {"binding": input_binding("run_digest", "run")}})
    step["arguments"] = {"instruction": "Present the briefing.", "knowledge_basis": "sources",
                         "saved_run_result": "as_is"}
    step.update(deepcopy(changes))
    return step


@pytest.fixture
def wait(modules):  # noqa: F811
    return importlib.import_module("functions_orchestration_workflow_run_wait")


def test_the_run_alone_is_the_answer(wait):
    assert wait.as_written_run_input(_answer(), "answer") == "digest"
    text = _answer(outputs=[{"name": "answer", "kind": "text-v1"}])
    assert wait.as_written_run_input(text, "answer") == "digest"
    # What the instruction says is a model's text and decides nothing.
    other = _answer(arguments={"instruction": "Anything else.", "saved_run_result": "as_is"})
    assert wait.as_written_run_input(other, "answer") == "digest"


BINDING = {"binding": {"step_id": "run_digest", "output_name": "run"}}
ADDS = {
    "another input": {"inputs": {"digest": BINDING, "notes": {"binding": {"step_id": "read", "output_name": "text"}}}},
    "an optional input": {"inputs": {"digest": {**BINDING, "optional": True}}},
    "another output of a step": {"inputs": {"digest": {"binding": {"step_id": "run_digest", "output_name": "text"}}}},
    "no input": {"inputs": {}},
    "two outputs": {"outputs": [{"name": "answer", "kind": "markdown-v1"}, {"name": "rows", "kind": "records-v1"}]},
    "records": {"outputs": [{"name": "rows", "kind": "records-v1"}]},
    "a profile": {"outputs": [{"name": "answer", "kind": "markdown-v1", "profile": "deck"}]},
    "a visual": {"arguments": {"instruction": "x", "saved_run_result": "as_is", "visuals": ["chart"]}},
    "a saved workflow": {"arguments": {"instruction": "x", "saved_run_result": "as_is", "workflows": ["w"]}},
    "a calculation": {"arguments": {
        "instruction": "x", "saved_run_result": "as_is", "tabular_requirement": {"mode": "overview"},
    }},
}


@pytest.mark.parametrize("adds", sorted(ADDS))
def test_a_plan_that_adds_something_is_written_by_its_answer_step(wait, adds):
    step = _answer(**ADDS[adds])
    assert wait.as_written_run_input(step, "answer") is None
    # A new plan may not promise as_is there; work_on says what the step does anyway.
    waits, final = {"run_digest": {}}, {"step_id": "answer"}
    assert wait.run_result_choice_problem([step], final, waits) == (step, "run_result_as_is_not_applicable")
    step["arguments"]["saved_run_result"] = "work_on"
    assert wait.run_result_choice_problem([step], final, waits) is None


def _choice(value, **arguments):
    """The answer step with this ``saved_run_result``; None leaves it out."""
    stated = {} if value is None else {"saved_run_result": value}
    return _answer(arguments={"instruction": "Translate it.", "knowledge_basis": "sources", **stated, **arguments})


def test_the_knowledge_basis_does_not_decide(wait):
    """No model writes an as_is answer, so what it could have written from is not asked."""
    assert wait.as_written_run_input(_choice("as_is", knowledge_basis="general_knowledge"), "answer") == "digest"


@pytest.mark.parametrize("value, rule", [
    (None, "run_result_choice_missing"), ("translate", "argument_schema_invalid"), ("", "argument_schema_invalid"),
])
def test_a_new_plan_without_a_valid_choice_is_returned_to_the_planner(world, wf, wr, monkeypatch, value, rule):  # noqa: F811
    schema = importlib.import_module("functions_orchestration_schema")
    planner = importlib.import_module("functions_orchestration_planner")
    with pytest.raises(schema.PlanValidationError) as refused:
        _execute(monkeypatch, wf, wr, answer=_choice(value))
    assert (refused.value.code, refused.value.rule) == ("plan_arguments_invalid", rule)
    assert planner.plan_refusal_correctable(refused.value.code, refused.value.rule)
    if value is None:
        assert "saved_run_result" in refused.value.feedback["correction"]


def test_a_saved_plan_without_the_choice_is_written_by_its_answer_step(wait, modules, wf):  # noqa: F811
    """A plan saved before the choice existed stands, also when it is checked again for a revision."""
    schema = importlib.import_module("functions_orchestration_schema")
    old = _choice(None)
    assert wait.as_written_run_input(old, "answer") is None
    planning = _ready(wf)
    steps = [{**_run(_handle(planning, "Weekly digest")), "enabled": True}, old]
    final = {"step_id": "answer", "output_name": "answer"}
    waits = schema._new_plan_run_waits(steps, final, wait.with_standing_plan(planning))
    assert set(waits) == {"run_digest"}
    with pytest.raises(schema.PlanValidationError):
        schema._new_plan_run_waits(steps, final, planning)


def test_the_planner_sees_the_choice_only_when_it_could_wait(modules):  # noqa: F811
    registry = importlib.import_module("functions_orchestration_registry")
    compose = next(item for item in registry.build_planner_capability_projection(
        [registry.get_capability("compose", contract_version=2)],
    ) if item["id"] == "compose")

    def shown(workflows):
        given = registry.planner_capabilities_for_workflows([compose], {"catalog": {"workflows": workflows}})
        return {"workflows", "saved_run_result"} & set(given[0]["inputs"]["properties"])

    assert shown([]) == set()
    assert shown([{"handle": "w"}]) == {"workflows"}
    assert shown([{"handle": "w", "waitable": True}]) == {"workflows", "saved_run_result"}


def test_only_the_answer_itself_is_delivered_as_written(wait):
    assert wait.as_written_run_input(_answer(), "summary") is None
    assert wait.as_written_run_input({**_answer(), "enabled": False}, "answer") is None
    assert wait.as_written_run_input({**_answer(), "capability_id": "render_file"}, "answer") is None


def _after_an_earlier_turn(monkeypatch, planning, steps):
    """The plan in a chat whose earlier turn's answer it also reads, as every saved run-now plan did."""
    harness = HarnessEnvironment(monkeypatch)
    harness.settings.update(RUN_SETTINGS)
    harness.create([compose_step("proposed")], replies=["I proposed the workflow."],
                   final_response=input_binding("proposed"), run_id="run-0", plan_id="plan-0")
    first = harness.prepare()
    try:
        decoded_frames(first.execute(emit=lambda event: None))
    finally:
        first.close()
    listed = harness.run_store.list_conversation_runs("conversation-1", "owner", limit=10, strict=True)
    offered = harness.service_bindings.discover_result_aliases(listed, harness.services().results)["aliases"]
    alias = next(iter(offered))
    for step in steps:
        for value in step["inputs"].values():
            if value["binding"].get("existing_result") == EARLIER:
                value["binding"]["existing_result"] = alias
    real_normalize = harness.schema.normalize_plan

    def normalize(raw, *args, **kwargs):
        kwargs["available_capability_ids"] = [*kwargs["available_capability_ids"], "workflow_run"]
        return real_normalize(raw, *args, workflow_planning=planning, existing_results=offered, **kwargs)

    monkeypatch.setattr(harness.schema, "normalize_plan", normalize)
    harness.model_calls.clear()
    harness.create(steps, replies=["A shorter note without the times."], final_response=input_binding("answer"),
                   workflow_planning=planning, result_aliases={name: ref.to_dict() for name, ref in offered.items()})
    return harness


def _execute(monkeypatch, wf, wr, *, result=None, outcome="consumed", answer=None, more=(), authorize=None):  # noqa: F811
    """Run the waited plan to its end; the run step completes as the resume path completes it."""
    results = importlib.import_module("functions_orchestration_workflow_results")
    values = importlib.import_module("functions_orchestration_result_runtime")
    planning = _ready(wf)
    planning["workflow_run_wait"]["headless_capability_ids"] += [step["capability_id"] for step in more]
    reads = []

    def read(user_id, workflow_id, run_id, **options):
        reads.append((user_id, workflow_id, run_id, options))
        return deepcopy(result or _result())

    monkeypatch.setattr(results, "_read_result", read)
    monkeypatch.setattr(results, "_authorize_result_context", authorize or (lambda *args, **kwargs: {}))

    def finished(step, context, *, settings, user_id, emit=None, cancel_requested=None):
        ended = wr._wait_record(
            outcome, run_id=POINTER["run_id"], run_status="completed",
            pointer=POINTER, posts_to_chat=outcome != "consumed",
        )
        return wr._complete_wait(
            step, context, service=values.require_result_service(context), producer=context.result_producer(step),
            user_id=user_id, start={"name": "Weekly digest", "status": "queued", "reason": None,
                                    "workflow_id": POINTER["workflow_id"], "run_id": POINTER["run_id"]},
            wait=ended, guard_token=context.result_guard_token_for_step(step["step_id"]),
            input_fingerprint=context.result_input_fingerprint_for_step(step["step_id"]),
        )

    monkeypatch.setattr(wr, "adapter_workflow_run", finished)
    steps = [_run(_handle(planning, "Weekly digest")), answer or _answer(), *more]
    if any("existing_result" in value["binding"] and value["binding"]["existing_result"]
           for step in steps for value in step["inputs"].values()):
        harness = _after_an_earlier_turn(monkeypatch, planning, steps)
    else:
        harness = _harness(monkeypatch, planning, steps, ["A shorter note without the times."])
    execution = _signed_in(harness.prepare())
    try:
        decoded_frames(execution.execute(emit=lambda event: None))
    finally:
        execution.close()
    return harness, reads


def _message(harness):
    return harness.assistant_messages()[-1]


def test_the_runs_note_is_the_answer_word_for_word(world, wf, wr, monkeypatch):  # noqa: F811
    harness, reads = _execute(monkeypatch, wf, wr)
    message = _message(harness)
    assert NOTE.strip() in message["content"]
    assert "This is its result as the workflow wrote it." in message["content"]
    assert harness.model_calls == [], "no model writes the run's text again"
    assert reads and all(call[3]["expected_sha256"] == POINTER["result_sha256"] for call in reads)
    assert [item["run_id"] for item in message["metadata"]["workflow_result_contexts"]] == [POINTER["run_id"]]


def test_the_saved_wf04_plan_delivers_the_runs_note(world, wf, wr, monkeypatch):  # noqa: F811
    """WF-04's saved run-now plan, scrubbed: its answer step also reads the message that proposed the workflow.

    Kept from the saved record: the two steps, both inputs, the one Markdown output and the
    arguments. The run was three tasks that saved no analysis. ``saved_run_result`` is what this
    version asks the planner for; the saved plan has none, so by itself it is still written.
    """
    saved = _answer(
        inputs={"prior_workflow_proposal": _earlier_input(),
                "weather": {"binding": input_binding("run_digest", "run"), "allow_partial": False}},
        arguments={"instruction": "Present the briefing.", "knowledge_basis": "sources",
                   "response_policy": "available_information", "content_intent": "substantive"},
    )
    waiting = importlib.import_module("functions_orchestration_workflow_run_wait")
    assert waiting.as_written_run_input(saved, "answer") is None
    problem = waiting.run_result_choice_problem([saved], {"step_id": "answer"}, {"run_digest": {}})
    assert problem == (saved, "run_result_choice_missing")
    saved["arguments"]["saved_run_result"] = "as_is"
    harness, _reads = _execute(monkeypatch, wf, wr, answer=saved, result=_result(analysis_excerpted=0))
    content = harness.assistant_messages()[-1]["content"]
    assert NOTE.strip() in content and content.count("UTC") == 3
    assert harness.model_calls == []


def test_a_result_to_work_on_is_written_by_the_answer_step(world, wf, wr, monkeypatch):  # noqa: F811
    harness, _reads = _execute(monkeypatch, wf, wr, answer=_choice("work_on"))
    content = _message(harness)["content"]
    assert len(harness.model_calls) >= 1
    assert "A shorter note without the times." in content and "Observed 18:53 UTC" not in content
    assert "Its results were used in this answer." in content


@pytest.mark.parametrize("result", [
    _result(partial=True),
    _result(excerpts=[_excerpt(NOTE, final=True, truncated=True)]),
    _result(excerpts=[_excerpt("{}", final=True, kind="records")]),
])
def test_a_result_that_is_not_whole_text_is_written_by_the_answer_step(world, wf, wr, monkeypatch, result):  # noqa: F811
    harness, _reads = _execute(monkeypatch, wf, wr, result=result)
    assert len(harness.model_calls) >= 1
    assert "Its results were used in this answer." in _message(harness)["content"]


def test_a_wait_that_ended_without_the_result_is_written_by_the_answer_step(world, wf, wr, monkeypatch):  # noqa: F811
    harness, reads = _execute(monkeypatch, wf, wr, outcome="timeout")
    assert reads == [] and len(harness.model_calls) >= 1
    assert "as the workflow wrote it" not in _message(harness)["content"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
