#!/usr/bin/env python3
# test_not_found_result_all_routes.py
"""
Functional test for a read the service answers "not there", in every route that reads a call.
Version: 1.0.405
Implemented in: 1.0.316

This test ensures that a plugin states at the source, as a typed result that is not an error,
that a read was answered "the thing asked for is not there" (``functions_call_outcomes``), and
that every route then reads it as an answer: the tool-call record of an agent step, a chat agent
and a saved workflow, the agent step's server note and observation, the workflow task's status,
and the action step's rule. A write so answered, and any other status, stays a failed call.

The saved case is run 26's OAGT-05 turn, scrubbed: an agent step whose agent made two openFDA
GET searches for a product code with no reports. Both were answered HTTP 404. Both tool-call
records were saved as failed, with the fixed failure text and no result, and the answer said
both searches "failed to complete". The real OpenAPI plugin, plugin logger and agent step
adapter run; only the HTTP reply and the agent's own model are stand-ins.
"""

import asyncio
import json
import os
import sys
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT, stubbed_config  # noqa: E402

if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

# The saved turn, scrubbed: the plan's two steps, and the two calls the agent made with their
# arguments and the records saved for them. The product code and the host are replaced.
SAVED_CASE = {
    "plan": [
        {"step_id": "retrieve_reports", "capability_id": "agent_invoke", "arguments": {
            "agent_name": "reports_reader", "execution_intent": "gather",
            "task": "Retrieve device adverse event reports for product code ZZZ0 and the trend.",
        }},
        {"step_id": "summarize_trend", "capability_id": "compose"},
    ],
    "calls": [
        {"search": "device.device_report_product_code:ZZZ0", "limit": 1},
        {"search": "device.device_report_product_code:ZZZ0", "count": "event_type.exact", "limit": 100},
    ],
    "saved_records": [
        {"function_name": "queryDeviceAdverseEvents", "plugin_name": "OpenApiPlugin", "success": False,
         "error_message": "This operation could not complete."},
        {"function_name": "queryDeviceAdverseEvents", "plugin_name": "OpenApiPlugin", "success": False,
         "error_message": "This operation could not complete."},
    ],
}
OPERATION = "queryDeviceAdverseEvents"
SPECIFICATION = {
    "openapi": "3.0.0", "info": {"title": "Reports", "version": "1"},
    "paths": {"/device/event.json": {"get": {
        "operationId": OPERATION, "summary": "Search device adverse event reports",
        "parameters": [
            {"name": name, "in": "query", "schema": {"type": "string"}} for name in ("search", "count", "limit")
        ],
        "responses": {"200": {"description": "OK"}},
    }}},
}
SERVICE_BODY = '{"error": {"code": "NOT_FOUND", "message": "No matches found!"}}'


class Reply:
    """One HTTP reply, as ``guarded_request`` returns it."""

    def __init__(self, status, body=SERVICE_BODY):
        self.status_code, self.text, self.content = status, body, body.encode("utf-8")
        self.url, self.headers = "https://reports.example.test/device/event.json", {}

    def json(self):
        return json.loads(self.text)


@pytest.fixture(scope="module")
def app():
    with stubbed_config(cognitive_services_scope="https://cognitiveservices.azure.com/.default"):
        import functions_call_outcomes as outcomes
        import functions_orchestration_actions as actions
        import functions_orchestration_adapters as adapters
        import functions_orchestration_executor as executor
        import functions_workflow_validation as workflow_validation
        import semantic_kernel_plugins.openapi_plugin as openapi
        import semantic_kernel_plugins.plugin_invocation_logger as invocation_logger
        from agent_execution_context import (
            AgentExecutionFrame, DelegationBudget, ExecutionIdentity, agent_execution,
        )

        yield SimpleNamespace(
            outcomes=outcomes, actions=actions, adapters=adapters, executor=executor, openapi=openapi,
            logger=invocation_logger, workflow_validation=workflow_validation,
            AgentExecutionFrame=AgentExecutionFrame, DelegationBudget=DelegationBudget,
            ExecutionIdentity=ExecutionIdentity, agent_execution=agent_execution,
        )


