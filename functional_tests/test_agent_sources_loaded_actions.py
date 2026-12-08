# test_agent_sources_loaded_actions.py
"""
Functional test for the agent's own sources as the loader registers them.
Version: 1.0.127
Implemented in: 1.0.127

Run 20, AGT-01 and AGT-06: an agent with a global Document Search action and a global Yamcs
read-only action asked the person for a handbook its Document Search could read. The check that
returns ``knowledge_not_consulted`` (1.0.90) never fired: it found the agent's actions through
``function.method.__self__.manifest``, and every action the loader registers has its ``method``
replaced by usage-binding and invocation-logging wrappers that have no ``__self__``. So
``describe_read_sources`` listed no read action and ``describe_agent_scope`` no attached action,
for personal, group and global actions alike.

This test loads the actions through the real ``LoggedPluginLoader`` (the same function wrapping
and ``register_action_plugin`` the agent's kernel gets) and checks that the agent's read sources,
its scope, and both the question and the reply paths see them.
"""

import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from semantic_kernel import Kernel
from semantic_kernel.contents import ChatMessageContent, FunctionCallContent
from semantic_kernel.functions import kernel_function

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_support.app_stubs import stubbed_app_imports  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402
from test_action_credentials_sk_continuation import continuation_services, runtime  # noqa: E402,F401
from test_guided_user_input import input_runtime, question_spec  # noqa: E402,F401

with stubbed_app_imports():
    from functions_action_manifest import bind_action_origin
    from functions_agent_turn_scope import describe_agent_scope, describe_read_sources, unconsulted_sources
    from functions_orchestration_turn_ledger import TurnLedger, ledger_scope
    import semantic_kernel_plugins.logged_plugin_loader as logged_plugin_loader
    from semantic_kernel_plugins.base_plugin import BasePlugin
    import semantic_kernel_plugins.user_input_plugin as user_input_plugin

IMPLEMENTED_VERSION = "1.0.127"
ORIGINS = [("global", "global"), ("personal", "actor"), ("group", "exercise-team")]


class DocumentSearchPlugin(BasePlugin):
    """Stands in for the native Document Search plugin the loader discovers by its type.

    The real one reads Azure AI Search; this one records the call. The loader finds it by class
    name exactly as it finds the real one, then wraps and registers it.
    """

    searched = []

    def __init__(self, manifest=None):
        super().__init__(manifest)

    @property
    def metadata(self):
        return {"name": "document_search", "description": "Search documents.", "methods": []}

    @kernel_function(description="Search the agent's documents.")
    def search_documents(self, query: str) -> str:
        DocumentSearchPlugin.searched.append(query)
        return json.dumps({"results": [{"file_name": "handbook.md", "chunk_text": "Check the timestamp first."}]})


def _manifests(scope_type, scope_id):
    """The agent's two actions as their store returns them: bound to their trusted origin."""
    documents = bind_action_origin(
        {"id": "action-documents", "name": "document_search", "type": "document_search"}, scope_type, scope_id,
    )
    telemetry = bind_action_origin({
        "id": "action-telemetry", "name": "yamcs_exercise_readonly", "type": "yamcs",
        "endpoint": "https://yamcs.example.test", "auth": {"type": "NoAuth"},
        "additionalFields": {"instance": "simulator"},
    }, scope_type, scope_id)
    return [documents, telemetry]


def _load(kernel, monkeypatch, origin=("global", "global")):
    """Load through the real loader: plugin creation, function wrapping and registration."""
    monkeypatch.setattr(logged_plugin_loader, "discover_plugins", lambda: {"DocumentSearchPlugin": DocumentSearchPlugin})
    monkeypatch.setattr(logged_plugin_loader, "log_event", lambda *args, **kwargs: None)
    DocumentSearchPlugin.searched = []
    results = logged_plugin_loader.LoggedPluginLoader(kernel).load_multiple_plugins(_manifests(*origin))
    assert results == {"document_search": True, "yamcs_exercise_readonly": True}


READ_ACTIONS = [
    {"plugin_name": "document_search", "name": "document_search", "searches_documents": True},
    {"plugin_name": "yamcs_exercise_readonly", "name": "yamcs_exercise_readonly", "searches_documents": False},
]


