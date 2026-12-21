#!/usr/bin/env python3
# test_agent_plugin_layering.py
"""
Functional test for the agent runtimes and plugins that no longer import the modules above them.
Version: 1.0.327
Implemented in: 1.0.267

This test ensures that the definitions moved below the kernel loader, the agent runtimes and the
MCP plugin have one copy, that only the plugins whose interrupted call may be made again carry the
credential pause mark, that the MCP plugin and its factory call one connector, and that none of
these modules is on the import layering allow-list as an importer.
"""

import ast
import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
MOVED = {
    "agent_usage_tracking": {
        "_identity_with_usage_workspace", "agent_usage_attempt", "legacy_group_chat_usage",
        "track_legacy_group_chat_agent",
    },
    "functions_action_recovery_decision": {
        "_actor", "_digest", "apply_action_recovery", "manifest_fingerprint", "request_fingerprint",
    },
    "functions_foundry_authority": {"resolve_authority"},
    "functions_mcp_connector": {"McpConnector"},
}
CAME_FROM = {
    "agent_usage_tracking": "agent_delegation_runtime",
    "functions_action_recovery_decision": "functions_action_recovery",
    "functions_foundry_authority": "foundry_agent_runtime",
    "functions_mcp_connector": "semantic_kernel_plugins/mcp_plugin_factory",
}
IMPORTERS = {
    "agent_delegation_runtime", "foundry_agent_runtime", "functions_action_recovery",
    "semantic_kernel_plugins.agent_plugin", "semantic_kernel_plugins.mcp_plugin",
}


def _tree(name):
    return ast.parse((APP / f"{name}.py").read_text(encoding="utf-8-sig"))


def _definitions(tree):
    return {
        node.name: node for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }


@pytest.mark.parametrize("module", sorted(MOVED))
def test_each_moved_definition_has_one_copy(module):
    """A context variable or a claim defined twice would never match its other copy."""
    assert MOVED[module] <= set(_definitions(_tree(module)))
    assert MOVED[module].isdisjoint(_definitions(_tree(CAME_FROM[module])))


def test_only_the_two_plugins_that_may_pause_carry_the_mark():
    """A mark on a plugin that writes would let an interrupted write be sent again."""
    marked = {
        node.name for path in sorted((APP / "semantic_kernel_plugins").glob("*.py"))
        for node in _definitions(ast.parse(path.read_text(encoding="utf-8-sig"))).values()
        if isinstance(node, ast.ClassDef)
        and any(isinstance(base, ast.Name) and base.id == "SafeCredentialPause" for base in node.bases)
    }
    assert marked == {"AgentPlugin", "YamcsPlugin"}


def test_the_mcp_factory_only_adds_building_the_plugin():
    """Anything else it overrode would not be used by a tool call, which goes to the connector."""
    factory = _definitions(_tree("semantic_kernel_plugins/mcp_plugin_factory"))["McpPluginFactory"]
    assert [base.id for base in factory.bases] == ["McpConnector"]
    assert [node.name for node in factory.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))] == [
        "create_from_config"]


def test_these_modules_have_no_allowed_link():
    layers = json.loads((ROOT / "functional_tests" / "import_layers.json").read_text(encoding="utf-8"))
    # The guard has no allow-list since stage 9; an upward link fails test_import_layering.
    assert "allowed_links" not in layers


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
