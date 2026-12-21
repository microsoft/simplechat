#!/usr/bin/env python3
# test_orchestration_run18a_calculation_inputs.py
"""
Functional test for an answer given two calculations of the same sources (run 18A, N3).
Version: 1.0.86
Implemented in: 1.0.86

This test ensures that a plan binding an earlier turn's calculation records beside its own
calculation is refused with a typed finding that names both inputs; that an answer step
refused at run time for more than one calculation fails with its own code and an
observation a plan revision reads; and that on the turn's last attempt (as the executor
marks it, the same mark the answer check reads since 1.0.85), the
answer is written from the plan's own calculation and its note says the earlier
calculation was left out.
"""

import os
import sys

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_dependency_runtime import (  # noqa: E402
    binding, compose, execute, runtime, source_input,  # noqa: F401 (fixture)
)

DOCUMENTS = ["doc-a", "doc-b"]


def _calculation_step(step_id="calculate"):
    return {
        "step_id": step_id, "capability_id": "tabular_analyze", "enabled": True,
        "arguments": {"document_ids": list(DOCUMENTS), "native_operation": "relate"},
        "outputs": [
            {"name": "records", "kind": "records-v1"}, {"name": "lineage", "kind": "records-v1"},
            {"name": "coverage", "kind": "structured-v1"},
        ],
    }


def _bound(step_id=None, output=None, alias=None):
    return {"binding": {"step_id": step_id, "output_name": output, "existing_result": alias}, "allow_partial": False}


def _plan(*, with_earlier=True):
    inputs = {
        "calculation_records": _bound("calculate", "records"),
        "calculation_lineage": _bound("calculate", "lineage"),
        "calculation_coverage": _bound("calculate", "coverage"),
    }
    if with_earlier:
        inputs.update(
            established_records=_bound(alias="saved_records"),
            established_lineage=_bound(alias="saved_lineage"),
        )
    return {"steps": [
        _calculation_step(),
        {"step_id": "answer", "capability_id": "compose", "enabled": True, "inputs": inputs,
         "arguments": {"tabular_requirement": {"mode": "calculation", "document_ids": list(DOCUMENTS)}}},
    ]}


PRODUCERS = {
    "saved_records": {"capability_id": "tabular_analyze", "output_name": "records", "complete": True},
    "saved_lineage": {"capability_id": "tabular_analyze", "output_name": "lineage", "complete": True},
}


def test_a_plan_that_binds_an_earlier_calculation_beside_its_own_is_refused(runtime):  # noqa: F811
    print("Testing the plan rule for one calculation...")
    schema = runtime.schema
    documents = {"saved_records": list(DOCUMENTS), "saved_lineage": list(DOCUMENTS)}
    with pytest.raises(schema.PlanValidationError) as caught:
        schema._validate_tabular_composition_requirements(
            _plan(), result_producers=PRODUCERS, result_documents=documents,
        )
    error = caught.value
    assert (error.code, error.rule) == ("plan_arguments_invalid", "tabular_calculation_not_single")
    assert error.feedback["calculation_record_inputs_of_this_plan"] == ["calculation_records"]
    assert error.feedback["earlier_calculation_record_inputs"] == ["established_records"]
    assert error.diagnostics["earlier_calculation_count"] == 1

    # The same plan through the planner's requirements pass, which carries the documents.
    with pytest.raises(schema.PlanValidationError) as caught:
        schema.validate_plan_requirements(
            _plan(), {}, result_producers=PRODUCERS, result_documents=documents,
        )
    assert caught.value.rule == "tabular_calculation_not_single"

    # Without the earlier result, or with one that reads only part of the sources, it stands.
    schema._validate_tabular_composition_requirements(
        _plan(with_earlier=False), result_producers=PRODUCERS, result_documents=documents,
    )
    schema._validate_tabular_composition_requirements(
        _plan(), result_producers=PRODUCERS, result_documents={"saved_records": ["doc-a"]},
    )
    # An earlier result that is not a calculation's records is not counted.
    schema._validate_tabular_composition_requirements(
        _plan(), result_documents=documents,
        result_producers={**PRODUCERS, "saved_records": {**PRODUCERS["saved_records"], "complete": False}},
    )
    print("Test passed!")


