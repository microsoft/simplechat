#!/usr/bin/env python3
# test_orchestration_action_not_found_result.py
"""
Functional test for an action call a service answers with an HTTP status.
Version: 1.0.405
Implemented in: 1.0.249

This test ensures that a read answered "not found" (HTTP 404 or 410) is the result of an
action step and not a broken action, that a write answered so fails its step and what depends
on it does not run (the whole rule for a write that was not done is tested in
test_orchestration_action_failed_write.py, from 1.0.259), that any other status fails the step with the status in its
observation, and that a step of an OpenAPI action that can only read is tried again without
confirmation. The plan and step rows are a saved run 25 turn (OAGT-05), scrubbed: its one GET
was answered HTTP 404, the step failed, the answer step was skipped and nothing followed.

The real OpenAPI plugin, action loop, adapter, executor, result retention, composition and
recovery run. Only the HTTP call and the two models' replies are stand-ins.
"""

import asyncio
import importlib
import json
import os
import sys
from contextlib import nullcontext
from copy import deepcopy
from types import ModuleType, SimpleNamespace

import pytest
from semantic_kernel.connectors.ai.open_ai import AzureChatCompletion
from semantic_kernel.contents import AuthorRole, ChatMessageContent, FunctionCallContent

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_external_sources import ExternalSourceWorld  # noqa: E402
from test_orchestration_harness_routes import modules  # noqa: E402,F401 (fixture)
from test_support.claim_check_stand_in import reply_to_completion  # noqa: E402
from test_support.workflow_step_preparers import workflow_step_preparers  # noqa: E402

CASE_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "test_support", "orchestration_action_not_found_case.json",
)
# The saved run 27 task whose two reads the service answered 404 (from 1.0.405).
with open(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "fixtures", "orchestration_run27_absence_cases.json",
), encoding="utf-8") as _cases:
    ABSENCE_CASES = json.load(_cases)
SEARCH = 'product_code:"ZZZ0"'
PRIVATE_BODY = "PRIVATE SERVICE REPLY TEXT"


def saved_case():
    with open(CASE_PATH, encoding="utf-8") as handle:
        return json.load(handle)


class Reply:
    """One HTTP reply, as ``guarded_request`` returns it."""

    def __init__(self, status, body=PRIVATE_BODY):
        self.status_code, self.text = status, body
        self.content = body.encode("utf-8")
        self.url, self.headers = "https://reports.example.test/reports.json", {}

    def json(self):
        return json.loads(self.text)


