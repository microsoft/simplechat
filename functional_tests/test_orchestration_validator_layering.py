#!/usr/bin/env python3
# test_orchestration_validator_layering.py
"""
Functional test for the plan validator's workflow step preparers and the workflow availability checks.
Version: 1.0.404
Implemented in: 1.0.295

This test ensures that the plan validator reaches the four workflow step preparers only through the
required ``WorkflowStepPreparers`` its caller passes, that the registry and the run waits read the
workflow availability checks from a module below them, that each moved definition has one copy, and
that the six links this change removed stay off the import layering allow-list.
"""

import ast
import inspect
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.insert(0, str(APP))
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

# Step module: (the preparer it owns, the field that loads it)
STEP_MODULES = {
    "functions_orchestration_workflow_runs": ("prepare_workflow_run_arguments", "load_workflow_run_preparer"),
    "functions_orchestration_workflow_results": (
        "prepare_workflow_results_arguments", "load_workflow_results_preparer"),
    "functions_orchestration_workflows": ("prepare_workflow_proposal_arguments", "load_workflow_proposal_preparer"),
    "functions_orchestration_workflow_handoffs": (
        "prepare_workflow_handoff_arguments", "load_workflow_handoff_preparer"),
}
FIELDS = sorted(field for _preparer, field in STEP_MODULES.values())
REMOVED_LINKS = [
    ["functions_orchestration_registry", "functions_orchestration_workflow_context"],
    ["functions_orchestration_schema", "functions_orchestration_workflow_handoffs"],
    ["functions_orchestration_schema", "functions_orchestration_workflow_results"],
    ["functions_orchestration_schema", "functions_orchestration_workflow_runs"],
    ["functions_orchestration_schema", "functions_orchestration_workflows"],
    ["functions_orchestration_workflow_run_wait", "functions_orchestration_workflow_context"],
]
# New home: (the module it came from, the definitions that moved)
MOVED = {
    "functions_orchestration_capability_allowlist": (
        "functions_orchestration_registry",
        {"CapabilityResolutionError", "_allowed_ids", "capability_allowlisted"}),
    "functions_orchestration_workflow_availability": (
        "functions_orchestration_workflow_context",
        {"workflow_proposals_configured", "workflow_runs_configured", "workflow_results_configured",
         "workflow_handoff_configured", "workflow_planning_gate", "workflow_run_settings_gate",
         "workflow_run_gate", "workflow_results_settings_gate", "workflow_results_gate",
         "workflow_handoff_settings_gate", "workflow_handoff_gate", "workflow_planning_ready",
         "workflow_run_ready", "workflow_results_ready", "workflow_handoff_ready",
         "workflow_planning_unavailable_reason", "workflow_run_unavailable_reason",
         "workflow_results_unavailable_reason", "workflow_handoff_unavailable_reason"}),
}


def _tree(name):
    return ast.parse((APP / f"{name}.py").read_text(encoding="utf-8-sig"))


def _definitions(name):
    return {
        node.name for node in _tree(name).body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }


def _top_level_names(name):
    """The functions, classes and constants a module defines itself, not the names it imports."""
    names = set()
    for node in _tree(name).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names |= {target.id for target in targets if isinstance(target, ast.Name)}
    return names


def _imports(name):
    nodes = list(ast.walk(_tree(name)))
    return {node.module for node in nodes if isinstance(node, ast.ImportFrom)} | {
        alias.name for node in nodes if isinstance(node, ast.Import) for alias in node.names
    }


def test_the_removed_links_stay_off_the_allow_list():
    layers = json.loads((ROOT / "functional_tests" / "import_layers.json").read_text(encoding="utf-8"))
    # The guard has no allow-list since stage 9; an upward link fails test_import_layering.
    assert "allowed_links" not in layers


def test_the_schema_does_not_import_the_workflow_step_modules():
    assert _imports("functions_orchestration_schema").isdisjoint(STEP_MODULES)


def test_the_registry_and_the_run_waits_do_not_import_the_planning_context():
    for module in ("functions_orchestration_registry", "functions_orchestration_workflow_run_wait"):
        assert "functions_orchestration_workflow_context" not in _imports(module), module


@pytest.mark.parametrize("module", sorted(MOVED))
def test_each_moved_definition_has_one_copy(module):
    """An error class defined twice would not be caught by a handler that names its other copy."""
    came_from, names = MOVED[module]
    assert names <= _definitions(module)
    assert names.isdisjoint(_definitions(came_from))
    assert came_from not in _imports(module)


def test_no_module_imports_a_moved_name_through_its_old_module():
    """A patch of the old module's copy would not reach a caller that uses the new module."""
    moved = {module: (came_from, _top_level_names(module)) for module, (came_from, _names) in MOVED.items()}
    found = []
    for path in sorted(APP.glob("*.py")):
        if path.stem in MOVED or path.stem in {came_from for came_from, _names in MOVED.values()}:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if not isinstance(node, ast.ImportFrom):
                continue
            for came_from, names in moved.values():
                if node.module == came_from:
                    found += [(path.stem, alias.name) for alias in node.names if alias.name in names]
    assert found == []


def test_the_validator_requires_the_preparers():
    from functions_orchestration_schema import normalize_plan, validate_dependency_plan, validate_plan

    for function in (validate_dependency_plan, validate_plan, normalize_plan):
        parameter = inspect.signature(function).parameters["workflow_step_preparers"]
        assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
        assert parameter.default is inspect.Parameter.empty


def test_the_preparers_object_has_no_defaults_and_holds_callables():
    from functions_orchestration_step_preparers import WorkflowStepPreparers, require_workflow_step_preparers

    fields = list(inspect.signature(WorkflowStepPreparers).parameters.values())
    assert sorted(field.name for field in fields) == FIELDS
    assert all(field.default is inspect.Parameter.empty for field in fields)
    with pytest.raises(TypeError):
        WorkflowStepPreparers(**{name: None for name in FIELDS})
    with pytest.raises(TypeError):
        require_workflow_step_preparers({name: print for name in FIELDS})


def test_each_loader_returns_the_step_modules_own_preparer():
    """The validator calls the step module's own function, so a refusal has the same frames."""
    import importlib

    from test_support.workflow_step_preparers import workflow_step_preparers

    preparers = workflow_step_preparers()
    for module, (preparer, field) in STEP_MODULES.items():
        assert getattr(preparers, field)() is getattr(importlib.import_module(module), preparer)


def test_building_the_object_does_not_load_a_step_module():
    """A step module is loaded only when a plan has that step, as before."""
    source = (APP / "functions_orchestration_workflow_step_preparers.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    top = {node.module for node in tree.body if isinstance(node, ast.ImportFrom)}
    assert top.isdisjoint(STEP_MODULES)


def test_the_validator_refuses_a_missing_or_wrong_object():
    from functions_orchestration_schema import validate_dependency_plan

    with pytest.raises(TypeError):
        validate_dependency_plan({"steps": []})
    with pytest.raises(TypeError):
        validate_dependency_plan({"steps": []}, workflow_step_preparers=object())


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
