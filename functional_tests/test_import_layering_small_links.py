#!/usr/bin/env python3
# test_import_layering_small_links.py
"""
Functional test for the import layering moves that removed eight small links.
Version: 1.0.327
Implemented in: 1.0.310

This test ensures that each definition these moves took out of a module now has one copy, in its new
module; that no application module imports a moved name through the module it came from; that the
modules a move separated no longer import each other; that the eight links stay off the import
layering allow-list; and that the generated-file source dispatch reaches its owners only through
registered platform hooks, so it is in no import cycle.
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
    ["conversation_memory_runtime", "functions_m365_runtime"],
    ["functions_generated_artifact_sources", "functions_workflow_artifacts"],
    ["functions_group_document_collaboration", "functions_group_document_publication"],
    ["functions_legacy_action_management", "semantic_kernel_plugins.plugin_health_checker"],
    ["functions_native_tabular_compute", "functions_native_analysis_results"],
    ["functions_native_tabular_compute", "functions_tabular_generated_exports"],
    ["functions_public_document_collaboration", "functions_public_document_publication"],
    ["runtime_usage", "functions_activity_logging"],
]
# New home: (the module it came from, the definitions that moved)
MOVED = {
    "functions_native_tabular_compute_callback": (
        "functions_native_tabular_compute", {"build_native_tabular_compute_callback", "_prepare_native_source"}),
    "functions_generated_artifact_address": (
        "functions_generated_artifact_sources", {"generated_chat_artifact_address"}),
    "functions_group_document_publication_view": (
        "functions_group_document_publication",
        {"group_publication_view", "_approval_available", "_has_publication", "_text_or_none"}),
    "functions_public_document_publication_view": (
        "functions_public_document_publication",
        {"public_publication_view", "_approval_available", "_has_publication", "_text_or_none"}),
    "runtime_usage_recording": ("runtime_usage", {"emit_usage", "usage_attempt"}),
    "functions_simplechat_endpoint": ("functions_simplechat_operations", {"SIMPLECHAT_DEFAULT_ENDPOINT"}),
    "functions_chat_memory_blob": ("conversation_memory_runtime", {"get_chat_memory_blob_client"}),
    "functions_m365_workflow_access": (
        "functions_m365_runtime", {"_conversation_access", "workflow_destination_access", "load_current_workflow"}),
    "functions_orchestration_artifact_binding": (
        "functions_orchestration_artifacts",
        {
            "ORCHESTRATION_ARTIFACT_KIND", "ORCHESTRATION_ARTIFACT_VERSION", "ORCHESTRATION_ARTIFACT_KEY_PREFIX",
            "_DIGEST", "_OUTPUT_ID", "_SOURCE_FIELDS",
            "is_orchestration_artifact_source", "validate_orchestration_artifact_binding",
        }),
}
# The owners the generated-file source dispatch reaches through platform hooks, by hook name
DISPATCH_HOOKS = {
    "authorize_analysis_artifact": "functions_saved_analysis",
    "authorize_orchestration_output_artifact": "functions_orchestration_artifacts",
    "authorize_workflow_saved_output_artifact": "functions_workflow_artifacts",
    "load_orchestration_artifact_binding": "functions_orchestration_artifacts",
    "load_workflow_artifact_binding": "functions_workflow_artifacts",
    "validate_workflow_artifact_binding": "functions_workflow_artifacts",
}
# Module: the modules it must not import, at any level
SEPARATED = {
    "functions_native_tabular_compute": {"functions_native_analysis_results", "functions_tabular_generated_exports"},
    "functions_group_document_collaboration": {"functions_group_document_publication"},
    "functions_public_document_collaboration": {"functions_public_document_publication"},
    "runtime_usage": {"functions_activity_logging"},
    "conversation_memory_runtime": {"functions_m365_runtime"},
    "functions_generated_artifact_sources": set(DISPATCH_HOOKS.values()),
    # The legacy action check still loads the health checker; the checker no longer reaches back
    # to it through the SimpleChat operations.
    "semantic_kernel_plugins.plugin_health_checker": {"functions_simplechat_operations"},
}


def _path(name):
    return APP.joinpath(*name.split(".")).with_suffix(".py")


def _tree(name):
    return ast.parse(_path(name).read_text(encoding="utf-8-sig"))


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


def _module_name(path):
    return ".".join(path.relative_to(APP).with_suffix("").parts)


def test_the_removed_links_stay_off_the_allow_list():
    layers = json.loads((ROOT / "functional_tests" / "import_layers.json").read_text(encoding="utf-8"))
    # The guard has no allow-list since stage 9; an upward link fails test_import_layering.
    assert "allowed_links" not in layers


@pytest.mark.parametrize("module", sorted(SEPARATED))
def test_the_separated_modules_do_not_import_each_other(module):
    assert _imports(module).isdisjoint(SEPARATED[module])


@pytest.mark.parametrize("module", sorted(MOVED))
def test_each_moved_definition_has_one_copy(module):
    came_from, names = MOVED[module]
    assert names <= _top_level_names(module)
    assert names.isdisjoint(_top_level_names(came_from))


def test_no_module_imports_a_moved_name_through_its_old_module():
    """A patch of the old module's copy would not reach a caller that uses the new module."""
    found = []
    for path in sorted(APP.rglob("*.py")):
        if "node_modules" in path.parts:
            continue
        importer = _module_name(path)
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if not isinstance(node, ast.ImportFrom):
                continue
            for module, (came_from, names) in MOVED.items():
                if node.module == came_from and importer != module:
                    found += [(importer, alias.name) for alias in node.names if alias.name in names]
    assert found == []


