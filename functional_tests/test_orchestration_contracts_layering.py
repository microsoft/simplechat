#!/usr/bin/env python3
# test_orchestration_contracts_layering.py
"""
Functional test for the orchestration step contracts that moved below the modules that use them.
Version: 1.0.327
Implemented in: 1.0.306

This test ensures that the source manifest resolver, the document transformation preparation, the
native computation contract, the image readiness check, the saved workflow catalog lookup and the
workflow run outcomes each live in one module below the modules that use them, that each moved
definition has one copy, that no application module imports a moved name through its old module,
and that the eight import layering links this change removed stay off the allow-list.
"""

import ast
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.insert(0, str(APP))
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

REMOVED_LINKS = [
    ["functions_orchestration_adapters", "functions_orchestration_composition"],
    ["functions_orchestration_adapters", "functions_orchestration_document_transform"],
    ["functions_orchestration_composition", "functions_orchestration_document_transform"],
    ["functions_orchestration_registry", "functions_orchestration_images"],
    ["functions_orchestration_registry", "functions_orchestration_native_results"],
    ["functions_orchestration_schema", "functions_orchestration_native_results"],
    ["functions_orchestration_workflow_run_wait", "functions_orchestration_schema"],
    ["functions_orchestration_workflow_runs", "functions_orchestration_workflow_results"],
]
# New home: (the module it came from, the definitions that moved)
MOVED = {
    "functions_orchestration_source_manifest": (
        "functions_orchestration_adapters",
        {"_ctx", "_text", "_string_list", "_public_workspace_ids", "_document_scope", "_selection_mode",
         "resolve_context_source_manifest"}),
    "functions_orchestration_transform_preparation": (
        "functions_orchestration_document_transform",
        {"TRANSFORM_MODES", "TRANSFORM_POLICY", "transform_preparation_context", "validate_transform_preparation"}),
    "functions_orchestration_native_results_contracts": (
        "functions_orchestration_native_results",
        {"_MESSAGES", "NativeOrchestrationBridgeError", "_task_type", "native_orchestration_output_specs",
         "native_orchestration_arguments_schema", "validate_native_orchestration_arguments"}),
    "functions_orchestration_image_readiness": (
        "functions_orchestration_images", {"_OPTION_NAMES", "image_generation_readiness"}),
    "functions_orchestration_workflow_run_catalog": (
        "functions_orchestration_schema", {"workflow_run_catalog_entry"}),
    "functions_orchestration_workflow_run_outcomes": (
        "functions_orchestration_workflow_runs",
        {"WORKFLOW_RUN_STATUS_QUEUED", "WORKFLOW_RUN_STATUS_RUNNING", "WORKFLOW_RUN_STATUS_ALREADY_STARTED",
         "WORKFLOW_RUN_STATUS_UNAVAILABLE", "_STEP_SUMMARIES", "WAIT_OUTCOME_CONSUMED", "WAIT_OUTCOME_TIMEOUT",
         "WAIT_OUTCOME_POSTED", "WAIT_OUTCOME_ENDED", "WAIT_OUTCOMES", "_WAIT_SUMMARIES",
         "_WAIT_SUMMARIES_UNPOSTED", "_wait_summary", "workflow_run_wait_text"}),
}
# Importers another part of the import layering work owns, left for that part to repoint. Each
# still gets the same object: its old module imports the name back for its own use.
LEFT_FOR_THEIR_OWNER = {
    ("functions_orchestration_bootstrap", "validate_native_orchestration_arguments"),
}


def _tree(name):
    return ast.parse((APP / f"{name}.py").read_text(encoding="utf-8-sig"))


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


def test_the_compose_and_transform_steps_do_not_import_the_adapters():
    for module in ("functions_orchestration_composition", "functions_orchestration_document_transform"):
        assert "functions_orchestration_adapters" not in _imports(module), module
    assert "functions_orchestration_document_transform" not in _imports("functions_orchestration_composition")


def test_the_registry_and_schema_read_contracts_not_the_steps():
    for module in ("functions_orchestration_registry", "functions_orchestration_schema"):
        assert "functions_orchestration_native_results" not in _imports(module), module
    assert "functions_orchestration_images" not in _imports("functions_orchestration_registry")
    assert "functions_orchestration_schema" not in _imports("functions_orchestration_workflow_run_wait")
    assert "functions_orchestration_workflow_runs" not in _imports("functions_orchestration_workflow_results")


@pytest.mark.parametrize("module", sorted(MOVED))
def test_each_moved_definition_has_one_copy(module):
    """An error class defined twice would not be caught by a handler that names its other copy."""
    came_from, names = MOVED[module]
    assert names <= _top_level_names(module)
    assert names.isdisjoint(_top_level_names(came_from))
    assert came_from not in _imports(module)


def test_no_module_imports_a_moved_name_through_its_old_module():
    """A patch of the old module's copy would not reach a caller that uses the new module."""
    moved = {module: (came_from, _top_level_names(module)) for module, (came_from, _names) in MOVED.items()}
    homes = set(MOVED) | {came_from for came_from, _names in MOVED.values()}
    found = []
    for path in sorted(APP.rglob("*.py")):
        stem = path.relative_to(APP).with_suffix("").as_posix().replace("/", ".")
        if stem in homes:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if not isinstance(node, ast.ImportFrom):
                continue
            for came_from, names in moved.values():
                if node.module == came_from:
                    found += [(stem, alias.name) for alias in node.names if alias.name in names]
    assert set(found) == LEFT_FOR_THEIR_OWNER


def test_the_bridge_error_subclasses_share_the_one_base_class():
    from functions_orchestration_native_results import (
        CalculationBoundError, EngineFaultError, FilterOutsideDataRangeError, NativeOrchestrationBridgeError,
    )
    from functions_orchestration_native_results_contracts import (
        NativeOrchestrationBridgeError as contract_error,
    )

    assert NativeOrchestrationBridgeError is contract_error
    for subclass in (EngineFaultError, FilterOutsideDataRangeError, CalculationBoundError):
        assert issubclass(subclass, contract_error)


def test_the_wait_text_is_unchanged():
    from functions_orchestration_workflow_run_outcomes import workflow_run_wait_text

    assert workflow_run_wait_text({"outcome": "consumed"}) == (
        "The saved workflow finished; its result is ready for this plan.")
    assert workflow_run_wait_text({"outcome": "timeout"}) == (
        "Still running. Open its run in Workflows to see the result when it finishes.")
    assert workflow_run_wait_text({"outcome": "timeout", "posts_to_chat": True}) == (
        "Still running. Its result will be posted to this chat when it finishes.")
    assert workflow_run_wait_text(None) == "Started the saved workflow."


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
