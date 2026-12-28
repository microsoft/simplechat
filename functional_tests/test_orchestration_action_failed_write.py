#!/usr/bin/env python3
# test_orchestration_action_failed_write.py
"""
Functional test for an action step in which a change was not made.
Version: 1.0.259
Implemented in: 1.0.259

This test ensures that an action step completes only if no call that can write is left
failed: one case for each way a step's calls can end (every call returned, every call failed,
mixed reads, a failed read beside a write that was made, a read beside a write that failed, a
write whose answer was lost, a write refused for its arguments, a Microsoft 365 write refused
before it was sent). It checks the step's status, what its record and the reply say, that what
depends on it does not run, that nothing is repeated without confirmation, and that a retry
makes again only a write the service refused.

The defect was found by reading the code, not by a run, so no saved turn shows it. The plan is
the scrubbed one of test_orchestration_action_not_found_result.py. The real OpenAPI plugin,
action loop, adapter, executor and recovery run; the HTTP call and the models are stand-ins.
"""

import ast
import importlib
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402
from test_support.m365 import CosmosContainer  # noqa: E402
from test_orchestration_action_not_found_result import (  # noqa: E402,F401 (fixtures)
    Reply, modules, recovery_of, turn,
)

DATA = '{"results": [{"year": 2025, "count": 3}]}'
READ, DELETE, CREATE = "countReports", "deleteReport", "createReport"


def script(turn, *calls):  # noqa: F811
    """Plan the action model's calls: (function, arguments, reply) in order."""
    turn.specification["paths"]["/reports.json"].update({
        "delete": {"operationId": DELETE, "responses": {}}, "post": {"operationId": CREATE, "responses": {}},
    })
    turn.case["plan"]["steps"][0]["arguments"]["visuals"] = []
    turn.calls = len(calls)
    turn.operations = [function for function, _arguments, _reply in calls]
    turn.arguments = [arguments for _function, arguments, _reply in calls]
    turn.replies = [reply for _function, _arguments, reply in calls]
    return turn


def outcomes(row):
    return [(call["outcome"], call.get("can_write", False)) for call in row["observation"]["calls"]]


# Every call returned, and mixed reads ---------------------------------------------------


def test_a_step_whose_every_call_returned_completes_without_an_observation(turn):  # noqa: F811
    run = script(turn, (READ, {}, Reply(200, DATA)), (CREATE, {"name": "a"}, Reply(201, "{}"))).run()
    step, answer = run.rows
    assert step["status"] == "completed" and "observation" not in step
    assert answer["status"] == "completed"


@pytest.mark.parametrize("status", [500, 404])
def test_a_failed_read_beside_a_write_that_was_made_completes_and_is_stated(turn, status):  # noqa: F811
    run = script(turn, (READ, {}, Reply(status)), (CREATE, {"name": "a"}, Reply(201, "{}"))).run()
    step, answer = run.rows
    assert step["status"] == "completed" and answer["status"] == "completed"
    assert outcomes(step) == [("failed" if status == 500 else "not_found", False), ("returned", True)]
    given = turn.compose_calls[0][-1]["content"]
    assert f"(HTTP {status})" in given


# A change that was not made -------------------------------------------------------------


@pytest.mark.parametrize("status", [404, 409, 500, 503])
@pytest.mark.parametrize("read_first", [True, False])
def test_a_read_that_returned_does_not_make_up_for_a_write_that_failed(turn, status, read_first):  # noqa: F811
    calls = [(READ, {}, Reply(200, DATA)), (DELETE, {"id": "7"}, Reply(status))]
    run = script(turn, *(calls if read_first else reversed(calls))).run()
    step, answer = run.rows
    assert step["status"] == "failed" and step["failure"]["code"] == "action_write_not_done"
    # What depends on the step does not run as if the change had been made.
    assert answer["status"] == "skipped" and answer["failure"]["code"] == "dependency_unavailable"
    assert not turn.compose_calls
    write = next(call for call in step["observation"]["calls"] if call["outcome"] == "failed")
    assert (write["function"], write["status_code"], write["method"], write["can_write"], write["arguments"]) == (
        DELETE, status, "DELETE", True, {"id": "7"},
    )
    assert sorted(outcomes(step)) == [("failed", True), ("returned", False)]
    # The reply says it, which is all a later turn is given of this step.
    message = run.result["message"]
    assert f"did not complete a change it was asked to make (the service answered HTTP {status})" in message
    assert "Nothing else was changed." in message and "What 1 call read is not shown here." in message
    assert "admin" not in message and "PRIVATE" not in json.dumps([step, message])