def agent_calls(app, monkeypatch, replies, method="get"):
    """Make the saved calls through the real plugin and logger, inside an agent's execution frame.

    Returns the budget, whose records are what the agent step reads.
    """
    queue = list(replies)
    monkeypatch.setattr(app.openapi, "guarded_request", lambda *args, **kwargs: queue.pop(0))
    monkeypatch.setattr(app.logger, "get_current_user_id", lambda: "owner")
    specification = deepcopy(SPECIFICATION)
    if method != "get":
        path = specification["paths"]["/device/event.json"]
        path[method] = path.pop("get")
    plugin = app.openapi.OpenApiPlugin(base_url="https://reports.example.test", openapi_spec_content=specification)
    budget = app.DelegationBudget()
    frame = app.AgentExecutionFrame(
        identity=app.ExecutionIdentity(user_id="owner", conversation_id="conversation-1"), caller={}, budget=budget,
    )
    with app.agent_execution(frame):
        for arguments in SAVED_CASE["calls"][:len(replies)]:
            result = getattr(plugin, OPERATION)(**arguments)
            if asyncio.iscoroutine(result):
                asyncio.run(result)
    return budget


def _module(name, **values):
    made = type(sys)(name)
    made.__dict__.update(values)
    return made


# The citation serializer imports the whole application; what it does is not under test here.
SERIALIZER = {"functions_message_artifacts": _module(
    "functions_message_artifacts", make_json_serializable=deepcopy,
    build_agent_citation_tool_label=lambda plugin, function, *args: f"{plugin}.{function}",
)}


def records(app, budget):
    """The tool-call records the agent step makes, the same fields a chat agent and a workflow keep."""
    with patch.dict(sys.modules, SERIALIZER):
        return app.adapters._agent_citations(
            None, "owner", "conversation-1", set(), root_id=budget.root_id, scoped_invocations=budget.invocations(),
        )


# --- the source --------------------------------------------------------------------------

def test_the_typed_result_is_not_an_error_and_only_its_plugin_sets_its_kind(app):
    result = app.outcomes.not_found_result("Nothing matched.", status_code=404, method="GET")
    assert result == {
        "outcome": "not_found", "reads_only": True, "message": "Nothing matched.", "status_code": 404, "method": "GET",
    }
    for reserved in ("outcome", "error", "reads_only", "success"):
        with pytest.raises(ValueError):
            app.outcomes.not_found_result("x", **{reserved: True})
    with pytest.raises(ValueError):
        app.outcomes.not_found_result("  ")


@pytest.mark.parametrize("value, reported, outcome", [
    ({"outcome": "not_found", "reads_only": True}, False, "not_found"),
    ('{"outcome": "not_found", "reads_only": true}', False, "not_found"),
    ({"results": []}, False, "returned"), ("text", False, "returned"), (None, False, "returned"),
    # A result no plugin typed keeps its result, whatever its keys; a plugin types its errors
    # as failed calls (failed_result, from 1.0.329).
    ({"error": "x", "error_type": "query_failed"}, False, "returned"),
    ({"error": "x", "error_type": "query_failed", "outcome": "failed"}, False, "failed"),
    # Not typed by a read: not a "not found".
    ({"outcome": "not_found"}, False, "returned"),
    # The record's own flag: the plugin reported the call as failed.
    ({"outcome": "not_found", "reads_only": True}, True, "failed"),
    ({"error": "HTTP 500"}, True, "failed"),
])
def test_one_rule_reads_the_record(app, value, reported, outcome):
    assert app.outcomes.call_outcome(value, reported_failure=reported) == outcome


@pytest.mark.parametrize("status", [404, 410])
def test_the_saved_reads_are_answers_in_the_record_every_route_reads(app, monkeypatch, status):
    budget = agent_calls(app, monkeypatch, [Reply(status), Reply(status)])
    invocations = budget.invocations()
    assert [inv.success for inv in invocations] == [True, True]
    assert [inv.error_message for inv in invocations] == [None, None]
    for inv in invocations:
        assert inv.result["outcome"] == "not_found" and inv.result["status_code"] == status
        assert inv.result["method"] == "GET" and "error" not in inv.result
    cited = records(app, budget)
    assert [(c["function_name"], c["success"], c["error_message"]) for c in cited] == [
        (OPERATION, True, None), (OPERATION, True, None),
    ]
    assert all(c["function_result"]["outcome"] == "not_found" for c in cited), "the answer is kept"
    # A saved workflow's task fails when any of its tool calls failed; these did not.
    assert app.workflow_validation.failed_workflow_tool_citation_count(cited) == 0


