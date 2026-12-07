#!/usr/bin/env python3
# test_orchestration_answer_after_files_order.py
"""
Unit tests for running the answer step after the render steps that do not read it.
Version: 1.0.87
Implemented in: 1.0.87

This test ensures that a compiled plan runs its answer step (the step final_response selects)
after every render_file step that neither reads the answer nor reads a step computed from it,
keeps every declared dependency edge while doing so, and leaves a plan alone when no such render
step follows the answer. It also checks that an answer step is told, as typed run data, which
files the run has already made: their names, formats and row counts from the render steps' own
committed file cards. Run 18A (FAA-02 t3, TRIB-04 t4): a confirmation step listed ahead of the
export steps ran first and said the CSV files were not ready while the same turn made both.
"""

import importlib
from copy import deepcopy

import pytest

from test_orchestration_harness_routes import modules  # noqa: F401
from test_support.versioning import assert_app_version_at_least


def test_version_includes_the_answer_after_files_order():
    assert_app_version_at_least("1.0.87")


@pytest.fixture
def schema(modules):  # noqa: F811
    return importlib.import_module("functions_orchestration_schema")


@pytest.fixture
def deliverables(modules):  # noqa: F811
    return importlib.import_module("functions_orchestration_deliverables")


def _step(step_id, capability_id="compose", depends_on=()):
    return {"step_id": step_id, "capability_id": capability_id, "depends_on": list(depends_on)}


def _ids(steps):
    return [step["step_id"] for step in steps]


def _keeps_every_edge(steps):
    place = {step["step_id"]: index for index, step in enumerate(steps)}
    return all(place[dependency] < place[step["step_id"]] for step in steps for dependency in step["depends_on"])


def _order(schema, steps, final):
    return schema.answer_after_independent_files(schema.order_dependency_steps(deepcopy(steps)), final)


# ------------------------------------------------------------------------------------------
# Ordering
# ------------------------------------------------------------------------------------------

def test_the_answer_runs_after_the_exports_listed_after_it(schema):
    """The FAA-02 shape: rows, a confirmation, then two CSV exports that read the rows."""
    steps = [
        _step("gather", "tabular_analyze"),
        _step("gate_rows", depends_on=["gather"]),
        _step("flight_rows", depends_on=["gather"]),
        _step("prepare_export_confirmation", depends_on=["gather"]),
        _step("gate_csv", "render_file", ["gate_rows"]),
        _step("flight_csv", "render_file", ["flight_rows"]),
    ]
    ordered = _order(schema, steps, "prepare_export_confirmation")
    assert _ids(ordered) == [
        "gather", "gate_rows", "flight_rows", "gate_csv", "flight_csv", "prepare_export_confirmation",
    ]
    assert _keeps_every_edge(ordered)


def test_a_render_that_reads_the_answer_stays_after_it(schema):
    steps = [
        _step("rows"),
        _step("answer"),
        _step("rows_csv", "render_file", ["rows"]),
        _step("answer_docx", "render_file", ["answer"]),
    ]
    ordered = _order(schema, steps, "answer")
    assert _ids(ordered) == ["rows", "rows_csv", "answer", "answer_docx"]
    assert _keeps_every_edge(ordered)


def test_steps_computed_from_the_answer_move_with_it_and_others_keep_their_place(schema):
    steps = [
        _step("rows"),
        _step("answer"),
        _step("summary", depends_on=["answer"]),
        _step("note"),
        _step("summary_md", "render_file", ["summary"]),
        _step("rows_csv", "render_file", ["rows"]),
        _step("late"),
    ]
    ordered = _order(schema, steps, "answer")
    assert _ids(ordered) == ["rows", "note", "rows_csv", "answer", "summary", "summary_md", "late"]
    assert _keeps_every_edge(ordered)


