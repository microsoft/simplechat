#!/usr/bin/env python3
# test_agent_argument_refusal_round.py
"""
Functional test for the agent's extra round after a correctable refusal.
Version: 1.0.XXX
Implemented in: 1.0.102

This test ensures that when the results of the model's last round of calls in an agent's turn
include a call its function refused for its arguments (functions_argument_refusal), and the
model replies without another call, the reply goes back to the agent once with the typed
finding argument_refusal_not_acted_on: the refused call, its arguments as made and the
correction the function gave. The agent continues the same thread; written again, the reply
stands; a reply after a call that was not refused is delivered at once; the round is given
once per agent turn, on both sides of a form; a streamed reply held for it is never streamed.
It is recorded in the turn's ledger, logged with codes and counts only, and kept as the chat
turn's agent_runtime metadata (AgentExecution.last_run_metadata). The run 19 AGT-02 sequence is
reproduced with a scripted model over a Yamcs-shaped action.
"""

import asyncio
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

from functions_action_manifest import bind_action_origin  # noqa: E402
from functions_argument_refusal import argument_refusal  # noqa: E402
import functions_agent_refusal_round as refusal_rounds  # noqa: E402
from functions_orchestration_turn_ledger import TurnLedger, ledger_scope  # noqa: E402

# The real local-agent runtime: a Semantic Kernel agent with a scripted model.
from test_action_credentials_sk_continuation import continuation_services, runtime  # noqa: E402,F401
from test_guided_user_input import input_runtime, question_spec  # noqa: E402,F401
from test_support.app_stubs import stubbed_app_imports  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402

IMPLEMENTED_VERSION = "1.0.102"
# Run 19 AGT-02: the agent named the parameter in words, and the refusal gave the qualified names.
IN_WORDS = "Orbit-1 battery voltage"
QUALIFIED = "/Exercise/Orbit-1/battery_voltage"
LISTED = [QUALIFIED, "/Exercise/Orbit-1/bus_current"]
FUNCTION = "mission-get_parameter_values"
ANSWERS = {
    "revision": 1, "submission_id": "answers-once",
    "response": {"action": "accept", "content": {"audience": "Partners", "focus": ["Risks"], "format": "brief"}},
    "context": {},
}


class Mission:
    """A configured Yamcs-shaped action whose refusal is the run 19 AGT-02 refusal."""

    def __init__(self, effects):
        self.manifest = bind_action_origin(
            {"id": "action-yamcs", "name": "mission_telemetry", "type": "yamcs"}, "personal", "actor",
        )
        self.effects = effects

    @kernel_function(description="Get the latest processed values for one or more Yamcs parameters.")
    def get_parameter_values(self, parameters: str) -> dict:
        self.effects.append(parameters)
        names = [name.strip() for name in parameters.split(",")]
        unqualified = [name for name in names if not name.startswith("/") and "/" not in name]
        if unqualified:
            return argument_refusal(
                "Yamcs addresses a parameter by its qualified name, such as /SPACE/SYSTEM/Name, or an alias "
                "written NAMESPACE/NAME. The named parameters were not read. qualified_names holds the "
                "first page of this instance's qualified names; list_parameters searches all of them.",
                code="parameter_name_not_qualified", argument="parameters", names=unqualified,
                instance="exercise", qualified_names_listed=True, qualified_names=LISTED,
                qualified_names_has_more=False, qualified_names_page_size=50,
            )
        return {"success": True, "rows": [{"name": names[0], "eng_value": 28.1}], "row_count": 1}

    @kernel_function(description="List the mission's parameters.")
    def list_parameters(self) -> dict:
        self.effects.append("list")
        return {"success": False, "error": "Yamcs is unavailable. Please retry later.", "error_type": "service"}


def _call(arguments, call_id, name=FUNCTION):
    return ChatMessageContent(role="assistant", items=[
        FunctionCallContent(id=call_id, name=name, arguments=json.dumps(arguments)),
    ])