@pytest.fixture
def turn(modules, monkeypatch):  # noqa: F811
    case = saved_case()
    actions = importlib.import_module("functions_orchestration_actions")
    contexts = importlib.import_module("agent_execution_context")
    openapi = importlib.import_module("semantic_kernel_plugins.openapi_plugin")
    factory = importlib.import_module("semantic_kernel_plugins.openapi_plugin_factory")
    invocation_logger = importlib.import_module("semantic_kernel_plugins.plugin_invocation_logger")
    adapters = importlib.import_module("functions_orchestration_adapters")
    composition = importlib.import_module("functions_orchestration_composition")
    executor = importlib.import_module("functions_orchestration_executor")
    schema = importlib.import_module("functions_orchestration_schema")
    capabilities = importlib.import_module("functions_model_capabilities")
    monkeypatch.setattr(invocation_logger, "get_current_user_id", lambda: "owner")
    monkeypatch.setattr(asyncio, "run", modules.execution_loop.run_until_complete)

    state = SimpleNamespace(
        case=case, replies=[], requests=[], compose_calls=[], manifest=None, calls=1, operations=["countReports"],
        arguments=None, create_plugin=factory.OpenApiPluginFactory.create_from_config, in_kwargs=True,
        specification=deepcopy(case["specification"]),
    )

    def request(method, url, **kwargs):
        state.requests.append((method, url, kwargs.get("params")))
        return state.replies.pop(0)

    monkeypatch.setattr(openapi, "guarded_request", request)

    class Loader:
        def __init__(self, kernel):
            self.kernel, self.plugin_instances = kernel, []

        def load_plugin_from_manifest(self, manifest, user_id):
            plugin = state.create_plugin(manifest)
            self.plugin_instances.append(plugin)
            self.kernel.add_plugin(plugin.get_kernel_plugin("reports"))
            return True

    for name, values in {
        "semantic_kernel_loader": {
            "get_max_auto_invoke_attempts": lambda settings: 5,
            "prepare_action_plugin_manifest": lambda manifest, settings: deepcopy(manifest),
        },
        "semantic_kernel_plugins.logged_plugin_loader": {"create_logged_plugin_loader": Loader},
    }.items():
        stub = ModuleType(name)
        stub.__dict__.update(values)
        monkeypatch.setitem(sys.modules, name, stub)

    service = AzureChatCompletion(
        service_id="orchestration-action", deployment_name="test-model",
        endpoint="https://model.example.test", api_key="not-a-real-key", api_version="2024-10-21",
    )
    monkeypatch.setattr(actions, "_build_action_model", lambda *args, **kwargs: service)

    async def action_reply(self, history, settings):
        made = sum(
            isinstance(item, FunctionCallContent) for message in history.messages for item in message.items
        )
        if made < state.calls:
            return [ChatMessageContent(role=AuthorRole.ASSISTANT, items=[FunctionCallContent(
                id=f"call-{made}", name=f"reports-{state.operations[made % len(state.operations)]}",
                arguments=json.dumps((lambda given: {"kwargs": given} if state.in_kwargs else given)(
                    state.arguments[made] if state.arguments else {"search": SEARCH, "count": "year"}
                )),
            )])]
        return [ChatMessageContent(role=AuthorRole.ASSISTANT, content="The lookup is finished.")]

    monkeypatch.setattr(AzureChatCompletion, "_inner_get_chat_message_contents", action_reply)

    class AnswerModel:
        model_metadata = capabilities.ModelTokenBudget(
            model_id="offline-composition", provider="openai", context_window=131072,
            input_limit=98304, output_limit=2048, output_accounting="total_generation",
        )
        provider, output_tokens = "openai", 512

        def __call__(self, messages, **kwargs):
            checked = reply_to_completion({**kwargs, "messages": messages})
            if checked is not None:
                return checked
            state.compose_calls.append(deepcopy(messages))
            return "No reports were found for that product code."

    with ExternalSourceWorld("action_invoke") as world:
        record = world.services.records[("actions", "group")][("group-a", "action-1")]
        record.update(endpoint="https://reports.example.test", auth={"type": "none"}, additionalFields={
            "openapi_source_type": "content", "openapi_spec_content": state.specification,
        })

        def run():
            plan = deepcopy(case["plan"])
            plan["steps"][0]["arguments"]["action_ref"] = world.action_selector
            plan.update(run_id="run-1", plan_id="plan-1", turn_id="turn-1")
            catalog = world.catalog("owner", settings=world.settings)
            plan = schema.normalize_plan(
                plan, "conversation-1", "owner", settings=world.settings, contract_version=2,
                available_capability_ids=["action_invoke", "compose"],
                actions=catalog,
                workflow_step_preparers=workflow_step_preparers(),
            )
            contracts = importlib.import_module("functions_orchestration_result_contracts")
            registry = importlib.import_module("functions_orchestration_registry")
            for step in plan["steps"]:
                world.fixture.add_producer(contracts.ProducerIdentity(
                    "owner", "conversation-1", "run-1", 1, step["step_id"], step["capability_id"],
                    registry.get_capability(step["capability_id"])["result_contract_version"],
                ))
            world.fixture.runs["run-1"]["plan"] = deepcopy(plan)
            provider = world.provider()
            context = executor.RunContext(
                run_id="run-1", plan_id="plan-1", conversation_id="conversation-1", user_id="owner",
                user_message="Is the reporting trend for ZZZ0 rising?", plan_contract_version=2,
                result_service=world.service(provider), action_catalog=catalog,
                result_guard_token_for_step=lambda step_id: "owned-execution-token",
                invoke_prompt=AnswerModel(),
            )
            context.agent_execution_identity = contexts.ExecutionIdentity(
                "owner", "conversation-1", bridge=lambda reference: nullcontext(), roles=world.roles,
            )
            context.delegation_budget = contexts.DelegationBudget()
            context.external_source_admission = lambda **kwargs: provider.admit_gather_result(
                **kwargs, selector=world.action_selector,
            )
            context.external_source_preflight = provider.preflight_gather_invocation
            context.capture_external_source_configuration = world.admit_configuration
            context.external_source_authorizer = provider.authorize
            context.user_roles = list(world.roles)
            monkeypatch.setattr(
                importlib.import_module("functions_settings"), "get_settings", lambda: deepcopy(world.settings),
            )
            result = executor.execute_plan(
                plan, context, settings=deepcopy(world.settings), user_id="owner",
                get_adapter=lambda capability: (
                    adapters.run_action_invoke if capability == "action_invoke" else composition.adapter_compose
                ),
            )
            return SimpleNamespace(result=result, rows=result["steps"], context=context, plan=plan)

        state.run = run
        yield state