class _Reader:
    def __init__(self, step_id, output_name):
        self.reference = type("Ref", (), {})()
        self.reference.output_name = output_name
        self.reference.producer = (step_id, output_name == "never")  # hashable identity per step
        self.result_kind = "records-v1"


def test_the_inputs_left_out_are_the_earlier_calculation_only(runtime):  # noqa: F811
    print("Testing which inputs an answer leaves out...")
    result_runtime = runtime.result_runtime
    error_type = runtime.contracts.ResultContractError
    step = _plan()["steps"][1]
    readers = {
        "calculation_records": _Reader("calculate", "records"),
        "calculation_lineage": _Reader("calculate", "lineage"),
        "calculation_coverage": _Reader("calculate", "coverage"),
        "established_records": _Reader("earlier", "records"),
        "established_lineage": _Reader("earlier", "lineage"),
    }

    def refused(*names):
        return error_type(
            "result_tabular_calculation_incomplete", rule="calculation_not_single",
            diagnostics={"qualifying_inputs": tuple(sorted(names))},
        )

    assert result_runtime.calculation_inputs_left_out(
        step, readers, refused("calculation_records", "established_records"),
    ) == ("established_lineage", "established_records")
    # Two calculations of this plan: nothing is chosen.
    two_own = {**step, "inputs": {**step["inputs"], "established_records": _bound("again", "records")}}
    assert result_runtime.calculation_inputs_left_out(
        two_own, readers, refused("calculation_records", "established_records"),
    ) == ()
    # Another rule, or a single qualifying input, leaves nothing out.
    other = error_type("result_tabular_calculation_incomplete", rule="calculation_outputs_missing")
    assert result_runtime.calculation_inputs_left_out(step, readers, other) == ()
    assert result_runtime.calculation_inputs_left_out(step, readers, refused("calculation_records")) == ()
    print("Test passed!")


class _Calculation:
    """A calculation's complete records of every source, as the requirement reads them."""

    def __init__(self, step_id):
        self.reference = type("Ref", (), {})()
        self.reference.output_name = "records"
        self.reference.producer = type("Producer", (), {
            "capability_id": "tabular_analyze", "step_id": step_id, "attempt_index": 1,
        })()
        self.result_kind = "records-v1"
        self.completeness = type("Completeness", (), {"status": "complete"})()

    def lineage_sources(self):
        return [{"document_id": document_id} for document_id in DOCUMENTS]


def test_the_run_time_rule_names_the_inputs_it_counted(runtime):  # noqa: F811
    print("Testing the inputs named by calculation_not_single...")
    step = {"arguments": {"tabular_requirement": {"mode": "calculation", "document_ids": list(DOCUMENTS)}}}
    readers = {"own_records": _Calculation("calculate"), "established_records": _Calculation("earlier")}
    with pytest.raises(runtime.contracts.ResultContractError) as stopped:
        runtime.result_runtime.validate_tabular_requirement_readers(step, readers, None)
    assert stopped.value.rule == "calculation_not_single"
    assert stopped.value.diagnostics["qualifying_inputs"] == ("established_records", "own_records")
    # The input names are the plan's own words: the run's log does not carry them.
    assert "qualifying_inputs" not in runtime.composition._contract_error_fields(stopped.value)
    print("Test passed!")


def test_the_answer_step_reads_the_turns_one_last_attempt_mark(runtime):  # noqa: F811
    print("Testing that the answer step reads the executor's last-attempt mark...")
    # One reading of the turn's last attempt (1.0.85, attempt_is_final), set on the context by
    # the executor; the answer step reads that mark and computes none of its own.
    source = runtime.composition.__file__
    with open(source, encoding="utf-8") as handle:
        composition = handle.read()
    assert (
        "calculation_inputs_left_out(step, readers, refused)\n"
        "                    if getattr(context, 'final_attempt', False) is True else ()"
    ) in composition
    assert "no_revision_follows" not in composition
    assert not hasattr(sys.modules["functions_orchestration_progress"], "no_revision_follows")
    print("Test passed!")


def test_a_delivered_answer_note_says_what_it_left_out(runtime):  # noqa: F811
    print("Testing the note of an answer that left an input out...")
    schema = runtime.schema
    left_out = schema.build_failure("calculation_inputs_left_out")
    note = schema.failure_explanation([left_out], partial=True, answered=True)
    assert note == schema.ANSWERED_PARTIAL_NOTE + "\n" + left_out["message"]
    # Other causes keep the one sentence, as before.
    assert schema.failure_explanation(
        [schema.build_failure("result_invalid")], partial=True, answered=True,
    ) == schema.ANSWERED_PARTIAL_NOTE
    print("Test passed!")