def _text(content):
    return ChatMessageContent(role="assistant", content=content)


def _finding(arguments=None):
    """The finding the agent is given in place of its reply, as the model reads it."""
    refusal = Mission([]).get_parameter_values(IN_WORDS)
    # Without the fields that only say it is a refusal; ``outcome`` from 1.0.XXX.
    correction = {key: value for key, value in refusal.items() if key not in ("success", "error_type", "outcome")}
    return {"finding": {
        "error_code": "argument_refusal_not_acted_on",
        "refused_calls": [{
            "function": FUNCTION, "arguments": arguments or {"parameters": IN_WORDS}, "correction": correction,
        }],
        "refused_call_performed_nothing": True,
        "call_admitted_with_corrected_arguments": True,
        "reply_delivered": False,
        "reply_stands_if_written_again": True,
    }}


def _findings(ledger):
    return [
        {name: entry.get(name) for name in ("code", "rule", "outcome", "count", "unrecorded")}
        for entry in ledger.entries(kind="finding")
    ]


def _logged(monkeypatch):
    records = []
    monkeypatch.setattr(
        refusal_rounds, "log_event", lambda message, **kwargs: records.append(kwargs.get("extra") or {}),
    )
    return records


def _mission(env):
    effects = []
    env.kernel.add_plugin(Mission(effects), plugin_name="mission")
    return effects


# --- the round, on the journaled chat path ------------------------------------------------


def test_agt02_a_reply_after_the_refusal_goes_back_and_the_corrected_call_is_made(input_runtime, monkeypatch):
    """Run 19 AGT-02: refused for a name in words, given the qualified names, the agent answered."""
    assert_app_version_at_least(IMPLEMENTED_VERSION)
    env = input_runtime
    logged = _logged(monkeypatch)
    effects = _mission(env)
    env.runtime.replies = [
        _call({"parameters": IN_WORDS}, "words"),
        _text("I could not read the Orbit-1 battery voltage."),
        _call({"parameters": QUALIFIED}, "qualified"),
        _text("Orbit-1 battery voltage is 28.1 V."),
    ]
    ledger = TurnLedger()
    with ledger_scope(ledger):
        result = asyncio.run(env.invoke())
    assert str(result) == "Orbit-1 battery voltage is 28.1 V."
    assert effects == [IN_WORDS, QUALIFIED] and len(env.runtime.requests) == 4
    # The held reply stays in the thread, beside the finding; the corrected call follows it.
    assert "I could not read the Orbit-1 battery voltage." in env.runtime.requests[2]
    assert json.dumps(_finding(), ensure_ascii=True) in env.runtime.requests[2]
    assert all("argument_refusal_not_acted_on" not in request for request in env.runtime.requests[:2])
    assert _findings(ledger) == [{
        "code": "argument_refusal_not_acted_on", "rule": "once_per_agent_turn", "outcome": "asked_again",
        "count": 1, "unrecorded": None,
    }]
    given, ended = logged
    assert given["stage"] == "agent_reply" and given["finding_code"] == "argument_refusal_not_acted_on"
    assert given["refusal_codes"] == ["parameter_name_not_qualified"] and given["refused_arguments"] == ["parameters"]
    assert given["refused_call_count"] == 1
    assert ended["round_outcome"] == "called_again" and ended["calls_after_note"] == 1
    assert ended["ended_on_refusal"] is False
    # Codes and counts only: no action, function or argument value, and no reply text.
    assert "mission" not in str(logged) and "Orbit-1" not in str(logged) and "voltage" not in str(logged)


