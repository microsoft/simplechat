# test_agent_sources_loaded_actions.py
"""
Functional test for the agent's own sources as the loader registers them.
Version: 1.0.160
Implemented in: 1.0.127
The agent's own document search runs through the loaded action: 1.0.160

Run 20, AGT-01 and AGT-06: an agent with a global Document Search action and a global Yamcs
read-only action asked the person for a handbook its Document Search could read. The check that
returned ``knowledge_not_consulted`` (1.0.90) never fired: it found the agent's actions through
``function.method.__self__.manifest``, and every action the loader registers has its ``method``
replaced by usage-binding and invocation-logging wrappers that have no ``__self__``. So the
agent's read sources and its scope listed no attached action, for personal, group and global
actions alike. From 1.0.127 both read the manifest the action was registered with.

From 1.0.160 the finding is replaced by the server running the agent's own Document Search for
the request (``functions_agent_source_search``). It finds the action the same way, through the
registered manifest.

This test loads the actions through the real ``LoggedPluginLoader`` (the same function wrapping
and ``register_action_plugin`` the agent's kernel gets) and checks that the agent's scope lists
them, that the search finds the Document Search among them, and that the server's call goes
through the loader's wrappers to the action and its result opens the agent's thread.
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
    import functions_agent_source_search as source_search
    from functions_agent_turn_scope import describe_agent_scope
    from functions_orchestration_turn_ledger import TurnLedger, ledger_scope
    import semantic_kernel_plugins.logged_plugin_loader as logged_plugin_loader
    from semantic_kernel_plugins.base_plugin import BasePlugin

IMPLEMENTED_VERSION = "1.0.160"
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


@pytest.mark.parametrize("origin", ORIGINS, ids=[origin[0] for origin in ORIGINS])
def test_loaded_actions_are_the_agents_scope_and_its_document_search(origin, monkeypatch):
    """Every origin takes one path: the manifest the action was registered with."""
    assert_app_version_at_least(IMPLEMENTED_VERSION)
    kernel = Kernel()
    _load(kernel, monkeypatch, origin)
    # The wrappers that made the 1.0.90 check blind are still in place.
    function = kernel.plugins["document_search"].functions["search_documents"]
    assert not hasattr(function.method, "__self__")
    agent = SimpleNamespace(
        kernel=kernel, assigned_knowledge_scope=None, description="Reviews exercises.", function_choice_behavior=None,
    )

    # The agent's Document Search, among its actions: the telemetry action is not one.
    assert source_search.source_search_plugins(agent) == ["document_search"]

    scope = describe_agent_scope(agent)
    assert [(action["name"], action["type"], action["callable"]) for action in scope["actions"]] == [
        ("document_search", "document_search", True), ("yamcs_exercise_readonly", "yamcs", True),
    ]
    assert "search_documents" in scope["actions"][0]["functions"]
    # The application's own plugins are not the agent's configuration.
    kernel.add_plugin(DocumentSearchPlugin(), plugin_name="Time")
    assert source_search.source_search_plugins(agent) == ["document_search"]
    assert len(describe_agent_scope(agent)["actions"]) == 2


def test_the_servers_search_runs_through_the_loaded_action(input_runtime, monkeypatch):
    """AGT-01 and AGT-06: the search is made through the loader's wrappers, before the model is called."""
    assert_app_version_at_least(IMPLEMENTED_VERSION)
    env = input_runtime
    monkeypatch.setattr(source_search, "log_event", lambda *args, **kwargs: None)
    _load(env.kernel, monkeypatch)
    request = "Prepare the brief."
    env.descriptor["turn_request"] = request
    env.descriptor["knowledge_result_count"] = 0
    env.runtime.replies = [ChatMessageContent(role="assistant", content="Check the timestamp first.")]
    ledger = TurnLedger()
    with ledger_scope(ledger):
        result = asyncio.run(env.invoke())
    assert str(result) == "Check the timestamp first."
    # One search, for the request, before the one model call; its result is in that call's thread.
    assert DocumentSearchPlugin.searched == [request] and len(env.runtime.requests) == 1
    first = env.runtime.requests[0]
    assert 'name="document_search-search_documents">{"query": "Prepare the brief."}' in first
    assert "handbook.md" in first and "Check the timestamp first." in first
    # Nothing was returned to the agent: there is no finding to record.
    assert ledger.entries(kind="finding") == []


def test_a_question_and_a_reply_are_not_returned_for_what_the_agent_read(input_runtime, monkeypatch):
    """Without a request from the turn nothing is searched, and nothing is held either."""
    env = input_runtime
    _load(env.kernel, monkeypatch)
    env.runtime.replies = [ChatMessageContent(role="assistant", content="Please share the handbook.")]
    ledger = TurnLedger()
    with ledger_scope(ledger):
        result = asyncio.run(env.invoke())
    assert str(result) == "Please share the handbook." and len(env.runtime.requests) == 1
    assert DocumentSearchPlugin.searched == [] and ledger.entries(kind="finding") == []
    env.runtime.replies = [ChatMessageContent(role="assistant", items=[
        FunctionCallContent(
            id="question-1", name="UserInput-request_user_input",
            arguments=json.dumps({"specification": json.dumps(question_spec())}),
        ),
    ])]
    with ledger_scope(ledger), pytest.raises(env.stop):
        asyncio.run(env.invoke())
    assert ledger.entries(kind="finding") == []


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
