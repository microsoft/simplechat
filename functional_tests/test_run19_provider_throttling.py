#!/usr/bin/env python3
# test_run19_provider_throttling.py
"""
Functional test for run 19's provider throttling and the Yamcs qualified-name contract.
Version: 1.0.128
Implemented in: 1.0.98

This test ensures that:

- the native Document Search action type, with every alias ``is_document_search_action``
  accepts, is a type whose functions only read, so a step of one that met a 429 is run
  again without the person's confirmation (FAA-11), and that the plugin still has exactly
  the four read functions it was read for: a new function fails this test until it is read;
- classic chat's answer request, when the provider says to come back later, tells the page
  it is waiting, waits once what the provider asked (or a minute for a limit), and is made
  once more before the rate-limit message is given; a second limit, and any other failure,
  is raised as it came; a cancel during the wait ends it (WEB-01);
- the Yamcs functions that take a parameter name state, in their own and their argument's
  descriptions, that the name is qualified and that list_parameters returns the qualified
  names, and a refusal says the call can be made again with them (AGT-02).
"""

import ast
import importlib
import os
import sys
from pathlib import Path

import httpx
import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

# The instance test's fixture builds the plugin over a client that records every read.
from test_yamcs_no_instance_argument import (  # noqa: E402,F401 (fixture)
    PLUGIN_NAME, RecordingYamcsClient, _kernel, _model_call, plugin,
)

DOCUMENT_SEARCH_PLUGIN = APP_ROOT / "semantic_kernel_plugins" / "document_search_plugin.py"
CHAT_ROUTE = APP_ROOT / "route_backend_chats.py"
# The functions DocumentSearchPlugin had when its type was listed as read-only (1.0.98).
# Each was read and found to read only. A function added to the plugin is not on this list
# and fails the test until it has been read and the list in functions_action_manifest.py
# (READ_ONLY_ACTION_TYPES) has been reviewed with it.
READ_DOCUMENT_SEARCH_FUNCTIONS = {
    "search_documents", "retrieve_document_chunks",
    "get_document_accessibility_report", "summarize_document",
}


# --- FAA-11: Document Search only reads -------------------------------------------------------

def _kernel_function_names(path, class_name):
    """The names of a class's ``@kernel_function`` methods, read from its source."""
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == class_name)
    names = set()
    for node in cls.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            target = decorator.func if isinstance(decorator, ast.Call) else decorator
            if getattr(target, "id", None) == "kernel_function" or getattr(target, "attr", None) == "kernel_function":
                named = next(
                    (kw.value.value for kw in getattr(decorator, "keywords", ()) if kw.arg == "name"), node.name,
                )
                names.add(named)
    return names


def test_the_document_search_plugin_has_only_the_read_functions_it_was_listed_for():
    assert _kernel_function_names(DOCUMENT_SEARCH_PLUGIN, "DocumentSearchPlugin") == READ_DOCUMENT_SEARCH_FUNCTIONS


def test_every_document_search_alias_is_read_only():
    from functions_action_manifest import (
        DOCUMENT_SEARCH_TYPE_ALIASES, READ_ONLY_ACTION_TYPES, action_type_is_read_only, is_document_search_action,
    )

    assert DOCUMENT_SEARCH_TYPE_ALIASES <= READ_ONLY_ACTION_TYPES
    for declared in ("document_search", "Document Search", "document-search", "documentsearch",
                     "DocumentSearchPlugin", "search"):
        manifest = {"type": declared}
        assert is_document_search_action(manifest), declared
        assert action_type_is_read_only(manifest) is True, declared
        assert action_type_is_read_only({"metadata": {"type": declared}}) is True, declared
    # Read from the action's own type, never from what a plan calls it.
    for other in ({"type": "msgraph"}, {"type": "openapi"}, {"type": "documents_upload"}, {},
                  {"type": "servicenow", "execution_intent": "gather", "read_only": True}):
        assert action_type_is_read_only(other) is False, other


def test_a_failed_document_search_step_needs_no_confirmation():
    recovery = importlib.import_module("functions_orchestration_recovery")
    failed = {"step_id": "search_docs", "capability_id": "action_invoke", "status": "failed",
              "effects_uncertain": True, "failure": {"code": "provider_http_error", "provider_status": 429}}
    # The executor marks a step of a read-only type when it starts it (functions_orchestration_adapters).
    assert recovery._effects_uncertain(failed) is True
    assert recovery._effects_uncertain({**failed, "action_read_only": True}) is False


# --- WEB-01: classic chat waits out a limit once -------------------------------------------------

def _provider_error(status=429, retry_after=None):
    openai = importlib.import_module("openai")
    headers = {"retry-after": retry_after} if retry_after is not None else {}
    response = httpx.Response(status, headers=headers, request=httpx.Request("POST", "https://offline.invalid/x"))
    error_type = {429: openai.RateLimitError, 503: openai.InternalServerError, 400: openai.BadRequestError}[status]
    return error_type("Provider detail that is never recorded.", response=response, body=None)


class _Clock:
    """A clock the wait reads; each sleep moves it on."""

    def __init__(self):
        self.now = 0.0
        self.slept = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def _drive(generator):
    """Run a ``yield from`` generator; return what it yielded and what it returned."""
    yielded = []
    try:
        while True:
            yielded.append(next(generator))
    except StopIteration as stop:
        return yielded, stop.value