def test_the_saved_records_are_what_a_failed_call_still_makes(app, monkeypatch):
    """The control: the saved records are the shape of a call reported failed. A 404 made that
    shape before this change; a 500 still does, and a workflow counts it."""
    budget = agent_calls(app, monkeypatch, [Reply(500), Reply(500)])
    cited = records(app, budget)
    assert [
        {key: c[key] for key in ("function_name", "plugin_name", "success", "error_message")} for c in cited
    ] == SAVED_CASE["saved_records"]
    assert [c["function_result"] for c in cited] == [None, None]
    assert app.workflow_validation.failed_workflow_tool_citation_count(cited) == 2


@pytest.mark.parametrize("method", ["post", "delete"])
def test_a_write_answered_not_found_is_still_a_failed_call(app, monkeypatch, method):
    budget = agent_calls(app, monkeypatch, [Reply(404)], method=method)
    [inv] = budget.invocations()
    assert inv.success is False and inv.result["error_type"] == "http_status"
    assert app.outcomes.call_outcome(inv.result, reported_failure=True) == "failed"


# --- the agent step ----------------------------------------------------------------------

def test_the_agent_step_tells_the_answer_what_the_service_replied(app, monkeypatch):
    budget = agent_calls(app, monkeypatch, [Reply(404), Reply(404)])
    context = SimpleNamespace()
    observation = app.adapters._agent_calls_observation(
        context, app.adapters._agent_call_records(budget.invocations(), set(), budget.root_id),
    )
    assert observation == {"code": "action_call_outcomes", "call_count": 2, "calls": [
        {"position": position, "outcome": "not_found", "function": OPERATION, "status_code": 404, "method": "GET",
         "arguments": arguments}
        for position, arguments in enumerate(SAVED_CASE["calls"], start=1)
    ]}
    [note] = app.adapters._action_call_notes("Reports reader", observation)
    assert note.count("the service answered that what was asked for was not found (HTTP 404)") == 2
    assert "could not complete" not in note and "failed" not in note
    assert "No matches found" not in json.dumps(observation) + note, "the reply's words are not read or kept"
    # Recorded in the turn's ledger as the server's observation, one per call.
    entries = context.turn_ledger.entries()
    assert [(e["author"], e["kind"], e["code"]) for e in entries] == [
        ("server", "observation", "action_call_not_found"),
    ] * 2


def test_a_failed_agent_call_is_stated_with_its_status_and_a_corrected_one_is_not(app, monkeypatch):
    budget = agent_calls(app, monkeypatch, [Reply(500), Reply(404)])
    observation = app.adapters._agent_calls_observation(
        SimpleNamespace(), app.adapters._agent_call_records(budget.invocations(), set(), budget.root_id),
    )
    assert [(c["outcome"], c["status_code"]) for c in observation["calls"]] == [("failed", 500), ("not_found", 404)]
    [note] = app.adapters._action_call_notes("Reports reader", observation)
    assert "the call failed (HTTP 500)" in note
    # The same call made again, and answered: the failure is made good and not stated.
    budget = agent_calls(app, monkeypatch, [Reply(500)])
    retried = budget.invocations()
    budget_two = agent_calls(app, monkeypatch, [Reply(200, '{"results": []}')])
    invocations = retried + budget_two.invocations()
    observation = app.adapters._agent_calls_observation(
        SimpleNamespace(), app.adapters._agent_call_records(invocations, set(), None),
    )
    assert observation["calls"][0].get("corrected") is True
    assert app.adapters._action_call_notes("Reports reader", observation) == [
        'Recorded by the server for action "Reports reader": of 2 calls, these returned no data.\n'
    ]


def test_an_agent_step_whose_calls_all_answered_has_no_observation(app, monkeypatch):
    budget = agent_calls(app, monkeypatch, [Reply(200, '{"results": [{"count": 3}]}')])
    assert app.adapters._agent_calls_observation(
        SimpleNamespace(), app.adapters._agent_call_records(budget.invocations(), set(), budget.root_id),
    ) is None


