# mcp_tickets.py
"""An MCP action with two tools, and a connector that answers every call it is given.

Version: 1.0.405
Implemented in: 1.0.405
"""

import importlib

import pytest


def _tool(name, **schema):
    return {"original_name": name, "function_name": name.replace("-", "_"), "input_schema": {"type": "object", **schema}}


MANIFEST = {
    "name": "tickets", "type": "mcp", "endpoint": "https://tickets.example.test/mcp", "auth": {"type": "NoAuth"},
    "additionalFields": {
        "transport": "streamable_http", "auth_method": "none", "load_tools": True, "validate_tool_arguments": True,
        "mcp_tools": [
            _tool("update-ticket", properties={"state": {"type": "string"}}, required=["state"]), _tool("read-ticket"),
        ],
    },
}
# The generic function is given the kernel's whole argument set as its tool's arguments, so a schema
# check would refuse every call of it.
UNCHECKED = {**MANIFEST, "additionalFields": {**MANIFEST["additionalFields"], "validate_tool_arguments": False}}
CLOSED = {"tool_name": "update-ticket", "arguments": {"state": "closed"}}


@pytest.fixture
def connected(monkeypatch):
    """The real plugin, whose connector answers every call it is given."""
    factory = importlib.import_module("semantic_kernel_plugins.mcp_plugin_factory")
    made = []

    async def answer(cls, config, tool_name, arguments=None, *, origin=None):
        made.append(tool_name)
        return {"success": True, "tool_name": tool_name, "content": {"id": 7}}

    monkeypatch.setattr(factory.McpConnector, "call_tool_from_config", classmethod(answer))
    return made
