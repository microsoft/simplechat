#!/usr/bin/env python3
# test_orchestration_collaboration_layering.py
"""
Functional test for the orchestration collaboration import layering (part B, first group).
Version: 1.0.404
Implemented in: 1.0.303

This test ensures that collaboration storage, orchestrating in a shared conversation, plan revision
and recovery no longer import the modules above them: the lease helpers, the chat Analyze cleanup and
the chat file cleanup sit below their users, deleting a shared conversation's Orchestrate backing
lives above them, the backing deletion and the output cleanup are passed in with no default, each
moved definition has one copy, and the ten links this change removed stay off the allow-list.
"""

import ast
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

REMOVED_LINKS = [
    ["functions_chat_content_review", "functions_collaboration"],
    ["functions_collaboration", "functions_simplechat_operations"],
    ["functions_orchestration_collaboration", "functions_collaboration"],
    ["functions_orchestration_collaboration", "functions_orchestration_bootstrap"],
    ["functions_orchestration_collaboration", "functions_orchestration_recovery"],
    ["functions_orchestration_collaboration", "functions_saved_analysis"],
    ["functions_orchestration_collaboration", "functions_simplechat_operations"],
    ["functions_orchestration_plan_revisions", "functions_orchestration_recovery"],
    ["functions_orchestration_recovery", "functions_orchestration_bootstrap"],
    ["functions_saved_analysis", "functions_collaboration"],
]
# New home below its users: (the module it came from, the definitions that moved)
MOVED_DOWN = {
    "functions_orchestration_leases": (
        "functions_orchestration_recovery", {"LEASE_SECONDS", "_now", "lease_fields"}),
    "functions_chat_analysis_cleanup": (
        "functions_saved_analysis", {"cleanup_chat_analysis_messages", "cleanup_chat_analysis_conversation"}),
    "functions_chat_message_blob_files": (
        "functions_simplechat_operations", {"delete_blob_backed_chat_message_files"}),
}
# New home above its old module: the backing deletion reaches recovery and the bootstrap.
MOVED_UP = {
    "functions_orchestration_backing_deletion": (
        "functions_orchestration_collaboration", {"delete_orchestration_backing", "_enroll_backing_outputs"}),
}
MOVED = {**MOVED_DOWN, **MOVED_UP}
# Modules that must not import the ones listed, in any function.
NOT_IMPORTED = {
    "functions_collaboration": {
        "functions_chat_content_review", "functions_orchestration_collaboration",
        "functions_orchestration_backing_deletion", "functions_saved_analysis",
        "functions_simplechat_operations",
    },
    "functions_orchestration_collaboration": {
        "functions_orchestration_backing_deletion", "functions_orchestration_bootstrap",
        "functions_orchestration_recovery", "functions_saved_analysis", "functions_simplechat_operations",
    },
    "functions_orchestration_plan_revisions": {"functions_orchestration_recovery"},
    "functions_orchestration_recovery": {"functions_orchestration_bootstrap"},
}
# Function: (module, the argument passed in)
PASSED_IN = {
    "_delete_collaboration_conversation_records": ("functions_collaboration", "delete_orchestration_backing"),
    "delete_collaboration_conversation_for_retention": ("functions_collaboration", "delete_orchestration_backing"),
    "delete_personal_collaboration_conversation": ("functions_collaboration", "delete_orchestration_backing"),
    "cleanup_conversation_checkpoints": ("functions_orchestration_recovery", "output_cleanup"),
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


@pytest.mark.parametrize("module", sorted(NOT_IMPORTED))
def test_lower_modules_do_not_import_the_modules_above_them(module):
    assert _imports(module).isdisjoint(NOT_IMPORTED[module]), _imports(module) & NOT_IMPORTED[module]


@pytest.mark.parametrize("module", sorted(MOVED))
def test_each_moved_definition_has_one_copy(module):
    """An error class or clock defined twice would not be patched or caught through its other copy."""
    came_from, names = MOVED[module]
    assert names <= _top_level_names(module)
    assert names.isdisjoint(_top_level_names(came_from))


@pytest.mark.parametrize("module", sorted(MOVED_DOWN))
def test_moved_down_modules_do_not_import_their_old_module(module):
    came_from, _names = MOVED_DOWN[module]
    assert came_from not in _imports(module)


def test_no_module_imports_a_moved_name_through_its_old_module():
    """A patch of the old module's copy would not reach a caller that uses the new module."""
    moved = {module: (came_from, _top_level_names(module)) for module, (came_from, _names) in MOVED.items()}
    homes = set(MOVED) | {came_from for came_from, _names in MOVED.values()}
    found = []
    for path in sorted(APP.glob("*.py")):
        if path.stem in homes:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if not isinstance(node, ast.ImportFrom):
                continue
            for came_from, names in moved.values():
                if node.module == came_from:
                    found += [(path.stem, alias.name) for alias in node.names if alias.name in names]
    assert found == []


@pytest.mark.parametrize("function", sorted(PASSED_IN))
def test_the_passed_in_argument_is_keyword_only_with_no_default(function):
    module, argument = PASSED_IN[function]
    node = next(
        node for node in _tree(module).body if isinstance(node, ast.FunctionDef) and node.name == function
    )
    names = [arg.arg for arg in node.args.kwonlyargs]
    assert argument in names, names
    assert node.args.kw_defaults[names.index(argument)] is None


def test_every_caller_passes_the_backing_deletion():
    """Found by syntax tree: each call of a collaboration deletion passes the argument by name."""
    targets = {name for name, (module, _argument) in PASSED_IN.items() if module == "functions_collaboration"}
    calls = []
    for path in sorted(APP.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if isinstance(node, ast.Call):
                name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
                if name in targets:
                    calls.append((path.stem, name, {keyword.arg for keyword in node.keywords}))
    assert calls, "no caller found"
    assert [call for call in calls if "delete_orchestration_backing" not in call[2]] == []


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
