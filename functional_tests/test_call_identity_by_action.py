#!/usr/bin/env python3
# test_call_identity_by_action.py
"""
Functional test for which action a call went to, in the rule that says a failed call was corrected.
Version: 1.0.419
Implemented in: 1.0.414

This test ensures that a failed call is made good only by a call of the same action, on the action
step, the agent step and a saved workflow's task. The calls are made by the real plugins, registered
as the application registers a person's actions, and the workflow task runs in the real runner.
"""

import asyncio
import importlib
import json
import os
import sys
from types import ModuleType, SimpleNamespace

import pytest
from semantic_kernel import Kernel
from semantic_kernel.exceptions import KernelInvokeException
from semantic_kernel.functions import KernelArguments

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_plugin_error_result_one_rule import app  # noqa: E402
from test_support.mcp_tickets import CLOSED, UNCHECKED, connected  # noqa: E402
from test_workflow_runtime_integration import integration, runtime, runtime_worker  # noqa: E402


# The fixtures, which tests take by name.
__all__ = ["app", "calls", "connected", "integration"]

LABELS = iter(range(1, 10_000))
SPECIFICATION = {
    "openapi": "3.0.0", "info": {"title": "Tickets", "version": "1"}, "paths": {"/ticket": {"patch": {
        "operationId": "patchTicket", "responses": {},
        "parameters": [{"name": "state", "in": "query", "schema": {"type": "string"}}],
    }}},
}
REFUSED = {
    "error": True, "outcome": "failed", "error_type": "http_status", "status_code": 400, "method": "PATCH",
}


def api(name):
    return {
        "name": name, "type": "openapi", "endpoint": f"https://{name}.example.test", "auth": {"type": "none"},
        "additionalFields": {"openapi_source_type": "content", "openapi_spec_content": SPECIFICATION},
    }


def delegation(name):
    return {
        "name": name, "type": "agent", "endpoint": "internal://agent", "auth": {"type": "user"},
        "additionalFields": {"target_agent": {"id": f"agent-{name}", "scope_type": "personal", "scope_id": "owner"}},
    }


@pytest.fixture
def calls(app, monkeypatch, connected):  # noqa: F811
    """Make calls as an agent's kernel does, and read them as each of the three routes does."""
    contracts = importlib.import_module("action_runtime_contracts")
    manifests = importlib.import_module("functions_action_manifest")
    delegations = importlib.import_module("agent_delegation_runtime")
    openapi = importlib.import_module("semantic_kernel_plugins.openapi_plugin")
    factory = importlib.import_module("semantic_kernel_plugins.openapi_plugin_factory")
    agents = importlib.import_module("semantic_kernel_plugins.agent_plugin")
    state = SimpleNamespace(replies=[])
    monkeypatch.setattr(app.logger, "get_current_user_id", lambda: "owner")
    monkeypatch.setattr(openapi.OpenApiPlugin, "_call_api_operation", lambda *args, **kwargs: state.replies.pop(0))

    def resolve(action_id, *, caller_agent, user_id):
        return caller_agent, {"id": action_id}, {
            "id": f"agent-{action_id}", "name": action_id, "display_name": "Reviewer", "user_id": "owner",
            "scope_type": "personal", "scope_id": "owner",
        }

    async def execute(target, task, context, frame):
        reply = state.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return {"response": reply, "citations": []}

    monkeypatch.setattr(delegations, "resolve_delegation_call", resolve)
    monkeypatch.setattr(delegations, "execute_target", execute)
    create = {
        "mcp": app.McpPlugin, "agent": agents.AgentPlugin,
        "openapi": factory.OpenApiPluginFactory.create_from_config,
    }

    def make(actions, *made, replies=()):
        """``made`` holds each call as its action's position, function and arguments."""
        state.replies[:] = replies
        kernel, names = Kernel(), []
        for action in actions:
            stored = manifests.bind_action_origin({"id": action["name"], **action}, "personal", "owner")
            names.append(contracts.register_action_plugin(kernel, create[action["type"]](stored), stored))
        budget = app.DelegationBudget()
        frame = app.AgentExecutionFrame(
            identity=app.ExecutionIdentity(user_id="owner", conversation_id="conversation-1"),
            caller={"id": "parent", "name": "parent", "scope_type": "personal", "scope_id": "owner"}, budget=budget,
        )

        async def run():
            for position, function, arguments in made:
                try:
                    await kernel.invoke(
                        plugin_name=names[position], function_name=function, arguments=KernelArguments(**arguments),
                    )
                except KernelInvokeException:
                    pass  # The model is told the call failed, and goes on.

        with app.agent_execution(frame):
            asyncio.run(run())
        return budget.invocations(), budget.root_id

    return make


