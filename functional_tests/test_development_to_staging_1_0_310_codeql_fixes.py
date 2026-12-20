#!/usr/bin/env python3
# test_development_to_staging_1_0_310_codeql_fixes.py
"""
Functional test for the CodeQL fixes made for the Development 1.0.310 to Staging pull request.
Version: 1.0.311
Implemented in: 1.0.311

This test ensures that:
- the agent plugin loader writes no plugin manifest values or plugin errors to standard output;
  its log_event records carry them instead;
- the two admin connection tests (GPT and Content Safety) return a fixed message to the browser
  and send the service's error to log_event;
- every name in the workflow runs module's __all__ is defined there;
- the conversation memory runtime reads its Cosmos DB containers through the config module when
  it uses them, not as values bound once at import.

The checks read the source, so they run offline and hold under ``python -O``.
"""

import ast
from pathlib import Path
import sys

import pytest


APP = Path(__file__).resolve().parents[1] / "application" / "single_app"


def _tree(name):
    return ast.parse((APP / f"{name}.py").read_text(encoding="utf-8"))


def _function(tree, name):
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
    raise AssertionError(f"{name} was not found")


def _calls(node, name):
    return [
        call for call in ast.walk(node)
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == name
    ]


def test_the_plugin_loader_prints_no_plugin_error_or_load_result():
    loader = _function(_tree("semantic_kernel_loader"), "_load_agent_plugins_original_method")
    printed = " ".join(ast.unparse(call) for call in _calls(loader, "print"))
    for text in ("Successfully loaded agent plugin", "No matching plugin class found", "Failed to load agent plugin"):
        if text in printed:
            raise AssertionError(f"The loader still prints: {text}")
    logged = " ".join(ast.unparse(call) for call in _calls(loader, "log_event"))
    for text in ("Successfully loaded agent plugin", "No matching plugin class found", "Failed to load agent plugin"):
        if text not in logged:
            raise AssertionError(f"The loader no longer logs: {text}")


@pytest.mark.parametrize("name", ["_test_gpt_connection", "_test_safety_connection"])
def test_admin_connection_tests_return_a_fixed_message_and_log_the_error(name):
    function = _function(_tree("route_backend_settings"), name)
    handlers = [
        node for node in ast.walk(function)
        if isinstance(node, ast.ExceptHandler) and isinstance(node.type, ast.Name) and node.type.id == "Exception"
    ]
    if len(handlers) != 1:
        raise AssertionError(f"{name} has {len(handlers)} catch-all handlers")
    handler = handlers[0]
    for response in _calls(handler, "jsonify"):
        names = {node.id for node in ast.walk(response) if isinstance(node, ast.Name)}
        if handler.name in names:
            raise AssertionError(f"{name} returns the exception to the browser: {ast.unparse(response)}")
    if not _calls(handler, "log_event"):
        raise AssertionError(f"{name} does not log the service error")
    if _calls(handler, "print"):
        raise AssertionError(f"{name} prints the service error")


def test_every_exported_workflow_runs_name_is_defined():
    tree = _tree("functions_orchestration_workflow_runs")
    defined = set()
    exported = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defined.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            defined |= {(alias.asname or alias.name).split(".")[0] for alias in node.names}
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                defined |= {item.id for item in ast.walk(target) if isinstance(item, ast.Name)}
                if isinstance(target, ast.Name) and target.id == "__all__":
                    exported = [item.value for item in node.value.elts]
    if not exported:
        raise AssertionError("functions_orchestration_workflow_runs has no __all__")
    missing = sorted(set(exported) - defined)
    if missing:
        raise AssertionError(f"__all__ names undefined members: {missing}")


def test_conversation_memory_reads_its_containers_through_config():
    tree = _tree("conversation_memory_runtime")
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "config":
            raise AssertionError("conversation_memory_runtime binds config values at import")
    reads = {
        node.attr for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "config"
    }
    if not {"cosmos_conversations_container", "cosmos_messages_container"} <= reads:
        raise AssertionError(f"The containers are not read through config: {sorted(reads)}")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
