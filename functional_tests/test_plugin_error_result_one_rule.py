#!/usr/bin/env python3
# test_plugin_error_result_one_rule.py
"""
Functional test for one rule for the error results plugins return.
Version: 1.0.397
Implemented in: 1.0.329

This test ensures that an error result a plugin returns without reporting the call as failed is a
failed call in every route that reads plugin results: the invocation record a chat agent, a saved
workflow and an orchestration agent step read, and the orchestration action step. Before, only
the OpenAPI and MCP plugins reported their failures; Blob Storage, Log Analytics, Microsoft 365,
document search and every other plugin returned errors unreported, which the action step read as
failed and the other three routes as returned. Each plugin now types its error result
(``functions_call_outcomes.failed_result``) and the invocation logger sets the record's flag from
the one rule (``call_outcome``). It also ensures that a failed call a later call made good is not
counted by a workflow task, by the rule the action step reads, and that a service's own data is
never read for this.
"""

import json
import logging
import os
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT, stubbed_config  # noqa: E402

if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))


@pytest.fixture(scope="module")
def app():
    with stubbed_config(cognitive_services_scope="https://cognitiveservices.azure.com/.default"):
        import functions_argument_refusal as refusal
        import functions_call_outcomes as outcomes
        import functions_m365_operations as m365
        import functions_orchestration_actions as actions
        import functions_orchestration_adapters as adapters
        import functions_workflow_validation as workflow_validation
        import semantic_kernel_plugins.plugin_invocation_logger as invocation_logger
        from agent_execution_context import (
            AgentExecutionFrame, DelegationBudget, ExecutionIdentity, agent_execution,
        )
        from semantic_kernel_plugins.blob_storage_plugin import BlobStoragePlugin
        from semantic_kernel_plugins.databricks_plugin import DatabricksPlugin
        from semantic_kernel_plugins.mcp_plugin import McpPlugin
        from semantic_kernel_plugins.microsoft_decision_plugin import MicrosoftDecisionPlugin

        yield SimpleNamespace(
            refusal=refusal, outcomes=outcomes, m365=m365, actions=actions, adapters=adapters,
            workflow_validation=workflow_validation, logger=invocation_logger,
            AgentExecutionFrame=AgentExecutionFrame, DelegationBudget=DelegationBudget,
            ExecutionIdentity=ExecutionIdentity, agent_execution=agent_execution,
            BlobStoragePlugin=BlobStoragePlugin, DatabricksPlugin=DatabricksPlugin, McpPlugin=McpPlugin,
            MicrosoftDecisionPlugin=MicrosoftDecisionPlugin,
        )


def error_results(app):
    """One error result of each shape, each built by the plugin's own code, as it returns it."""
    return {
        # success: false, error, error_type (Blob Storage's, Databricks's helper)
        "blob_storage": app.BlobStoragePlugin._error_response(None, "Upload failed.", "storage_error"),
        "databricks": app.DatabricksPlugin._error_response(None, "Statement failed.", "query_failed"),
        "microsoft_decision": app.MicrosoftDecisionPlugin._error_result("No answer.", "model_failed"),
        # The shared argument refusal.
        "argument_refusal": app.refusal.argument_refusal(
            "limit must be a number", code="limit_not_a_number", argument="limit",
        ),
        # A Microsoft 365 closed code, typed as it leaves the function.
        "m365": app.m365.m365_typed_result({"error": "permission_denied", "message": "x", "operation": "list_mail"}),
        "m365_file": app.m365.m365_typed_result({
            "status": "error", "error": {"code": "provider_unavailable", "message": "x"}, "results": [],
        }),
        # The tabular engine's answers are JSON text.
        "tabular_text": json.dumps(app.outcomes.failed_result({
            "error": "Unsupported operation.", "error_code": "tabular_analysis_failed",
        })),
    }


def logged_call(app, monkeypatch, result, plugin_name="ProbePlugin", function_name="probe", arguments=None):
    """Make one call through the real invocation logger, inside an agent's execution frame.

    Returns the invocation record every route reads.
    """
    monkeypatch.setattr(app.logger, "get_current_user_id", lambda: "owner")

    def probe(**kwargs):
        return result

    probe.__name__ = function_name
    wrapped = app.logger.plugin_function_logger(plugin_name)(probe)
    budget = app.DelegationBudget()
    frame = app.AgentExecutionFrame(
        identity=app.ExecutionIdentity(user_id="owner", conversation_id="conversation-1"), caller={}, budget=budget,
    )
    with app.agent_execution(frame):
        wrapped(**(arguments or {}))
    [invocation] = budget.invocations()
    return invocation, budget


def citation(invocation, **extra):
    """The citation a chat agent and a saved workflow keep: the record's own fields."""
    return {
        "plugin_name": invocation.plugin_name, "function_name": invocation.function_name,
        "function_arguments": invocation.parameters, "function_result": invocation.result,
        "success": invocation.success, **extra,
    }