def test_written_again_the_reply_stands(input_runtime, monkeypatch):
    env = input_runtime
    logged = _logged(monkeypatch)
    effects = _mission(env)
    env.runtime.replies = [
        _call({"parameters": IN_WORDS}, "words"),
        _text("I could not read the voltage."),
        _text("The voltage could not be read by name."),
    ]
    assert str(asyncio.run(env.invoke())) == "The voltage could not be read by name."
    assert effects == [IN_WORDS] and len(env.runtime.requests) == 3
    assert logged[-1]["round_outcome"] == "answer_stands" and logged[-1]["calls_after_note"] == 0
    assert logged[-1]["ended_on_refusal"] is False


def test_the_round_is_given_once_per_turn(input_runtime, monkeypatch):
    env = input_runtime
    logged = _logged(monkeypatch)
    effects = _mission(env)
    env.runtime.replies = [
        _call({"parameters": IN_WORDS}, "words"),
        _text("I could not read the voltage."),
        _call({"parameters": "battery voltage"}, "words-again"),
        _text("The voltage still could not be read."),
    ]
    assert str(asyncio.run(env.invoke())) == "The voltage still could not be read."
    assert effects == [IN_WORDS, "battery voltage"] and len(env.runtime.requests) == 4
    # One finding: it stays in the thread, and the reply after the second refusal is delivered.
    assert [request.count("argument_refusal_not_acted_on") for request in env.runtime.requests] == [0, 0, 1, 1]
    assert len(logged) == 2 and logged[0]["stage"] == "agent_reply"
    assert logged[-1]["round_outcome"] == "called_again" and logged[-1]["ended_on_refusal"] is True


def test_a_reply_after_a_call_that_was_not_refused_is_delivered_at_once(input_runtime, monkeypatch):
    env = input_runtime
    logged = _logged(monkeypatch)
    effects = _mission(env)
    # Refused, then corrected by the agent itself: the last result is a reading.
    env.runtime.replies = [
        _call({"parameters": IN_WORDS}, "words"),
        _call({"parameters": QUALIFIED}, "qualified"),
        _text("Orbit-1 battery voltage is 28.1 V."),
    ]
    assert str(asyncio.run(env.invoke())) == "Orbit-1 battery voltage is 28.1 V."
    assert effects == [IN_WORDS, QUALIFIED] and len(env.runtime.requests) == 3
    # A failure of another kind is not a refusal of the call's arguments.
    env.runtime.replies = [_call({}, "list", name="mission-list_parameters"), _text("Yamcs is unavailable.")]
    assert str(asyncio.run(env.invoke())) == "Yamcs is unavailable."
    assert all("argument_refusal_not_acted_on" not in request for request in env.runtime.requests)
    assert logged == []


def test_after_a_form_the_restored_thread_keeps_the_round_given(input_runtime, monkeypatch):
    """Given before a question, the round is not given again when the answers continue the turn."""
    env = input_runtime
    _logged(monkeypatch)
    effects = _mission(env)
    env.runtime.replies = [
        _call({"parameters": IN_WORDS}, "words"),
        _text("I could not read the voltage."),
        _call({"specification": json.dumps(question_spec())}, "question-call", name="UserInput-request_user_input"),
    ]
    with pytest.raises(env.stop) as stopped:
        asyncio.run(env.invoke())
    saved = env.state.read("actor", env.descriptor["checkpoint_id"])["value"]["root"]["history"]
    assert env.continuation._thread_findings(ChatHistory.restore_chat_history(saved)) == [
        "argument_refusal_not_acted_on",
    ]
    env.owner.answer_request("actor", stopped.value.input_request["id"], ANSWERS)
    env.descriptor["resume"] = True
    before = len(env.runtime.requests)
    env.runtime.replies = [_call({"parameters": "voltage"}, "after-form"), _text("Still no reading.")]
    assert str(asyncio.run(env.invoke())) == "Still no reading."
    assert effects == [IN_WORDS, "voltage"]
    # Refused again after the form, the reply is delivered: the thread holds the one finding.
    assert len(env.runtime.requests) == before + 2
    assert env.runtime.requests[-1].count("argument_refusal_not_acted_on") == 1


