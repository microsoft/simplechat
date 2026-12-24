#!/usr/bin/env python3
# test_agent_paths_run18.py
"""
Functional test for the run 18 agent-path fixes.
Version: 1.0.332
Implemented in: 1.0.90
The owed-file outcome holds one entry per owed file from: 1.0.332
The knowledge_not_consulted finding replaced by the agent's own document search: 1.0.160

This test ensures that:
- the first AgentScope.decline_request in an invocation whose turn gave the agent web results
  goes back to the agent as the typed finding web_results_provided, with the result count, one
  ledger entry and a log of flags and counts; a decline made again stands (AGT-05);
- a chat agent's question opens when it asks, and its reply is delivered when it writes it,
  whatever it has read. From 1.0.90 to 1.0.149 the first end of an invocation before the agent
  had consulted its own sources went back to it as the typed finding knowledge_not_consulted;
  in run 21 no agent searched after it and one lost its reply. The agent's own Document Search
  action is now run for the request before its first model call, which
  test_run21_agent_sources.py covers on the run 21 turns;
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
    AuthorRole, ChatMessageContent, FunctionCallContent, StreamingChatMessageContent,
)
from semantic_kernel.functions import kernel_function  # noqa: E402

from agent_interaction_contracts import REPLY_NO_FILE_NOTE  # noqa: E402
from action_runtime_contracts import register_action_plugin  # noqa: E402
from functions_action_manifest import bind_action_origin  # noqa: E402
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


def _register(kernel, action):
    """Register a configured action as the loader does: by its trusted manifest."""
    return register_action_plugin(kernel, action, action.manifest)


def _read_call():
    return FunctionCallContent(id="read-1", index=0, name="mission_telemetry-list_parameters", arguments="{}")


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
    _register(kernel, Telemetry(effects))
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


# --- 4c: a question and a reply are not held for what the agent has read ---------------------
#
# From 1.0.90 to 1.0.149 the first question or reply of an invocation before the agent had
# consulted its own sources was returned to it with knowledge_not_consulted. From 1.0.160 the
# agent's own Document Search action is run for the request instead, and nothing is returned.


def test_a_question_opens_when_the_agent_asks_it(input_runtime, monkeypatch):
    """A question before any read opens at once: nothing is returned to the agent first."""
    assert_app_version_at_least(IMPLEMENTED_VERSION)
    env = input_runtime
    logged = _logged(monkeypatch, user_input_plugin)
    effects = []
    _register(env.kernel, Telemetry(effects))
    question = {"specification": json.dumps(question_spec())}
    env.runtime.replies = [_call("UserInput-request_user_input", question, "question-1")]
    ledger = TurnLedger()
    with ledger_scope(ledger), pytest.raises(env.stop) as stopped:
        asyncio.run(env.invoke())
    assert stopped.value.input_request["id"] and len(env.runtime.requests) == 1
    assert effects == [] and _findings(ledger) == []
    assert [record["stage"] for record in logged] == ["user_input_offer", "user_input_request"]
    # After the answer the agent continues from it; no finding is in its thread.
    env.owner.answer_request("actor", stopped.value.input_request["id"], ANSWERS)
    env.descriptor["resume"] = True
    env.runtime.replies = []
    with ledger_scope(ledger):
        assert str(asyncio.run(env.invoke()))
    resumed = env.runtime.requests[-1]
    assert "Partners" in resumed and "knowledge_not_consulted" not in resumed
    assert _findings(ledger) == []


def test_a_question_after_a_read_opens(input_runtime, monkeypatch):
    env = input_runtime
    _logged(monkeypatch, user_input_plugin)
    effects = []
    _register(env.kernel, Telemetry(effects))
    env.runtime.replies = [
        _call("mission_telemetry-list_parameters", {}, "read-1"),
        _call("UserInput-request_user_input", {"specification": json.dumps(question_spec())}, "question-1"),
    ]
    with pytest.raises(env.stop):
        asyncio.run(env.invoke())
    assert effects == ["read"]


def test_a_reply_is_delivered_whatever_the_agent_read(input_runtime, monkeypatch):
    """Nothing reads the reply or holds it for what the agent called."""
    assert_app_version_at_least(IMPLEMENTED_VERSION)
    env = input_runtime
    _logged(monkeypatch, user_input_plugin)
    effects = []
    _register(env.kernel, Telemetry(effects))
    ledger = TurnLedger()
    # Before any read: one model call, and the reply is the result.
    env.runtime.replies = [_text("No selected handbook is available.")]
    with ledger_scope(ledger):
        assert str(asyncio.run(env.invoke())) == "No selected handbook is available."
    assert len(env.runtime.requests) == 1 and effects == []
    # After a read.
    env.runtime.replies = [_call("mission_telemetry-list_parameters", {}, "read-1"), _text("Below 26.5 V.")]
    with ledger_scope(ledger):
        assert str(asyncio.run(env.invoke())) == "Below 26.5 V."
    assert effects == ["read"] and len(env.runtime.requests) == 3
    assert _findings(ledger) == []
    assert all("knowledge_not_consulted" not in request for request in env.runtime.requests)


def test_a_reply_after_a_typed_decline_is_delivered_at_once(input_runtime, monkeypatch):
    """Run 18A AGT-03 declined through AgentScope: the decline ended the invocation."""
    env = input_runtime
    _logged(monkeypatch, user_input_plugin)
    _logged(monkeypatch, agent_scope_plugin)
    _register(env.kernel, Telemetry([]))
    env.runtime.replies = [
        _call("AgentScope-decline_request", EXPLANATION, "decline-1"),
        _text("Launch schedules are outside this exercise review."),
    ]
    assert str(asyncio.run(env.invoke())) == "Launch schedules are outside this exercise review."
    assert len(env.runtime.requests) == 2
    assert '{"declined": true, "code": "outside_agent_scope"}' in env.runtime.requests[1]


def test_a_streamed_reply_reaches_the_page_as_it_is_written(input_runtime, monkeypatch):
    """A reply is held only while it follows a refused call: here it streams, before and after a read."""
    env = input_runtime
    _logged(monkeypatch, user_input_plugin)
    effects = []
    script = [["No selected handbook ", "is available."]]
    assert _streamed(env, monkeypatch, script, effects) == "No selected handbook is available."
    assert effects == [] and len(env.runtime.requests) == 1
    script = [["Checking the handbook. ", _read_call()], ["Below 26.5 V."]]
    assert _streamed(env, monkeypatch, script, effects) == "Checking the handbook. Below 26.5 V."
    assert effects == ["read"] and len(env.runtime.requests) == 3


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
        # A Word document owed is a file owed too (from 1.0.332): the record's first file, and the
        # record itself, kept for the form's continuation.
        record = {"contract_version": "request-intent-v2", "files": [{"format": "docx", "format_named": True}]}
        agent, descriptor = run(owed_file_format="docx", request_intent=record)
        assert agent is built and descriptor["owed_file_format"] == "docx"
        assert descriptor["request_intent"] == record and descriptor["request_intent"] is not record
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
        _call("GeneratedFile-use_action_result", {"results": [{"function_name": "list_events"}]}, "name-1"),
        _call("GeneratedFile-use_action_result", {"results": [{"function_name": "filter_rows"}]}, "name-2"),
    ]
    ledger = TurnLedger()
    with ledger_scope(ledger):
        asyncio.run(env.invoke())
    assert "GeneratedFile" in env.kernel.plugins
    assert '"error_code": "function_not_called", "selected": false' in env.runtime.requests[1]
    assert ('"nameable_results": [{"turn": 0, "function_name": "filter_rows", "plugin_name": "TabularProcessingPlugin", '
            '"call_count": 1, "row_count": 5, "columns": ["Requirement", "Status"], "calls_differ_by": []}]'
            ) in env.runtime.requests[1]
    assert ('{"selected": true, "row_count": 5, "columns": ["Requirement", "Status"], "column_count": 2, '
            '"rows_truncated": false, "results": [{"function_name": "filter_rows", '
            '"plugin_name": "TabularProcessingPlugin", ') in env.runtime.requests[2]
    assert _findings(ledger) == [{
        "code": "function_not_called", "rule": "named_action_result", "outcome": "asked_again",
        "count": 1, "unrecorded": None,
    }]
    assert [record["selected"] for record in logged] == [False, True]
    assert logged[0]["nameable_result_count"] == 1 and logged[1]["row_count"] == 5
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
            "resolve_owed_file_outcome", "note_owed_file_not_made", "owed_files_not_made",
            "_generated_output_failed", "_generated_output_attached", "_generated_output_pending",
        }
    ) or (isinstance(node, ast.Assign) and any(getattr(target, "id", "") == "OWED_FILE_NOTE_FORMATS" for target in node.targets))]
    assert len(nodes) == 7
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(CHAT_ROUTE_FILE), "exec"), namespace)
    return namespace["resolve_owed_file_outcome"], namespace["note_owed_file_not_made"]


def test_a_reply_that_owed_a_file_and_got_none_says_so():
    """NASA-02 turn 3: the reply said its CSV was attached, and none was made."""
    resolve, note = _owed_file_helpers()
    claim = "The filtered exceptions are attached as a CSV."
    outcome = resolve(["csv"], [])
    assert outcome == {"owed_file_format": "csv", "file_created": False, "file_pending": False,
                       "file_failure_reported": False,
                       "files": [{"format": "csv", "file_created": False, "file_pending": False,
                                  "file_failure_reported": False}]}
    assert note(claim, outcome) == f"{claim}\n\n{REPLY_NO_FILE_NOTE.format(output_format='CSV')}"
    # Made, failed visibly, not owed, or empty: the reply is left as it is. A file the turn's
    # record does not owe (from 1.0.332) is never passed in, so there is no withheld case.
    made = resolve(["csv"], [{"output_format": "csv", "file_name": "exceptions.csv",
                              "artifact_message_id": "c1_generated_file_1"}])
    assert made["file_created"] is True and note(claim, made) == claim
    failed = resolve(["csv"], [{"output_format": "csv", "status": "failed"}])
    assert failed["file_failure_reported"] is True and failed["file_created"] is False and note(claim, failed) == claim
    assert resolve(["md"], [])["owed_file_format"] is None and note(claim, resolve([], [])) == claim
    assert note("  ", outcome) == "  "
    # A JSON file made for a CSV request is not the CSV it owed.
    assert resolve(["csv"], [{"output_format": "json"}])["file_created"] is False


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
