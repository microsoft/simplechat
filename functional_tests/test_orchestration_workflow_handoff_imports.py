#!/usr/bin/env python3
# test_orchestration_workflow_handoff_imports.py
"""
Functional test for cold imports of the chat workflow hand-off modules.
Version: 1.0.421
Implemented in: 0.261.250; split in 1.0.311

This test ensures that the workflow hand-off step module and the one-time workflow builder load in
a fresh normal interpreter (test_orchestration_workflow_handoff_imports_optimized.py runs the same
orders under ``python -O``; the probe and the orders live in test_support/handoff_import_probe.py) in the orders the application uses: during the web
bootstrap, between the settings module and the orchestration routes, after the scheduler that runs
background continuations, before and after the plan schema and the executor, and before and after
the draft service, with the builder loaded first. The hand-off decisions module behind the
accept-and-run routes loads after the settings module, before and after the routes, the step module
and the proposal decisions, and the routes' accessor returns that same module. Each order then
resolves every import made inside a function of a hand-off module, and every one into a hand-off
module, as a plan check, a step, a recovery, a decision and the reply would once the settings are
loaded. The draft service and the decisions module cannot load before the settings module on any
branch (a cycle through the document actions that predates hand-off), so the probe never loads
them first. Only Cosmos DB is doubled; every network socket is blocked. It also checks that the
schema, the executor, the reply, the planner and the step adapter reach the step module only from
inside a function, so loading any of them never imports the step module back, and that the proposal
decisions reach it the same way.

Checks use explicit raises, so they hold under ``python -O``.
"""

import ast
import sys

import pytest

from test_support.handoff_import_probe import (
    APP,
    BUILDER_MODULE,
    DECISIONS_MODULE,
    HANDOFFS_MODULE,
    IMPORT_ORDERS,
    PROPOSALS_MODULE,
    order_id,
    run_probe,
)


@pytest.mark.parametrize("order", IMPORT_ORDERS, ids=order_id)
def test_the_hand_off_modules_load_in_every_application_import_order(order):
    run_probe(order, optimized=False)


def _module(name):
    return ast.parse((APP / f"{name}.py").read_text(encoding="utf-8"))


def _imports_of(tree, module):
    """``(name, at_load_time)`` for each name ``tree`` imports from ``module``."""
    return sorted(
        (alias.name, node in tree.body)
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == module
        for alias in node.names
    )


def test_the_plan_modules_reach_the_step_module_only_from_inside_a_function():
    expected = {
        # The schema calls the preparer its caller passes (from 1.0.295); the builder loads it.
        "functions_orchestration_schema": [],
        "functions_orchestration_workflow_step_preparers": [("prepare_workflow_handoff_arguments", False)],
        "functions_orchestration_executor": [("rebuild_workflow_handoff", False)],
        # The note in the reply, and whether its card is open for the after-answer step (from 1.0.421).
        "functions_orchestration_execution": [
            ("WORKFLOW_HANDOFF_STATUS_READY", False), ("workflow_handoff_note", False),
        ],
        "functions_orchestration_adapters": [("adapter_workflow_handoff", False)],
    }
    for name, reached in expected.items():
        found = _imports_of(_module(name), HANDOFFS_MODULE)
        if found != reached:
            raise AssertionError(f"{name} reaches the step module as {found}, not {reached}")
    planner = _imports_of(_module("functions_orchestration_planner"), HANDOFFS_MODULE)
    if not planner or any(at_load for _name, at_load in planner):
        raise AssertionError(f"The planner reaches the step module as {planner}")
    proposals = _imports_of(_module(PROPOSALS_MODULE), HANDOFFS_MODULE)
    if proposals != [("workflow_handoff_id", False)]:
        raise AssertionError(f"The proposal decisions reach the step module as {proposals}")


def test_the_routes_reach_the_decisions_module_only_through_their_accessor():
    tree = _module("route_backend_orchestration")
    found = sorted(
        (owner.name if owner is not tree else "<module>")
        for owner in [tree, *(item for item in ast.walk(tree) if isinstance(item, ast.FunctionDef))]
        for node in (owner.body if owner is not tree else tree.body)
        if (isinstance(node, ast.Import) and any(alias.name == DECISIONS_MODULE for alias in node.names))
        or (isinstance(node, ast.ImportFrom) and node.module == DECISIONS_MODULE)
    )
    if found != ["_workflow_handoffs"]:
        raise AssertionError(f"The routes reach the decisions module from {found}")


def test_the_builder_imports_no_application_service():
    tree = _module(BUILDER_MODULE)
    modules = sorted(
        {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
        | {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    )
    if modules != ["copy", "functions_workflow_limits", "functions_workflow_loop_schema"]:
        raise AssertionError(f"The builder imports {modules}")
    context = _module("functions_orchestration_workflow_context")
    reached = _imports_of(context, BUILDER_MODULE)
    if not reached or any(at_load for _name, at_load in reached):
        raise AssertionError(f"The planning context reaches the builder as {reached}")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
