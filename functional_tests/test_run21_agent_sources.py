#!/usr/bin/env python3
# test_run21_agent_sources.py
"""
Functional test for run 21 class 4: an agent reads its own sources for a request, and no agent
output is lost.
Version: 1.0.160
Implemented in: 1.0.160

Built from the real failing turns of run 21 (build 1.0.139) and the real configuration of the
agent they ran on, read from the test deployment. Identifiers, the agent's name, the telemetry
server and the person's name are replaced; the structure, the agent's instructions, the
actions' settings and the requests are as saved.

This test ensures that:
- AGT-01 and AGT-06: the agent's own Document Search action is run for the turn's request
  before the agent's first model call, so the handbook is in its thread when it first answers.
  In run 21 each agent was given the typed finding knowledge_not_consulted, called nothing and
  asked the person for the handbook; its instructions say to use the action only when documents
  are requested or selected, and none was selected in the chat. The finding is removed.
- AGT-02: the reply the agent wrote after four telemetry reads is delivered. In run 21 it was
  held for the finding, the agent's next end had no text, and the person was told the agent had
  written nothing. A reply that goes back to its agent for the remaining finding (a refused
  call's correction) is delivered when the agent's next end has no text.
- NASA-02 turn 3: a form's continuation is offered the tools the first part was offered, its
  thread holds the turn's tabular evidence, and the rows the chat's tabular analysis computed
  before the agent ran are kept with the question, cited with the reply and nameable as the
  rows of the CSV the reply owes. In run 21 the continuation's saved reply carried no citation
  at all.
- The search runs only for the agent a chat turn is sent to, on a new thread, when the chat's
  own search gave it no document results; its record holds counts only.
"""

