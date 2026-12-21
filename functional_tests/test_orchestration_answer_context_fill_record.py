#!/usr/bin/env python3
# test_orchestration_answer_context_fill_record.py
"""
Functional test for the context ring on orchestration plan replies.
Version: 1.0.405
Implemented in: 1.0.405

This test ensures that the size of the request that wrote a plan's answer reaches the reply
(`metadata.context_fill`) when the answer step ran under its own model binding (Auto routing)
and when an attempt used the step's saved result instead of running it. Before 1.0.405 the size
was kept on the model-call function of the run, so a step given its own function lost it and
an attempt that made no answer request had none.

The model-call function and the step model binding are the application's own; only the model
endpoint is a stand-in.
"""

import sys
from copy import copy
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.insert(0, str(APP))
sys.path.insert(0, str(Path(__file__).resolve().parent))

# The application path is established above, before application imports.
import functions_orchestration_usage as plan_usage  # noqa: E402
from functions_orchestration_model_routing import step_model_context  # noqa: E402
from test_support.app_stubs import import_app_module  # noqa: E402

FILL = {"model": "gpt-5", "peak_request": 46000, "limit": 200000, "percent": 23}


def _reply(prompt_tokens):
    return SimpleNamespace(
        usage=SimpleNamespace(prompt_tokens=prompt_tokens, completion_tokens=20, total_tokens=prompt_tokens + 20),
        choices=[SimpleNamespace(
            finish_reason="stop", message=SimpleNamespace(content="An answer.", refusal=None),
        )],
    )


def _model(deployment, sizes):
    sizes = list(sizes)
    return SimpleNamespace(
        deployment=deployment, provider="aoai", behavior_name=deployment, response_length=256,
        model_metadata={"id": deployment}, model_id=deployment, endpoint_id=f"ep-{deployment}",
        create_completion=lambda **_: _reply(sizes.pop(0)),
        as_planner_client=lambda: "planner", close=lambda: None,
    )


def test_a_step_bound_to_its_own_model_keeps_the_answer_request():
    """Auto routing gives the answer step its own model-call function; the size is still kept."""
    execution = import_app_module("functions_orchestration_execution")
    routing = sys.modules["functions_orchestration_model_routing"]
    observations = {}

    def build(model):
        return execution.build_harness_invoke_prompt(
            model, token_usage={}, revalidate=lambda: None, observations=observations,
        )

    run_invoke = build(_model("run-model", []))
    context = SimpleNamespace(
        user_id="user", invoke_prompt=run_invoke, gpt_model="run-model", model_context={},
        planner_client="planner", planner_deployment="run-model",
    )
    # The executor runs each step on a copy of the run's context, as here.
    scoped = copy(context)
    step_model = _model("step-model", [900, 46000])
    step = {"capability_id": "compose", "model_binding": {
        "selection": {"model_deployment": "step-model"}, "profile_id": "p",
        "profile_revision": "r", "required_capabilities": [],
    }}
    original = routing.validate_step_binding
    routing.validate_step_binding = lambda *args, **kwargs: None
    try:
        before = plan_usage.begin_step_observations(observations)
        with step_model_context(
            step, scoped, settings={}, seeds={}, resolve_model=lambda *_: step_model, invoke_factory=build,
        ):
            assert scoped.invoke_prompt is not run_invoke
            scoped.invoke_prompt("Read the inputs.", stage="orchestration_gather")
            scoped.invoke_prompt("Write the answer.", stage=plan_usage.ANSWER_COMPOSE_STAGE)
        rows = plan_usage.end_step_observations(before, observations)
    finally:
        routing.validate_step_binding = original
    # The run's own function made no answer request and holds nothing; the record does.
    assert not hasattr(run_invoke, "answer_context_fill")
    fill = plan_usage.step_answer_context_fill(rows)
    assert fill["model"] == "step-model" and fill["peak_request"] == 46000, fill
    # The step's fullest request is a different number and is still reported as before.
    assert plan_usage.step_context_fill(rows)["peak_request"] == 46000
    assert [row["request_count"] for row in rows] == [2]


def test_the_answer_request_belongs_to_the_step_that_made_it():
    """The size is cleared when the next step begins, and the last answer request wins."""
    observations = {}
    plan_usage.observe_model_request(observations, "gpt-5", {"prompt_tokens": 30000}, limit=200000, answer_request=True)
    plan_usage.observe_model_request(observations, "gpt-5", {"prompt_tokens": 46000}, limit=200000, answer_request=True)
    plan_usage.observe_model_request(observations, "gpt-5", {"prompt_tokens": 90000}, limit=200000)
    rows = plan_usage.end_step_observations({}, observations)
    assert plan_usage.step_answer_context_fill(rows) == FILL
    assert plan_usage.step_context_fill(rows)["peak_request"] == 90000

    before = plan_usage.begin_step_observations(observations)
    plan_usage.observe_model_request(observations, "gpt-5", {"prompt_tokens": 500}, limit=200000)
    later = plan_usage.end_step_observations(before, observations)
    assert plan_usage.step_answer_context_fill(later) is None
    assert all("answer_request" not in row for row in later)
    for odd in (None, [], [None], [{"answer_request": 0}], [{"answer_request": "9"}]):
        assert plan_usage.step_answer_context_fill(odd) is None


