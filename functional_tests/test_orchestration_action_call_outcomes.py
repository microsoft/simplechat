#!/usr/bin/env python3
# test_orchestration_action_call_outcomes.py
"""
Functional test for how an action step reads its calls and its action's definition.
Version: 1.0.329
Implemented in: 1.0.249

This test ensures that one rule says what a function call came to (returned, not found or
failed) from the result's typed parts and never from its words; that the step's observation
of those calls is bounded; and that an OpenAPI action is read-only only when every operation
of its stored specification is GET or HEAD.
"""

import json
import os
import sys

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from test_orchestration_dependency_runtime import runtime  # noqa: E402,F401 (fixture)


@pytest.mark.parametrize("value, outcome", [
    ({"rows": []}, "returned"), ("plain text", "returned"), (None, "returned"), ([1], "returned"),
    ({"success": True, "rows": []}, "returned"),
    # A read whose plugin typed its result "not found" (from 1.0.316: not_found_result).
    ({"outcome": "not_found", "reads_only": True, "status_code": 404, "method": "GET", "message": "x"}, "not_found"),
    ({"outcome": "not_found", "reads_only": True, "status_code": 410, "method": "HEAD", "message": "x"}, "not_found"),
    ({"outcome": "not_found", "reads_only": True, "message": "x"}, "not_found"),
    ('{"outcome": "not_found", "reads_only": true, "status_code": 404, "method": "GET"}', "not_found"),
    # The same from a write, or from a call that does not say it only read.
    ({"outcome": "not_found", "reads_only": True, "status_code": 404, "method": "POST"}, "failed"),
    ({"outcome": "not_found", "reads_only": True, "status_code": 404, "method": "DELETE"}, "failed"),
    ({"outcome": "not_found", "status_code": 404}, "failed"),
    ({"outcome": "not_found"}, "failed"),
    # Every error a plugin returns is typed a failed call (failed_result, from 1.0.329),
    # whatever its message says. The older "not found" spellings are failed calls too.
    ({"error": "HTTP 404", "error_type": "http_status", "status_code": 404, "method": "GET", "outcome": "failed"}, "failed"),
    ({"success": False, "error": "x", "error_type": "not_found", "reads_only": True, "outcome": "failed"}, "failed"),
    ({"error": "HTTP 500", "error_type": "http_status", "status_code": 500, "outcome": "failed"}, "failed"),
    ({"error": "HTTP 429", "error_type": "http_status", "status_code": 429, "outcome": "failed"}, "failed"),
    ({"error": "No matches found! Not found (404)", "outcome": "failed"}, "failed"),
    ({"success": False, "error": "x", "error_type": "invalid_argument", "outcome": "failed"}, "failed"),
    # A result no plugin typed is the service's own data, whatever its keys (from 1.0.329; before,
    # an ``error`` key or ``success: false`` in it made a call that returned a failed one).
    ({"error": "HTTP 404", "error_type": "http_status", "status_code": 404, "method": "GET"}, "returned"),
    ({"success": False, "error": "x", "error_type": "not_found"}, "returned"),
    ({"error": "No matches found! Not found (404)"}, "returned"),
    ({"success": False}, "returned"),
])
def test_one_rule_reads_what_a_call_came_to(runtime, value, outcome):  # noqa: F811
    import functions_orchestration_actions as actions

    assert actions._function_result_outcome(value) == outcome


def test_microsoft_365_says_by_function_which_calls_write(runtime):  # noqa: F811
    import functions_orchestration_actions as actions
    from functions_m365_operations import M365_WRITE_FUNCTIONS

    manifest = {"type": "msgraph"}
    for missing in ({"error": "not_found", "status_code": 404}, {"error": {"code": "not_found"}}):
        assert actions._function_result_outcome(missing, "read_mail_message", manifest) == "not_found"
        assert M365_WRITE_FUNCTIONS
        for function in M365_WRITE_FUNCTIONS:
            assert actions._function_result_outcome(missing, function, manifest) == "failed", function


def test_only_the_reads_of_a_plugin_state_that_they_only_read():
    """A typed "not found" (which states ``reads_only``) is built only where a plugin's read found
    nothing, never in a function that writes. From 1.0.316 it is built by ``not_found_result``."""
    import ast
    from pathlib import Path

    stated = {}
    for path in (Path(APP_ROOT) / "semantic_kernel_plugins").glob("*.py"):
        for function in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(function, ast.FunctionDef) and any(
                (isinstance(node, ast.keyword) and node.arg == "reads_only")
                or (isinstance(node, ast.Constant) and node.value == "reads_only")
                or (isinstance(node, ast.Call) and getattr(node.func, "id", None) == "not_found_result")
                for node in ast.walk(function)
            ):
                stated.setdefault(path.name, set()).add(function.name)
    assert stated == {
        "blob_storage_plugin.py": {"list_container_contents", "read_file_content"},
        "bitbucket_plugin.py": {"_invoke"}, "log_analytics_plugin.py": {"run_query"},
        # The plugin's one HTTP call; it builds one only for a GET or HEAD.
        "openapi_plugin.py": {"_call_api_operation"},
        # The plugin's one answer path; all four of its functions only read a catalog.
        "planetary_computer_plugin.py": {"_answer"},
    }