# --- the source --------------------------------------------------------------------------

def test_a_failed_result_keeps_the_plugins_error_and_states_the_call_failed(app):
    error = {"success": False, "error": "Upload failed.", "error_type": "storage_error", "container": "c"}
    assert app.outcomes.failed_result(error) == {**error, "outcome": "failed"}
    assert "outcome" not in error, "the plugin's own dict is not changed"
    assert app.outcomes.failed_result({"error": {"code": "throttled"}})["outcome"] == "failed"
    for refused in ({"error": "x", "outcome": "returned"}, {"success": False}, {"error": "  "}, {"error": {}}):
        with pytest.raises(ValueError):
            app.outcomes.failed_result(refused)
    with pytest.raises(TypeError):
        app.outcomes.failed_result("Error: x")


@pytest.mark.parametrize("value, outcome", [
    ({"error": "x", "error_type": "query_failed", "outcome": "failed"}, "failed"),
    ('{"error": "x", "outcome": "failed"}', "failed"),
    ({"outcome": "not_found", "reads_only": True}, "not_found"),
    # A result no plugin typed came back with data, whatever its keys: nothing reads its shape.
    ({"error": "x", "error_type": "query_failed"}, "returned"),
    ({"success": False, "error": "x"}, "returned"),
    ({"results": []}, "returned"), ("Error: x", "returned"), (None, "returned"),
])
def test_one_rule_reads_the_type_the_plugin_stated(app, value, outcome):
    assert app.outcomes.call_outcome(value) == outcome
    assert app.outcomes.call_outcome(value, reported_failure=True) == "failed"


def test_a_result_paired_with_server_metadata_is_read_by_its_data(app):
    """SQL, Cosmos and RocksDB return their result paired with metadata for the server."""
    paired = SimpleNamespace(data=app.outcomes.failed_result({"error": "x", "error_type": "query_failed"}), metadata={})
    assert app.outcomes.call_outcome(paired) == "failed"
    assert app.outcomes.call_outcome(SimpleNamespace(data={"rows": []}, metadata={})) == "returned"


# --- every route reads the same outcome ----------------------------------------------------

@pytest.mark.parametrize("name", [
    "blob_storage", "databricks", "microsoft_decision", "argument_refusal", "m365", "m365_file", "tabular_text",
])
def test_an_error_result_is_a_failed_call_in_every_route(app, monkeypatch, name):
    result = error_results(app)[name]
    invocation, budget = logged_call(app, monkeypatch, result)
    # The record a chat agent, a saved workflow and an agent step read.
    assert invocation.success is False and invocation.error_message
    # A saved workflow's task.
    assert app.workflow_validation.failed_workflow_tool_citation_count([citation(invocation)]) == 1
    # An orchestration agent step: listed as failed beside the agent's reply.
    observation = app.adapters._agent_calls_observation(
        SimpleNamespace(), app.adapters._agent_call_records(budget.invocations(), set(), budget.root_id),
    )
    assert [call["outcome"] for call in observation["calls"]] == ["failed"]
    # The orchestration action step.
    manifest = {"type": "msgraph"} if name.startswith("m365") else None
    assert app.actions._function_result_outcome(result, "probe", manifest) == "failed"


def test_a_result_that_came_back_with_data_is_returned_in_every_route(app, monkeypatch):
    """A service's own data holding an ``error`` key or ``success: false`` is its data, not a
    failed call (before, the action step read it as failed)."""
    body = {"success": False, "error": "a field of the service's own record", "items": [1]}
    invocation, budget = logged_call(app, monkeypatch, body)
    assert invocation.success is True and invocation.error_message is None
    assert app.workflow_validation.failed_workflow_tool_citation_count([citation(invocation)]) == 0
    assert app.adapters._agent_calls_observation(
        SimpleNamespace(), app.adapters._agent_call_records(budget.invocations(), set(), budget.root_id),
    ) is None
    assert app.actions._function_result_outcome(body, "probe") == "returned"


def test_a_read_answered_not_found_stays_an_answer(app, monkeypatch):
    found_nothing = app.outcomes.not_found_result("Nothing matched.", status_code=404, method="GET")
    invocation, _ = logged_call(app, monkeypatch, found_nothing)
    assert invocation.success is True
    assert app.actions._function_result_outcome(found_nothing, "probe") == "not_found"


# --- Microsoft 365 -----------------------------------------------------------------------

