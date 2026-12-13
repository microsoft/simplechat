#!/usr/bin/env python3
# test_chat_response_tracking_stored_user_message.py
"""
Functional test for reply tracking without a second user-message read.
Version: 1.0.181
Implemented in: 1.0.159

This test ensures that ``_initialize_assistant_response_tracking`` takes the
user/thread context for the reply from the user message body the request has
just written or read, instead of reading the same Cosmos item again, and that
every caller (new turn, retry and edit; streaming, non-streaming, document
action, saved analysis and workflow-result follow-up) passes that stored body.
"""

import ast
import os
import sys

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

import pytest  # noqa: E402

from test_support.agent_delegation import APP_ROOT  # noqa: E402
from test_support.app_source import run_definitions  # noqa: E402

ROUTE_FILE = "route_backend_chats.py"
FOLLOWUP_FILE = "functions_workflow_result_followup.py"
# Calls whose result is the body Cosmos holds for the item they read or wrote.
STORED_BODY_SOURCES = {"read_item", "patch_chat_message_metadata", "_save_chat_user_metadata"}
WHOLE_BODY_WRITES = {"upsert_item"}


class _Tracker:
    def __init__(self, **kwargs):
        self.kwargs = kwargs


class _NoCosmos:
    """Every attribute read is recorded, and the test fails after it (1.0.181).

    The read raises AttributeError, as an attribute lookup should; recording it means a
    lookup that swallows the error (``hasattr``, ``getattr`` with a default) still fails.
    """

    touched = []

    def __getattr__(self, name):
        _NoCosmos.touched.append(name)
        raise AttributeError(f"Reply tracking touched Cosmos: {name}")


@pytest.fixture(autouse=True)
def _cosmos_untouched():
    _NoCosmos.touched.clear()
    yield
    assert not _NoCosmos.touched, f"Reply tracking touched Cosmos: {_NoCosmos.touched}"


def _tracking_namespace():
    import random
    import time

    namespace = {
        "ThoughtTracker": _Tracker,
        "time": time,
        "random": random,
        "cosmos_messages_container": _NoCosmos(),
    }
    return run_definitions(
        ROUTE_FILE,
        ["_user_message_response_context", "_initialize_assistant_response_tracking"],
        namespace,
    )


def _stored(thread_info, user_info=None, message_id="conv_user_1"):
    metadata = {"thread_info": thread_info}
    if user_info is not None:
        metadata["user_info"] = user_info
    return {"id": message_id, "conversation_id": "conv", "role": "user", "metadata": metadata}


def _track(namespace, stored, *, thread_id="request-thread", previous="request-previous", **extra):
    return namespace["_initialize_assistant_response_tracking"](
        conversation_id="conv",
        user_message_id=extra.pop("user_message_id", "conv_user_1"),
        current_user_thread_id=thread_id,
        previous_thread_id=previous,
        retry_thread_attempt=extra.pop("retry_thread_attempt", None),
        is_retry=extra.pop("is_retry", False),
        user_id="user-1",
        stored_user_message=stored,
        **extra,
    )


def test_context_comes_from_stored_body_without_a_read():
    namespace = _tracking_namespace()
    stored = _stored(
        {"thread_id": "stored-thread", "previous_thread_id": "stored-previous", "thread_attempt": 2},
        user_info={"user_id": "user-1", "display_name": "Person"},
    )
    assistant_id, tracker, attempt, context = _track(
        namespace, stored, is_retry=True, retry_thread_attempt=3,
    )
    assert context == {
        "user_info": {"user_id": "user-1", "display_name": "Person"},
        "thread_id": "stored-thread",
        "previous_thread_id": "stored-previous",
    }
    assert attempt == 3
    assert assistant_id.startswith("conv_assistant_")
    assert tracker.kwargs["thread_id"] == "request-thread"


def test_fallbacks_match_the_old_read():
    """A body without a thread id or previous id keeps the caller's values, as the read did."""
    namespace = _tracking_namespace()
    _, _, attempt, context = _track(namespace, _stored({}, user_info=None))
    assert context == {"user_info": None, "thread_id": "request-thread", "previous_thread_id": "request-previous"}
    assert attempt == 1
    # An explicit None previous thread is the stored value, not a missing one.
    _, _, _, context = _track(namespace, _stored({"thread_id": "t", "previous_thread_id": None}))
    assert context["previous_thread_id"] is None


def test_assistant_id_is_kept_when_given():
    namespace = _tracking_namespace()
    assistant_id, _, _, _ = _track(namespace, _stored({"thread_id": "t"}), assistant_message_id="given")
    assert assistant_id == "given"


@pytest.mark.parametrize("stored", [None, "conv_user_1", {"id": "another"}])
def test_body_of_another_message_is_refused(stored):
    namespace = _tracking_namespace()
    with pytest.raises(ValueError):
        _track(namespace, stored)


def test_old_read_owner_is_gone():
    source = (APP_ROOT / ROUTE_FILE).read_text(encoding="utf-8")
    assert "_load_user_message_response_context" not in source


def _innermost_functions(tree):
    """Map each call node to the innermost function definition that contains it."""
    owners = {}

    def visit(node, owner):
        for child in ast.iter_child_nodes(node):
            next_owner = child if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else owner
            if isinstance(child, ast.Call):
                owners[child] = owner
            visit(child, next_owner)

    visit(tree, None)
    return owners


def _call_name(call):
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _written_or_read_names(function):
    """Names bound to a stored body, or written whole, inside ``function``."""
    names = set()
    for node in ast.walk(function):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            if _call_name(node.value) in STORED_BODY_SOURCES:
                names.update(target.id for target in node.targets if isinstance(target, ast.Name))
        if isinstance(node, ast.Call) and _call_name(node) in WHOLE_BODY_WRITES and node.args:
            argument = node.args[0]
            # upsert_item(doc) or upsert_item(serialize(doc)): both write doc's fields whole.
            while isinstance(argument, ast.Call) and argument.args:
                argument = argument.args[0]
            if isinstance(argument, ast.Name):
                names.add(argument.id)
    return names


@pytest.mark.parametrize(
    "file_name,call_name,expected",
    [
        (ROUTE_FILE, "_initialize_assistant_response_tracking", 4),
        (FOLLOWUP_FILE, "initialize_response_tracking", 1),
    ],
)
def test_every_caller_passes_the_body_it_wrote_or_read(file_name, call_name, expected):
    tree = ast.parse((APP_ROOT / file_name).read_text(encoding="utf-8"))
    owners = _innermost_functions(tree)
    calls = [node for node in owners if _call_name(node) == call_name]
    assert len(calls) == expected, f"{file_name}: expected {expected} calls, found {len(calls)}"
    for call in calls:
        keywords = {keyword.arg: keyword.value for keyword in call.keywords}
        stored = keywords.get("stored_user_message")
        assert isinstance(stored, ast.Name), f"{file_name}:{call.lineno} passes no stored_user_message"
        owner = owners[call]
        assert owner is not None
        assert stored.id in _written_or_read_names(owner), (
            f"{file_name}:{call.lineno} passes {stored.id}, which {owner.name} neither "
            "read from Cosmos nor wrote whole"
        )


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
