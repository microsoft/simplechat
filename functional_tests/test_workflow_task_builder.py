#!/usr/bin/env python3
# test_workflow_task_builder.py
"""
Functional test for the workflow task builder.
Version: 1.0.284
Implemented in: 1.0.275

This test ensures that the definitions the task builder produces, and the saved workflows it only
opens, are ones the real server compiler accepts, and that opening a workflow changes nothing in
it. The builder's own logic is exercised by test_workflow_task_builder_logic.mjs, which this test
also runs.
"""

import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "application" / "single_app"))

from functions_workflow_definitions import workflow_definition_revision
from functions_workflow_flow import compile_workflow_flow

LOGIC = Path(__file__).with_name("test_workflow_task_builder_logic.mjs")
FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "workflow_flow_authoring.json").read_text(encoding="utf-8"))


def run_logic(*arguments):
    return subprocess.run(
        ["node", str(LOGIC), *arguments],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=120, check=False,
    )


@pytest.fixture(scope="module")
def definitions():
    completed = run_logic("--emit-definitions")
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def test_builder_logic_contracts():
    completed = run_logic()
    assert completed.returncode == 0, completed.stdout + completed.stderr


def test_every_definition_the_builder_produces_compiles(definitions):
    assert set(definitions) == {
        "untouched_structured", "untouched_chain", "inserted_task", "reordered", "first_removed", "decision_with_branch",
        "plain_decision", "plain_choice",
    }
    for name, item in definitions.items():
        assert item["errors"] == [], name
        definition = item["definition"]
        compiled = compile_workflow_flow(copy.deepcopy(definition))
        assert compiled["flow"] == definition["flow"], name
        assert set(compiled["task_nodes"]) == {task["id"] for task in definition["tasks"]}, name


def test_an_opened_workflow_keeps_its_meaning_and_revision(definitions):
    saved = {**copy.deepcopy(FIXTURE["initial"]), **copy.deepcopy(FIXTURE["expected"])}
    opened = definitions["untouched_structured"]["definition"]
    assert opened["flow"] == saved["flow"]
    assert opened["limits"] == saved["limits"]
    assert opened["definition_revision"] == saved["definition_revision"]
    before, after = compile_workflow_flow(saved), compile_workflow_flow(copy.deepcopy(opened))
    for field in ("flow", "limits", "nodes", "regions", "task_nodes", "successor", "dependencies", "definite_outputs"):
        assert after[field] == before[field], field


def test_no_layout_is_saved(definitions):
    """Positions would be rejected by the compiler and would change the revision, so none are sent."""
    layout_words = {"position", "positions", "x", "y", "layout", "viewport", "direction"}

    def keys(value):
        if isinstance(value, dict):
            for key, child in value.items():
                yield key
                yield from keys(child)
        elif isinstance(value, list):
            for child in value:
                yield from keys(child)

    for name, item in definitions.items():
        definition = item["definition"]
        assert not layout_words & set(definition), name
        assert not layout_words & set(keys(definition["flow"])), name


def test_moving_a_step_is_the_only_layout_like_edit_that_changes_the_revision(definitions):
    chain = definitions["untouched_chain"]["definition"]
    assert workflow_definition_revision(chain) == workflow_definition_revision(copy.deepcopy(chain))
    assert workflow_definition_revision(chain) != workflow_definition_revision(definitions["reordered"]["definition"])


def test_a_checked_step_keeps_its_own_output(definitions):
    """A decision's check step reads the step; the step and its readers compile exactly as before."""
    plain = compile_workflow_flow(copy.deepcopy(definitions["plain_decision"]["definition"]))
    tasks = {task["id"]: task for task in plain["tasks"]}
    assert "output_contract" not in tasks["step-2"], "The checked step still returns its own text."
    check = next(task for task in plain["tasks"] if (task.get("output_contract") or {}).get("kind") == "json")
    assert check["inputs"][0]["source"] == {"kind": "node_output", "node_id": "step-2", "output": "authoritative", "scope": "current"}
    decision = next(node for node in plain["flow"]["nodes"] if node["kind"] == "if")
    assert decision["inputs"][0]["source"]["node_id"] == check["id"]
    assert tasks["step-3"]["inputs"][0]["source"]["node_id"] == "step-2"


def test_steps_read_the_one_before_them_after_an_edit(definitions):
    compiled = compile_workflow_flow(copy.deepcopy(definitions["inserted_task"]["definition"]))
    order = [node["id"] for node in compiled["flow"]["nodes"]]
    sources = {
        task["id"]: [binding["source"]["node_id"] for binding in task["inputs"]] for task in compiled["tasks"]
    }
    assert [sources[step] for step in order] == [[], [order[0]], [order[1]], [order[2]]]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