def recovery_of(run):
    """The server's recovery and what it does next, for an attempt saved with these rows."""
    recovery = importlib.import_module("functions_orchestration_recovery")
    progress = importlib.import_module("functions_orchestration_progress")
    record = {
        "id": "run-1", "run_id": "run-1", "conversation_id": "conversation-1", "status": "failed",
        "outcome": "failed", "attempt_index": 1, "started_at": "2026-12-15T17:00:00Z",
        "checkpoint_version": recovery.CHECKPOINT_VERSION, "execution_binding": {"version": 1},
        "plan": run.plan, "execution_steps": run.rows, "failure": run.rows[0]["failure"],
    }
    offered = recovery.recovery_projection(record)
    return offered, progress.automatic_continuation(record, offered, {
        "enable_chat_orchestration_reactive_loop": True, "enable_chat_orchestration_plan_revision": True,
    })


@pytest.mark.parametrize("status", [404, 410])
def test_a_service_that_found_nothing_completes_the_step_and_the_answer_is_told(turn, status):
    turn.replies = [Reply(status)]
    run = turn.run()
    read, answer = run.rows
    assert read["status"] == "completed", read
    assert read["observation"] == {
        "code": "action_call_outcomes", "call_count": 1, "calls": [{
            # Typed by the plugin as a result, not an error (from 1.0.316), so it has no error type.
            "position": 1, "outcome": "not_found", "function": "countReports",
            "status_code": status, "method": "GET", "arguments": {"search": SEARCH, "count": "year"},
        }],
    }
    assert answer["status"] == "completed", answer
    assert "No reports were found" in run.result["message"]
    given = turn.compose_calls[0][-1]["content"]
    assert f"the service answered that what was asked for was not found (HTTP {status})" in given
    assert "ZZZ0" in given
    # The saved turn, on the code before: the step failed and the answer step was skipped.
    assert [row["status"] for row in turn.case["saved_steps"]] == ["failed", "skipped"]


@pytest.mark.parametrize("status", [400, 429, 500, 503])
def test_any_other_status_fails_the_step_and_the_attempt_is_followed_without_confirmation(turn, status):
    turn.replies = [Reply(status)]
    run = turn.run()
    read, answer = run.rows
    assert read["status"] == "failed" and read["failure"]["code"] == "action_results_missing"
    assert answer["status"] == "skipped" and not turn.compose_calls
    call = read["observation"]["calls"][0]
    assert (call["outcome"], call["status_code"], call["method"]) == ("failed", status, "GET")
    assert PRIVATE_BODY not in json.dumps(read)
    assert read["action_read_only"] is True and read["effects_uncertain"] is False
    offered, (decision, reason) = recovery_of(run)
    assert offered["requires_confirmation"] is False
    assert reason is None and decision["kind"] in ("retry", "revise_plan")


@pytest.mark.parametrize("status", [404, 410])
@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
def test_a_write_whose_target_was_not_found_fails_and_what_depends_on_it_does_not_run(turn, method, status):
    paths = turn.specification["paths"]["/reports.json"]
    paths[method] = paths.pop("get")
    turn.replies = [Reply(status)]
    run = turn.run()
    write, answer = run.rows
    assert write["status"] == "failed" and write["failure"]["code"] == "action_write_not_done"
    call = write["observation"]["calls"][0]
    assert (call["outcome"], call["error_type"], call["status_code"], call["method"]) == (
        "failed", "http_status", status, method.upper(),
    )
    assert answer["status"] == "skipped" and not turn.compose_calls
    assert "action_read_only" not in write and write["effects_uncertain"] is True


