#!/usr/bin/env python3
# test_mcp_call_correction_action_step.py
"""
Functional test for an action step whose MCP tool call was refused and then corrected.
Version: 1.0.411
Implemented in: 1.0.411

This test ensures that, with the real MCP plugin in the real action step, a call refused for the
tool it named is made good by the corrected call, and that a call refused for its arguments is made
good only by the same tool.
"""

import importlib
import os
import sys

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_action_not_found_result import Reply, modules, turn  # noqa: E402
from test_support.mcp_tickets import CLOSED, MANIFEST, UNCHECKED, connected  # noqa: E402


# The fixtures, which tests take by name.
__all__ = ["connected", "modules", "turn"]


# The action step ----------------------------------------------------------------------


def _step(turn, function, manifest, *calls):  # noqa: F811
    plugin = importlib.import_module("semantic_kernel_plugins.mcp_plugin")
    turn.create_plugin = lambda _stored: plugin.McpPlugin(manifest)
    turn.in_kwargs = function is None
    turn.calls = len(calls)
    turn.operations = [call.pop("function", function) for call in calls]
    turn.arguments = [call.get("given", call) for call in calls]
    turn.specification["paths"]["/reports.json"]["post"] = {"operationId": "write", "responses": {}}
    return turn.run().rows[0]


@pytest.mark.parametrize("named", ["update_ticket", ""], ids=["tool_not_configured", "tool_name_required"])
def test_a_step_whose_call_named_no_tool_of_the_action_completes_when_corrected(turn, connected, named):  # noqa: F811
    step = _step(turn, "call_tool", UNCHECKED, {**CLOSED, "tool_name": named}, dict(CLOSED))
    assert connected == ["update-ticket"]
    assert step["status"] == "completed", step
    (first, second) = step["request_coverage"]["requests"]
    assert (first["outcome"], first.get("corrected"), first["code"]) == ("failed", True, "invalid_argument")
    assert second["outcome"] == "returned"


@pytest.mark.parametrize("later, tool, status", [
    ("update_ticket", "update-ticket", "completed"), ("read_ticket", "read-ticket", "failed"),
])
def test_a_step_whose_call_was_refused_for_its_arguments_is_corrected_by_the_same_tool(  # noqa: F811
    turn, connected, later, tool, status,
):
    step = _step(
        turn, None, MANIFEST, {"function": "update_ticket", "given": {}},
        {"function": later, "given": {"state": "closed"}},
    )
    assert connected == [tool]
    assert step["status"] == status, step


def test_an_openapi_call_that_named_no_operation_ends_the_step(turn):  # noqa: F811
    """The OpenAPI plugin raises for an operation it does not have, and a raise ends the step, as before 1.0.411."""
    turn.in_kwargs, turn.calls, turn.replies = False, 2, [Reply(200)]
    turn.operations = ["call_operation", "call_operation"]
    turn.arguments = [{"operation_id": "fetchInvoice", "kwargs": {}}, {"operation_id": "countReports", "kwargs": {}}]
    step = turn.run().rows[0]
    assert step["status"] == "failed", step
    assert [call["code"] for call in step["request_coverage"]["requests"]] == ["function_raised"]
    assert turn.requests == []


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
