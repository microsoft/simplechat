#!/usr/bin/env python3
# test_saved_analysis_image_layering.py
"""
Functional test for the saved Analyze and image import layering (part B, second group).
Version: 1.0.404
Implemented in: 1.0.308

This test ensures that saved Analyze, workflow reporting, the chat operations, the workflow artifact
exports, image generation, image editing and image instruction options no longer import the modules
above them: the run item ids, the report checks, the alert signals, the chat image upload and the
image edit capability sit below their users, the uploaders are passed in with no default by every
caller, each moved definition has one copy, and the eight links this change removed stay off the
allow-list.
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
    ["functions_image_edit", "functions_image_generation"],
    ["functions_image_edit", "functions_image_instruction_options"],
    ["functions_image_edit", "functions_simplechat_operations"],
    ["functions_image_generation", "functions_simplechat_operations"],
    ["functions_saved_analysis", "functions_simplechat_operations"],
    ["functions_saved_analysis", "functions_workflow_reporting"],
    ["functions_saved_analysis", "functions_workflow_runner"],
    ["functions_simplechat_operations", "functions_workflow_runner"],
]
# New home below its users: (the module it came from, the definitions that moved)
MOVED_DOWN = {
    "functions_workflow_task_run_items": ("functions_workflow_runner", {"_workflow_task_run_item_id"}),
    "functions_saved_report_checks": (
        "functions_saved_analysis", {"_report_json", "_report_numbers_supported", "_report_ref_key"}),
    "functions_workflow_alert_signals": (
        "functions_workflow_runner", {
            "_workflow_alert_signal_context", "workflow_alert_signal_scope",
            "is_workflow_alert_signal_scope_active", "record_workflow_alert_signal", "get_workflow_alert_signals",
        }),
    "functions_chat_image_uploads": (
        "functions_simplechat_operations", {"_normalize_chat_image_file_name", "upload_chat_image_bytes_for_user"}),
    "functions_image_edit_capability": (
        "functions_image_edit", {
            "MAX_SOURCE_IMAGE_BYTES", "MAX_IMAGE_PIXELS", "ImageEditError", "IMAGE_EDIT_MODE_MASKED",
            "IMAGE_EDIT_MODE_REFERENCE", "IMAGE_EDIT_MODE_REGENERATE", "IMAGE_EDIT_MODE_UNAVAILABLE",
            "MIN_IMAGE_EDIT_API_VERSION", "image_api_version_supports_edit", "resolve_image_edit_capability",
            "_open_image",
        }),
}
# Modules that must not import the ones listed, in any function.
NOT_IMPORTED = {
    "functions_image_edit": {"functions_simplechat_operations"},
    "functions_image_generation": {"functions_image_edit", "functions_simplechat_operations"},
    "functions_image_instruction_options": {"functions_image_edit"},
    "functions_saved_analysis": {"functions_simplechat_operations", "functions_workflow_runner"},
    "functions_workflow_reporting": {"functions_saved_analysis"},
    "functions_simplechat_operations": {"functions_workflow_runner"},
    "functions_workflow_artifacts": {"functions_simplechat_operations"},
}
# (module, function, the argument passed in)
PASSED_IN = [
    ("functions_saved_analysis", "format_saved_analysis", "upload_artifact"),
    ("functions_saved_analysis", "format_saved_analysis", "delete_artifact"),
    ("functions_workflow_artifacts", "materialize_workflow_saved_output", "upload"),
    ("functions_workflow_artifacts", "materialize_workflow_file_output", "upload"),
    ("functions_workflow_artifacts", "materialize_workflow_merged_file", "upload"),
]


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


@pytest.mark.parametrize("module", sorted(MOVED_DOWN))
def test_each_moved_definition_has_one_copy(module):
    """An error class or context variable defined twice would not be caught or read through its other copy."""
    came_from, names = MOVED_DOWN[module]
    assert names <= _top_level_names(module)
    assert names.isdisjoint(_top_level_names(came_from))


@pytest.mark.parametrize("module", sorted(MOVED_DOWN))
def test_moved_down_modules_do_not_import_their_old_module(module):
    came_from, _names = MOVED_DOWN[module]
    assert came_from not in _imports(module)


def test_no_module_imports_a_moved_name_through_its_old_module():
    """A patch of the old module's copy would not reach a caller that uses the new module."""
    moved = {module: (came_from, _top_level_names(module)) for module, (came_from, _names) in MOVED_DOWN.items()}
    homes = set(MOVED_DOWN) | {came_from for came_from, _names in MOVED_DOWN.values()}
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


@pytest.mark.parametrize("module,function,argument", PASSED_IN)
def test_the_passed_in_argument_is_keyword_only_with_no_default(module, function, argument):
    node = next(
        node for node in _tree(module).body if isinstance(node, ast.FunctionDef) and node.name == function
    )
    names = [arg.arg for arg in node.args.kwonlyargs]
    assert argument in names, names
    assert node.args.kw_defaults[names.index(argument)] is None


def test_every_caller_passes_the_uploaders():
    """Found by syntax tree: each application call passes every passed-in argument by name."""
    required = {}
    for _module, function, argument in PASSED_IN:
        required.setdefault(function, set()).add(argument)
    calls = []
    for path in sorted(APP.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if isinstance(node, ast.Call):
                # `(injected or materialize_workflow_file_output)(...)` calls the named function too.
                funcs = node.func.values if isinstance(node.func, ast.BoolOp) else [node.func]
                for func in funcs:
                    name = getattr(func, "id", None) or getattr(func, "attr", None)
                    if name in required:
                        calls.append((path.stem, name, required[name] - {keyword.arg for keyword in node.keywords}))
    assert {name for _path, name, _missing in calls} == set(required)
    assert [call for call in calls if call[2]] == []


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