def test_recording_runtime_usage_loads_the_activity_logger_only_when_it_records():
    """``action_usage`` imports the recorder at startup, so the recorder must not bootstrap the app."""
    tree = _tree("runtime_usage_recording")
    top_level = {
        node.module for node in tree.body if isinstance(node, ast.ImportFrom)
    } | {alias.name for node in tree.body if isinstance(node, ast.Import) for alias in node.names}
    assert "functions_activity_logging" not in top_level
    assert "functions_activity_logging" in _imports("runtime_usage_recording")


def _application_import_graph():
    modules = {
        _module_name(path): path for path in APP.rglob("*.py")
        if "node_modules" not in path.parts and path.name != "__init__.py"
    }
    graph = {}
    for name, path in modules.items():
        targets = set()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                targets |= {node.module} | {f"{node.module}.{alias.name}" for alias in node.names}
            elif isinstance(node, ast.Import):
                targets |= {alias.name for alias in node.names}
        graph[name] = targets & set(modules)
    return graph


def test_the_generated_source_dispatch_is_in_no_import_cycle():
    """Imports inside functions count: code scanning reports a cycle through them too."""
    graph = _application_import_graph()
    start = "functions_generated_artifact_sources"
    seen, pending = set(), list(graph[start])
    while pending:
        module = pending.pop()
        if module not in seen:
            seen.add(module)
            pending.extend(graph[module])
    assert start not in seen


def test_each_dispatch_hook_is_declared_and_registered_for_its_owner():
    import platform_hook_registration
    import platform_hooks

    registration = _tree("platform_hook_registration")
    owners = {
        node.name: {
            inner.module for inner in ast.walk(node) if isinstance(inner, ast.ImportFrom)
        }
        for node in registration.body if isinstance(node, ast.FunctionDef)
    }
    for hook, owner in DISPATCH_HOOKS.items():
        assert hook in platform_hooks.PLATFORM_HOOK_NAMES
        assert owners[hook] == {owner}
        assert hook not in platform_hook_registration.unregistered_platform_hooks()


def test_an_unregistered_dispatch_hook_fails_loudly():
    import platform_hooks
    from functions_generated_artifact_sources import authorize_generated_artifact_source

    saved = dict(platform_hooks._registered_hooks)
    platform_hooks._registered_hooks.clear()
    try:
        with pytest.raises(platform_hooks.PlatformHookNotRegisteredError):
            authorize_generated_artifact_source("user", {"metadata": {}})
    finally:
        platform_hooks._registered_hooks.update(saved)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
