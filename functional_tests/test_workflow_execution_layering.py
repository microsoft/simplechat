#!/usr/bin/env python3
# test_workflow_execution_layering.py
"""
Functional test for the workflow runtime, its background worker and the modules a run executes.
Version: 1.0.404
Implemented in: 1.0.283

This test ensures that the definitions moved out of the workflow runtime, the plan replay and the
chat execution modules have one copy, that submitting, reading or cancelling a run does not load the
runner, and that none of these modules is on the import layering allow-list as an importer.
"""

import ast
import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
# New home: (the module it came from, the functions and classes that moved)
MOVED = {
    "functions_workflow_chat_cancellation": (
        "functions_workflow_chat_execution", {"WorkflowChatExecutionError", "cancel_workflow_chat_executions"}),
    "functions_workflow_execution_access": ("functions_workflow_runtime", {"_authorize_execution"}),
    "functions_workflow_plan_replay_contract": (
        "functions_workflow_plan_replay",
        {"PlanReplaySaveError", "_browser_json", "_canonical", "_same_json", "attach_plan_replay",
         "normalize_plan_replay_update", "stored_plan_replay_task"}),
    "functions_workflow_runtime_worker": (
        "functions_workflow_runtime",
        {"check_durable_workflows_once", "continue_durable_workflow_run", "resume_m365_durable_workflow_run"}),
}
IMPORTERS = {
    "functions_workflow_chat_execution", "functions_workflow_plan_replay",
    "functions_workflow_readiness", "functions_workflow_runtime",
}


def _tree(name):
    return ast.parse((APP / f"{name}.py").read_text(encoding="utf-8-sig"))


def _definitions(name):
    return {
        node.name for node in _tree(name).body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }


def _imports(name):
    nodes = list(ast.walk(_tree(name)))
    return {node.module for node in nodes if isinstance(node, ast.ImportFrom)} | {
        alias.name for node in nodes if isinstance(node, ast.Import) for alias in node.names
    }


@pytest.mark.parametrize("module", sorted(MOVED))
def test_each_moved_definition_has_one_copy(module):
    """An error class defined twice would not be caught by a handler that names its other copy."""
    came_from, names = MOVED[module]
    assert names <= _definitions(module)
    assert names.isdisjoint(_definitions(came_from))


@pytest.mark.parametrize("module", sorted(set(MOVED) - {"functions_workflow_runtime_worker"}))
def test_a_module_moved_down_does_not_import_where_it_came_from(module):
    assert MOVED[module][0] not in _imports(module)


def test_the_runtime_does_not_import_its_worker_or_what_a_run_executes():
    """The worker sits above the runtime: it starts the runner, which can queue another run."""
    above = {
        "functions_workflow_runtime_worker", "functions_workflow_runner",
        "functions_workflow_chat_execution", "functions_workflow_plan_replay",
    }
    assert _imports("functions_workflow_runtime").isdisjoint(above)


def test_what_a_run_executes_does_not_import_the_runtime():
    for module in ("functions_workflow_chat_execution", "functions_workflow_plan_replay"):
        assert "functions_workflow_runtime" not in _imports(module), module


def test_these_modules_have_no_allowed_link():
    layers = json.loads((ROOT / "functional_tests" / "import_layers.json").read_text(encoding="utf-8"))
    # The guard has no allow-list since stage 9; an upward link fails test_import_layering.
    assert "allowed_links" not in layers


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