def test_the_writes_that_were_made_are_listed_and_nothing_follows_by_itself(turn):  # noqa: F811
    run = script(
        turn, (READ, {}, Reply(200, DATA)), (CREATE, {"name": "a"}, Reply(201, "{}")),
        (DELETE, {"id": "7"}, Reply(404)),
    ).run()
    step = run.rows[0]
    assert step["status"] == "failed"
    made = [call for call in step["observation"]["calls"] if call["outcome"] == "returned" and call.get("can_write")]
    assert [(call["position"], call["function"], call["arguments"]) for call in made] == [(2, CREATE, {"name": "a"})]
    assert "1 other call that can make changes completed and was not undone." in run.result["message"]
    assert "Nothing else was changed" not in run.result["message"]
    assert step["effects_uncertain"] is True and "action_read_only" not in step
    offered, (decision, reason) = recovery_of(run)
    assert offered["requires_confirmation"] is True and offered["eligible"] is True
    assert decision is None and reason == "confirmation_required"


def test_a_write_whose_answer_was_lost_is_not_said_to_have_failed(turn):  # noqa: F811
    run = script(turn, (READ, {}, Reply(200, DATA)), (CREATE, {"name": "a"}, Reply(502))).run()
    step, answer = run.rows
    assert step["status"] == "failed" and step["failure"]["code"] == "operation_recovery_required"
    assert answer["status"] == "skipped"
    assert "may already have run" in run.result["message"]
    lost = step["observation"]["calls"][1]
    assert (lost["error_type"], lost["can_write"]) == ("outcome_unknown", True)
    offered, (decision, _reason) = recovery_of(run)
    assert offered["eligible"] is False and decision is None


def test_a_read_that_failed_and_then_returned_is_not_stated(turn):  # noqa: F811
    run = script(turn, (READ, {}, Reply(500)), (READ, {}, Reply(200, DATA))).run()
    assert run.rows[0]["status"] == "completed" and "observation" not in run.rows[0]


def test_a_step_stopped_by_a_call_that_raised_still_says_what_was_made(turn, monkeypatch):  # noqa: F811
    openapi = importlib.import_module("semantic_kernel_plugins.openapi_plugin")
    run_operation = openapi.OpenApiPlugin._call_api_operation

    def raising(self, operation_id, *args, **kwargs):
        if operation_id == DELETE:
            raise RuntimeError("PRIVATE SERVICE REPLY TEXT")
        return run_operation(self, operation_id, *args, **kwargs)

    monkeypatch.setattr(openapi.OpenApiPlugin, "_call_api_operation", raising)
    step = script(turn, (CREATE, {"name": "a"}, Reply(201, "{}")), (DELETE, {"id": "7"}, Reply(204, ""))).run().rows[0]
    assert step["status"] == "failed" and "PRIVATE" not in json.dumps(step)
    assert [(call["outcome"], call.get("error_type")) for call in step["observation"]["calls"]] == [
        ("returned", None), ("failed", "outcome_unknown"),
    ], "a write that gave no answer may have been carried out"


@pytest.mark.parametrize("status", [400, 422])
def test_a_refused_request_made_again_corrected_completes_the_step(turn, status):  # noqa: F811
    run = script(
        turn, (CREATE, {"name": ""}, Reply(status)), (CREATE, {"name": "a"}, Reply(201, "{}")),
    ).run()
    assert [row["status"] for row in run.rows] == ["completed", "completed"]
    assert "observation" not in run.rows[0]


def test_another_write_does_not_make_up_for_one_whose_target_was_missing(turn):  # noqa: F811
    run = script(turn, (DELETE, {"id": "7"}, Reply(404)), (DELETE, {"id": "8"}, Reply(204, ""))).run()
    assert run.rows[0]["status"] == "failed"
    assert [(call["arguments"], call["outcome"]) for call in run.rows[0]["observation"]["calls"]] == [
        ({"id": "7"}, "failed"), ({"id": "8"}, "returned"),
    ]