def test_microsoft_365_types_its_closed_codes_and_keeps_not_found_an_answer(app):
    typed = app.m365.m365_typed_result
    assert typed({"error": "permission_denied", "operation": "x"})["outcome"] == "failed"
    refused = typed({"error": "invalid_parameters", "message": "x", "operation": "x"})
    assert (refused["outcome"], refused["error_type"]) == ("failed", "validation")
    # A read the service answered "not there" stays on its closed code, an answer (tracker 69).
    assert typed({"error": "not_found", "operation": "x"}) == {"error": "not_found", "operation": "x"}
    assert typed({"value": [], "count": 0}) == {"value": [], "count": 0}
    stated = typed({"error": "throttled"})
    assert typed(stated) is stated
    manifest = {"type": "msgraph"}
    assert app.actions._function_result_outcome({"error": "not_found"}, "read_mail_message", manifest) == "not_found"


def test_an_mcp_tools_own_failure_is_typed(app, monkeypatch):
    monkeypatch.setattr("semantic_kernel_plugins.mcp_plugin.report_plugin_invocation_failure", lambda message: None)
    failed = app.McpPlugin._report_tool_outcome({"success": False, "error": "Tool failed."})
    assert (failed["outcome"], failed["error_type"]) == ("failed", "tool_failed")
    answered = {"success": True, "result": {"content": []}}
    assert app.McpPlugin._report_tool_outcome(answered) is answered


# --- a call made good ----------------------------------------------------------------------

def records_of(app, monkeypatch, calls):
    """Citations of a run of calls through the real logger: ``(result, arguments)`` in order."""
    return [citation(logged_call(app, monkeypatch, result, arguments=arguments)[0]) for result, arguments in calls]


def test_a_workflow_task_counts_only_failures_no_later_call_made_good(app, monkeypatch):
    count = app.workflow_validation.failed_workflow_tool_citation_count
    refused = app.refusal.argument_refusal("limit must be a number", code="limit_not_a_number", argument="limit")
    failed = app.outcomes.failed_result({"error": "x", "error_type": "query_failed"})
    lost = app.outcomes.failed_result({"error": "x", "error_type": "outcome_unknown"})
    answer = {"rows": [1]}
    # Refused for what it asked, then corrected with other arguments: made good.
    assert count(records_of(app, monkeypatch, [(refused, {"limit": "ten"}), (answer, {"limit": 10})])) == 0
    # Failed, then the same call answered: made good. With other arguments: not.
    assert count(records_of(app, monkeypatch, [(failed, {"q": "a"}), (answer, {"q": "a"})])) == 0
    assert count(records_of(app, monkeypatch, [(failed, {"q": "a"}), (answer, {"q": "b"})])) == 1
    # A write whose answer was lost may have been carried out: never made good.
    assert count(records_of(app, monkeypatch, [(lost, {"q": "a"}), (answer, {"q": "a"})])) == 1
    # The same failed call made twice counts once.
    assert count(records_of(app, monkeypatch, [(failed, {"q": "a"}), (failed, {"q": "a"})])) == 1


def test_an_agent_step_marks_a_corrected_refusal(app, monkeypatch):
    refused = app.refusal.argument_refusal("limit must be a number", code="limit_not_a_number", argument="limit")
    first, budget = logged_call(app, monkeypatch, refused, arguments={"limit": "ten"})
    second, _ = logged_call(app, monkeypatch, {"rows": [1]}, arguments={"limit": 10})
    observation = app.adapters._agent_calls_observation(
        SimpleNamespace(), app.adapters._agent_call_records([first, second], set(), None),
    )
    assert observation["calls"][0]["outcome"] == "failed" and observation["calls"][0].get("corrected") is True


def test_the_action_step_marks_good_by_the_same_rule(app):
    records = [
        {"function": "query", "outcome": "failed", "arguments": {"q": "a"}, "refused": True, "can_write": False},
        {"function": "query", "outcome": "returned", "arguments": {"q": "b"}, "can_write": False},
    ]
    assert app.actions._mark_corrected_calls(records) == [] and records[0]["corrected"] is True


# --- the log -----------------------------------------------------------------------------

def test_a_failed_result_is_logged_and_a_refusal_at_warning(app, monkeypatch):
    levels = []
    monkeypatch.setattr(app.logger, "log_event", lambda message, extra=None, level=logging.INFO, **kwargs: levels.append(
        (message, level),
    ))
    logged_call(app, monkeypatch, app.outcomes.failed_result({"error": "x", "error_type": "query_failed"}))
    logged_call(app, monkeypatch, app.refusal.argument_refusal("bad", code="bad_limit", argument="limit"))
    failures = [level for message, level in levels if "Function failed" in message]
    assert failures == [logging.ERROR, logging.WARNING]


def test_a_failed_result_counts_as_a_failed_action_use(app, monkeypatch):
    with patch.object(app.logger, "report_action_usage_failure") as reported:
        logged_call(app, monkeypatch, app.outcomes.failed_result({"error": "x", "error_type": "query_failed"}))
        logged_call(app, monkeypatch, {"rows": []})
    assert reported.call_count == 1


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
