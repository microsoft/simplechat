#!/usr/bin/env python3
# test_agent_paths_run18.py
"""
Functional test for the run 18 agent-path fixes.
Version: 1.0.90
Implemented in: 1.0.90

This test ensures that:
- the first AgentScope.decline_request in an invocation whose turn gave the agent web results
  goes back to the agent as the typed finding web_results_provided, with the result count, one
  ledger entry and a log of flags and counts; a decline made again stands (AGT-05);
- the first end of a chat agent's invocation, by UserInput.request_user_input or by a reply,
  before it consulted its own sources goes back as the typed finding knowledge_not_consulted,
  listing the read actions it has not called and its knowledge counts. Documents come first: an
  agent with a Document Search action has consulted its sources once it has documents, from its
  own search or the chat's; one without, once it called any read action. Asked again, the
  question opens, written again, the reply stands, and the finding is given once per
  invocation, on either side of a form, never after a typed decline; a reply held for it is
  never streamed (AGT-01, AGT-06, NASA-02 turn 3; run 18A AGT-01, AGT-03, AGT-06 and NASA-01);
- the turn tells the agent it was sent to how many web results it gave it and which file its
  reply owes, and an agent whose reply owes a file is offered GeneratedFile.use_action_result,
  which names one of its action results from this turn as the file's rows or returns a typed
  finding; a written reply that owed a file and got none says so, on the streaming chat route
  and after a form; the request-phrase checks that used to choose rows are gone (NASA-02 turn 3).

The Yamcs page of qualified names (AGT-02) is tested in test_yamcs_parameter_name_refusal.py,
and the rows a file is built from in test_generated_csv_uses_authorized_action_rows.py.
"""

