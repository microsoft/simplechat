#!/usr/bin/env python3
# test_workflow_assist_structure_parity.py
"""
Functional test for Ask AI's step edits matching the task builder's.
Version: 1.0.292
Implemented in: 1.0.292

This test ensures that Ask AI adds, moves and removes steps exactly as the task builder does.
fixtures/workflow_structure_scenarios.json lists builder edits: converting a plain list, adding
every kind of step, moving steps into and out of decisions and loops, removing a decision with
the steps inside it, adding a check step and pointing a decision at another result. The builder's
own TypeScript replays them (test_support/workflowStructureScenarios.mjs, run with Node) and
``functions_workflow_assist_structure`` replays them in Python; after every command the two
workflows must be identical, including which result each step reads.
"""

import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "application" / "single_app"))
sys.path.insert(0, str(ROOT / "functional_tests"))

import functions_workflow_assist_structure as structure  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402

FIXTURES = ROOT / "functional_tests" / "fixtures"
SCENARIOS = json.loads((FIXTURES / "workflow_structure_scenarios.json").read_text(encoding="utf-8"))
AUTHORING = json.loads((FIXTURES / "workflow_flow_authoring.json").read_text(encoding="utf-8"))
REPLAY = ROOT / "functional_tests" / "test_support" / "workflowStructureScenarios.mjs"


def test_version_is_at_least_the_implementing_release():
    assert_app_version_at_least("1.0.292")


@pytest.fixture(scope="module")
def builder_results():
    completed = subprocess.run(
        ["node", str(REPLAY)], capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT), timeout=300,
    )
    assert completed.returncode == 0, completed.stderr[-4000:]
    return {item["name"]: item["steps"] for item in json.loads(completed.stdout)}


class Ids:
    def __init__(self):
        self.drawn = 0

    def __call__(self):
        self.drawn += 1
        return f"00000000-0000-4000-8000-{self.drawn:012d}"


def _start(name):
    if name == "fixture":
        return copy.deepcopy({**AUTHORING["initial"], **AUTHORING["expected"]})
    return copy.deepcopy(SCENARIOS["plain"])


def _source(workflow, decision_id, node_id):
    found = next((item for item in structure.decision_sources(workflow, decision_id) if item["node_id"] == node_id), None)
    assert found is not None, f"{node_id} is not a source for {decision_id}."
    return found


def _node(workflow, node_id):
    return structure.flow_targets(workflow)[node_id]["node"]


def _run(workflow, command, new_id):
    options = AUTHORING["options"]
    op = command["op"]
    if op == "convert":
        return structure.convert_to_structured(workflow, command["root"])
    if op == "add":
        workflow, _step = structure.add_step(workflow, command["region"], command["kind"], command["before"], new_id(), options)
        return workflow
    if op == "move":
        return structure.move_step(workflow, command["step"], command["region"], command["before"])
    if op == "remove":
        return structure.remove_step(workflow, command["step"])
    if op == "check":
        source = _source(workflow, command["decision"], command["source"])
        workflow, _check = structure.with_answer_check(
            workflow, command["decision"], source["node_id"], structure.step_title(workflow, source["node_id"]),
            command["question"], command["type"], command.get("choices") or [], new_id(),
        )
        return workflow
    if op == "source":
        node = structure.with_decision_source(workflow, _node(workflow, command["decision"]),
                                              _source(workflow, command["decision"], command["source"]))
        return structure.replace_step(workflow, node)
    if op == "condition":
        node = structure.with_decision_condition(_node(workflow, command["decision"]), command["path"], command["is"], command["value"])
        return structure.replace_step(workflow, node)
    raise AssertionError(f"Unknown command {op}.")


@pytest.mark.parametrize("scenario", SCENARIOS["scenarios"], ids=[item["name"] for item in SCENARIOS["scenarios"]])
def test_every_step_edit_matches_the_task_builder(builder_results, scenario):
    expected = builder_results[scenario["name"]]
    new_id = Ids()
    workflow = _start(scenario["workflow"])
    for index, command in enumerate(scenario["commands"]):
        before = copy.deepcopy(workflow)
        workflow = _run(workflow, command, new_id)
        assert workflow == expected[index], f"Command {index + 1} ({command['op']}) differs from the task builder."
        assert workflow != before, f"Command {index + 1} ({command['op']}) changed nothing."


def test_the_scenarios_cover_every_kind_of_step():
    kinds = {command["kind"] for scenario in SCENARIOS["scenarios"] for command in scenario["commands"] if command["op"] == "add"}
    assert kinds == set(structure.STEP_KINDS)
    ops = {command["op"] for scenario in SCENARIOS["scenarios"] for command in scenario["commands"]}
    assert ops == {"convert", "add", "move", "remove", "check", "source", "condition"}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