def _two_calculations_run(runtime, monkeypatch, *, last_attempt):  # noqa: F811
    """An answer step with this plan's calculation and, in its place, an earlier turn's."""
    steps = [
        compose("calculate"), compose("earlier"),
        compose("answer", inputs={
            "own_records": source_input("calculate", "answer"),
            "established_records": source_input("earlier", "answer"),
        }),
    ]
    case = runtime.make(
        steps, ["Own figures.", "Earlier figures.", "The answer from the own figures."],
        final_response=binding("answer"),
    )
    composition = runtime.composition
    real_resolve = composition.resolve_step_inputs
    original = {}
    seen = {}

    def resolve(step, context):
        return real_resolve(original.get(step["step_id"], step), context)

    def validate(step, readers, service, **_options):
        if step["step_id"] == "answer":
            seen.setdefault("readers", []).append(sorted(readers))
        if {"own_records", "established_records"} <= set(readers):
            raise runtime.contracts.ResultContractError(
                "result_tabular_calculation_incomplete", rule="calculation_not_single",
                diagnostics={"qualifying_inputs": ("established_records", "own_records"), "calculation_input_count": 2},
            )

    monkeypatch.setattr(composition, "resolve_step_inputs", resolve)
    monkeypatch.setattr(composition, "validate_tabular_requirement_readers", validate)
    # The executor marks the turn's last attempt on the context (attempt_is_final, 1.0.85).
    monkeypatch.setattr(runtime.executor, "attempt_is_final", lambda settings, *, attempt_index: (
        seen.setdefault("attempts", []).append(attempt_index) or last_attempt
    ))

    def run(step, context, **options):
        if step["step_id"] == "answer":
            # The answer step reads the second calculation as an earlier turn's kept result.
            original["answer"] = step
            step = {**step, "inputs": {
                **step["inputs"],
                "established_records": {**step["inputs"]["established_records"], "binding": {
                    **step["inputs"]["established_records"]["binding"],
                    "step_id": None, "output_name": None, "existing_result": "saved_records",
                }},
            }}
        return composition.adapter_compose(step, context, **options)

    result = execute(runtime, case, get_adapter=lambda capability: run)
    return result, seen


def test_an_earlier_attempt_fails_with_its_own_code_and_the_inputs_it_counted(runtime, monkeypatch):  # noqa: F811
    print("Testing the failure a revision reads...")
    result, seen = _two_calculations_run(runtime, monkeypatch, last_attempt=False)
    [answer] = [step for step in result["steps"] if step["step_id"] == "answer"]
    assert answer["status"] == "failed"
    assert answer["failure"]["code"] == "calculation_inputs_not_single"
    assert answer["failure"]["repeats_on_retry"] is True
    assert answer["observation"] == {"code": "calculation_inputs_not_single", "inputs": [
        {"input": "established_records", "reads": "earlier_result"},
        {"input": "own_records", "reads": "plan_step"},
    ]}
    assert result["message"].endswith(runtime.schema.build_failure("calculation_inputs_not_single")["message"])
    assert seen["attempts"] == [1]
    print("Test passed!")


def test_the_last_attempt_answers_from_its_own_calculation_and_says_so(runtime, monkeypatch):  # noqa: F811
    print("Testing the last attempt's answer...")
    result, seen = _two_calculations_run(runtime, monkeypatch, last_attempt=True)
    [answer] = [step for step in result["steps"] if step["step_id"] == "answer"]
    assert answer["status"] == "partial"
    assert answer["failure"]["code"] == "calculation_inputs_left_out"
    assert answer["observation"] == {
        "code": "calculation_inputs_left_out", "inputs_left_out": ["established_records"],
    }
    # Checked again without the earlier calculation, then written from the rest.
    assert seen["readers"] == [["established_records", "own_records"], ["own_records"]]
    left_out = runtime.schema.build_failure("calculation_inputs_left_out")["message"]
    assert result["message"].startswith("The answer from the own figures.")
    assert result["message"].endswith(runtime.schema.ANSWERED_PARTIAL_NOTE + "\n" + left_out)
    assert result["outcome"] == "partial"
    print("Test passed!")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