def test_a_step_that_does_not_run_keeps_its_saved_answer_request():
    """A reused step takes the size from this run's earlier record, else from what it inherited."""
    prior = [{"step_id": "answer", "answer_context_fill": dict(FILL)}, {"step_id": "search"}]
    assert plan_usage.carried_answer_context_fill("answer", prior, {}) == FILL
    assert plan_usage.carried_answer_context_fill("search", prior, {}) is None
    inherited = {"answer": {"model": "gpt-5", "peak_request": 12000, "limit": None, "percent": None}}
    assert plan_usage.carried_answer_context_fill("answer", [], inherited)["peak_request"] == 12000
    assert plan_usage.carried_answer_context_fill("answer", prior, inherited) == FILL
    for odd in (None, "x", {"answer": "x"}, {"answer": {"peak_request": 0}}):
        assert plan_usage.carried_answer_context_fill("answer", None, odd) is None


def test_a_new_attempt_inherits_the_sizes_of_the_steps_it_reuses():
    """Only reused steps are inherited, through a chain of attempts, and extra fields are dropped."""
    first = {"execution_steps": [
        {"step_id": "answer", "answer_context_fill": {**FILL, "secret": "x"}},
        {"step_id": "draft", "answer_context_fill": {"model": "m", "peak_request": 7, "limit": None, "percent": None}},
    ]}
    assert plan_usage.inherited_answer_context_fills(["answer"], first) == {"answer": FILL}
    # The second attempt reused the step, so its record holds the size only as inherited.
    second = {
        "answer_context_fills": {"answer": dict(FILL)},
        "execution_steps": [{"step_id": "answer", "reused": True, "answer_context_fill": None}],
    }
    assert plan_usage.inherited_answer_context_fills(["answer"], second, second) == {"answer": FILL}
    newer = {"execution_steps": [{"step_id": "answer", "answer_context_fill": {**FILL, "peak_request": 50000}}]}
    assert plan_usage.inherited_answer_context_fills(["answer"], first, newer)["answer"]["peak_request"] == 50000
    assert plan_usage.inherited_answer_context_fills([], first) == {}
    assert plan_usage.inherited_answer_context_fills(["answer"], None, {}, {"execution_steps": [None]}) == {}


def test_the_reply_reads_the_final_response_step():
    """The reply's size is the final response step's, not an earlier step that also wrote text."""
    plan = {"final_response": {"step_id": "answer", "output_name": "answer"}}
    steps = [
        {"step_id": "answer", "answer_context_fill": dict(FILL)},
        {"step_id": "appendix", "answer_context_fill": {"model": "m", "peak_request": 7, "limit": None, "percent": None}},
    ]
    assert plan_usage.reply_context_fill(plan, steps) == FILL
    # The final step made no such request: the last step that did is used.
    assert plan_usage.reply_context_fill({"final_response": {"step_id": "render"}}, steps)["peak_request"] == 7
    assert plan_usage.reply_context_fill(plan, [{"step_id": "answer"}], {"answer": dict(FILL)}) == FILL
    assert plan_usage.reply_context_fill(plan, [{"step_id": "search"}]) is None
    assert plan_usage.reply_context_fill(None, None) is None
    assert plan_usage.reply_context_fill({}, [None, {"answer_context_fill": "x"}]) is None


def test_the_run_records_and_saves_the_size_through_the_step_record():
    """The harness notes the answer request, the executor records it, and the reply reads the record."""
    execution = (APP / "functions_orchestration_execution.py").read_text(encoding="utf-8")
    assert "answer_request=stage == ANSWER_COMPOSE_STAGE," in execution
    assert "invoke_prompt.answer_context_fill" not in execution
    saved = execution.index('metadata["context_fill"] = context_fill')
    assert execution.index("context_fill = reply_context_fill(") < saved
    assert saved < execution.index('"metadata": metadata, **model_metadata, **reasoning,')
    assert "self.context.inherited_answer_context_fills = deepcopy(" in execution

    executor = (APP / "functions_orchestration_executor.py").read_text(encoding="utf-8")
    assert "'answer_context_fill': answer_fill or carried_answer_context_fill(" in executor
    assert executor.count("answer_fill = step_answer_context_fill(") == 2

    recovery = (APP / "functions_orchestration_recovery.py").read_text(encoding="utf-8")
    assert "child['answer_context_fills'] = inherited_answer_context_fills(" in recovery


def run_all():
    tests = [
        test_a_step_bound_to_its_own_model_keeps_the_answer_request,
        test_the_answer_request_belongs_to_the_step_that_made_it,
        test_a_step_that_does_not_run_keeps_its_saved_answer_request,
        test_a_new_attempt_inherits_the_sizes_of_the_steps_it_reuses,
        test_the_reply_reads_the_final_response_step,
        test_the_run_records_and_saves_the_size_through_the_step_record,
    ]
    for test in tests:
        print(f"Testing {test.__name__}...")
        try:
            test()
            print("Test passed!")
        except Exception as error:
            print(f"Test failed: {error}")
            import traceback
            traceback.print_exc()
            return False
    return True


if __name__ == "__main__":
    sys.exit(0 if run_all() else 1)