def agent_step(app, invocations, root_id):  # noqa: F811
    """How many failed calls an agent step is left with."""
    records = app.adapters._agent_call_records(invocations, set(), root_id)
    return sum(record["outcome"] == "failed" and not record.get("corrected") for record in records)


def workflow_task(integration, invocations, saved=lambda citation: citation):  # noqa: F811
    """A task whose agent made these calls, through the real runner: its status and the run's."""
    workflow, runner, services, _store, _clock, _requests = integration
    logger = importlib.import_module("semantic_kernel_plugins.plugin_invocation_logger")
    runner.update(
        sanitize_plugin_invocation_value=logger.sanitize_plugin_invocation_value,
        make_json_serializable=lambda value: json.loads(json.dumps(value, default=str)),
        # A label names what the call was about, so no two of them are the same.
        build_agent_citation_tool_label=lambda *args: f"Label {next(LABELS)}",
    )
    runner["_execute_workflow_dispatch"] = lambda *args, **kwargs: {
        "reply": "The work is done.",
        "agent_citations": [
            saved(citation) for citation in runner["_build_agent_citations_from_plugin_invocations"](invocations)
        ],
    }
    workflow["tasks"] = [{**workflow["tasks"][1], "id": "act", "name": "Act"}]
    services["definitions"].upsert_item(workflow)
    queued = runtime.queue_durable_workflow_run(workflow, actor_user_id="owner")
    runtime_worker.continue_durable_workflow_run(workflow, queued["run"]["id"])
    saved = services["runs"].read_item(item=queued["run"]["id"], partition_key="owner")
    return saved["task_results"][0]["status"], saved["status"]


DONE, NOT_DONE = ("succeeded", "completed"), ("failed", "failed")


@pytest.mark.parametrize("second, left, ended", [(1, 1, NOT_DONE), (0, 0, DONE)], ids=["another_agent", "same_agent"])
def test_a_failed_delegation_is_made_good_only_by_the_same_agent(app, calls, integration, second, left, ended):  # noqa: F811
    delegations = importlib.import_module("agent_delegation_runtime")
    invocations, root_id = calls(
        [delegation("review"), delegation("summary")],
        (0, "call_agent", {"task": "Review the plan."}), (second, "call_agent", {"task": "Summarize the notes."}),
        replies=[delegations.AgentDelegationError("The delegated agent returned no answer."), "The notes say so."],
    )
    assert [(call.success, call.parameters) for call in invocations] == [(False, {}), (True, {})]
    assert agent_step(app, invocations, root_id) == left
    assert workflow_task(integration, invocations) == ended


@pytest.mark.parametrize("second, state, left, ended", [
    (1, "closed", 1, NOT_DONE), (1, "open", 1, NOT_DONE), (0, "closed", 0, DONE),
], ids=["another_api", "another_api_same_arguments", "same_api"])
@pytest.mark.parametrize("function", ["patchTicket", "call_operation"])
def test_a_write_one_api_refused_is_not_made_good_by_another(  # noqa: F811
    app, calls, integration, function, second, state, left, ended,
):
    def arguments(value):
        given = {"kwargs": {"state": value}}
        return {**given, "operation_id": "patchTicket"} if function == "call_operation" else given

    invocations, root_id = calls(
        [api("tickets"), api("invoices")], (0, function, arguments("open")), (second, function, arguments(state)),
        replies=[dict(REFUSED), {"id": 7}],
    )
    assert [call.outcome for call in invocations] == ["failed", "returned"]
    assert len({call.plugin_name for call in invocations}) == 1, "one label for every action of a type"
    assert agent_step(app, invocations, root_id) == left
    assert workflow_task(integration, invocations) == ended


