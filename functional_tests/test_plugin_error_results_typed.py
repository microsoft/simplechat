#!/usr/bin/env python3
# test_plugin_error_results_typed.py
"""
Functional test for the types of the error results action plugins return.
Version: 1.0.XXX
Implemented in: 1.0.249

This test ensures that every error result an action plugin builds says what kind of error it is
in ``error_type``, so a caller never reads the words of a message. The plugin modules are read
as code: a new untyped error result in a covered module fails here. The modules not yet covered
are named below with the reason. It also ensures that the OpenAPI plugin states an HTTP status
and method as fields.
"""

import ast
import importlib
import os
import sys
from pathlib import Path

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT, stubbed_app_imports  # noqa: E402

PLUGINS = Path(APP_ROOT) / "semantic_kernel_plugins"
# Modules whose error results are not typed by ``error_type``, and why each may wait.
NOT_YET_TYPED = {
    "msgraph_plugin.py": "its ``error`` value is itself a closed code, read by the Microsoft 365 step rule",
    "document_search_plugin.py": "a bound document read is typed by ``error_code`` and stops the step by its own rule",
    "tabular_processing_plugin.py": "the tabular engine, a built-in tool of chat agents, typed by ``error_code``",
}


def untyped_error_results(source):
    """The lines of a module that build an error result without an ``error_type``."""
    tree = ast.parse(source)
    logged = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
        fields = [node] if name == "log_event" else [key.value for key in node.keywords if key.arg == "extra"]
        logged.update(id(child) for field in fields for child in ast.walk(field))
    lines = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict) and id(node) not in logged:
            entries = {
                key.value: value for key, value in zip(node.keys, node.values) if isinstance(key, ast.Constant)
            }
            # A list is a table of names, not what a function says went wrong.
            if "error" in entries and "error_type" not in entries and not isinstance(entries["error"], ast.List):
                lines.append(node.lineno)
        elif isinstance(node, ast.Assign):
            lines.extend(
                node.lineno for target in node.targets
                if isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant)
                and target.slice.value == "error"
            )
    return sorted(lines)


def test_every_error_result_of_a_covered_plugin_has_a_type():
    untyped = {}
    for path in sorted(PLUGINS.glob("*.py")):
        lines = untyped_error_results(path.read_text(encoding="utf-8"))
        if lines:
            untyped[path.name] = lines
    assert {name: lines for name, lines in untyped.items() if name not in NOT_YET_TYPED} == {}
    assert set(NOT_YET_TYPED) <= set(untyped), "a module that is now typed leaves the list"


def test_the_check_sees_an_untyped_result_and_not_a_log_field():
    assert untyped_error_results('def f():\n    return {"error": "x"}\n') == [2]
    assert untyped_error_results('result["error"] = "x"\n') == [1]
    assert untyped_error_results('x = {"error": "x", "error_type": "failed"}\n') == []
    assert untyped_error_results('log_event("m", extra={"error": "x"})\n') == []


class Reply:
    def __init__(self, status, body=""):
        self.status_code, self.text, self.content = status, body, body.encode("utf-8")
        self.url, self.headers = "https://reports.example.test/reports", {}

    def json(self):
        import json

        return json.loads(self.text)


@pytest.fixture
def openapi():
    with stubbed_app_imports():
        module = importlib.import_module("semantic_kernel_plugins.openapi_plugin")
        yield module


def call(module, monkeypatch, reply, method="get"):
    def request(*args, **kwargs):
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(module, "guarded_request", request)
    operation = {"operationId": "reports", "responses": {}}
    plugin = module.OpenApiPlugin(
        base_url="https://reports.example.test", openapi_spec_content={
            "openapi": "3.0.0", "info": {"title": "Reports", "version": "1"}, "paths": {"/reports": {method: operation}},
        },
    )
    return plugin._call_api_operation("reports", "/reports", method, operation)


@pytest.mark.parametrize("status", [400, 429, 500])
def test_an_http_error_states_its_status_and_method_as_fields(openapi, monkeypatch, status):
    result = call(openapi, monkeypatch, Reply(status, "anything the service says"))
    assert (result["error_type"], result["status_code"], result["method"]) == ("http_status", status, "GET")


@pytest.mark.parametrize("status", [404, 410])
def test_a_read_answered_not_found_is_a_typed_result_and_a_write_an_error(openapi, monkeypatch, status):
    """From 1.0.XXX a read the service answers "not there" is no error; a write so answered is."""
    for method in ("get", "head"):
        result = call(openapi, monkeypatch, Reply(status, "anything the service says"), method)
        assert "error" not in result and "error_type" not in result
        assert (result["outcome"], result["reads_only"], result["status_code"], result["method"]) == (
            "not_found", True, status, method.upper(),
        )
        assert result["response"] == "anything the service says", "the reply is passed on, unread"
    for method in ("post", "put", "patch", "delete"):
        result = call(openapi, monkeypatch, Reply(status), method)
        assert (result["error_type"], result["status_code"], result["method"]) == ("http_status", status, method.upper())


def test_a_write_whose_answer_was_lost_keeps_its_own_type_and_its_status(openapi, monkeypatch):
    result = call(openapi, monkeypatch, Reply(502), "post")
    assert (result["error_type"], result["status_code"], result["method"]) == ("outcome_unknown", 502, "POST")
    assert call(openapi, monkeypatch, Reply(502))["error_type"] == "http_status"


def test_the_other_errors_are_typed(openapi, monkeypatch):
    import requests

    assert call(openapi, monkeypatch, Reply(200, "not json"))["error_type"] == "response_not_json"
    assert call(openapi, monkeypatch, requests.exceptions.Timeout("slow"))["error_type"] == "request_failed"
    assert call(openapi, monkeypatch, RuntimeError("fault"))["error_type"] == "operation_failed"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