# --- streaming: a held reply is never streamed ---------------------------------------------


def _stream_call(arguments, call_id):
    return FunctionCallContent(id=call_id, index=0, name=FUNCTION, arguments=json.dumps(arguments))


def _streamed(env, monkeypatch, script, *, journaled=True):
    """The agent streamed through the continuation, with a scripted streaming model."""
    async def stream(self, history, settings, function_invoke_attempt=0):
        env.runtime.requests.append(str(history))
        for part in script.pop(0) if script else ["Done."]:
            chunk = {"content": part} if isinstance(part, str) else {"items": [part]}
            yield [StreamingChatMessageContent(role=AuthorRole.ASSISTANT, choice_index=0, **chunk)]

    monkeypatch.setattr(AzureChatCompletion, "_inner_get_streaming_chat_message_contents", stream)
    contexts = env.runtime.contexts
    credentials = importlib.import_module("functions_action_credentials")
    kernel, agent = env.make_agent()
    effects = []
    kernel.add_plugin(Mission(effects), plugin_name="mission")
    frame = contexts.AgentExecutionFrame(env.identity, {"id": "reader", "name": "Reader"}, contexts.DelegationBudget())
    question = [ChatMessageContent(role="user", content="What is the Orbit-1 battery voltage?")]

    async def collect():
        return [str(item.message.content) async for item in env.continuation.stream_credential_agent(agent, question)]

    async def run():
        if not journaled:
            return await collect()
        with contexts.agent_execution(frame), credentials.credential_continuation(env.descriptor):
            return await collect()

    return "".join(asyncio.run(run())), effects


@pytest.mark.parametrize("journaled", [True, False])
def test_a_streamed_reply_after_a_refusal_is_held_and_never_streamed(input_runtime, monkeypatch, journaled):
    env = input_runtime
    logged = _logged(monkeypatch)
    script = [
        [_stream_call({"parameters": IN_WORDS}, "words")],
        ["I could not read ", "the voltage."],
        [_stream_call({"parameters": QUALIFIED}, "qualified")],
        ["Orbit-1 battery voltage ", "is 28.1 V."],
    ]
    text, effects = _streamed(env, monkeypatch, script, journaled=journaled)
    assert text == "Orbit-1 battery voltage is 28.1 V."
    assert effects == [IN_WORDS, QUALIFIED] and len(env.runtime.requests) == 4
    assert json.dumps(_finding(), ensure_ascii=True) in env.runtime.requests[2]
    assert logged[-1]["round_outcome"] == "called_again"
    # Text the agent writes before a corrected call is held until the call, then delivered in order.
    before = len(env.runtime.requests)
    script = [
        [_stream_call({"parameters": IN_WORDS}, "words")],
        ["Reading the qualified name. ", _stream_call({"parameters": QUALIFIED}, "qualified")],
        ["28.1 V."],
    ]
    text, effects = _streamed(env, monkeypatch, script, journaled=journaled)
    assert text == "Reading the qualified name. 28.1 V." and effects == [IN_WORDS, QUALIFIED]
    assert all("argument_refusal_not_acted_on" not in request for request in env.runtime.requests[before:])


# --- without a journal: an orchestration step's agent and a delegated agent ----------------


def test_an_agent_invoked_without_a_journal_is_given_the_round(input_runtime, monkeypatch):
    env = input_runtime
    _logged(monkeypatch)
    env.runtime.replies = [
        _call({"parameters": IN_WORDS}, "words"),
        _text("I could not read the voltage."),
        _call({"parameters": QUALIFIED}, "qualified"),
        _text("28.1 V."),
    ]
    kernel, agent = env.make_agent()
    effects = []
    kernel.add_plugin(Mission(effects), plugin_name="mission")
    question = [ChatMessageContent(role="user", content="What is the Orbit-1 battery voltage?")]
    # No execution frame or continuation descriptor: invoke_credential_agent runs no journal.
    result = asyncio.run(env.continuation.invoke_credential_agent(agent, question))
    assert str(result) == "28.1 V." and effects == [IN_WORDS, QUALIFIED]
    assert json.dumps(_finding(), ensure_ascii=True) in env.runtime.requests[2]