def test_the_saved_agent_step_completes_with_the_note_beside_the_agents_reply(app, monkeypatch):
    """The saved plan's agent step through the real adapter, the agent being a stand-in that
    makes the two saved calls through the real plugin."""
    queue = [Reply(404), Reply(404)]
    monkeypatch.setattr(app.openapi, "guarded_request", lambda *args, **kwargs: queue.pop(0))
    monkeypatch.setattr(app.logger, "get_current_user_id", lambda: "owner")
    plugin = app.openapi.OpenApiPlugin(base_url="https://reports.example.test", openapi_spec_content=SPECIFICATION)

    async def invoke_scoped_agent(agent_cfg, task, *, identity, budget, **kwargs):
        frame = app.AgentExecutionFrame(identity=identity, caller={}, budget=budget)
        with app.agent_execution(frame):
            for arguments in SAVED_CASE["calls"]:
                getattr(plugin, OPERATION)(**arguments)
        return {"response": "## Results for product code ZZZ0\nNo reports were returned.", "citations": []}

    class Capture:
        def __call__(self, *args, **kwargs):
            return None

    agent = {"id": "agent1", "name": "reports_reader", "display_name": "Reports reader",
             "catalog_key": "global:global:agent1"}
    module = _module
    stubs = {
        **SERIALIZER,
        "functions_agent_scope": module("functions_agent_scope", is_selected_agent_scope_enabled=lambda *a: True),
        "functions_agent_delegation": module("functions_agent_delegation", agent_reference=lambda cfg, user_id: {
            "scope_type": "global", "scope_id": "global", "id": cfg["id"]}),
        "agent_delegation_runtime": module(
            "agent_delegation_runtime", invoke_scoped_agent=invoke_scoped_agent, delegation_citations=lambda budget: [],
        ),
    }
    context = app.executor.RunContext(
        run_id="run-1", attempt_index=1, user_id="owner", conversation_id="conversation-1",
        user_message="Find device adverse event reports for product code ZZZ0 and summarize the trend.",
        agent_catalog=[agent], user_enable_agents=True,
        agent_execution_identity=app.ExecutionIdentity(user_id="owner", conversation_id="conversation-1"),
        delegation_budget=app.DelegationBudget(),
        capture_external_source_configuration=lambda *a, **k: None, external_source_preflight=lambda **k: None,
    )
    step = deepcopy(SAVED_CASE["plan"][0])
    with patch.dict(sys.modules, stubs), patch.object(
        app.adapters, "_external_invocation_capture", lambda *args, **kwargs: Capture(),
    ):
        result = app.adapters.run_agent_invoke(
            step, context, settings={"enable_semantic_kernel": True}, user_id="owner",
            emit=None, cancel_requested=lambda: False,
        )
    assert result["status"] == "completed", result
    assert [(c["outcome"], c["status_code"]) for c in result["observation"]["calls"]] == [("not_found", 404)] * 2
    replied, stated = result["notes"][:2]
    assert replied.startswith('Agent "Reports reader" replied:')
    assert stated.startswith('Recorded by the server for agent "Reports reader": of 2 calls')
    assert stated.count("was not found (HTTP 404)") == 2
    cited = [c for c in result["citations"] if c.get("function_name") == OPERATION]
    assert [(c["success"], c["error_message"]) for c in cited] == [(True, None), (True, None)]
    assert "could not complete" not in json.dumps(result)
    # What the agent's calls covered, one record of each (from 1.0.405).
    covered = result["request_coverage"]
    assert (covered["outcome"], covered["request_count"]) == ("not_found", 2)
    assert [record["function"] for record in covered["requests"]] == [OPERATION] * 2
    # The executor keeps the observation on the step's record.
    assert result["observation"]["code"] in app.executor._recorded_observation_codes()


# --- the action step and the operation journal --------------------------------------------

def test_the_action_step_reads_the_same_typed_result(app):
    found_nothing = app.outcomes.not_found_result("x", status_code=404, method="GET")
    assert app.actions._function_result_outcome(found_nothing) == "not_found"
    # Microsoft 365 keeps its closed code, read for its own actions only.
    assert app.actions._function_result_outcome({"error": "not_found"}, "read_mail_message", {"type": "msgraph"}) == "not_found"
    # Another plugin's untyped result is its data: nothing reads its shape (from 1.0.329).
    assert app.actions._function_result_outcome({"error": "not_found"}, "read_mail_message") == "returned"


def test_a_read_answered_not_found_is_read_again_on_a_retry(app):
    """The operation journal saves a call's answer to replay it; a read that found nothing did
    nothing, so it is not saved and a retry asks again, as a 404 error was before."""
    import functions_orchestration_operations as operations

    assert operations._service_refused(app.outcomes.not_found_result("x", status_code=404, method="GET")) is True
    assert operations._service_refused({"results": []}) is False


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