import asyncio
import importlib
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SINGLE_APP_DIR = ROOT / "application" / "single_app"
CHAT_ROUTE_FILE = SINGLE_APP_DIR / "route_backend_chats.py"
sys.path.insert(0, str(SINGLE_APP_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from semantic_kernel import Kernel  # noqa: E402
from semantic_kernel.agents import ChatCompletionAgent  # noqa: E402
from semantic_kernel.connectors.ai.function_choice_behavior import FunctionChoiceBehavior  # noqa: E402
from semantic_kernel.connectors.ai.open_ai import AzureChatCompletion  # noqa: E402
from semantic_kernel.contents import (  # noqa: E402
    AuthorRole, ChatMessageContent, FunctionCallContent, StreamingChatMessageContent,
)
from semantic_kernel.functions import kernel_function  # noqa: E402

from action_runtime_contracts import register_action_plugin  # noqa: E402
from functions_action_manifest import bind_action_origin  # noqa: E402
import functions_agent_refusal_round as refusal_rounds  # noqa: E402
import functions_agent_source_search as source_search  # noqa: E402
import functions_agent_turn_scope as turn_scope  # noqa: E402
from functions_argument_refusal import argument_refusal  # noqa: E402
import functions_generated_file_exports as exports  # noqa: E402
from functions_orchestration_turn_ledger import TurnLedger, ledger_scope  # noqa: E402
# Loaded before the question runtime's fixtures lay stub logging modules over the app's.
import semantic_kernel_plugins.generated_file_plugin as generated_file_plugin  # noqa: E402
import semantic_kernel_plugins.user_input_plugin as user_input_plugin  # noqa: E402

# The real local-agent runtime: a Semantic Kernel agent with a scripted model.
from test_action_credentials_sk_continuation import continuation_services, runtime  # noqa: E402,F401
from test_guided_user_input import input_runtime  # noqa: E402,F401
from test_support.app_stubs import stubbed_app_imports  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402

IMPLEMENTED_VERSION = "1.0.160"

# --- The real agent, as /api/user/agents returned it (ids and names replaced) -----------------

AGENT = {
    "id": "agent-exercise-reviewer",
    "name": "Exercise-Reviewer",
    "display_name": "Exercise Reviewer",
    "agent_type": "local",
    "is_global": False,
    "is_group": False,
    "actions_to_load": ["action-document-search", "action-telemetry-readonly"],
    "description": (
        "Reviews fictional NASA exercise evidence using selected documents and authenticated read-only "
        "Yamcs JSON. Not real mission operations or an operational/compliance approval."
    ),
    "instructions": (
        "You review fictional NASA exercise evidence only, never real or current mission operations. "
        "Honor the user-selected documents and explicit exercise time window. Use only document_search "
        "and yamcs_exercise_readonly; use document_search only when relevant documents are "
        "requested/selected. Ground claims in actual document/provider results, cite timestamps and "
        "units, distinguish observation from inference, and state uncertainty and real "
        "access/configuration errors without inventing results. Yamcs access is read-only JSON: never "
        "command spacecraft, write parameter/event/table data, control processors/links/alarms, run "
        "scripts, change access, or perform native CSV export. Do not call ServiceNow or other "
        "integrations. Follow the user request for bounded reads and do not widen data scope or retry "
        "failed access without approval. SimpleChat may generate scenario CSV later from actual JSON "
        "results when separately requested. A qualification read is not a business-scenario pass or "
        "operational/compliance approval."
    ),
    "other_settings": {"assigned_knowledge": {
        "allow_user_workspace_context": False,
        "allowed_user_workspace_actions": ["search", "analyze", "compare"],
        "document_ids": [], "enabled": False,
        "scopes": {"group_ids": [], "personal": False, "public_workspace_ids": []},
        "tags": [], "web_sources": [],
    }},
}

# Its two actions, as /api/user/plugins returned them (ids, the server and the identity replaced).
DOCUMENT_SEARCH_ACTION = {
    "id": "action-document-search",
    "name": "document_search",
    "displayName": "document_search",
    "type": "document_search",
    "description": (
        "Search and read documents in my personal workspace, including their full stored native "
        "accessibility, structure, and style reports."
    ),
    "endpoint": "internal://document-search",
    "auth": {"type": "NoAuth"},
    "is_enabled": True,
    "metadata": {},
    "additionalFields": {
        "allowed_group_ids": [], "allowed_public_workspace_ids": [], "allowed_scopes": ["personal"],
        "default_doc_scope": "all", "default_final_target_length": "2 pages", "default_top_n": 50,
        "default_window_target_length": "2 pages", "default_window_unit": "pages",
    },
}
TELEMETRY_ACTION = {
    "id": "action-telemetry-readonly",
    "name": "yamcs_exercise_readonly",
    "displayName": "yamcs_exercise_readonly",
    "type": "yamcs",
    "description": (
        "Read-only JSON access to the fictional Orbit-1 and Relay-2 frozen Yamcs exercise. Use the saved "
        "YamcsExerciseReadOnly identity; respect the explicit historical window and report actual provider "
        "results/errors. No commands, writes, control, native CSV exports or real-mission claims."
    ),
    "endpoint": "https://yamcs.example.test",
    "auth": {"type": "identity", "identity": "identity-telemetry-readonly"},
    "identity_id": "identity-telemetry-readonly",
    "is_enabled": True,
    "metadata": {},
    "additionalFields": {
        "auth_method": "username_password", "byte_limit": 250000, "enable_archive_sql": False,
        "enable_basic_auth": False, "identity_auth_type": "username_password", "instance": "exercise",
        "max_rows": 500, "processor": "realtime", "read_only": True,
        "server_url": "https://yamcs.example.test", "timeout": 30, "tls_verify": True,
    },
}
SEARCH_FUNCTION = "document_search-search_documents"

# --- The real turns (run 21, 2026-12-09) ------------------------------------------------------

AGT_01 = "What battery voltage counts as a warning for Orbit-1, and what does the handbook say to check first?"
AGT_06 = "What does the Orbit-1 handbook say about battery warnings?"
AGT_02 = "What's Orbit-1's battery voltage right now, and is it in the warning range?"
NASA_02_T3 = "Put the exceptions in a CSV so the engineer can review them."
# What each agent wrote in run 21, without the person's name.
AGT_01_REPLY_IN_RUN_21 = (
    "I need the explicit fictional exercise time window and the selected handbook document to verify "
    "the Orbit-1 battery-warning threshold and its prescribed first check."
)
AGT_06_REPLY_IN_RUN_21 = (
    "Please upload or select the Orbit-1 handbook, or paste the relevant section. I do not currently "
    "have an accessible handbook document to review for battery-warning guidance."
)
# AGT-02's four telemetry reads, as its saved citations list them.
AGT_02_READS = [
    ("yamcs_exercise_readonly-list_parameters", {"search": "Orbit-1 battery voltage"}),
    ("yamcs_exercise_readonly-list_parameters", {"search": "battery"}),
    ("yamcs_exercise_readonly-get_parameter_values", {"parameters": "/Exercise/Orbit-1/battery_voltage"}),
    ("yamcs_exercise_readonly-describe_parameter", {"parameter": "/Exercise/Orbit-1/battery_voltage"}),
]
AGT_02_REPLY = "Orbit-1 battery voltage is 27.8 V at 2026-11-16T00:55:00Z, IN_LIMITS: not in the warning range."
# NASA-02 turn 3: what the person answered in the agent's form.
NASA_02_ANSWERS = {
    "columns": "Use source fields plus a review_note column",
    "exception_scope": "Battery/telemetry warning exceptions",
}
NASA_02_QUESTION = {
    "message": "Two details are needed to make the exceptions CSV.",
    "requested_schema": {
        "type": "object",
        "properties": {
            "exception_scope": {"type": "string", "title": "exception_scope"},
            "columns": {"type": "string", "title": "columns"},
        },
        "required": ["exception_scope", "columns"],
    },
    "ui_hints": {"fields": {
        "exception_scope": {"input": "choices", "allow_custom": True, "choices": [
            "Battery/telemetry warning exceptions", "Contact register exceptions",
        ]},
        "columns": {"input": "choices", "allow_custom": True, "choices": [
            "Use source fields plus a review_note column", "Source fields only",
        ]},
    }},
}
# The rows the chat's own tabular analysis filtered for the turn before the agent ran, as the
# citation the reply carries (the structure of the turn's saved tabular citations).
REGISTER_ROWS = [
    {"contact_id": "EX-CONTACT-02", "start_utc": "2026-11-16T00:10:00Z",
     "stop_exclusive_utc": "2026-11-16T00:25:00Z", "station_alias": "EX-Ground-A",
     "evidence_kind": "exercise register; current contact flags available in Yamcs"},
    {"contact_id": "EX-CONTACT-03", "start_utc": "2026-11-16T00:40:00Z",
     "stop_exclusive_utc": "2026-11-16T00:55:00Z", "station_alias": "EX-Ground-C",
     "evidence_kind": "exercise register; current contact flags available in Yamcs"},
]
TABULAR_CITATION = {
    "tool_name": "TabularProcessingPlugin.filter_rows", "plugin_name": "TabularProcessingPlugin",
    "function_name": "filter_rows", "success": True, "duration_ms": 186.2,
    "timestamp": "2026-12-09T14:37:11.182000",
    "function_arguments": {"filename": "orbit1-contact-register.csv", "column": "evidence_kind", "max_rows": "100"},
    "function_result": json.dumps({"filename": "orbit1-contact-register.csv", "data": REGISTER_ROWS, "has_more": False}),
}
CONTEXT_CITATION = {
    "tool_name": "Conversation Context", "plugin_name": "SimpleChat", "function_name": "conversation_context",
    "success": True, "function_arguments": {"schema_version": "1.0"}, "function_result": {"application": {}},
}
TABULAR_EVIDENCE = (
    "The following tabular results were computed from the file(s) orbit1-contact-register.csv using "
    "tabular_processing plugin functions:\n\nTwo register rows carry current contact flags: EX-CONTACT-02 "
    "and EX-CONTACT-03.\n\nThese are tool-backed results derived from the full underlying tabular data."
)

HANDBOOK = {
    "scope": "personal", "top_n": 50, "result_count": 2, "document_count": 1,
    "results": [
        {"document_id": "doc-handbook", "file_name": "orbit1-handbook.md", "page_number": 1,
         "chunk_text": "Battery warning: bus voltage below 26.5 V. First check the sample timestamp and acquisition status.",
         "citation": "(Source: orbit1-handbook.md, Page: 1) [#doc-handbook_1]"},
        {"document_id": "doc-handbook", "file_name": "orbit1-handbook.md", "page_number": 2,
         "chunk_text": "A warning that persists across consecutive samples is a trend, not a bad sample.",
         "citation": "(Source: orbit1-handbook.md, Page: 2) [#doc-handbook_2]"},
    ],
}


class DocumentSearch:
    """The native Document Search action: its four functions, with the search's real arguments.

    The real plugin reads Azure AI Search. This one records how it was called and returns a
    result in the real payload's shape, so the test sees exactly what the server asked of it.
    """

    def __init__(self, calls, payload=None):
        self.manifest = bind_action_origin(DOCUMENT_SEARCH_ACTION, "personal", "actor")
        self.calls = calls
        self.payload = HANDBOOK if payload is None else payload

    @kernel_function(name="search_documents", description="Run hybrid document search over accessible workspaces.")
    def search_documents(
        self, query: str, doc_scope: str = "", top_n: int = 0, document_ids: str = "", tags_filter: str = "",
        active_group_ids: str = "", active_public_workspace_id: str = "",
    ) -> dict:
        self.calls.append({
            "query": query, "doc_scope": doc_scope, "top_n": top_n, "document_ids": document_ids,
            "tags_filter": tags_filter, "active_group_ids": active_group_ids,
            "active_public_workspace_id": active_public_workspace_id,
        })
        return {"query": query, **self.payload}

    @kernel_function(name="retrieve_document_chunks", description="Retrieve ordered chunks for one document.")
    def retrieve_document_chunks(self, document_id: str) -> dict:
        return {"document_id": document_id, "chunks": []}

    @kernel_function(name="get_document_accessibility_report", description="Return stored document metadata.")
    def get_document_accessibility_report(self, document_id: str) -> dict:
        return {"document_id": document_id}

    @kernel_function(name="summarize_document", description="Summarize one document.")
    def summarize_document(self, document_id: str) -> dict:
        return {"document_id": document_id, "summary": ""}


class Telemetry:
    """The read-only telemetry action, with the functions AGT-02 called and what they returned."""

    def __init__(self, calls):
        self.manifest = bind_action_origin(TELEMETRY_ACTION, "personal", "actor")
        self.calls = calls

    @kernel_function(description="List the instance's parameters.")
    def list_parameters(self, search: str = "") -> dict:
        self.calls.append(("list_parameters", search))
        rows = [] if " " in search else [{
            "name": "battery_voltage", "qualified_name": "/Exercise/Orbit-1/battery_voltage",
            "type": "float", "data_source": "TELEMETERED",
        }]
        return {"instance": "exercise", "search": search.lower(), "row_count": len(rows), "rows": rows, "success": True}

    @kernel_function(description="Get the latest processed values for one or more parameters.")
    def get_parameter_values(self, parameters: str) -> dict:
        self.calls.append(("get_parameter_values", parameters))
        if not parameters.startswith("/"):
            return argument_refusal(
                "Yamcs addresses a parameter by its qualified name. The named parameters were not read.",
                code="parameter_name_not_qualified", argument="parameters", names=[parameters],
                instance="exercise", qualified_names_listed=True,
                qualified_names=["/Exercise/Orbit-1/battery_voltage"],
                qualified_names_has_more=False, qualified_names_page_size=50,
            )
        return {"instance": "exercise", "processor": "realtime", "row_count": 1, "success": True, "rows": [{
            "name": parameters, "eng_value": 27.8, "generation_time": "2026-11-16T00:55:00+00:00",
            "monitoring_result": "IN_LIMITS", "available": True,
        }]}

    @kernel_function(description="Describe one parameter.")
    def describe_parameter(self, parameter: str) -> dict:
        self.calls.append(("describe_parameter", parameter))
        return {"instance": "exercise", "success": True, "parameter": {
            "name": "battery_voltage", "qualified_name": parameter, "type": "float", "units": ["V"],
        }}


def _call(name, arguments, call_id):
    return FunctionCallContent(id=call_id, index=0, name=name, arguments=json.dumps(arguments))


def _call_message(name, arguments, call_id):
    return ChatMessageContent(role="assistant", items=[_call(name, arguments, call_id)])


def _text(content):
    return ChatMessageContent(role="assistant", content=content)


def _tool_names(settings):
    return sorted(tool["function"]["name"] for tool in getattr(settings, "tools", None) or [])


def _function_calls(request):
    """``(name, arguments)`` of each function call a model request's thread holds, in order."""
    return [
        (name, json.loads(arguments))
        for name, arguments in re.findall(r'<function_call id="[^"]*" name="([^"]+)">(.*?)</function_call>', request, re.S)
    ]


def _function_result(request, name):
    found = re.findall(rf'<function_result id="[^"]*" name="{re.escape(name)}">(.*?)</function_result>', request, re.S)
    return found[0] if found else None


class Turn:
    """One chat turn sent to the real agent's configuration, with a scripted model.

    The agent is built as its invocation builds it: the instructions from its record, and its
    two actions registered with their trusted manifests under the names the model calls them by.
    """

    def __init__(self, env, monkeypatch, request, *, knowledge_result_count=0, payload=None, descriptor=None):
        self.env, self.monkeypatch, self.request = env, monkeypatch, request
        self.contexts = env.runtime.contexts
        self.credentials = importlib.import_module("functions_action_credentials")
        self.searches, self.reads, self.requests, self.tools = [], [], [], []
        # What reached the page so far: kept as it is yielded, so a turn that stops for a form shows it.
        self.streamed = []
        self.payload = payload
        self.budget = self.contexts.DelegationBudget()
        self.frame = self.contexts.AgentExecutionFrame(
            env.identity, {"id": AGENT["id"], "name": AGENT["name"]}, self.budget,
        )
        self.descriptor = {
            "mode": "chat", "checkpoint_id": f"checkpoint-{len(request)}", "user_input_enabled": True,
            "agent_reference": {"id": AGENT["id"]},
            # What the streaming chat route gives the agent execution for the turn.
            "turn_request": request, "knowledge_result_count": knowledge_result_count,
            **(descriptor or {}),
        }
        self.kernel, self.agent = self.build()

    def build(self):
        kernel = Kernel()
        kernel.add_service(self.env.runtime.service)
        register_action_plugin(kernel, DocumentSearch(self.searches, self.payload), DocumentSearch([]).manifest)
        register_action_plugin(kernel, Telemetry(self.reads), Telemetry([]).manifest)
        agent = ChatCompletionAgent(
            name=AGENT["name"], instructions=AGENT["instructions"], description=AGENT["description"],
            kernel=kernel, function_choice_behavior=FunctionChoiceBehavior.Auto(),
        )
        return kernel, agent

    def messages(self, before=()):
        return [*before, ChatMessageContent(role="user", content=self.request)]

    def _record(self, history, settings):
        self.requests.append(str(history))
        self.tools.append(_tool_names(settings))

    def stream(self, script, *, before=(), frame=None, agent=None):
        """The page's text: what ``stream_credential_agent`` yields, joined."""
        turn = self

        async def model(self, history, settings, function_invoke_attempt=0):
            turn._record(history, settings)
            for part in script.pop(0) if script else ["Done."]:
                chunk = {"content": part} if isinstance(part, str) else {"items": [part]}
                yield [StreamingChatMessageContent(role=AuthorRole.ASSISTANT, choice_index=0, **chunk)]

        self.monkeypatch.setattr(AzureChatCompletion, "_inner_get_streaming_chat_message_contents", model)

        self.streamed = []

        async def run():
            with self.contexts.agent_execution(frame or self.frame), self.credentials.credential_continuation(self.descriptor):
                async for item in self.env.continuation.stream_credential_agent(
                    agent or self.agent, None if self.descriptor.get("resume") else self.messages(before),
                ):
                    self.streamed.append(str(item.message.content if hasattr(item, "message") else item.content))

        asyncio.run(run())
        return "".join(self.streamed)

    def invoke(self, replies, *, before=(), frame=None, agent=None):
        """The reply ``invoke_credential_agent`` returns: the non-streaming path, as a form's continuation uses."""
        turn = self

        async def model(self, history, settings):
            turn._record(history, settings)
            return [replies.pop(0) if replies else _text("Done.")]

        self.monkeypatch.setattr(AzureChatCompletion, "_inner_get_chat_message_contents", model)

        async def run():
            with self.contexts.agent_execution(frame or self.frame), self.credentials.credential_continuation(self.descriptor):
                return await self.env.continuation.invoke_credential_agent(
                    agent or self.agent, None if self.descriptor.get("resume") else self.messages(before),
                )

        return asyncio.run(run())


def _logged(monkeypatch, module):
    records = []
    monkeypatch.setattr(
        module, "log_event",
        lambda message, **kwargs: records.append({"message": message, **(kwargs.get("extra") or {})}),
    )
    return records


# --- AGT-01 and AGT-06: the handbook reaches the agent ----------------------------------------


@pytest.mark.parametrize("case,request_text", [("AGT-01", AGT_01), ("AGT-06", AGT_06)])
def test_the_handbook_reaches_the_agent_before_its_first_model_call(case, request_text, input_runtime, monkeypatch):
    """Run 21: the agent called nothing and asked the person for the handbook its action could read."""
    assert_app_version_at_least(IMPLEMENTED_VERSION)
    logged = _logged(monkeypatch, source_search)
    turn = Turn(input_runtime, monkeypatch, request_text)
    answer = "A warning is a bus voltage below 26.5 V; check the sample timestamp first."
    ledger = TurnLedger()
    with ledger_scope(ledger):
        assert turn.stream([[answer]]) == answer

    # The server ran the agent's own Document Search for the request, once, with nothing but the
    # request: every other argument is left to the action's stored settings (personal workspace,
    # its default result count), as when the model calls it with a query alone.
    assert turn.searches == [{
        "query": request_text, "doc_scope": "", "top_n": 0, "document_ids": "", "tags_filter": "",
        "active_group_ids": "", "active_public_workspace_id": "",
    }]
    # One model call, and it already held the call and the handbook it returned, after the request.
    assert len(turn.requests) == 1
    first = turn.requests[0]
    assert _function_calls(first) == [(SEARCH_FUNCTION, {"query": request_text})]
    result = _function_result(first, SEARCH_FUNCTION)
    assert "orbit1-handbook.md" in result and "below 26.5 V" in result and "[#doc-handbook_1]" in result
    assert first.index(request_text) < first.index("<function_call") < first.index("<function_result")
    # The agent is still offered its action: it can search again with its own query.
    assert SEARCH_FUNCTION in turn.tools[0] and "UserInput-request_user_input" in turn.tools[0]
    # The finding that asked it to search is gone: nothing was returned to the agent.
    assert "knowledge_not_consulted" not in first and ledger.entries(kind="finding") == []
    # Recorded with the invocation's calls, as a call the model made is.
    record = next(item for item in logged if item["stage"] == "agent_source_search")
    assert record["search_action_count"] == 1 and record["search_failed_count"] == 0
    assert record["search_result_count"] == 2 and record["search_document_count"] == 1
    assert record["knowledge_result_count"] == 0
    # Counts and flags only: no action name, request or result.
    assert "document_search" not in str(logged) and "handbook" not in str(logged).lower()
    assert request_text not in str(logged)


def test_the_search_is_recorded_with_the_invocations_calls(input_runtime, monkeypatch):
    """A decline or a file's rows read the invocation's call record: the server's call is in it."""
    _logged(monkeypatch, source_search)
    turn = Turn(input_runtime, monkeypatch, AGT_01)
    seen = []
    original = turn.env.continuation.invocation_calls

    class Probe:
        @kernel_function(description="Report the calls made so far.")
        def calls(self) -> str:
            seen.append(original())
            return "noted"

    turn.kernel.add_plugin(Probe(), plugin_name="probe")
    turn.invoke([_call_message("probe-calls", {}, "probe-1"), _text("Below 26.5 V.")])
    assert seen == [(("document_search", "search_documents"),)]


def test_what_the_agent_wrote_in_run_21_is_still_its_reply_to_give(input_runtime, monkeypatch):
    """Nothing reads the reply: an agent that still asks for the handbook is not held or corrected.

    The scripted model writes what each agent wrote in run 21. The difference the fix makes is
    what the model was given, not what it is allowed to say.
    """
    _logged(monkeypatch, source_search)
    for request_text, reply in ((AGT_01, AGT_01_REPLY_IN_RUN_21), (AGT_06, AGT_06_REPLY_IN_RUN_21)):
        turn = Turn(input_runtime, monkeypatch, request_text)
        assert turn.stream([[reply]]) == reply
        assert len(turn.requests) == 1 and len(turn.searches) == 1


# --- AGT-02: the reply after the telemetry reads is delivered ---------------------------------


def test_agt_02_the_reply_after_four_telemetry_reads_is_delivered(input_runtime, monkeypatch):
    """Run 21: the reply was held, the agent's next end was empty, and the person got the empty-reply note."""
    assert_app_version_at_least(IMPLEMENTED_VERSION)
    _logged(monkeypatch, source_search)
    turn = Turn(input_runtime, monkeypatch, AGT_02)
    # The model's turn as its saved citations show it, then its reply; the last entry is what it
    # returned in run 21 when its reply went back to it: nothing.
    script = [[_call(name, arguments, f"read-{index}")] for index, (name, arguments) in enumerate(AGT_02_READS)]
    script += [[AGT_02_REPLY], []]
    ledger = TurnLedger()
    with ledger_scope(ledger):
        page = turn.stream(script)
    assert page == AGT_02_REPLY
    assert [name for name, _value in turn.reads] == [
        "list_parameters", "list_parameters", "get_parameter_values", "describe_parameter",
    ]
    # Five model calls: four that read, one that replied. The reply was not sent back, so the
    # empty end of run 21 was never asked for.
    assert len(turn.requests) == 5 and script == [[]]
    assert ledger.entries(kind="finding") == []
    # It answered from telemetry with the handbook's threshold already in its thread.
    assert "below 26.5 V" in _function_result(turn.requests[0], SEARCH_FUNCTION)
    assert all("knowledge_not_consulted" not in request for request in turn.requests)


@pytest.mark.parametrize("streamed", [True, False], ids=["streamed", "invoked"])
def test_a_reply_that_went_back_to_its_agent_is_delivered_when_the_next_end_is_empty(streamed, input_runtime, monkeypatch):
    """The rule for every finding that returns a reply: the reply is kept until the agent ends again."""
    _logged(monkeypatch, source_search)
    rounds = _logged(monkeypatch, refusal_rounds)
    turn = Turn(input_runtime, monkeypatch, AGT_02)
    refused = ("yamcs_exercise_readonly-get_parameter_values", {"parameters": "Orbit-1 battery voltage"})
    reply = "The battery voltage could not be read by that name."
    if streamed:
        # The model names the parameter in words, is refused, and replies; the reply goes back
        # with the correction, and the model then ends without writing.
        page = turn.stream([[_call(*refused, "read-1")], [reply], []])
    else:
        page = str(turn.invoke([_call_message(*refused, "read-1"), _text(reply), _text("")]))
    assert page == reply
    assert len(turn.requests) == 3
    assert '"error_code": "argument_refusal_not_acted_on"' in turn.requests[2]
    ended = next(item for item in rounds if item.get("stage") == "agent_reply_round")
    assert ended["round_outcome"] == "earlier_reply_delivered"


@pytest.mark.parametrize("streamed", [True, False], ids=["streamed", "invoked"])
def test_a_reply_written_again_after_a_correction_replaces_the_returned_one(streamed, input_runtime, monkeypatch):
    """Unchanged: the agent's next reply is the turn's reply, and the returned one is never shown."""
    _logged(monkeypatch, source_search)
    rounds = _logged(monkeypatch, refusal_rounds)
    turn = Turn(input_runtime, monkeypatch, AGT_02)
    refused = ("yamcs_exercise_readonly-get_parameter_values", {"parameters": "Orbit-1 battery voltage"})
    qualified = ("yamcs_exercise_readonly-get_parameter_values", {"parameters": "/Exercise/Orbit-1/battery_voltage"})
    if streamed:
        page = turn.stream([
            [_call(*refused, "read-1")], ["It could not be read."], [_call(*qualified, "read-2")], [AGT_02_REPLY],
        ])
    else:
        page = str(turn.invoke([
            _call_message(*refused, "read-1"), _text("It could not be read."),
            _call_message(*qualified, "read-2"), _text(AGT_02_REPLY),
        ]))
    assert page == AGT_02_REPLY
    ended = next(item for item in rounds if item.get("stage") == "agent_reply_round")
    assert ended["round_outcome"] == "called_again"


def _continue_after_the_form(turn, env, request_id, answers):
    """The continuation as route_backend_user_input builds it: a new kernel, agent and budget."""
    env.owner.answer_request("actor", request_id, {
        "revision": 1, "submission_id": "answers-once",
        "response": {"action": "accept", "content": answers}, "context": {},
    })
    answered = env.state.read("actor", request_id, record_type="user_input_request")
    turn.descriptor = {
        **answered["continuation"], "resume": True, "user_input_enabled": True,
        "retained_agent_citations": answered.get("retained_agent_citations", []),
    }
    kernel, agent = turn.build()
    frame = turn.contexts.AgentExecutionFrame(
        env.identity, {"id": AGENT["id"], "name": AGENT["name"]}, turn.contexts.DelegationBudget(),
    )
    return answered, frame, agent


@pytest.mark.parametrize("continued", ["", "The battery voltage is 27.8 V, in limits."], ids=["empty", "written"])
def test_a_returned_reply_is_kept_across_a_form(continued, input_runtime, monkeypatch):
    """The reply a thread holds as returned is delivered when the turn's continuation ends empty."""
    env = input_runtime
    _logged(monkeypatch, source_search)
    _logged(monkeypatch, refusal_rounds)
    _logged(monkeypatch, user_input_plugin)
    turn = Turn(env, monkeypatch, AGT_02)
    refused = ("yamcs_exercise_readonly-get_parameter_values", {"parameters": "Orbit-1 battery voltage"})
    reply = "The battery voltage could not be read by that name."
    question = {"specification": json.dumps(NASA_02_QUESTION)}
    # The reply goes back with the correction, and in that round the agent asks its form.
    with pytest.raises(env.stop) as stopped:
        turn.stream([
            [_call(*refused, "read-1")], [reply], [_call("UserInput-request_user_input", question, "question-1")],
        ])
    # While the turn waits on the person, the returned reply is not shown.
    assert turn.streamed == []
    _answered, frame, agent = _continue_after_the_form(turn, env, stopped.value.input_request["id"], NASA_02_ANSWERS)
    result = turn.invoke([_text(continued)], frame=frame, agent=agent)
    # Written after the answers, the new reply is the turn's; with nothing written, the kept one is.
    assert str(result) == (continued or reply)
    # A continuation asked for again gives the same reply, without another model call.
    asked = len(turn.requests)
    assert str(turn.invoke([_text("not asked for")], frame=frame, agent=agent)) == (continued or reply)
    assert len(turn.requests) == asked


# --- NASA-02 turn 3: the form's continuation has its tools and evidence -----------------------


def _nasa_02_turn(env, monkeypatch):
    """The first part of NASA-02 turn 3, up to the form, as the streaming chat route ran it.

    The person had selected three documents, so the chat's search gave the agent results and its
    tabular analysis filtered the register before the agent ran. The agent asked a form twice:
    the first specification was returned to it, the second opened.
    """
    owner = env.owner
    normalize = owner._services.normalize_question
    asked = []

    def normalize_question(spec, checkpoint_id):
        asked.append(spec)
        if len(asked) == 1:
            # The telemetry's record: requested_schema_invalid, first_schema_problem_rule fields_missing.
            raise owner.specification_refusal(
                "requested_schema_invalid", schema_problem_count=1, first_schema_problem_rule="fields_missing",
            )
        return normalize(spec, checkpoint_id)

    def capture_citations(frame):
        # As the application composes it: what the turn gathered, then the agent's own calls.
        return [*frame.budget.turn_citations(), *[
            {"plugin_name": call.plugin_name, "function_name": call.function_name, "success": True,
             "function_result": call.result}
            for call in frame.budget.invocations()
        ]]

    monkeypatch.setattr(owner, "_services", owner.UserInputServices(
        normalize_question, owner._services.normalize_answer, owner._services.check_display_text, capture_citations,
    ))
    turn = Turn(env, monkeypatch, NASA_02_T3, knowledge_result_count=3, descriptor={"owed_file_format": "csv"})
    # What the route gathered before the agent ran, given to the agent execution with the turn.
    turn.budget.keep_turn_citations([CONTEXT_CITATION, TABULAR_CITATION])
    return turn


def _nasa_02_history():
    return [
        ChatMessageContent(role="system", content=TABULAR_EVIDENCE),
        ChatMessageContent(role="system", content=exports.build_generated_file_output_guidance(NASA_02_T3)),
        ChatMessageContent(role="user", content="Is Orbit-1's battery warning a real trend, or did we just catch a few bad samples?"),
        ChatMessageContent(role="assistant", content="The battery warning reflects a real, coherent low-power interval."),
        ChatMessageContent(role="user", content="Show me the last three contact periods."),
        ChatMessageContent(role="assistant", content="The last three registered Orbit-1 contact periods are EX-CONTACT-03, -02 and -01."),
    ]


def test_nasa_02_turn_3_the_continuation_has_its_tools_and_evidence(input_runtime, monkeypatch):
    """Run 21: the continuation's one model call wrote nothing, and its saved reply held no citation."""
    assert_app_version_at_least(IMPLEMENTED_VERSION)
    env = input_runtime
    logged = _logged(monkeypatch, source_search)
    _logged(monkeypatch, user_input_plugin)
    _logged(monkeypatch, generated_file_plugin)
    turn = _nasa_02_turn(env, monkeypatch)
    question = {"specification": json.dumps(NASA_02_QUESTION)}
    with pytest.raises(env.stop) as stopped:
        turn.stream(
            [[_call("UserInput-request_user_input", {"specification": "{}"}, "question-1")],
             [_call("UserInput-request_user_input", question, "question-2")]],
            before=_nasa_02_history(),
        )
    first_part_tools = turn.tools[0]
    # The person selected the documents, so the chat's search gave the agent its results: the
    # agent's own search is not run on top of the person's selection.
    assert turn.searches == [] and logged == []
    assert {"GeneratedFile-use_action_result", "UserInput-request_user_input", SEARCH_FUNCTION,
            "yamcs_exercise_readonly-get_parameter_values"} <= set(first_part_tools)

    # The question keeps what the turn gathered before the agent ran: the rows the chat filtered.
    request_id = stopped.value.input_request["id"]
    item = env.state.read("actor", request_id, record_type="user_input_request")
    assert item["retained_agent_citations"] == [CONTEXT_CITATION, TABULAR_CITATION]
    # Kept once, beside the continuation: the descriptor a sign-in request also stores stays small.
    assert "retained_agent_citations" not in item["continuation"]

    # The continuation: a new kernel and agent from the agent's record, the question's descriptor
    # and its kept citations, and a budget without the first part's.
    answered, frame, agent = _continue_after_the_form(turn, env, request_id, NASA_02_ANSWERS)
    reply = "The exceptions are in the CSV, with a review_note column for the engineer."
    before = len(turn.requests)
    result = turn.invoke(
        [_call_message("GeneratedFile-use_action_result", {"results": [{"function_name": "filter_rows"}]}, "name-1"), _text(reply)],
        frame=frame, agent=agent,
    )
    assert str(result) == reply

    # Its tools are the first part's: its two actions, the question, the decline and the file's rows.
    assert turn.tools[before] == first_part_tools
    # Its thread holds what the first part held: the tabular evidence, the file guidance, the
    # earlier turns, the request and the answers.
    continued = turn.requests[before]
    for held in (TABULAR_EVIDENCE.splitlines()[0], "The server writes the requested CSV artifact",
                 "Show me the last three contact periods.", NASA_02_T3, *NASA_02_ANSWERS.values()):
        assert held in continued, held
    # No search is run on a continued thread, and no finding is given.
    assert turn.searches == [] and "knowledge_not_consulted" not in continued
    # The rows the chat filtered before the agent ran are nameable as the file's rows.
    selection = json.loads(_function_result(turn.requests[before + 1], "GeneratedFile-use_action_result"))
    assert selection["selected"] is True and selection["row_count"] == 2
    assert selection["columns"] == list(REGISTER_ROWS[0]) and selection["rows_truncated"] is False
    assert [(item["function_name"], item["plugin_name"], item["call_count"]) for item in selection["results"]] == [
        ("filter_rows", "TabularProcessingPlugin", 1),
    ]

    # The reply's citations, as the continuation saves them: the first part's evidence and the
    # selection. The file step builds the CSV from the rows the agent named.
    citations = [*answered["retained_agent_citations"], {
        "plugin_name": "GeneratedFile", "function_name": "use_action_result", "success": True,
        "function_result": json.dumps(selection),
    }]
    export = exports.build_generated_file_export(NASA_02_T3, reply, function_results=citations)
    assert export["row_count"] == 2 and export["row_source"] == exports.ROW_SOURCE_CURRENT_ACTION
    assert "EX-CONTACT-02" in export["file_content"] and "EX-CONTACT-03" in export["file_content"]


def test_a_reply_table_after_the_form_is_the_csv(input_runtime, monkeypatch):
    """The CSV is the server's to publish from the reply: the table the agent writes after the answers."""
    table = (
        "| parameter | sample_utc | value | review_note |\n|---|---|---|---|\n"
        "| battery_voltage | 2026-11-16T00:25:00Z | 26.4 | below 26.5 V |\n"
        "| battery_voltage | 2026-11-16T00:35:00Z | 25.2 | lowest sample |"
    )
    export = exports.build_generated_file_export(NASA_02_T3, table, function_results=[CONTEXT_CITATION, TABULAR_CITATION])
    # Rows nobody named never become the file: the table is the file, not the register rows.
    assert export["row_count"] == 2 and export["row_source"] == exports.ROW_SOURCE_ASSISTANT
    assert "review_note" in export["file_content"] and "EX-CONTACT-02" not in export["file_content"]
    # An empty reply names nothing, and no file is made from evidence nobody named.
    assert exports.build_generated_file_export(NASA_02_T3, "", function_results=[TABULAR_CITATION]) is None


def test_the_turns_records_are_one_list_for_the_file_function_and_the_file_step(input_runtime, monkeypatch):
    """What the chat computed before the agent ran, then the agent's calls: on both sides of a form."""
    env = input_runtime
    _logged(monkeypatch, source_search)
    _logged(monkeypatch, generated_file_plugin)
    turn = _nasa_02_turn(env, monkeypatch)
    # Without a form: the agent names the chat's result in the first part.
    turn.stream([[_call("GeneratedFile-use_action_result", {"results": [{"function_name": "filter_rows"}]}, "name-1")], ["Done."]])
    selection = json.loads(_function_result(turn.requests[1], "GeneratedFile-use_action_result"))
    assert selection["selected"] is True and selection["row_count"] == 2


# --- When the search runs --------------------------------------------------------------------


def test_the_search_is_due_from_typed_facts_of_the_turn_and_the_agent(input_runtime, monkeypatch):
    env = input_runtime
    turn = Turn(env, monkeypatch, AGT_01)
    contexts, credentials = turn.contexts, turn.credentials

    def due(descriptor=None, *, depth=0, agent=None):
        frame = contexts.AgentExecutionFrame(env.identity, {"id": AGENT["id"]}, contexts.DelegationBudget(), depth=depth)
        with contexts.agent_execution(frame), credentials.credential_continuation({**turn.descriptor, **(descriptor or {})}):
            return source_search.source_search_due(agent or turn.agent)

    assert due() == {"request": AGT_01, "plugins": ["document_search"]}
    # The chat's own search gave the agent documents: the person's selection or assigned knowledge.
    assert due({"knowledge_result_count": 3}) is None
    # Not counted is not given.
    assert due({"knowledge_result_count": None}) == {"request": AGT_01, "plugins": ["document_search"]}
    # A thread continued after a form or a sign-in already holds the search.
    assert due({"resume": True}) is None
    # Only the agent a chat turn was sent to: not an orchestration step, not a delegated agent.
    assert due({"mode": "orchestration"}) is None and due(depth=1) is None
    # The turn states its request; without one there is nothing to search for.
    assert due({"turn_request": None}) is None and due({"turn_request": "  "}) is None
    # An agent that may not call functions cannot be given a function's result.
    turn.agent.function_choice_behavior = None
    assert due() is None
    turn.agent.function_choice_behavior = FunctionChoiceBehavior.Auto(filters={"excluded_plugins": ["document_search"]})
    assert due() is None
    # No Document Search action attached: nothing to run. A read action that is not one is not run.
    kernel = Kernel()
    kernel.add_service(env.runtime.service)
    register_action_plugin(kernel, Telemetry([]), Telemetry([]).manifest)
    telemetry_only = ChatCompletionAgent(
        name="Telemetry-Only", instructions="Read telemetry.", kernel=kernel,
        function_choice_behavior=FunctionChoiceBehavior.Auto(),
    )
    assert due(agent=telemetry_only) is None
    # Outside an agent execution there is no turn.
    assert source_search.source_search_due(turn.agent) is None


def test_documents_the_chat_gave_the_agent_are_not_searched_again(input_runtime, monkeypatch):
    """NASA-01: the person selected the handbook, the chat's search gave results, the agent answered."""
    logged = _logged(monkeypatch, source_search)
    turn = Turn(input_runtime, monkeypatch, AGT_06, knowledge_result_count=3)
    assert turn.stream([["The handbook says to check the timestamp first."]]) == "The handbook says to check the timestamp first."
    assert turn.searches == [] and logged == [] and _function_calls(turn.requests[0]) == []


def test_a_delegated_agent_and_an_orchestration_step_are_not_searched_for(input_runtime, monkeypatch):
    env = input_runtime
    _logged(monkeypatch, source_search)
    turn = Turn(env, monkeypatch, AGT_06)
    child = turn.contexts.AgentExecutionFrame(env.identity, {"id": AGENT["id"]}, turn.contexts.DelegationBudget(), depth=1)
    assert str(turn.invoke([_text("Delegated reply.")], frame=child)) == "Delegated reply."
    turn.descriptor["mode"] = "orchestration"
    turn.descriptor["step_id"] = "step-1"
    assert str(turn.invoke([_text("Step reply.")])) == "Step reply."
    assert turn.searches == []


def test_a_search_that_fails_is_the_agents_result_and_is_counted(input_runtime, monkeypatch):
    """A real access error reaches the agent as its action's result; nothing is invented for it."""
    logged = _logged(monkeypatch, source_search)
    turn = Turn(input_runtime, monkeypatch, AGT_06, payload={"error": "The search service is unavailable."})
    assert turn.stream([["The handbook could not be read: the search service is unavailable."]])
    assert "The search service is unavailable." in _function_result(turn.requests[0], SEARCH_FUNCTION)
    record = next(item for item in logged if item["stage"] == "agent_source_search")
    assert record["search_failed_count"] == 1 and record["search_result_count"] is None


def test_the_turn_gives_its_agent_the_request_and_what_it_gathered(monkeypatch):
    """The descriptor carries the request; the turn's budget carries what the chat gathered."""
    seen = []
    with stubbed_app_imports():
        monkeypatch.delitem(sys.modules, "agent_delegation_runtime", raising=False)
        delegation = importlib.import_module("agent_delegation_runtime")
        contexts = importlib.import_module("agent_execution_context")
        credentials = importlib.import_module("functions_action_credentials")
        continuation = importlib.import_module("functions_action_credential_continuation")

        async def invoke(agent, messages, **kwargs):
            seen.append(dict(credentials._continuation.get()))
            return "Reply."

        monkeypatch.setattr(continuation, "invoke_credential_agent", invoke)
        shared = SimpleNamespace(name="shared")

        def run(**values):
            execution = delegation.AgentExecution(
                shared, {"id": "reader", "name": "Reader"}, settings={},
                identity=contexts.ExecutionIdentity("actor", "conversation"), **values,
            )
            asyncio.run(execution.invoke([]))
            return execution, seen[-1]

        execution, descriptor = run(turn_request=AGT_01, turn_citations=[TABULAR_CITATION, "not a citation"])
        assert descriptor["turn_request"] == AGT_01
        # On the budget, not in the descriptor a sign-in request hashes and stores.
        assert "retained_agent_citations" not in descriptor
        assert execution.budget.turn_citations() == [TABULAR_CITATION]
        # A copy: a citation the route adds later is not the agent's to name before it exists.
        execution.budget.turn_citations().append({})
        assert execution.budget.turn_citations() == [TABULAR_CITATION]
        execution, descriptor = run(turn_request="   ")
        assert "turn_request" not in descriptor and execution.budget.turn_citations() == []
        assert "turn_request" not in run()[1]
        # How the model's last response ended is kept for the record of a reply with no text.
        ended = SimpleNamespace(finish_reason=SimpleNamespace(value="length"), items=[], metadata={
            "usage": {"prompt_tokens": 20000, "completion_tokens": 64},
        })
        assert delegation.reply_end_facts(ended) == {
            "finish_reason": "length", "reply_completion_size": 64, "reply_item_count": 0,
        }
        assert delegation.reply_end_facts(None) == {
            "finish_reason": None, "reply_completion_size": None, "reply_item_count": None,
        }
    # Both chat routes state the turn's request and the documents the chat's search gave.
    flat = " ".join(CHAT_ROUTE_FILE.read_text(encoding="utf-8").split())
    assert flat.count("turn_request=user_message,") == 2
    assert flat.count("knowledge_result_count=len(search_results or []),") == 2
    assert flat.count("turn_citations=agent_citations_list,") == 2


def test_the_finding_the_search_replaces_is_removed():
    """One design: nothing asks the agent to search for itself any more."""
    for module, names in (
        (user_input_plugin, ("return_knowledge_finding", "KNOWLEDGE_NOT_CONSULTED_CODE", "KNOWLEDGE_FINDING_HELD")),
        (turn_scope, ("unconsulted_sources", "describe_read_sources")),
    ):
        for name in names:
            assert not hasattr(module, name), name
    continuation = (SINGLE_APP_DIR / "functions_action_credential_continuation.py").read_text(encoding="utf-8")
    for removed in ("knowledge_finding_due", "_reply_finding", "read_sources", "interaction_plugins"):
        assert removed not in continuation, removed
    assert not hasattr(user_input_plugin.UserInputPlugin(), "_sources_finding")
    # The agent's scope in its turn context is unchanged: its actions are stated as callable.
    assert hasattr(turn_scope, "describe_agent_scope")


def test_the_real_configuration_names_the_function_the_server_calls(input_runtime, monkeypatch):
    """The finding named the action's plugin; the model's tool is the plugin and the function."""
    turn = Turn(input_runtime, monkeypatch, AGT_01)
    assert source_search.source_search_plugins(turn.agent) == ["document_search"]
    function = turn.kernel.plugins["document_search"].functions["search_documents"]
    assert function.fully_qualified_name == SEARCH_FUNCTION
    scope = turn_scope.describe_agent_scope(turn.agent)
    assert [(action["name"], action["type"]) for action in scope["actions"]] == [
        ("document_search", "document_search"), ("yamcs_exercise_readonly", "yamcs"),
    ]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