import ast
import asyncio
from dataclasses import replace
import importlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SINGLE_APP_DIR = ROOT / "application" / "single_app"
CHAT_ROUTE_FILE = SINGLE_APP_DIR / "route_backend_chats.py"
sys.path.insert(0, str(SINGLE_APP_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from semantic_kernel.connectors.ai.open_ai import AzureChatCompletion  # noqa: E402
from semantic_kernel.contents import (  # noqa: E402
    AuthorRole, ChatHistory, ChatMessageContent, FunctionCallContent, StreamingChatMessageContent,
)
from semantic_kernel.functions import kernel_function  # noqa: E402

from agent_interaction_contracts import REPLY_NO_FILE_NOTE  # noqa: E402
from functions_action_manifest import bind_action_origin  # noqa: E402
from functions_agent_turn_scope import describe_read_sources, unconsulted_sources  # noqa: E402
from functions_assigned_knowledge import describe_assigned_knowledge  # noqa: E402
import functions_generated_file_exports as exports  # noqa: E402
from functions_orchestration_turn_ledger import TurnLedger, ledger_scope  # noqa: E402
# Loaded before the question runtime's fixtures lay stub logging modules over the app's.
import semantic_kernel_plugins.agent_scope_plugin as agent_scope_plugin  # noqa: E402
import semantic_kernel_plugins.generated_file_plugin as generated_file_plugin  # noqa: E402
import semantic_kernel_plugins.user_input_plugin as user_input_plugin  # noqa: E402

# The real local-agent question runtime: a Semantic Kernel agent with a scripted model.
from test_action_credentials_sk_continuation import continuation_services, runtime  # noqa: E402,F401
from test_guided_user_input import input_runtime, question_spec  # noqa: E402,F401
from test_support.app_stubs import stubbed_app_imports  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402

IMPLEMENTED_VERSION = "1.0.90"
EXPLANATION = {"explanation": "Launch schedules are outside this exercise review."}
ANSWERS = {
    "revision": 1, "submission_id": "answers-once",
    "response": {"action": "accept", "content": {"audience": "Partners", "focus": ["Risks"], "format": "brief"}},
    "context": {},
}
FILTERED = [{"Requirement": f"REQ-{index}", "Status": "Exception"} for index in range(5)]
FILTER_CITATION = {
    "plugin_name": "TabularProcessingPlugin", "function_name": "filter_rows", "success": True,
    "function_result": json.dumps({"filename": "requirements.xlsx", "data": FILTERED, "has_more": False}),
}


def _call(name, arguments, call_id):
    return ChatMessageContent(role="assistant", items=[
        FunctionCallContent(id=call_id, name=name, arguments=json.dumps(arguments)),
    ])


def _text(content):
    return ChatMessageContent(role="assistant", content=content)


TELEMETRY_ACTION = {"name": "mission_telemetry", "plugin_name": "telemetry", "searches_documents": False}
DOCUMENTS_ACTION = {"name": "exercise_documents", "plugin_name": "documents", "searches_documents": True}


def _read_call():
    return FunctionCallContent(id="read-1", index=0, name="telemetry-list_parameters", arguments="{}")


def _sources_finding(held, knowledge_result_count=None, actions_not_called=(TELEMETRY_ACTION,)):
    fields = {
        "question": {"question_opened": False, "question_opens_if_asked_again": True},
        "reply": {"reply_delivered": False, "reply_stands_if_written_again": True},
    }[held]
    return {"finding": {
        "error_code": "knowledge_not_consulted", "assigned_knowledge": None,
        "knowledge_result_count": knowledge_result_count, "actions_not_called": list(actions_not_called), **fields,
    }}


def _streamed(env, monkeypatch, script, effects):
    """A chat agent streamed through the continuation, with a scripted streaming model.

    Each script entry is one model response: text chunks and function calls, in order.
    """
    async def stream(self, history, settings, function_invoke_attempt=0):
        env.runtime.requests.append(str(history))
        for part in script.pop(0) if script else ["Done."]:
            chunk = {"content": part} if isinstance(part, str) else {"items": [part]}
            yield [StreamingChatMessageContent(role=AuthorRole.ASSISTANT, choice_index=0, **chunk)]

    monkeypatch.setattr(AzureChatCompletion, "_inner_get_streaming_chat_message_contents", stream)
    contexts = env.runtime.contexts
    credentials = importlib.import_module("functions_action_credentials")
    kernel, agent = env.make_agent()
    kernel.add_plugin(Telemetry(effects), plugin_name="telemetry")
    frame = contexts.AgentExecutionFrame(env.identity, {"id": "reader", "name": "Reader"}, contexts.DelegationBudget())

    async def run():
        with contexts.agent_execution(frame), credentials.credential_continuation(env.descriptor):
            question = [ChatMessageContent(role="user", content="What does the handbook say to check first?")]
            return [
                str(item.message.content)
                async for item in env.continuation.stream_credential_agent(agent, question)
            ]

    return "".join(asyncio.run(run()))


def _logged(monkeypatch, module):
    records = []
    monkeypatch.setattr(module, "log_event", lambda message, **kwargs: records.append(kwargs.get("extra") or {}))
    return records


def _findings(ledger):
    return [
        {name: entry.get(name) for name in ("code", "rule", "outcome", "count", "unrecorded")}
        for entry in ledger.entries(kind="finding")
    ]


class Telemetry:
    """A configured read-only action, as the loader binds one to its manifest."""

    def __init__(self, effects):
        self.manifest = bind_action_origin(
            {"id": "action-2", "name": "mission_telemetry", "type": "yamcs"}, "personal", "actor",
        )
        self.effects = effects

    @kernel_function(description="List the mission's parameters.")
    def list_parameters(self) -> str:
        self.effects.append("read")
        return json.dumps({"rows": [{"qualified_name": "/YSS/SIMULATOR/BatteryVoltage1"}]})


class Documents:
    """A configured native Document Search action, as the loader binds one to its manifest."""

    def __init__(self, effects):
        self.manifest = bind_action_origin(
            {"id": "action-5", "name": "exercise_documents", "type": "document_search"}, "personal", "actor",
        )
        self.effects = effects

    @kernel_function(description="Search the exercise documents.")
    def search_documents(self, query: str) -> str:
        self.effects.append("search")
        return json.dumps({"results": [{"file_name": "handbook.md", "chunk_text": "Warning below 26.5 V."}]})


# --- 4a: a decline when the turn gave the agent web results --------------------------------


def test_the_first_decline_with_web_results_is_returned_and_a_second_stands(input_runtime, monkeypatch):
    """AGT-05: the agent declined a question its web results answered."""
    assert_app_version_at_least(IMPLEMENTED_VERSION)
    env = input_runtime
    logged = _logged(monkeypatch, agent_scope_plugin)
    env.descriptor["web_result_count"] = 4
    env.runtime.replies = [
        _call("AgentScope-decline_request", EXPLANATION, "decline-1"),
        _call("AgentScope-decline_request", EXPLANATION, "decline-2"),
    ]
    ledger = TurnLedger()
    with ledger_scope(ledger):
        result = asyncio.run(env.invoke())
    assert str(result)
    after_first, after_second = env.runtime.requests[1], env.runtime.requests[2]
    finding = '{"finding": {"error_code": "web_results_provided", "declined": false, "web_result_count": 4, ' \
              '"decline_stands_if_called_again": true}}'
    assert finding in after_first
    assert '{"declined": true, "code": "outside_agent_scope"}' in after_second
    assert _findings(ledger) == [{
        "code": "web_results_provided", "rule": "first_decline_in_invocation", "outcome": "asked_again",
        "count": 1, "unrecorded": None,
    }]
    # Flags and counts only: never the explanation.
    assert [record.get("finding_code") or record.get("decline_code") for record in logged] == [
        "web_results_provided", "outside_agent_scope",
    ]
    assert logged[0]["web_results_provided"] is True and logged[0]["web_result_count"] == 4
    assert EXPLANATION["explanation"] not in str(logged)


def test_only_the_agent_given_web_results_is_told_of_them(input_runtime, monkeypatch):
    env = input_runtime
    _logged(monkeypatch, agent_scope_plugin)
    contexts = env.runtime.contexts
    credentials = importlib.import_module("functions_action_credentials")
    plugin = agent_scope_plugin.AgentScopePlugin()
    root = contexts.AgentExecutionFrame(env.identity, {"id": "reader"}, contexts.DelegationBudget())

    def decline(frame, descriptor):
        with contexts.agent_execution(frame), credentials.credential_continuation(descriptor):
            return json.loads(plugin.decline(EXPLANATION["explanation"]))

    assert decline(root, {"web_result_count": 2})["finding"]["web_result_count"] == 2
    # A delegated agent was not given the person's web results; no count, or none, is no finding.
    assert decline(replace(root, depth=1), {"web_result_count": 2}) == {"declined": True, "code": "outside_agent_scope"}
    assert decline(root, {"web_result_count": 0})["declined"] is True
    assert decline(root, {"web_result_count": "2"})["declined"] is True
    assert decline(root, {})["declined"] is True


# --- 4c: a question while the agent's own sources are unread -------------------------------


def test_read_sources_are_typed_from_the_agent_configuration():
    effects = []
    kernel = SimpleNamespace(plugins={})
    agent = SimpleNamespace(kernel=kernel, assigned_knowledge_scope=describe_assigned_knowledge({"other_settings": {
        "assigned_knowledge": {"enabled": True, "document_ids": ["d1", "d2"], "tags": ["t"],
                               "scopes": {"personal": True, "group_ids": [], "public_workspace_ids": []}},
    }}))

    def plugin(instance, *names):
        return SimpleNamespace(functions={name: SimpleNamespace(method=getattr(instance, name)) for name in names})

    writer = Telemetry(effects)
    writer.manifest = bind_action_origin({"id": "action-3", "name": "ticket_writer", "type": "openapi"}, "personal", "actor")
    search = Telemetry(effects)
    search.manifest = bind_action_origin({"id": "action-4", "name": "documents", "type": "document_search"}, "personal", "actor")
    kernel.plugins.update({
        "telemetry": plugin(Telemetry(effects), "list_parameters"),
        "writer": plugin(writer, "list_parameters"),
        "search": plugin(search, "list_parameters"),
        "Time": SimpleNamespace(functions={"now": SimpleNamespace(method=lambda: None)}),
    })
    sources = describe_read_sources(agent)
    assert sources["assigned_knowledge"]["enabled"] is True and sources["assigned_knowledge"]["document_count"] == 2
    # Only actions whose stored type reads: not a write-capable action, not a built-in plugin.
    # The native Document Search is marked: an agent that has one has documents to read first.
    assert sources["read_actions"] == [
        {"plugin_name": "telemetry", "name": "mission_telemetry", "searches_documents": False},
        {"plugin_name": "search", "name": "documents", "searches_documents": True},
    ]
    assert "d1" not in str(sources)
    agent.assigned_knowledge_scope = {**sources["assigned_knowledge"], "enabled": False}
    assert describe_read_sources(agent)["assigned_knowledge"] is None
    assert describe_read_sources(SimpleNamespace()) == {"assigned_knowledge": None, "read_actions": []}


def test_the_first_question_with_unread_sources_is_returned_and_asked_again_opens(input_runtime, monkeypatch):
    """AGT-01, AGT-06, NASA-02: the agent asked the person before reading its own sources."""
    assert_app_version_at_least(IMPLEMENTED_VERSION)
    env = input_runtime
    logged = _logged(monkeypatch, user_input_plugin)
    effects = []
    env.kernel.add_plugin(Telemetry(effects), plugin_name="telemetry")
    question = {"specification": json.dumps(question_spec())}
    env.runtime.replies = [
        _call("UserInput-request_user_input", question, "question-1"),
        _call("UserInput-request_user_input", question, "question-2"),
    ]
    ledger = TurnLedger()
    with ledger_scope(ledger), pytest.raises(env.stop) as stopped:
        asyncio.run(env.invoke())
    result_tag = '<function_result id="question-1" name="UserInput-request_user_input">'
    finding = json.loads(env.runtime.requests[1].split(result_tag)[1].split("</function_result>")[0])
    assert finding == _sources_finding("question")
    # Asked again, the question opened; nothing was read on the agent's behalf.
    assert stopped.value.input_request["id"] and effects == [] and env.effects == []
    assert _findings(ledger) == [{
        "code": "knowledge_not_consulted", "rule": "first_end_of_invocation", "outcome": "asked_again",
        "count": 1, "unrecorded": None,
    }]
    record = next(record for record in logged if record.get("finding_code") == "knowledge_not_consulted")
    assert record["held"] == "question" and record["stage"] == "user_input_request"
    assert record["assigned_knowledge_enabled"] is False and record["knowledge_result_count"] is None
    assert record["actions_not_called_count"] == 1
    assert "mission_telemetry" not in str(logged)

    # The form's continuation replays the question it paused on: the answer goes to the agent,
    # not a second finding, because the restored thread holds both questions.
    env.owner.answer_request("actor", stopped.value.input_request["id"], ANSWERS)
    env.descriptor["resume"] = True
    env.runtime.replies = []
    with ledger_scope(ledger):
        assert str(asyncio.run(env.invoke()))
    resumed = env.runtime.requests[-1]
    assert "Partners" in resumed and resumed.count("knowledge_not_consulted") == 1
    assert len(_findings(ledger)) == 1


def test_a_question_after_the_agent_read_its_sources_opens_at_once(input_runtime, monkeypatch):
    env = input_runtime
    _logged(monkeypatch, user_input_plugin)
    effects = []
    env.kernel.add_plugin(Telemetry(effects), plugin_name="telemetry")
    env.runtime.replies = [
        _call("telemetry-list_parameters", {}, "read-1"),
        _call("UserInput-request_user_input", {"specification": json.dumps(question_spec())}, "question-1"),
    ]
    with pytest.raises(env.stop):
        asyncio.run(env.invoke())
    assert effects == ["read"]
    assert all("knowledge_not_consulted" not in request for request in env.runtime.requests)


def test_the_finding_is_due_once_while_the_agent_has_not_consulted_its_sources(monkeypatch):
    continuation = importlib.import_module("functions_action_credential_continuation")
    logged = _logged(monkeypatch, user_input_plugin)
    knowledge = {"enabled": True, "document_count": 3, "tag_count": 0}
    sources = {"assigned_knowledge": knowledge, "read_actions": [TELEMETRY_ACTION]}
    # Typed from the agent's configuration, its call record and the turn's document results.
    assert unconsulted_sources(sources, ()) == {
        "assigned_knowledge": knowledge, "knowledge_result_count": None, "actions_not_called": [TELEMETRY_ACTION],
    }
    assert unconsulted_sources(sources, (), knowledge_result_count=0)["knowledge_result_count"] == 0
    # With no Document Search action: consulted once it called a read action, or the chat's
    # search gave it documents (NASA-01: the person selected the handbook).
    assert unconsulted_sources(sources, [("telemetry", "list_parameters")]) is None
    assert unconsulted_sources(sources, (), knowledge_result_count=4) is None
    # With one, documents come first (run 18A AGT-01 read telemetry, then wrote that the handbook
    # was missing): still due after the telemetry read, listing only what it has not called.
    both = {**sources, "read_actions": [TELEMETRY_ACTION, DOCUMENTS_ACTION]}
    assert unconsulted_sources(both, [("telemetry", "list_parameters")])["actions_not_called"] == [DOCUMENTS_ACTION]
    assert unconsulted_sources(both, [("documents", "search_documents")]) is None
    assert unconsulted_sources(both, [("telemetry", "list_parameters")], knowledge_result_count=9) is None
    # Nothing to search with: knowledge alone, which the chat searches before the agent runs.
    assert unconsulted_sources({"assigned_knowledge": knowledge, "read_actions": []}, ()) is None
    assert unconsulted_sources(None, ()) is None
    # Once per invocation: not after a question or a typed decline, either of which ends it,
    # nor after the finding was given for a reply.
    journal = SimpleNamespace(
        read_sources=sources, calls=[], findings=[], interaction_plugins=frozenset({"UserInput", "AgentScope"}),
    )
    token = continuation._journal.set(journal)
    try:
        plugin = user_input_plugin.UserInputPlugin(sources_finding=continuation.knowledge_finding_due)
        assert json.loads(plugin._sources_finding())["finding"]["assigned_knowledge"] == knowledge
        for ending in (("UserInput", "request_user_input"), ("AgentScope", "decline_request")):
            journal.calls[:] = [ending]
            assert continuation.knowledge_finding_due() is None and plugin._sources_finding() is None
        journal.calls.clear()
        journal.findings.append("knowledge_not_consulted")
        assert continuation.knowledge_finding_due() is None
        # Not the chat's agent: an orchestration step or a delegated agent has no read sources set.
        journal.findings.clear()
        journal.read_sources = None
        assert continuation.knowledge_finding_due() is None
    finally:
        continuation._journal.reset(token)
    assert logged[0]["assigned_knowledge_enabled"] is True
    # A plugin built without an agent returns nothing; it imports nothing from the continuation,
    # which imports it (an import cycle, caught in CI).
    assert user_input_plugin.UserInputPlugin()._sources_finding() is None
    source = Path(user_input_plugin.__file__).read_text(encoding="utf-8")
    assert "functions_action_credential_continuation" not in source


def test_a_reply_before_the_agent_read_its_sources_goes_back_and_written_again_stands(input_runtime, monkeypatch):
    """Run 18A AGT-01 and AGT-06: the agent wrote that the handbook was missing, unsearched."""
    assert_app_version_at_least(IMPLEMENTED_VERSION)
    env = input_runtime
    logged = _logged(monkeypatch, user_input_plugin)
    effects = []
    env.kernel.add_plugin(Telemetry(effects), plugin_name="telemetry")
    env.runtime.replies = [_text("No selected handbook is available."), _text("The handbook was not found.")]
    ledger = TurnLedger()
    with ledger_scope(ledger):
        result = asyncio.run(env.invoke())
    # Written again, the reply stands. The first reply stays in the thread, beside the finding.
    assert str(result) == "The handbook was not found." and len(env.runtime.requests) == 2
    assert "No selected handbook is available." in env.runtime.requests[1]
    assert json.dumps(_sources_finding("reply"), ensure_ascii=True) in env.runtime.requests[1]
    assert effects == [] and env.effects == []
    assert _findings(ledger) == [{
        "code": "knowledge_not_consulted", "rule": "first_end_of_invocation", "outcome": "asked_again",
        "count": 1, "unrecorded": None,
    }]
    record = next(record for record in logged if record.get("finding_code") == "knowledge_not_consulted")
    assert record["held"] == "reply" and record["stage"] == "agent_reply"
    assert record["actions_not_called_count"] == 1
    assert "mission_telemetry" not in str(logged) and "handbook" not in str(logged)


def test_a_reply_after_a_read_or_with_knowledge_results_is_delivered_at_once(input_runtime, monkeypatch):
    env = input_runtime
    _logged(monkeypatch, user_input_plugin)
    effects = []
    env.kernel.add_plugin(Telemetry(effects), plugin_name="telemetry")
    env.runtime.replies = [_call("telemetry-list_parameters", {}, "read-1"), _text("Below 26.5 V.")]
    assert str(asyncio.run(env.invoke())) == "Below 26.5 V."
    assert effects == ["read"] and len(env.runtime.requests) == 2
    # The chat's search gave the agent document results (run 18A NASA-01): it consulted them.
    env.descriptor["knowledge_result_count"] = 3
    env.runtime.replies = [_text("The handbook says to check the timestamp first.")]
    assert str(asyncio.run(env.invoke())) == "The handbook says to check the timestamp first."
    assert len(env.runtime.requests) == 3
    assert all("knowledge_not_consulted" not in request for request in env.runtime.requests)


def test_an_agent_that_can_search_documents_has_consulted_its_sources_once_it_has_them(input_runtime, monkeypatch):
    """Run 18A AGT-01: it read telemetry, then wrote that the handbook was missing, unsearched."""
    env = input_runtime
    _logged(monkeypatch, user_input_plugin)
    effects = []
    env.kernel.add_plugin(Telemetry(effects), plugin_name="telemetry")
    env.kernel.add_plugin(Documents(effects), plugin_name="documents")
    env.runtime.replies = [
        _call("telemetry-list_parameters", {}, "read-1"),
        _text("No selected handbook is available."),
        _call("documents-search_documents", {"query": "battery warning"}, "search-1"),
        _text("Below 26.5 V; check the timestamp first."),
    ]
    assert str(asyncio.run(env.invoke())) == "Below 26.5 V; check the timestamp first."
    assert effects == ["read", "search"] and len(env.runtime.requests) == 4
    # The finding lists only the Document Search it had not called.
    returned = _sources_finding("reply", actions_not_called=[DOCUMENTS_ACTION])
    assert json.dumps(returned, ensure_ascii=True) in env.runtime.requests[2]
    # With documents from the chat's search, the telemetry answer is delivered at once.
    env.descriptor["knowledge_result_count"] = 9
    env.runtime.replies = [_call("telemetry-list_parameters", {}, "read-2"), _text("Below 26.5 V.")]
    assert str(asyncio.run(env.invoke())) == "Below 26.5 V."
    assert len(env.runtime.requests) == 6
    assert all("knowledge_not_consulted" not in request for request in env.runtime.requests[4:])


def test_a_reply_after_a_typed_decline_is_delivered_at_once(input_runtime, monkeypatch):
    """Run 18A AGT-03 declined through AgentScope: the decline ended the invocation."""
    env = input_runtime
    _logged(monkeypatch, user_input_plugin)
    _logged(monkeypatch, agent_scope_plugin)
    env.kernel.add_plugin(Telemetry([]), plugin_name="telemetry")
    env.runtime.replies = [
        _call("AgentScope-decline_request", EXPLANATION, "decline-1"),
        _text("Launch schedules are outside this exercise review."),
    ]
    assert str(asyncio.run(env.invoke())) == "Launch schedules are outside this exercise review."
    assert len(env.runtime.requests) == 2
    assert '{"declined": true, "code": "outside_agent_scope"}' in env.runtime.requests[1]
    assert all("knowledge_not_consulted" not in request for request in env.runtime.requests)


def test_only_the_agent_the_chat_turn_was_sent_to_is_given_the_finding(input_runtime, monkeypatch):
    env = input_runtime
    _logged(monkeypatch, user_input_plugin)
    contexts = env.runtime.contexts
    credentials = importlib.import_module("functions_action_credentials")
    question = [ChatMessageContent(role="user", content="What does the handbook say?")]

    def reply(descriptor, depth=0):
        kernel, agent = env.make_agent()
        kernel.add_plugin(Telemetry([]), plugin_name="telemetry")
        frame = contexts.AgentExecutionFrame(env.identity, {"id": "reader"}, contexts.DelegationBudget(), depth=depth)
        env.runtime.replies = [_text("No handbook is available.")]
        with contexts.agent_execution(frame), credentials.credential_continuation(descriptor):
            return str(asyncio.run(env.continuation.invoke_credential_agent(agent, question)))

    # A delegated agent, an orchestration step, or an agent not offered the question function.
    assert reply(env.descriptor, depth=1) == "No handbook is available."
    assert reply({**env.descriptor, "mode": "orchestration"}) == "No handbook is available."
    assert reply({**env.descriptor, "user_input_enabled": False}) == "No handbook is available."
    assert all("knowledge_not_consulted" not in request for request in env.runtime.requests)


def test_a_question_after_a_returned_reply_opens_and_the_thread_keeps_the_record(input_runtime, monkeypatch):
    env = input_runtime
    _logged(monkeypatch, user_input_plugin)
    env.kernel.add_plugin(Telemetry([]), plugin_name="telemetry")
    question = {"specification": json.dumps(question_spec())}
    env.runtime.replies = [_text("Please select the handbook."), _call("UserInput-request_user_input", question, "q-1")]
    ledger = TurnLedger()
    with ledger_scope(ledger), pytest.raises(env.stop) as stopped:
        asyncio.run(env.invoke())
    # The finding was the invocation's first end: the question opened at once.
    assert stopped.value.input_request["id"] and len(_findings(ledger)) == 1
    saved = env.state.read("actor", env.descriptor["checkpoint_id"])["value"]["root"]["history"]
    restored = ChatHistory.restore_chat_history(saved)
    assert env.continuation._thread_findings(restored) == ["knowledge_not_consulted"]
    # After the form the restored thread holds the record: the reply the answer leads to stands.
    env.owner.answer_request("actor", stopped.value.input_request["id"], ANSWERS)
    env.descriptor["resume"] = True
    env.runtime.replies = [_text("Here is the brief for the partners.")]
    with ledger_scope(ledger):
        assert str(asyncio.run(env.invoke())) == "Here is the brief for the partners."
    assert len(_findings(ledger)) == 1 and env.runtime.requests[-1].count("knowledge_not_consulted") == 1


def test_a_streamed_reply_is_held_while_no_source_is_read(input_runtime, monkeypatch):
    """The held reply is never streamed; text before a read reaches the page once it is made."""
    env = input_runtime
    _logged(monkeypatch, user_input_plugin)
    effects = []
    script = [["No selected handbook ", "is available."], [_read_call()], ["Below 26.5 V; ", "check the timestamp."]]
    assert _streamed(env, monkeypatch, script, effects) == "Below 26.5 V; check the timestamp."
    assert effects == ["read"] and len(env.runtime.requests) == 3
    assert json.dumps(_sources_finding("reply"), ensure_ascii=True) in env.runtime.requests[1]
    # Text written before the agent's read is held until the read, then delivered in order.
    effects.clear()
    before = len(env.runtime.requests)
    script = [["Checking the handbook. ", _read_call()], ["Below 26.5 V."]]
    assert _streamed(env, monkeypatch, script, effects) == "Checking the handbook. Below 26.5 V."
    assert effects == ["read"] and len(env.runtime.requests) == before + 2
    assert all("knowledge_not_consulted" not in request for request in env.runtime.requests[before:])


# --- 4d: the turn's facts, and the rows a reply names ---------------------------------------


def test_the_turn_gives_its_agent_the_web_result_count_and_the_owed_file(monkeypatch):
    seen = []
    with stubbed_app_imports():
        # A copy imported here, under the stubs, is not left for later tests.
        monkeypatch.delitem(sys.modules, "agent_delegation_runtime", raising=False)
        delegation = importlib.import_module("agent_delegation_runtime")
        contexts = importlib.import_module("agent_execution_context")
        credentials = importlib.import_module("functions_action_credentials")
        continuation = importlib.import_module("functions_action_credential_continuation")

        async def invoke(agent, messages, **kwargs):
            seen.append((agent, dict(credentials._continuation.get())))
            return "Reply."

        async def close(kernel):
            return None

        built = SimpleNamespace(name="built")
        monkeypatch.setattr(continuation, "invoke_credential_agent", invoke)
        monkeypatch.setattr(delegation, "resolve_delegation_agent", lambda reference, **kwargs: dict(reference))
        monkeypatch.setattr(delegation, "_build_local_agent", lambda *args, **kwargs: (SimpleNamespace(services={}), built))
        monkeypatch.setattr(delegation, "close_agent_resources", close)
        shared = SimpleNamespace(name="shared")

        def run(**values):
            execution = delegation.AgentExecution(
                shared, {"id": "reader", "name": "Reader"}, settings={},
                identity=contexts.ExecutionIdentity("actor", "conversation"), **values,
            )
            asyncio.run(execution.invoke([]))
            return seen[-1]

        agent, descriptor = run(web_result_count=3)
        assert agent is shared and descriptor["web_result_count"] == 3 and "owed_file_format" not in descriptor
        # A reply that owes a file runs on a kernel built for its invocation, and says so.
        agent, descriptor = run(owed_file_format=" CSV ")
        assert agent is built and descriptor["owed_file_format"] == "csv" and "web_result_count" not in descriptor
        assert "web_result_count" not in run(web_result_count="3")[1]
        # The document results the chat's search gave the agent, zero included.
        assert run(knowledge_result_count=0)[1]["knowledge_result_count"] == 0
        assert "knowledge_result_count" not in run(knowledge_result_count="2")[1]
        assert "knowledge_result_count" not in run()[1]
    # The streaming chat route passes all three, after its searches ran.
    flat = " ".join(CHAT_ROUTE_FILE.read_text(encoding="utf-8").split())
    assert "web_result_count=( len(web_search_citations_list or []) if web_search_enabled else None )," in flat
    assert "owed_file_format=requested_streamed_file_format or None," in flat
    # Whatever selected the documents: the person, or the agent's assigned knowledge.
    assert "knowledge_result_count=len(search_results or [])," in flat


def test_the_file_function_is_offered_only_to_the_agent_whose_reply_owes_a_file(input_runtime):
    env = input_runtime
    env.runtime.replies = []
    # No file owed: not offered.
    asyncio.run(env.invoke())
    assert "GeneratedFile" not in env.kernel.plugins
    # A workflow's agent is not interactive: not offered.
    env.descriptor["owed_file_format"] = "csv"
    contexts = env.runtime.contexts
    with contexts.workflow_identity_scope(env.identity):
        asyncio.run(env.invoke())
    assert "GeneratedFile" not in env.kernel.plugins
    # A delegated agent's results are not the file's rows: not offered.
    kernel, agent = env.make_agent()
    credentials = importlib.import_module("functions_action_credentials")
    child = contexts.AgentExecutionFrame(env.identity, {"id": "reader"}, contexts.DelegationBudget(), depth=1)
    with contexts.agent_execution(child), credentials.credential_continuation(env.descriptor):
        asyncio.run(env.continuation.invoke_credential_agent(agent, [ChatMessageContent(role="user", content="Go.")]))
    assert "GeneratedFile" not in kernel.plugins
    # The agent the turn was sent to, whose reply owes the file: offered.
    asyncio.run(env.invoke())
    assert "GeneratedFile" in env.kernel.plugins


def test_an_agent_names_its_action_result_as_the_file_rows(input_runtime, monkeypatch):
    """NASA-02 turn 3: the agent filtered a spreadsheet and wrote prose; now it can name the rows."""
    env = input_runtime
    logged = _logged(monkeypatch, generated_file_plugin)
    env.descriptor["owed_file_format"] = "csv"
    # Kept before a form on one side, captured in this invocation on the other.
    env.descriptor["retained_agent_citations"] = [FILTER_CITATION]
    monkeypatch.setattr(env.owner, "_services", replace(env.owner._services, capture_citations=lambda frame: []))
    env.runtime.replies = [
        _call("GeneratedFile-use_action_result", {"function_name": "list_events"}, "name-1"),
        _call("GeneratedFile-use_action_result", {"function_name": "filter_rows"}, "name-2"),
    ]
    ledger = TurnLedger()
    with ledger_scope(ledger):
        asyncio.run(env.invoke())
    assert "GeneratedFile" in env.kernel.plugins
    assert '"error_code": "function_not_called", "selected": false, "nameable_functions": ["filter_rows"]' in (
        env.runtime.requests[1]
    )
    assert ('{"selected": true, "function_name": "filter_rows", "plugin_name": "TabularProcessingPlugin", '
            '"row_count": 5, "call_count": 1, "columns": ["Requirement", "Status"], "rows_truncated": false}'
            ) in env.runtime.requests[2]
    assert _findings(ledger) == [{
        "code": "function_not_called", "rule": "named_action_result", "outcome": "asked_again",
        "count": 1, "unrecorded": None,
    }]
    assert [record["selected"] for record in logged] == [False, True]
    assert logged[0]["nameable_function_count"] == 1 and logged[1]["row_count"] == 5
    # Counts and codes only: no function, column or row.
    assert "filter_rows" not in str(logged) and "Requirement" not in str(logged)


def _owed_file_helpers(withheld=False):
    namespace = {
        "REPLY_NO_FILE_NOTE": REPLY_NO_FILE_NOTE, "ACTION_FILE_EXPORT": "file_export",
        "has_generated_file_output": exports.has_generated_file_output,
        "action_withheld": lambda message, action, conversation_id=None: withheld,
    }
    tree = ast.parse(CHAT_ROUTE_FILE.read_text(encoding="utf-8"), filename=str(CHAT_ROUTE_FILE))
    nodes = [node for node in tree.body if (
        isinstance(node, ast.FunctionDef) and node.name in {
            "resolve_owed_file_outcome", "note_owed_file_not_made",
            "_generated_output_failed", "_generated_output_attached", "_generated_output_pending",
        }
    ) or (isinstance(node, ast.Assign) and any(getattr(target, "id", "") == "OWED_FILE_NOTE_FORMATS" for target in node.targets))]
    assert len(nodes) == 6
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(CHAT_ROUTE_FILE), "exec"), namespace)
    return namespace["resolve_owed_file_outcome"], namespace["note_owed_file_not_made"]