def test_the_same_write_made_again_and_done_completes_the_step(turn):  # noqa: F811
    run = script(turn, (DELETE, {"id": "7"}, Reply(429)), (DELETE, {"id": "7"}, Reply(204, ""))).run()
    assert run.rows[0]["status"] == "completed"


# The rule on typed records, for what the OpenAPI plugin does not return -------------------


def record(function, outcome="returned", *, can_write=False, **typed):
    return {"function": function, "outcome": outcome, "can_write": can_write, "arguments": {}, **typed}


def test_an_argument_refusal_never_corrected_is_a_write_not_done(turn):  # noqa: F811
    actions = importlib.import_module("functions_orchestration_actions")
    refused = record("send", "failed", can_write=True, error_type="invalid_argument", refused=True, arguments={"a": 1})
    assert actions._mark_corrected_calls([refused, record("read")]) == [refused]
    assert actions._mark_corrected_calls([refused, record("post", can_write=True)]) == [refused], "another function"
    assert actions._mark_corrected_calls([record("send", can_write=True), refused]) == [refused], "an earlier call"
    assert actions._mark_corrected_calls([refused, record("send", can_write=True)]) == []
    # A lost answer is never made good, and a failed read is not a write.
    lost = record("send", "failed", can_write=True, error_type="outcome_unknown")
    assert actions._mark_corrected_calls([lost, record("send", can_write=True)]) == [lost]
    assert actions._mark_corrected_calls([record("read", "failed", error_type="http_status")]) == []


@pytest.mark.parametrize("function, named", [("call_operation", "operation_id"), ("call_tool", "tool_name")])
def test_a_refused_write_through_a_generic_function_is_corrected_by_its_own_operation_only(turn, function, named):  # noqa: F811
    actions = importlib.import_module("functions_orchestration_actions")

    def call(operation, outcome="returned", **typed):
        arguments = {**({named: operation} if operation else {}), **typed.pop("given", {})}
        return record(function, outcome, arguments=arguments, **typed)

    def refused(operation="updateRow"):
        return call(operation, "failed", can_write=True, refused=True, error_type="http_status", status_code=400)

    # A read of something else, answered "not there" or with data, did not do the refused write.
    for later in (call("getRow", "not_found"), call("getRow"), call("createRow", can_write=True), call(None)):
        write = refused()
        assert actions._mark_corrected_calls([write, later]) == [write] and "corrected" not in write
    corrected = call("updateRow", can_write=True, given={"code": "A1"})
    assert actions._mark_corrected_calls([refused(), corrected]) == []
    # A call that does not say what it ran is made good by the same call alone.
    unnamed = refused(None)
    assert actions._mark_corrected_calls([unnamed, call(None, given={"code": "A1"})]) == [unnamed]
    assert actions._mark_corrected_calls([refused(None), call(None)]) == []


def test_what_a_call_ran_is_its_function_and_the_operation_it_names():
    called = importlib.import_module("functions_call_outcomes").called_operation
    assert called("updateRow", {"operation_id": "ignored"}) == ("updateRow", None)
    assert called("call_operation", {"operation_id": " updateRow "}) == ("call_operation", "updateRow")
    assert called("call_tool", {"tool_name": "update_row"}) == ("call_tool", "update_row")
    for arguments in ({}, {"operation_id": " "}, {"operation_id": 3}, None):
        assert called("call_operation", arguments) is None


def test_not_there_makes_good_only_the_same_request(turn):  # noqa: F811
    outcomes_of = importlib.import_module("functions_call_outcomes")
    failed = record("getRow", "failed", error_type="http_status", status_code=400, refused=True, arguments={"id": 1})
    assert outcomes_of.made_good([failed, record("getRow", "not_found", arguments={"id": 1})], 0)
    assert not outcomes_of.made_good([failed, record("getRow", "not_found", arguments={"id": 2})], 0)
    assert outcomes_of.made_good([failed, record("getRow", arguments={"id": 2})], 0), "a corrected request"


