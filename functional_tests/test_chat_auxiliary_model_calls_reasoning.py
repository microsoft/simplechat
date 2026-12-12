#!/usr/bin/env python3
# test_chat_auxiliary_model_calls_reasoning.py
"""
Functional test for chat's auxiliary model calls on reasoning models.
Version: 1.0.159
Implemented in: 1.0.159

This test ensures that the short model calls the chat route makes beside the
answer (the history-only check, the older-history summary and the search-query
summary) all go through ``create_auxiliary_completion``. A reasoning model,
found by the model capability lookup rather than by deployment name, gets
``max_completion_tokens`` with room for hidden reasoning and the lowest
reasoning effort its policy accepts, never ``max_tokens`` or ``temperature``.
Other models keep ``max_tokens`` and their temperature.
"""

import ast
import os
import sys

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

import pytest  # noqa: E402

from test_support.agent_delegation import APP_ROOT  # noqa: E402
from test_support.app_source import run_definitions  # noqa: E402

ROUTE_FILE = "route_backend_chats.py"
APP_DIR = str(APP_ROOT)
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)


class _Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, **kwargs):
        self.calls.append(dict(kwargs))
        return {"ok": True}


def _namespace():
    from functions_model_capabilities import is_reasoning_model, lowest_reasoning_effort
    from model_endpoint_clients import create_completion_with_reasoning

    return run_definitions(
        ROUTE_FILE,
        ["AUXILIARY_REASONING_TOKEN_ALLOWANCE", "create_auxiliary_completion"],
        {
            "is_reasoning_model": is_reasoning_model,
            "lowest_reasoning_effort": lowest_reasoning_effort,
            "create_completion_with_reasoning": create_completion_with_reasoning,
        },
    )


def _call(model_name, *, model="deployment-a", temperature=0):
    namespace = _namespace()
    recorder = _Recorder()
    response = namespace["create_auxiliary_completion"](
        recorder,
        model=model,
        model_name=model_name,
        messages=[{"role": "user", "content": "q"}],
        output_tokens=180,
        temperature=temperature,
    )
    assert response == {"ok": True}
    assert len(recorder.calls) == 1
    return namespace, recorder.calls[0]


@pytest.mark.parametrize("model_name,effort", [
    ("gpt-5.1", "none"),
    ("gpt-5", "minimal"),
    ("gpt-5-mini", "minimal"),
    ("o3-mini", "low"),
    ("o4-mini", "low"),
])
def test_reasoning_models_get_completion_budget_and_lowest_effort(model_name, effort):
    namespace, params = _call(model_name)
    assert "max_tokens" not in params and "temperature" not in params
    assert params["max_completion_tokens"] == 180 + namespace["AUXILIARY_REASONING_TOKEN_ALLOWANCE"]
    assert namespace["AUXILIARY_REASONING_TOKEN_ALLOWANCE"] >= 1024
    assert params["reasoning_effort"] == effort
    assert params["model"] == "deployment-a"


@pytest.mark.parametrize("model_name", ["gpt-4o", "gpt-4.1", "claude-sonnet-4-5", "my-chat-deployment"])
def test_other_models_keep_max_tokens_and_temperature(model_name):
    _namespace_unused, params = _call(model_name)
    assert params == {
        "model": "deployment-a",
        "messages": [{"role": "user", "content": "q"}],
        "max_tokens": 180,
        "temperature": 0,
    }


def test_canonical_name_decides_not_the_deployment_name():
    """An admin-named deployment of a reasoning model is still a reasoning model."""
    _namespace_unused, params = _call("gpt-5.1", model="team-chat-prod")
    assert params["model"] == "team-chat-prod"
    assert "max_completion_tokens" in params and "max_tokens" not in params


def test_no_temperature_when_not_requested():
    _namespace_unused, params = _call("gpt-4o", temperature=None)
    assert "temperature" not in params and params["max_tokens"] == 180


def _route_tree():
    return ast.parse((APP_ROOT / ROUTE_FILE).read_text(encoding="utf-8"))


def test_route_sends_no_fixed_token_or_temperature_arguments_elsewhere():
    """Only the helper chooses the length parameter for an auxiliary call."""
    tree = _route_tree()
    helper = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "create_auxiliary_completion"
    )
    inside_helper = {id(node) for node in ast.walk(helper)}
    offenders = [
        f"line {node.lineno}: {keyword.arg}={keyword.value.value}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and id(node) not in inside_helper
        # The helper's own temperature argument is a request it may drop, not a send.
        and getattr(node.func, "id", None) != "create_auxiliary_completion"
        for keyword in node.keywords
        if keyword.arg in {"max_tokens", "max_completion_tokens", "temperature"}
        and isinstance(keyword.value, ast.Constant)
    ]
    assert not offenders, offenders


def test_route_has_no_name_prefix_reasoning_detection():
    source = (APP_ROOT / ROUTE_FILE).read_text(encoding="utf-8")
    assert '("gpt-5", "o1", "o3", "o4")' not in source
    assert "is_reasoning_summary_model" not in source


def test_auxiliary_callers_use_the_helper():
    tree = _route_tree()
    callers = {
        node.name for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and any(
            isinstance(call, ast.Call) and getattr(call.func, "id", None) == "create_auxiliary_completion"
            for call in ast.walk(node)
        )
    }
    assert {"assess_history_only_answerability", "build_conversation_history_segments"} <= callers
    # The search-query summary lives in the chat route registrar.
    assert "register_route_backend_chats" in callers


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