def test_a_reply_that_owed_a_file_and_got_none_says_so():
    """NASA-02 turn 3: the reply said its CSV was attached, and none was made."""
    resolve, note = _owed_file_helpers()
    claim = "The filtered exceptions are attached as a CSV."
    outcome = resolve("csv", [], "Put the exceptions in a CSV.", "c1")
    assert outcome == {"owed_file_format": "csv", "file_created": False, "file_pending": False,
                       "file_failure_reported": False, "file_export_withheld": False}
    assert note(claim, outcome) == f"{claim}\n\n{REPLY_NO_FILE_NOTE.format(output_format='CSV')}"
    # Made, failed visibly, withheld, not owed, or empty: the reply is left as it is.
    made = resolve("csv", [{"output_format": "csv", "file_name": "exceptions.csv",
                            "artifact_message_id": "c1_generated_file_1"}], "m", "c1")
    assert made["file_created"] is True and note(claim, made) == claim
    failed = resolve("csv", [{"output_format": "csv", "status": "failed"}], "m", "c1")
    assert failed["file_failure_reported"] is True and failed["file_created"] is False and note(claim, failed) == claim
    withheld_resolve, _note = _owed_file_helpers(withheld=True)
    assert note(claim, withheld_resolve("csv", [], "m", "c1")) == claim
    assert resolve("md", [], "m", "c1")["owed_file_format"] is None and note(claim, resolve("", [], "m", "c1")) == claim
    assert note("  ", outcome) == "  "
    # A JSON file made for a CSV request is not the CSV it owed.
    assert resolve("csv", [{"output_format": "json"}], "m", "c1")["file_created"] is False