@pytest.mark.parametrize("origin", ORIGINS, ids=[origin[0] for origin in ORIGINS])
def test_loaded_actions_are_the_agents_read_sources_and_scope(origin, monkeypatch):
    """Every origin takes one path: the manifest the action was registered with."""
    assert_app_version_at_least(IMPLEMENTED_VERSION)
    kernel = Kernel()
    _load(kernel, monkeypatch, origin)
    # The wrappers that made the check blind are still in place.
    function = kernel.plugins["document_search"].functions["search_documents"]
    assert not hasattr(function.method, "__self__")
    agent = SimpleNamespace(kernel=kernel, assigned_knowledge_scope=None, description="Reviews exercises.")

    sources = describe_read_sources(agent)
    assert sources == {"assigned_knowledge": None, "read_actions": READ_ACTIONS}
    finding = unconsulted_sources(sources, ())
    assert finding["actions_not_called"] == READ_ACTIONS
    # Reading telemetry does not consult the documents; searching them does.
    assert unconsulted_sources(sources, [("yamcs_exercise_readonly", "list_parameters")])["actions_not_called"] == [
        READ_ACTIONS[0],
    ]
    assert unconsulted_sources(sources, [("document_search", "search_documents")]) is None

    scope = describe_agent_scope(agent)
    assert [(action["name"], action["type"], action["callable"]) for action in scope["actions"]] == [
        ("document_search", "document_search", True), ("yamcs_exercise_readonly", "yamcs", True),
    ]
    assert "search_documents" in scope["actions"][0]["functions"]
    # The application's own plugins are not the agent's configuration.
    kernel.add_plugin(DocumentSearchPlugin(), plugin_name="Time")
    assert describe_read_sources(agent)["read_actions"] == READ_ACTIONS
    assert len(describe_agent_scope(agent)["actions"]) == 2


def _call(name, arguments, call_id):
    return ChatMessageContent(role="assistant", items=[
        FunctionCallContent(id=call_id, name=name, arguments=json.dumps(arguments)),
    ])


def _finding_codes(ledger):
    return [entry.get("code") for entry in ledger.entries(kind="finding")]


def _returned(request, call_id):
    tag = f'<function_result id="{call_id}" name="UserInput-request_user_input">'
    return json.loads(request.split(tag)[1].split("</function_result>")[0])


def test_a_question_before_searching_is_returned_with_knowledge_not_consulted(input_runtime, monkeypatch):
    """AGT-06: the agent opened a form asking for the handbook its Document Search could read."""
    assert_app_version_at_least(IMPLEMENTED_VERSION)
    env = input_runtime
    monkeypatch.setattr(user_input_plugin, "log_event", lambda *args, **kwargs: None)
    _load(env.kernel, monkeypatch)
    question = {"specification": json.dumps(question_spec())}
    env.runtime.replies = [
        _call("UserInput-request_user_input", question, "question-1"),
        _call("UserInput-request_user_input", question, "question-2"),
    ]
    ledger = TurnLedger()
    with ledger_scope(ledger), pytest.raises(env.stop):
        asyncio.run(env.invoke())
    finding = _returned(env.runtime.requests[1], "question-1")["finding"]
    assert finding["error_code"] == "knowledge_not_consulted"
    assert finding["actions_not_called"] == READ_ACTIONS
    assert _finding_codes(ledger) == ["knowledge_not_consulted"]


def test_a_reply_before_searching_is_returned_with_knowledge_not_consulted(input_runtime, monkeypatch):
    """AGT-01: the agent replied in text asking for the handbook its Document Search could read."""
    assert_app_version_at_least(IMPLEMENTED_VERSION)
    env = input_runtime
    monkeypatch.setattr(user_input_plugin, "log_event", lambda *args, **kwargs: None)
    _load(env.kernel, monkeypatch)
    env.runtime.replies = [
        ChatMessageContent(role="assistant", content="Please share the handbook."),
        _call("document_search-search_documents", {"query": "first check"}, "search-1"),
        ChatMessageContent(role="assistant", content="Check the timestamp first."),
    ]
    ledger = TurnLedger()
    with ledger_scope(ledger):
        result = asyncio.run(env.invoke())
    assert str(result) == "Check the timestamp first."
    assert '"error_code": "knowledge_not_consulted"' in env.runtime.requests[1]
    assert DocumentSearchPlugin.searched == ["first check"]
    assert _finding_codes(ledger) == ["knowledge_not_consulted"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