# --- the record the chat turn keeps ---------------------------------------------------------


CALL = {"plugin_name": "mission", "function_name": "get_parameter_values", "function": FUNCTION,
        "arguments": {"parameters": IN_WORDS}}
REFUSAL = Mission([]).get_parameter_values(IN_WORDS)
RECORD = {
    "code": "argument_refusal_not_acted_on", "rule": "once_per_agent_turn",
    "refused_calls": [{
        "plugin_name": "mission", "function_name": "get_parameter_values",
        "refusal_code": "parameter_name_not_qualified", "argument": "parameters",
    }],
    "calls_after_note": 0, "ended_on_refusal": False, "outcome": "answer_stands",
}


def _give(state):
    state.note_result(0, dict(CALL), REFUSAL)
    state.note_reply(_text("I could not read the voltage."))
    assert state.give() is not None


def test_the_round_record_goes_only_to_the_turn_that_gave_it(monkeypatch):
    _logged(monkeypatch)
    records = []
    agent = SimpleNamespace()
    with refusal_rounds.refusal_round_records(records):
        with refusal_rounds.refusal_round(agent) as outer:
            # A delegated agent's turn, inside this one, keeps no record here.
            with refusal_rounds.refusal_round(agent) as inner:
                _give(inner)
            assert outer.record is None
        with refusal_rounds.refusal_round(agent) as state:
            _give(state)
            assert state.give() is None, "given once per turn"
    assert records == [RECORD]
    assert refusal_rounds.refusal_round_metadata(records) == {"argument_refusal_round": RECORD}
    assert refusal_rounds.refusal_round_metadata([]) == {}


def test_the_chat_turn_keeps_the_round_in_its_message_metadata(monkeypatch):
    _logged(monkeypatch)
    with stubbed_app_imports():
        # A copy imported here, under the stubs, is not left for later tests.
        monkeypatch.delitem(sys.modules, "agent_delegation_runtime", raising=False)
        delegation = importlib.import_module("agent_delegation_runtime")
        contexts = importlib.import_module("agent_execution_context")
        continuation = importlib.import_module("functions_action_credential_continuation")

        async def invoke(agent, messages, **kwargs):
            with refusal_rounds.refusal_round(agent) as state:
                _give(state)
            return "Reply."

        async def stream(agent, messages, **kwargs):
            with refusal_rounds.refusal_round(agent) as state:
                _give(state)
                yield "Reply."

        monkeypatch.setattr(continuation, "invoke_credential_agent", invoke)
        monkeypatch.setattr(continuation, "stream_credential_agent", stream)

        def execution():
            return delegation.AgentExecution(
                SimpleNamespace(name="shared"), {"id": "reader", "name": "Reader"}, settings={},
                identity=contexts.ExecutionIdentity("actor", "conversation"),
            )

        invoked = execution()
        assert invoked.last_run_metadata == {}
        assert asyncio.run(invoked.invoke([])) == "Reply."
        assert invoked.last_run_metadata == {"argument_refusal_round": RECORD}

        streamed = execution()

        async def consume():
            return [item async for item in streamed.invoke_stream([])]

        assert asyncio.run(consume()) == ["Reply."]
        assert streamed.last_run_metadata == {"argument_refusal_round": RECORD}
    # Both chat routes store the agent's last_run_metadata as the message's agent_runtime.
    flat = " ".join(CHAT_ROUTE_FILE.read_text(encoding="utf-8").split())
    assert "metadata = getattr(agent, 'last_run_metadata', None)" in flat
    assert flat.count("'agent_runtime': agent_runtime_metadata or None,") == 2