@pytest.mark.parametrize("steps, final", [
    # No render step at all.
    ([_step("rows"), _step("answer", depends_on=["rows"])], "answer"),
    # Every render step already runs before the answer.
    ([_step("rows"), _step("rows_csv", "render_file", ["rows"]), _step("answer")], "answer"),
    # The only render step reads the answer.
    ([_step("answer"), _step("answer_pdf", "render_file", ["answer"])], "answer"),
    # No answer step is selected, or it names no step of the plan.
    ([_step("answer"), _step("rows"), _step("rows_csv", "render_file", ["rows"])], None),
    ([_step("answer"), _step("rows"), _step("rows_csv", "render_file", ["rows"])], "missing"),
])
def test_a_plan_without_an_independent_render_after_the_answer_keeps_its_order(schema, steps, final):
    ordered = schema.order_dependency_steps(deepcopy(steps))
    assert _ids(schema.answer_after_independent_files(ordered, final)) == _ids(ordered)


def test_proposals_still_run_first(schema):
    steps = [
        _step("answer"),
        _step("propose", "workflow_propose"),
        _step("rows"),
        _step("rows_csv", "render_file", ["rows"]),
    ]
    ordered = schema._workflow_proposals_first(_order(schema, steps, "answer"))
    assert _ids(ordered) == ["propose", "rows", "rows_csv", "answer"]


# ------------------------------------------------------------------------------------------
# What the answer is told about the run's files
# ------------------------------------------------------------------------------------------

def _answer_step():
    return {
        "step_id": "answer", "capability_id": "compose",
        "outputs": [{"name": "answer", "kind": "markdown-v1"}], "deliverable_context": [],
    }


def _card(file_name, output_format="csv", row_count=None):
    return {
        "capability": "render_file", "file_name": file_name, "output_format": output_format,
        "row_count": row_count, "summary": "The requested file is ready.",
    }


def test_the_answer_is_told_the_files_the_run_made(deliverables):
    guidance = "\n".join(deliverables.compose_deliverable_guidance(
        _answer_step(), [], files=[_card("gate_turnarounds.csv", row_count=12), _card("flights.csv", row_count=113)],
    ))
    assert "This run has already made these files." in guidance
    assert "- gate_turnarounds.csv, a CSV file, 12 rows" in guidance
    assert "- flights.csv, a CSV file, 113 rows" in guidance


def test_a_file_without_rows_is_named_by_its_format(deliverables):
    guidance = "\n".join(deliverables.compose_deliverable_guidance(
        _answer_step(), [], files=[_card("brief.docx", "docx")],
    ))
    assert "- brief.docx, a Word document (.docx)\n" in guidance + "\n"


@pytest.mark.parametrize("files", [None, [], [{"file_name": ""}], [{"output_format": "csv"}], ["brief.docx"]])
def test_no_made_file_adds_no_guidance(deliverables, files):
    assert deliverables.compose_deliverable_guidance(_answer_step(), [], files=files) == []


def test_the_same_file_is_listed_once(deliverables):
    guidance = "\n".join(deliverables.compose_deliverable_guidance(
        _answer_step(), [], files=[_card("a.csv", row_count=2), _card("a.csv", row_count=2)],
    ))
    assert guidance.count("- a.csv, a CSV file, 2 rows") == 1


# ------------------------------------------------------------------------------------------
# A step's own context carries the run's files
# ------------------------------------------------------------------------------------------

def test_a_step_context_carries_the_files_earlier_steps_made(modules):  # noqa: F811
    executor = importlib.import_module("functions_orchestration_executor")
    composition = importlib.import_module("functions_orchestration_composition")

    class _Context:
        pass

    run = _Context()
    run.artifacts = [_card("gate.csv", row_count=12)]
    for name in ("evidence", "citations", "notes", "saved_analyses", "documents_touched"):
        setattr(run, name, [])
    scoped = executor._dependency_adapter_context(run, [], {"step_id": "answer"}, "fingerprint")

    # The step collects its own files apart from the run's, and reads the run's.
    assert scoped.artifacts == []
    assert composition._run_files(scoped) == [_card("gate.csv", row_count=12)]
    scoped.artifacts.append(_card("own.csv"))
    scoped.run_files[0]["file_name"] = "changed.csv"
    assert run.artifacts == [_card("gate.csv", row_count=12)]
    # The run's own context, which checks a retained final answer, reads its artifacts.
    assert composition._run_files(run) == [_card("gate.csv", row_count=12)]
    assert composition._delivered_outputs(scoped) == [{"kind": "file", "description": "changed.csv csv"}]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