@pytest.mark.parametrize("named, code", [
    ("update_ticket", "tool_not_configured"), ("", "tool_name_required"), ("read-ticket", "tool_not_allowed"),
])
@pytest.mark.parametrize("second, ended", [(0, DONE), (1, NOT_DONE)], ids=["same_action", "another_action"])
def test_a_refused_tool_name_is_made_good_by_the_right_call_of_its_action(  # noqa: F811
    app, calls, integration, named, code, second, ended,
):
    allowed = {"allowed_tool_names": ["update-ticket"]} if code == "tool_not_allowed" else {}
    tickets = {**UNCHECKED, "additionalFields": {**UNCHECKED["additionalFields"], **allowed}}
    invocations, root_id = calls(
        [tickets, {**tickets, "name": "invoices"}],
        (0, "call_tool", {**CLOSED, "tool_name": named}), (second, "call_tool", CLOSED),
    )
    assert [call.outcome for call in invocations] == ["failed", "returned"]
    assert code in json.dumps(invocations[0].result), invocations[0].result
    assert agent_step(app, invocations, root_id) == second
    assert workflow_task(integration, invocations) == ended


@pytest.mark.parametrize("function, refusal, later", [
    ("call_agent", {}, {}),
    ("patchTicket", {"error_type": "http_status", "refused": True}, {"state": "closed"}),
    ("call_tool", {"error_type": "invalid_argument", "refused": True, "name_refused": True}, {"tool_name": "b"}),
])
def test_the_action_steps_record_says_which_action_it_called(app, function, refusal, later):  # noqa: F811
    """One step runs one action. Its record says which, so the shared rule reads the same fact."""
    def record(action, outcome, arguments, **facts):
        invocation = SimpleNamespace(
            function=SimpleNamespace(name=function, plugin_name=action), arguments=arguments,
            result=SimpleNamespace(value={}),
        )
        return {**app.actions._call_record(invocation, outcome, {"type": "openapi"}), **facts}

    for action, corrected in (("first", True), ("second", False)):
        records = [record("first", "failed", {}, **refusal), record(action, "returned", later)]
        app.actions._mark_corrected_calls(records)
        assert bool(records[0].get("corrected")) is corrected


def test_a_record_that_states_no_action_matches_only_another_that_states_none(app):  # noqa: F811
    """The application's own calls, and records saved before 1.0.414. The label is never read instead."""
    count = app.workflow_validation.failed_workflow_tool_citation_count

    def cited(success, label, plugin="TabularProcessingPlugin", **facts):
        return {
            "plugin_name": plugin, "function_name": "query", "tool_name": label, "success": success,
            "function_arguments": {"sheet": 1}, **facts,
        }

    assert count([cited(False, "One"), cited(True, "Two")]) == 0
    assert count([cited(False, "One"), cited(True, "One", plugin="OtherPlugin")]) == 1
    assert count([cited(False, "One"), cited(True, "One", action_key="a")]) == 1
    assert count([cited(False, "One", action_key="a"), cited(True, "One")]) == 1
    assert count([cited(False, "One", action_key="a"), cited(False, "One", action_key="b")]) == 2


def before_1_0_414(citation):
    """The citation as Development saved it: everything but the key."""
    return {name: value for name, value in citation.items() if name != "action_key"}


@pytest.mark.parametrize("second, ended", [(1, NOT_DONE), (0, DONE)], ids=["another_agent", "same_agent"])
def test_a_delegation_saved_before_the_key_is_told_apart_by_its_action(app, calls, integration, second, ended):  # noqa: F811
    """A run that resumes after the upgrade builds its task's result again from such records."""
    delegations = importlib.import_module("agent_delegation_runtime")
    results = importlib.import_module("functions_workflow_results")
    invocations, _root_id = calls(
        [delegation("review"), delegation("summary")],
        (0, "call_agent", {"task": "Review the plan."}), (second, "call_agent", {"task": "Summarize the notes."}),
        replies=[delegations.AgentDelegationError("The delegated agent returned no answer."), "The notes say so."],
    )
    assert workflow_task(integration, invocations, saved=before_1_0_414) == ended
    build = integration[1]["_build_agent_citations_from_plugin_invocations"]
    saved = [before_1_0_414(citation) for citation in build(invocations)]
    assert all("action_key" not in citation and citation["delegation"]["action_id"] for citation in saved)
    # The references kept with the result no longer hold the delegation, so they keep its key.
    kept = results._provenance_references(saved)
    assert len({reference["action_key"] for reference in kept}) == second + 1
    assert app.workflow_validation.failed_workflow_tool_citation_count(kept) == second


