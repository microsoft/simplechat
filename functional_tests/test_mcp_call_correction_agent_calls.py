#!/usr/bin/env python3
# test_mcp_call_correction_agent_calls.py
"""
Functional test for an agent whose MCP tool call was refused and then corrected.
Version: 1.0.425
Implemented in: 1.0.425

This test ensures that, with the real MCP plugin, a call refused for the tool it named is made good
by the corrected call, that a call refused for its arguments is made good only by the same tool,
and that the record of a call names the tool whichever way the call was made.
"""

import asyncio
import os
import sys

import pytest
from semantic_kernel import Kernel
from semantic_kernel.functions import KernelArguments

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_plugin_error_result_one_rule import app, citation  # noqa: E402,F401 (fixture)
from test_support.mcp_tickets import CLOSED, MANIFEST, UNCHECKED, connected  # noqa: E402,F401 (fixture)


# The agent step and a workflow's task, through the kernel -------------------------------


def _through_the_kernel(app, monkeypatch, *calls, manifest=MANIFEST):  # noqa: F811
    """Make each call as a chat agent does, and return the records every route reads."""
    monkeypatch.setattr(app.logger, "get_current_user_id", lambda: "owner")
    kernel = Kernel()
    kernel.add_plugin(app.McpPlugin(manifest).get_kernel_plugin("tickets"))
    budget = app.DelegationBudget()
    frame = app.AgentExecutionFrame(
        identity=app.ExecutionIdentity(user_id="owner", conversation_id="conversation-1"), caller={}, budget=budget,
    )

    async def make():
        for function, arguments in calls:
            await kernel.invoke(plugin_name="tickets", function_name=function, arguments=KernelArguments(**arguments))

    with app.agent_execution(frame):
        asyncio.run(make())
    return budget.invocations(), budget.root_id


def _left(app, invocations, root_id):  # noqa: F811
    records = app.adapters._agent_call_records(invocations, set(), root_id)
    failed = [record for record in records if record["outcome"] == "failed"]
    assert failed
    return (
        [record for record in failed if not record.get("corrected")],
        app.workflow_validation.failed_workflow_tool_citation_count([citation(call) for call in invocations]),
    )


def test_a_tools_own_function_is_recorded_with_the_tool_it_ran(app, monkeypatch, connected):  # noqa: F811
    invocations, root_id = _through_the_kernel(
        app, monkeypatch, ("update_ticket", {"kwargs": {}}), ("update_ticket", {"kwargs": {"state": "closed"}}),
    )
    generic = [call.parameters for call in invocations if call.function_name == "call_tool"]
    assert [parameters["tool_name"] for parameters in generic] == ["update-ticket", "update-ticket"]
    assert not any(name.startswith("arg_") for call in invocations for name in call.parameters)
    assert _left(app, invocations, root_id) == ([], 0)


def test_a_tools_own_function_is_not_corrected_by_another_tool(app, monkeypatch, connected):  # noqa: F811
    invocations, root_id = _through_the_kernel(
        app, monkeypatch, ("update_ticket", {"kwargs": {}}), ("read_ticket", {"kwargs": {}}),
    )
    left, count = _left(app, invocations, root_id)
    assert {record["function"] for record in left} == {"call_tool", "update_ticket"} and count == 2


def test_a_refused_tool_name_is_corrected_on_the_agent_and_workflow_routes(app, monkeypatch, connected):  # noqa: F811
    invocations, root_id = _through_the_kernel(
        app, monkeypatch, ("call_tool", {**CLOSED, "tool_name": "update_ticket"}), ("call_tool", CLOSED),
        manifest=UNCHECKED,
    )
    assert _left(app, invocations, root_id) == ([], 0)


def test_only_the_refusal_of_the_name_itself_is_corrected_by_any_call(app):  # noqa: F811
    refusal = app.refusal.argument_refusal
    names = app.outcomes.refused_operation_name
    refused = refusal("Not a tool.", code="tool_not_configured", argument="tool_name")
    assert names("call_tool", refused)
    assert not names("call_operation", refused) and not names("update_ticket", refused)
    assert not names("call_tool", refusal("Not valid.", code="arguments_failed_input_schema", argument="arguments"))
    assert not names("call_tool", {"error": "x", "argument": "tool_name"}) and not names("call_tool", None)


def test_positional_arguments_are_recorded_by_name(app, monkeypatch):  # noqa: F811
    monkeypatch.setattr(app.logger, "get_current_user_id", lambda: "owner")
    recorded = []
    monkeypatch.setattr(app.logger, "log_plugin_invocation", lambda **values: recorded.append(values["parameters"]))
    logged = app.logger.plugin_function_logger("Probe")

    class Probe:
        @logged
        def read(self, table, limit=5):
            return {"rows": []}

        @logged
        def rest(self, table, *more, **named):
            return {"rows": []}

    Probe().read("a", 3)
    Probe().read("a", limit=3)
    Probe().rest("a", "b", "c", d=1)
    assert recorded == [{"table": "a", "limit": 3}, {"table": "a", "limit": 3}, {
        "table": "a", "arg_1": "b", "arg_2": "c", "d": 1,
    }]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