def _calls(*outcomes):
    made = []

    def call():
        made.append(len(made) + 1)
        outcome = outcomes[len(made) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    return call, made


def test_a_limit_is_waited_out_once_then_the_request_is_made_again():
    failures = importlib.import_module("functions_orchestration_model_failures")
    call, made = _calls(_provider_error(429, "20"), "stream")
    clock = _Clock()
    yielded, result = _drive(failures.call_after_provider_wait_with_notice(
        call, notice=lambda seconds: f"waiting {seconds}", cancel_requested=lambda: False,
        stage="chat_answer", clock=clock, sleep=clock.sleep,
    ))
    assert result == "stream" and made == [1, 2]
    # The page is told once, before the wait, how long the provider asked.
    assert yielded == ["waiting 20"]
    assert clock.now == 20 and max(clock.slept) <= 1.0


def test_a_limit_without_retry_after_waits_a_minute():
    failures = importlib.import_module("functions_orchestration_model_failures")
    call, made = _calls(_provider_error(429), "stream")
    clock = _Clock()
    yielded, result = _drive(failures.call_after_provider_wait_with_notice(
        call, notice=lambda seconds: seconds, cancel_requested=lambda: False,
        stage="chat_answer", clock=clock, sleep=clock.sleep,
    ))
    assert result == "stream" and yielded == [60] and clock.now == 60 and made == [1, 2]


def test_a_limit_that_outlasts_the_budget_is_raised_for_the_rate_limit_message():
    failures = importlib.import_module("functions_orchestration_model_failures")
    second = _provider_error(429, "5")
    call, made = _calls(_provider_error(429, "5"), second)
    clock = _Clock()
    # From 1.0.128 the request waits again while the waits fit in the budget; a budget of 8
    # seconds holds one wait of 5, and the second limit is raised as it came.
    generator = failures.call_after_provider_wait_with_notice(
        call, notice=lambda seconds: seconds, cancel_requested=lambda: False,
        stage="chat_answer", clock=clock, sleep=clock.sleep, budget=failures.ProviderWaitBudget(8),
    )
    assert next(generator) == 5
    with pytest.raises(type(second)) as raised:
        next(generator)
    assert raised.value is second and made == [1, 2]


def test_a_request_the_provider_judged_is_not_waited_on():
    failures = importlib.import_module("functions_orchestration_model_failures")
    refused = _provider_error(400)
    call, made = _calls(refused)
    with pytest.raises(type(refused)):
        _drive(failures.call_after_provider_wait_with_notice(
            call, notice=lambda seconds: seconds, cancel_requested=lambda: False, stage="chat_answer",
            sleep=lambda seconds: pytest.fail("no wait for a refused request"),
        ))
    assert made == [1]
    assert failures.provider_wait_failure(refused) is None
    assert failures.provider_wait_failure(ValueError("x")) is None
    assert failures.provider_wait_failure(_provider_error(503))["code"] == "provider_http_error"


def test_a_cancel_during_the_wait_ends_it_without_another_request():
    failures = importlib.import_module("functions_orchestration_model_failures")
    call, made = _calls(_provider_error(429, "30"), "never")
    clock = _Clock()
    yielded, result = _drive(failures.call_after_provider_wait_with_notice(
        call, notice=lambda seconds: seconds, cancel_requested=lambda: clock.now >= 3,
        stage="chat_answer", clock=clock, sleep=clock.sleep,
    ))
    assert result is failures.PROVIDER_WAIT_CANCELLED and made == [1] and clock.now == 3


def _generate_source():
    """The source of classic chat's answer request, from the stream route."""
    source = CHAT_ROUTE.read_text(encoding="utf-8")
    start = source.index("def create_answer_stream():")
    end = source.index("stream, reasoning_resolution = answer_call", start)
    return source[start:end]


def test_classic_chat_answers_through_the_wait():
    block = _generate_source()
    assert "answer_call = yield from call_after_provider_wait_with_notice(" in block
    # The page is told through the thought stream it already reads.
    assert "notice=lambda seconds: emit_thought(" in block
    assert "cancel_requested=stream_cancel_requested" in block
    assert "if answer_call is PROVIDER_WAIT_CANCELLED:" in block
    # A limit with images attached is the provider's, not a judgment of the images.
    assert "if not current_turn_images_attached or provider_wait_failure(vision_stream_error):" in block
    # One shared rule: the route reads no status or text of its own.
    assert "429" not in block and "retry_after" not in block.lower()


# --- AGT-02: the qualified-name contract is stated before the first call -------------------------

def test_the_qualified_name_contract_is_in_each_functions_own_description(plugin):
    kernel = _kernel(plugin)
    for function_name, argument in (
        ("get_parameter_values", "parameters"),
        ("describe_parameter", "parameter"),
        ("list_parameter_history", "parameter"),
    ):
        metadata = kernel.get_function(PLUGIN_NAME, function_name).metadata
        assert "qualified name" in metadata.description, function_name
        assert "list_parameters returns the qualified names" in metadata.description, function_name
        described = next(item for item in metadata.parameters if item.name == argument)
        assert "qualified" in (described.description or ""), (function_name, argument)
        assert "list_parameters returns the qualified names" in described.description, (function_name, argument)


def test_a_refusal_says_the_call_can_be_made_again_with_the_listed_names(plugin):
    result = _model_call(_kernel(plugin), "get_parameter_values", {"parameters": "Orbit-1 battery voltage"})
    assert result["code"] == "parameter_name_not_qualified" and result["qualified_names_listed"] is True
    assert "Make this call again with the qualified names of the parameters you need." in result["error"]
    # The plugin names no candidate of its own: the names are the instance's first page.
    assert "names" in result and result["names"] == ["Orbit-1 battery voltage"]
    RecordingYamcsClient.reads = []


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