@pytest.mark.parametrize("second", [1, 0], ids=["another_agent", "same_agent"])
def test_a_delegation_in_a_reply_saved_before_the_key_keeps_its_failure(  # noqa: F811
    app, calls, integration, monkeypatch, second,
):
    """A chat task that failed before the upgrade is read again from its reply on each later pass.

    The reply's citations say neither which action was called nor which agent. The earlier rule told
    a failed delegation from one that returned by their labels, so it was never corrected.
    """
    delegations = importlib.import_module("agent_delegation_runtime")
    maps = ModuleType("functions_azure_maps")
    maps.refresh_azure_maps_citation_payload = lambda payload: payload
    monkeypatch.setitem(sys.modules, "functions_azure_maps", maps)
    artifacts = importlib.import_module("functions_message_artifacts")

    def in_a_saved_reply(citation):
        stored = before_1_0_414(artifacts.build_compact_agent_citation(citation))
        assert stored["function_name"] == "call_agent" and "delegation" not in stored
        return stored

    invocations, _root_id = calls(
        [delegation("review"), delegation("summary")],
        (0, "call_agent", {"task": "Review the plan."}), (second, "call_agent", {"task": "Summarize the notes."}),
        replies=[delegations.AgentDelegationError("The delegated agent returned no answer."), "The notes say so."],
    )
    assert workflow_task(integration, invocations, saved=in_a_saved_reply) == NOT_DONE


def test_two_apis_saved_before_the_key_are_not_told_apart(app, calls, integration):  # noqa: F811
    """The documented limit: such a record holds no fact that says which action was called."""
    invocations, _root_id = calls(
        [api("tickets"), api("invoices")],
        (0, "patchTicket", {"kwargs": {"state": "open"}}), (1, "patchTicket", {"kwargs": {"state": "closed"}}),
        replies=[dict(REFUSED), {"id": 7}],
    )
    assert workflow_task(integration, invocations, saved=before_1_0_414) == DONE


def test_the_key_stays_with_the_call_and_names_nothing(app, calls, monkeypatch):  # noqa: F811
    results = importlib.import_module("functions_workflow_results")
    maps = ModuleType("functions_azure_maps")
    maps.refresh_azure_maps_citation_payload = lambda payload: payload
    monkeypatch.setitem(sys.modules, "functions_azure_maps", maps)
    artifacts = importlib.import_module("functions_message_artifacts")
    mixed = importlib.import_module("functions_mixed_source_orchestration")
    given = {"kwargs": {"state": "open"}}
    invocations, _root_id = calls(
        [api("tickets"), api("invoices")], (0, "patchTicket", given), (1, "patchTicket", given), (0, "patchTicket", given),
        replies=[{"id": 1}, {"id": 2}, {"id": 3}],
    )
    first, second, again = (call.action_key for call in invocations)
    assert first == again != second and len(first) == 64
    assert "owner" not in first and "tickets" not in first
    citation = {"plugin_name": "OpenApiPlugin", "function_name": "patchTicket", "function_arguments": {}, "action_key": first}
    assert artifacts.build_compact_agent_citation(citation)["action_key"] == first
    assert results._provenance_references([citation])[0]["action_key"] == first
    # An action step redacts its citations before they are kept. The key is not a secret to redact.
    assert app.logger.sanitize_plugin_invocation_value(citation)["action_key"] == first
    kept = mixed.deduplicate_mixed_source_references([citation, dict(citation), {**citation, "action_key": second}])
    assert [item["action_key"] for item in kept] == [first, second]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