def test_a_read_that_found_nothing_does_not_make_up_for_a_write_that_was_not_done(turn):
    turn.specification["paths"]["/reports.json"]["delete"] = {"operationId": "deleteReport", "responses": {}}
    turn.calls, turn.operations = 2, ["countReports", "deleteReport"]
    turn.replies = [Reply(404), Reply(404)]
    run = turn.run()
    assert [row["status"] for row in run.rows] == ["failed", "skipped"]
    assert [(call["method"], call["outcome"]) for call in run.rows[0]["observation"]["calls"]] == [
        ("GET", "not_found"), ("DELETE", "failed"),
    ]


def test_an_action_that_can_act_still_waits_for_confirmation(turn):
    turn.specification["paths"]["/reports.json"]["post"] = {"operationId": "createReport", "responses": {}}
    turn.replies = [Reply(500)]
    run = turn.run()
    read = run.rows[0]
    assert read["status"] == "failed" and "action_read_only" not in read and read["effects_uncertain"] is True
    offered, (decision, reason) = recovery_of(run)
    assert offered["requires_confirmation"] is True and decision is None and reason == "confirmation_required"


def test_a_failed_call_beside_one_that_found_nothing_is_stated_with_it(turn):
    turn.calls, turn.arguments = 2, [{"search": SEARCH, "count": "month"}, {"search": SEARCH, "count": "year"}]
    turn.replies = [Reply(500), Reply(404)]
    run = turn.run()
    assert run.rows[0]["status"] == "completed"
    assert [(call["position"], call["outcome"]) for call in run.rows[0]["observation"]["calls"]] == [
        (1, "failed"), (2, "not_found"),
    ]
    assert "the call failed (HTTP 500)" in turn.compose_calls[0][-1]["content"]


def test_a_failed_call_is_made_good_when_the_same_request_is_answered_with_not_found(turn):
    """One rule on every route (from 1.0.405): the service answered the request that had failed."""
    turn.calls, turn.replies = 2, [Reply(500), Reply(404)]
    run = turn.run()
    assert run.rows[0]["status"] == "completed"
    failed, answered = run.rows[0]["request_coverage"]["requests"]
    assert (failed["outcome"], failed["corrected"], answered["outcome"]) == ("failed", True, "not_found")
    note = importlib.import_module("functions_answer_delivery").answer_coverage_note(run.plan, run.rows)
    assert "Searched: nothing returned." in note and "Not checked" not in note


def test_a_failed_read_beside_returned_data_completes_the_step_and_is_stated(turn):
    turn.calls, turn.arguments = 2, [{"search": SEARCH, "count": "month"}, {"search": SEARCH, "count": "year"}]
    turn.case["plan"]["steps"][0]["arguments"]["visuals"] = []
    turn.replies = [Reply(500), Reply(200, '{"results": [{"year": 2025, "count": 3}]}')]
    run = turn.run()
    assert run.rows[0]["status"] == "completed"
    # From 1.0.259 the answer is told; before, only a call that found nothing was stated.
    assert [(call["position"], call["outcome"]) for call in run.rows[0]["observation"]["calls"]] == [
        (1, "failed"), (2, "returned"),
    ]
    assert "the call failed (HTTP 500)" in turn.compose_calls[0][-1]["content"]


def test_wf07_an_actions_two_empty_reads_reach_the_reply(turn):
    turn.calls, turn.replies = 2, [Reply(404), Reply(404)]
    turn.arguments = [call["arguments"] for call in ABSENCE_CASES["queried_nothing"]["calls"]]
    run = turn.run()
    gathered = next(row for row in run.rows if row["capability_id"] == "action_invoke")
    assert gathered["status"] == "completed", gathered
    coverage = gathered["request_coverage"]
    assert (coverage["outcome"], coverage["request_count"]) == ("not_found", 2)
    note = importlib.import_module("functions_answer_delivery").answer_coverage_note(run.plan, run.rows)
    assert note.count("Searched: nothing returned.") == 2 and "20261215" in note
    # Kept with the result, so a later turn's answer reads the same; never sent to the browser.
    task = run.context.task_results[gathered["step_id"]]
    value = run.context.result_service.open_result(task.output("prepared")).read_value()
    assert value["request_coverage"] == coverage
    runs = importlib.import_module("functions_orchestration_runs")
    assert "request_coverage" not in runs.public_step_record(gathered)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