def test_both_routes_save_the_owed_file_outcome():
    source = CHAT_ROUTE_FILE.read_text(encoding="utf-8")
    streaming = source[source.index("owed_file_outcome = resolve_owed_file_outcome("):]
    assert "accumulated_content = note_owed_file_not_made(accumulated_content, owed_file_outcome)" in streaming
    assert "{'generated_file_outcome': owed_file_outcome}" in source
    finalize = source[source.index("def finalize_resumed_agent_reply("):]
    finalize = finalize[:finalize.index("\ndef ")]
    assert "content = note_owed_file_not_made(content, outcome)" in finalize
    assert "**outcome," in finalize
    form = (SINGLE_APP_DIR / "route_backend_user_input.py").read_text(encoding="utf-8")
    assert "finalize_resumed_agent_reply" in form


def test_no_request_phrase_or_earlier_turn_chooses_a_file_rows():
    for removed in (
        "_question_requests_unchanged_copy", "_question_requires_derived_output", "_question_requests_serialization",
        "PASSTHROUGH_DERIVED_OUTPUT_PATTERNS", "PASSTHROUGH_COPY_PATTERNS", "PASSTHROUGH_SERIALIZE_PATTERNS",
        "evaluate_generated_file_passthrough_eligibility", "extract_authorized_function_result_rows",
        "select_prior_turn_action_citations",
    ):
        assert not hasattr(exports, removed), removed
    source = CHAT_ROUTE_FILE.read_text(encoding="utf-8")
    assert "prior_function_results_loader" not in source and "_load_prior_turn_function_results" not in source


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