def test_microsoft_365_writes_follow_the_rule_and_approval_cards_stay_out_of_it(turn):  # noqa: F811
    actions = importlib.import_module("functions_orchestration_actions")
    m365 = importlib.import_module("functions_orchestration_m365")
    manifest = {"type": "msgraph"}

    def came_to(function, value):
        invocation = SimpleNamespace(
            function=SimpleNamespace(name=function), arguments={}, result=SimpleNamespace(value=value),
        )
        outcome = actions._function_result_outcome(value, function, manifest)
        return actions._call_record(invocation, outcome, manifest)

    read = came_to("get_my_events", {"value": []})
    refused = came_to("send_mail", {"error": "invalid_parameters", "message": "x"})
    assert actions._mark_corrected_calls([read, refused]) == [refused], "refused before anything was sent"
    assert actions._mark_corrected_calls([refused, came_to("send_mail", {"mail_send_status": "sent"})]) == []
    # A read that was throttled or found nothing stays data.
    assert actions._mark_corrected_calls([came_to("get_my_events", {"error": "throttled"})]) == []
    # A message or event waiting on its card came back without an error: it is not a failed call.
    for function, field, states in (
        ("send_mail", "mail_send_status", ("pending_review", "pending", "scheduled_pending", "scheduled")),
        ("create_calendar_invite", "calendar_invite_status", ("pending_review", "pending", "scheduled")),
    ):
        for state in states:
            held = came_to(function, {field: state})
            assert held["outcome"] == "returned" and actions._mark_corrected_calls([held]) == []
    # An approval asked for before the call stops the step under its own code, ahead of the rule.
    for code in ("m365_approval_required", "m365_approval_pending"):
        assert m365.result_refusal({"error": code}).orchestration_failure_code == "m365_approval_required"


def test_the_observation_keeps_the_writes_when_it_is_cut(turn):  # noqa: F811
    failures = importlib.import_module("functions_orchestration_failures")
    calls = [record("read")] * 15 + [record("create", can_write=True), record("remove", "failed", can_write=True)]
    observation = failures.action_calls_observation(calls)
    assert observation["call_count"] == 17 and observation["calls_not_all_listed"] is True
    assert len(observation["calls"]) == failures.ACTION_CALLS_MAX
    assert [call["position"] for call in observation["calls"] if call.get("can_write")] == [16, 17]
    assert "arguments" not in observation["calls"][0], "a read that returned is only named"


def test_the_failure_text_is_written_from_bounded_counts_only(turn):  # noqa: F811
    failures = importlib.import_module("functions_orchestration_failures")
    counts = {"writes_not_done": 2, "writes_returned": 3, "reads_returned": 0, "status_code": None}
    failure = failures.build_failure("action_write_not_done", action_calls=counts)
    assert failure["message"] == (
        "This step did not complete 2 changes it was asked to make, so steps that need it did not run. "
        "3 other calls that can make changes completed and were not undone."
    )
    assert failures.safe_failure(failure) == failure, "it is restated the same from a saved run"
    for bad in (None, {}, {**counts, "writes_not_done": 0}, {**counts, "writes_returned": "DROP"}, {"note": "x"}):
        plain = failures.build_failure("action_write_not_done", action_calls=bad)
        assert "action_calls" not in plain and plain["message"] == failures.FAILURE_MESSAGES["action_write_not_done"]
    assert "action_calls" not in failures.build_failure("step_failed", action_calls=counts)


# What a retry may make again -------------------------------------------------------------


@pytest.mark.parametrize("refusal, made_again", [
    ({"error": "HTTP 409", "error_type": "http_status", "status_code": 409, "method": "POST"}, True),
    ('{"error": "HTTP 404", "error_type": "http_status", "status_code": 404, "method": "DELETE"}', True),
    ({"error": "HTTP 500", "error_type": "http_status", "status_code": 500, "method": "POST"}, False),
    ({"error": "HTTP 409", "status_code": 409}, False),
])
def test_a_retry_makes_again_only_a_write_the_service_refused(modules, refusal, made_again):  # noqa: F811
    from semantic_kernel.functions import FunctionResult, kernel_function
    from semantic_kernel.functions.kernel_function_from_method import KernelFunctionFromMethod

    operations = importlib.import_module("functions_orchestration_operations")
    receipts, sent = CosmosContainer("run_id"), []

    def journal():
        return operations.OperationJournal(
            receipts, "root", "step", "owner", "conversation-1", fingerprint="f", authorize=lambda: None,
            sanitize=lambda value: value,
        )

    def call(current, name, result):
        @kernel_function(name=name)
        def operation():
            return None

        function = KernelFunctionFromMethod(operation, plugin_name="reports")
        invocation = SimpleNamespace(function=function, arguments={"id": "7"}, result=None)

        async def run(value):
            sent.append(name)
            value.result = FunctionResult(function=function.metadata, value=result)

        modules.execution_loop.run_until_complete(current.function_filter(invocation, run))
        return invocation.result.value

    first = journal()
    call(first, "create", {"id": "new"})
    assert call(first, "remove", refusal) == refusal
    again = journal()
    assert call(again, "create", {"id": "second"}) == {"id": "new"}, "a write that was made is never repeated"
    call(again, "remove", {"removed": True})
    assert sent == ["create", "remove", *(["remove"] if made_again else [])]
    with pytest.raises(operations.OperationRecoveryError):
        call(again, "something_else", {})


