#!/usr/bin/env python3
# test_orchestration_workflow_handoff_file_deliverables.py
"""
Functional test for chat plans whose hand-off makes the request's files.
Version: 1.0.210
Implemented in: 1.0.210

This test ensures that a chat plan may declare the files a hand-off makes as file deliverables:
the workflow_handoff step delivers a planned file when its blueprint ``outputs`` name it with the
same format, its ``delivers`` is filled from those outputs, and its outputs count toward a file's
quantity. A hand-off output that names no planned file, a format that differs from the plan's, or
a planned file the hand-off does not make are each refused with a typed rule. The hand-off note
says which files the run will deliver, and the planner is told how to declare them.
"""

import importlib
from copy import deepcopy

import pytest

from test_orchestration_harness_routes import modules  # noqa: F401
from test_orchestration_workflow_handoff_capability import _documents_loop, _normalize, _rejection
from test_orchestration_workflow_handoff_planner import _context, _handoff_plan, _handoff_step


TRACKER = {"deliverable": "tracker", "output_format": "csv", "profile": "exact_tabular_records_v1"}
MEMO = {
    "deliverable": "memo", "output_format": "docx", "profile": "prepared_report_v1",
    "instructions": "Write a memo of the findings, one section per contract.",
}
FILES = [
    {"id": "tracker", "kind": "file", "format": "csv", "description": "Contract tracker", "requested": "explicit",
     "status": "planned"},
    {"id": "memo", "kind": "file", "format": "docx", "description": "Findings memo", "requested": "explicit",
     "status": "planned"},
]


def _plan(context, outputs, deliverables, **step_fields):
    step = _handoff_step(_documents_loop(context), **step_fields)
    if outputs:
        step["arguments"]["blueprint"]["outputs"] = deepcopy(outputs)
    return _handoff_plan(step, deliverables=deepcopy(deliverables))


def test_a_hand_off_delivers_the_files_its_outputs_name(modules):
    settings, context = _context("on")
    plan = _normalize(settings, context, _plan(context, [TRACKER, MEMO], FILES))
    handoff = next(step for step in plan["steps"] if step["step_id"] == "handoff")
    assert handoff["delivers"] == ["tracker", "memo"], handoff["delivers"]
    outputs = handoff["arguments"]["blueprint"]["outputs"]
    # The plan's description travels to the workflow with each output.
    assert [output["description"] for output in outputs] == ["Contract tracker", "Findings memo"]
    assert [item["id"] for item in plan["deliverables"]] == ["tracker", "memo"]


@pytest.mark.parametrize(("outputs", "deliverables", "rule"), [
    ([TRACKER], FILES, "missing_deliverable_producer"),
    ([{**TRACKER, "output_format": "xlsx", "profile": "exact_tabular_workbook_v1"}], FILES[:1],
     "handoff_output_format_mismatch"),
    ([TRACKER, MEMO], FILES[:1], "handoff_output_undeclared"),
])
def test_wrong_wiring_is_refused_with_a_typed_rule(modules, outputs, deliverables, rule):
    settings, context = _context("on")
    error = _rejection(settings, context, _plan(context, outputs, deliverables))
    assert error.rule == rule, (error.code, error.rule, str(error))


def test_a_hand_off_without_outputs_still_declares_no_deliverable(modules):
    settings, context = _context("on")
    plan = _normalize(settings, context, _plan(context, [], []))
    handoff = next(step for step in plan["steps"] if step["step_id"] == "handoff")
    assert not handoff.get("delivers")


def test_the_note_says_which_files_the_run_delivers(modules):
    handoffs = importlib.import_module("functions_orchestration_workflow_handoffs")
    note = handoffs.workflow_handoff_delivers([
        {"description": "Contract tracker", "format_label": "CSV file"},
        {"description": "Findings memo", "format_label": "Word document"},
    ])
    assert note.endswith("with 2 files: a CSV file and a Word document."), note
    assert handoffs.workflow_handoff_delivers([]) == handoffs.WORKFLOW_HANDOFF_DELIVERS


def test_the_planner_is_told_how_a_hand_off_makes_files(modules):
    planner = importlib.import_module("functions_orchestration_planner")
    text = planner.WORKFLOW_HANDOFF_INSTRUCTIONS
    assert '"outputs" is optional' in text
    assert "The hand-off itself is not a deliverable; only the files it makes are." in text