def test_the_observation_is_typed_and_bounded(runtime):  # noqa: F811
    import functions_orchestration_failures as failures
    from functions_orchestration_plan_successor import _finding_shown

    observe = failures.action_calls_observation
    assert observe([]) is None and observe([{"function": "f", "outcome": "returned"}]) is None
    call = {
        "function": "lookup", "outcome": "failed", "error_type": "http_status", "status_code": 500, "method": "GET",
        "arguments": {"query": "q" * 1000, "limit": 5, "filter": {"year": 2025}, "flag": None},
        "response": "never kept",
    }
    observation = observe([{"function": "lookup", "outcome": "returned"}, *[call] * 15])
    assert observation["call_count"] == 16 and len(observation["calls"]) == failures.ACTION_CALLS_MAX
    assert observation["calls_not_all_listed"] is True and "never kept" not in json.dumps(observation)
    first = observation["calls"][0]
    assert first["position"] == 2 and len(first["arguments"]["query"]) == failures.ACTION_CALL_ARGUMENT_CHARS
    assert first["arguments"]["limit"] == 5 and first["arguments"]["filter"] == '{"year": 2025}'
    assert _finding_shown(observation) == observation, "the planner is shown it whole"
    # What is not a closed token or an HTTP method is left out, never passed on.
    odd = observe([{"outcome": "failed", "error_type": "Some words", "method": "get it", "status_code": "500"}])
    assert odd["calls"] == [{"position": 1, "outcome": "failed", "arguments": {}}]


def test_a_write_whose_answer_was_lost_is_not_stated_as_failed(runtime):  # noqa: F811
    import functions_orchestration_actions as actions
    import functions_orchestration_adapters as adapters
    import functions_orchestration_failures as failures

    lost = {
        "error": "HTTP 502", "error_type": "outcome_unknown", "status_code": 502, "method": "POST", "outcome": "failed",
    }
    assert actions._function_result_outcome(lost) == "failed", "it returned nothing and found nothing"
    missing = {"outcome": "not_found", "status_code": 404, "method": "GET"}
    [note] = adapters._action_call_notes("Reports", failures.action_calls_observation([
        {**lost, "outcome": "failed", "function": "createReport"}, {**missing, "function": "readReport"},
    ]))
    created, read = note.splitlines()[1:]
    assert "may or may not have been carried out (HTTP 502)" in created and "failed" not in created
    assert "not found (HTTP 404)" in read


def test_the_executor_keeps_the_observation(runtime):  # noqa: F811
    import functions_orchestration_failures as failures

    assert failures.ACTION_CALL_OUTCOMES in runtime.executor._recorded_observation_codes()


def action(paths, *, top_level=False, **fields):
    spec = {"openapi": "3.0.0", "paths": paths}
    stored = {"openapi_spec_content": spec} if top_level else {"additionalFields": {"openapi_spec_content": spec}}
    return {"type": "openapi", **stored, **fields}


GET, POST = {"get": {"operationId": "read"}}, {"post": {"operationId": "write"}}


def test_an_openapi_action_is_read_only_by_its_own_definition():
    from functions_action_manifest import action_is_read_only

    for reads in (
        action({"/a": GET}), action({"/a": GET, "/b": {"HEAD": {}, "get": {}}}), action({"/a": GET}, top_level=True),
        action({"/a": {**GET, "parameters": [], "summary": "Reads"}}), action({"/a": GET}, type="OpenAPI"),
    ):
        assert action_is_read_only(reads) is True, reads
    for acts in (
        action({"/a": GET, "/b": POST}), action({"/a": {**GET, **POST}}), action({"/a": {"delete": {}}}),
        # An object under a key this does not know is made a function by the plugin.
        action({"/a": {**GET, "x-command": {}}}), action({"/a": {**GET, "options": {}}}),
        # What says nothing is treated as able to act.
        action({}), action({"/a": {}}), action({"/a": None}), action(None), {"type": "openapi"},
        {"type": "openapi", "additionalFields": {"openapi_source_type": "file"}},
        {"type": "openapi", "additionalFields": {"openapi_spec_content": "openapi: 3.0.0"}},
        # An operation the action does not enable still counts.
        action({"/a": GET, "/b": POST}, allowed_operations=["read"]),
        # The definition answers for OpenAPI actions only, and a plan's word for none.
        action({"/a": GET}, type="servicenow"), action({"/a": POST}, read_only=True, execution_intent="gather"),
    ):
        assert action_is_read_only(acts) is False, acts


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