# What a plugin states of its functions ----------------------------------------------------


def test_every_plugin_names_functions_it_has_and_none_that_is_known_to_write():
    """A plugin's reads are its own functions; each function not named is taken as able to write."""
    writes = {
        "blob_storage_plugin.py": {"upload_file_to_container"},
        "rocksdb_plugin.py": {"put_value", "delete_value", "write_batch"},
        "queue_storage_plugin.py": {"send_message"}, "agent_plugin.py": {"call_agent"},
        "mcp_plugin.py": {"call_tool"}, "openapi_plugin.py": {"call_operation"},
        # These run a statement, and only read while the action allows no other kind.
        "sql_query_plugin.py": {"execute_query", "execute_scalar", "query_database"},
        "databricks_plugin.py": {"execute_sql_query"}, "snowflake_plugin.py": {"execute_sql_query"},
    }
    def kernel_functions(tree):
        return {
            node.name for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
                "kernel_function" in ast.dump(decorator) for decorator in node.decorator_list
            )
        }

    # The Azure Maps action's lookups are mixed in from their own module, and all of them only read.
    lookups = kernel_functions(ast.parse(
        (Path(APP_ROOT) / "functions_azure_maps_lookup_action.py").read_text(encoding="utf-8")
    ))
    assert "find_place" in lookups
    stated = {}
    for path in sorted((Path(APP_ROOT) / "semantic_kernel_plugins").glob("*_plugin.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        functions, reads = kernel_functions(tree), None
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and any(
                getattr(target, "id", None) == "READ_ONLY_FUNCTIONS" for target in node.targets
            ):
                reads = {
                    item.value for item in ast.walk(node.value)
                    if isinstance(item, ast.Constant) and isinstance(item.value, str)
                }
        if reads:
            stated[path.name] = reads
            inherited = {"get_map_summary", "show_map", "compare_map_layers"} | lookups if path.name.startswith("azure_maps") else set()
            assert reads <= functions | inherited, path.name
            assert not reads & writes.get(path.name, set()), path.name
            if path.name in writes:
                assert functions - reads == writes[path.name], path.name
    assert {"bitbucket_plugin.py", "log_analytics_plugin.py", "tableau_plugin.py", "openapi_plugin.py"} <= set(stated)


def test_an_openapi_call_is_known_by_the_operation_it_runs(turn):  # noqa: F811
    factory = importlib.import_module("semantic_kernel_plugins.openapi_plugin_factory")
    paths = {
        "/a": {"get": {"operationId": "getReport"}, "delete": {"operationId": "removeReport"}},
        "/b": {"post": {"responses": {}}},
    }
    plugin = factory.OpenApiPluginFactory.create_from_config({
        "name": "reports", "type": "openapi", "endpoint": "https://reports.example.test", "auth": {"type": "none"},
        "additionalFields": {
            "openapi_source_type": "content",
            "openapi_spec_content": {
                "openapi": "3.0.0", "info": {"title": "t", "version": "1"},
                "servers": [{"url": "https://reports.example.test"}], "paths": paths,
            },
        },
    })
    reads = plugin.call_only_reads
    assert reads("getReport") and reads("list_available_apis") and reads("get_available_operations")
    assert not reads("removeReport") and not reads("post__b") and not reads("unknown")
    assert reads("call_operation", {"operation_id": "getReport"})
    assert reads("call_operation", {"operation_id": "getAppReport"}), "the loose match the call itself uses"
    assert not reads("call_operation", {"operation_id": "removeReport"})
    assert not reads("call_operation", {"operation_id": "nothing_like_it"}) and not reads("call_operation")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
