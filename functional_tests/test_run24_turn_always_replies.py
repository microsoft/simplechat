# test_run24_turn_always_replies.py
"""Functional test: a chat turn always ends with a saved message its last frame names.

Version: 1.0.220
Implemented in: 1.0.220

Run 24, NASA-02 turn 3: after the agent's form was answered, the user-input resume raised
UnboundLocalError (``frames()`` read the execution frame ``frame`` and later bound ``frame``
as a loop variable), and its failure branch sent an error frame and saved nothing. This test
ensures that:

- the resume route runs from a saved agent question to a saved reply with citations
  captured, as the V2 runtime configures the capture (it failed before the rename);
- a resume that fails ends with a saved failure reply its done frame names, and a reply saved
  before the failure is named, never replaced;
- the failure-reply function says when nothing could be saved;
- every stream frame that ends a turn without naming a saved message is listed in
  functional_tests/turn_end_without_reply.json, and that list may only shrink.
"""

import asyncio
import importlib
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

sys.path.append(str(Path(__file__).resolve().parent))

from test_guided_user_input import input_runtime, runtime, continuation_services  # noqa: F401,E402
from test_guided_user_input_routes import answer_body, routes, sign_in  # noqa: F401,E402


REPO_ROOT = Path(__file__).resolve().parents[1]
SINGLE_APP_DIR = REPO_ROOT / "application" / "single_app"
sys.path.insert(0, str(REPO_ROOT / "scripts"))
sys.path.insert(0, str(SINGLE_APP_DIR))

import check_turn_ends  # noqa: E402
import functions_chat_turn_end as turn_end  # noqa: E402

CAPTURED_CITATION = {
    "tool_name": "tickets.lookup", "function_arguments": {"ticket": "T-1"},
    "function_result": "A retained result",
}


def _module(name, **values):
    result = ModuleType(name)
    result.__dict__.update(values)
    return result


def _frames(response):
    return [json.loads(line[6:]) for line in response.get_data(as_text=True).splitlines() if line.startswith("data: ")]


def _continue(routes, monkeypatch, *, finalize=None):
    """Answer the saved question and continue it through the real chat continuation.

    Citation capture is configured as the V2 runtime configures it, so the continuation
    reads its execution frame; the frame given to the capture is recorded.
    """
    delegation = importlib.import_module("agent_delegation_runtime")
    contexts = importlib.import_module("agent_execution_context")
    agents = importlib.import_module("functions_agent_delegation")
    monkeypatch.setattr(routes.owner, "_chat_continue", routes.real_continue)
    monkeypatch.setattr(contexts, "capture_execution_identity", lambda *args, **kwargs: routes.env.identity)
    monkeypatch.setattr(delegation, "_build_local_agent", lambda *args, **kwargs: routes.env.make_agent())
    monkeypatch.setattr(agents, "resolve_delegation_agent", lambda *args, **kwargs: {"id": "reader", "name": "Reader"})
    captured_frames = []

    def capture_citations(frame):
        captured_frames.append(frame)
        return [CAPTURED_CITATION]

    services = routes.env.owner._services
    monkeypatch.setattr(routes.env.owner, "_services", type(services)(
        services.normalize_question, services.normalize_answer, services.check_display_text, capture_citations,
    ))
    persisted = []

    def persist(message, user_id, **kwargs):
        persisted.append(message)
        return message

    def finished_reply(**kwargs):
        return {"content": kwargs["reply"], "metadata": {"agent_reply_outcome": {"file_created": False}}}

    monkeypatch.setitem(sys.modules, "route_backend_chats", _module(
        "route_backend_chats", _persist_screened_assistant=persist,
        finalize_resumed_agent_reply=finalize or finished_reply,
    ))
    monkeypatch.setitem(sys.modules, "functions_m365_runtime", _module(
        "functions_m365_runtime", initialize_m365_chat_context=lambda *args: None,
        record_m365_pending=lambda error: error.payload, record_m365_auth_wait=lambda error: error.payload,
    ))
    sign_in(routes.client)
    path = "/api/v2/user-input/" + routes.request["id"]
    headers = {"X-CSRFToken": "fixture-token"}
    assert routes.client.post(path + "/answer", json=answer_body(), headers=headers).status_code == 200
    response = routes.client.post(path + "/continue", json={"submission_id": "answer-once"}, headers=headers)
    assert response.status_code == 200
    return _frames(response), persisted, captured_frames


def test_resume_with_citation_capture_saves_the_reply(routes, monkeypatch):
    """NASA-02 turn 3: before the rename this ended with an error frame and nothing saved."""
    frames, persisted, captured_frames = _continue(routes, monkeypatch)
    terminal = frames[-1]
    assert terminal.get("done") is True and "error" not in terminal, terminal
    assert terminal.get("status") != "failed", "The continuation failed: " + json.dumps(terminal)
    assert len(persisted) == 1 and terminal["message_id"] == persisted[0]["id"]
    assert CAPTURED_CITATION in persisted[0]["agent_citations"]
    contexts = importlib.import_module("agent_execution_context")
    assert len(captured_frames) == 1 and isinstance(captured_frames[0], contexts.AgentExecutionFrame)
    assert routes.ended_waits == [(routes.request["id"], "completed", None)]


def test_a_failed_resume_ends_with_a_saved_failure_reply(routes, monkeypatch):
    def failing_finalize(**kwargs):
        raise RuntimeError("publication stopped")

    frames, persisted, _captured = _continue(routes, monkeypatch, finalize=failing_finalize)
    terminal = frames[-1]
    assert len(persisted) == 1
    reply = persisted[0]
    assert reply["role"] == "assistant" and reply["id"].startswith("input_answer_")
    assert reply["metadata"][turn_end.TURN_END_METADATA] == {"state": "failed", "code": "input_continuation_failed"}
    assert terminal == {
        "done": True, "status": "failed", "outcome": "failed", "code": "input_continuation_failed",
        "conversation_id": "conversation", "message_id": reply["id"], "message_saved": True,
        "full_content": reply["content"], "role": "assistant", "reload_messages": True,
    }
    assert "error" not in terminal
    current = routes.env.owner.read_request("actor", routes.request["id"])
    assert current["status"] == "failed"
    assert routes.ended_waits == [(routes.request["id"], "failed", None)]


def test_a_failure_after_the_reply_was_saved_names_that_reply(routes, monkeypatch):
    real_finish = routes.owner.finish_request

    def finish(user_id, request_id, claim, status, outcome=None):
        if status == "completed":
            raise RuntimeError("the request could not be closed")
        return real_finish(user_id, request_id, claim, status) if outcome is None else real_finish(
            user_id, request_id, claim, status, outcome,
        )

    monkeypatch.setattr(routes.owner, "finish_request", finish)
    frames, persisted, _captured = _continue(routes, monkeypatch)
    terminal = frames[-1]
    assert len(persisted) == 1, "The saved answer was replaced by a failure reply."
    assert terminal["message_id"] == persisted[0]["id"] and terminal["message_saved"] is True
    assert terminal["status"] == "failed" and terminal["full_content"] == persisted[0]["content"]
    assert turn_end.TURN_END_METADATA not in persisted[0]["metadata"]


def test_the_failure_reply_function_says_when_nothing_was_saved():
    def refuse(message, user_id):
        raise OSError("storage unavailable")

    frame = turn_end.end_turn_with_failure_reply(
        message_id="reply-1", conversation_id="conversation", user_id="actor",
        content="The saved work could not finish.", code="input_continuation_failed", persist=refuse,
    )
    assert frame["done"] is True and frame["status"] == "failed"
    assert frame["message_saved"] is False and frame["message_id"] is None
    assert frame["code"] == turn_end.MESSAGE_NOT_SAVED and frame["error"] == "The saved work could not finish."


def test_a_failure_reply_that_cannot_be_published_is_named_where_it_was_saved():
    saved = []

    def persist(message, user_id):
        saved.append(message)
        return message

    def publish(reply):
        raise OSError("shared conversation unavailable")

    frame = turn_end.end_turn_with_failure_reply(
        message_id="reply-1", conversation_id="source", user_id="actor", content="Could not finish.",
        code="credential_continuation_failed", persist=persist, publish=publish,
        frame_conversation_id="visible",
    )
    assert frame["message_id"] == "reply-1" and frame["conversation_id"] == "source"
    assert saved[0]["agent_display_name"] is None


def test_the_sign_in_resume_saves_a_failure_reply_through_the_same_function():
    source = (SINGLE_APP_DIR / "route_backend_action_credentials.py").read_text(encoding="utf-8")
    branch = source[source.index("        except Exception as error:\n            status = \"failed\""):]
    branch = branch[:branch.index("    return Response(frames()")]
    assert "end_turn_with_failure_reply(" in branch and 'code="credential_continuation_failed"' in branch
    # A saved reply that is not yet delivered waits for the person's retry (a listed wait).
    assert 'if status == "ready" and not delivered:' in branch


def _inventory():
    text = (REPO_ROOT / check_turn_ends.INVENTORY_PATH).read_text(encoding="utf-8")
    return json.loads(text), check_turn_ends.inventory_counts(text)


def test_every_turn_end_without_a_saved_reply_is_listed():
    document, listed = _inventory()
    current = check_turn_ends.scan()
    new = sorted(set(current) - set(listed))
    gone = sorted(set(listed) - set(current))
    changed = sorted(key for key in set(current) & set(listed) if current[key] != listed[key])
    assert not new, (
        "A stream can end a turn without naming a saved message. Save the turn's reply and name it "
        "(functions_chat_turn_end.end_turn_with_failure_reply); the list may only shrink: " + "; ".join(new)
    )
    assert not gone, "These exits now name a saved message or are gone: remove them from the list: " + "; ".join(gone)
    assert not changed, "Counts changed; lower them (they may not rise): " + "; ".join(
        f"{key} {listed[key]} -> {current[key]}" for key in changed
    )
    assert all(entry["kind"] in check_turn_ends.KINDS for entry in document["exits"])
    exits = [entry["exit"] for entry in document["exits"]]
    assert exits == sorted(exits) and len(exits) == len(set(exits))


def test_the_resume_routes_have_no_unlisted_failure_exit():
    _document, listed = _inventory()
    resume = {key: count for key, count in listed.items() if key.startswith((
        "route_backend_user_input.py::", "route_backend_action_credentials.py::",
    ))}
    kinds = {entry["exit"]: entry["kind"] for entry in _document["exits"]}
    assert all(kinds[key] != "failure" for key in resume), resume


def test_the_scan_follows_builders_and_named_frames(tmp_path):
    source = '''
def build_error(message):
    return {"error": message}

def build_done(conversation_id, message_id=None):
    return serialize_sse({"done": True, "conversation_id": conversation_id, "message_id": message_id})

def stream():
    yield build_error("failed")
    yield build_done("c", message_id=saved["id"])
    yield build_done("c")
    payload = {"error": "x", "done": True}
    yield f"data: {json.dumps(payload)}"
    yield {"done": True, "message_id": saved["id"]}
'''
    (tmp_path / "fixture_stream.py").write_text(source, encoding="utf-8")
    found = check_turn_ends.scan(tmp_path)
    assert found == {
        "fixture_stream.py::stream::build_error()": 1,
        "fixture_stream.py::stream::build_done()": 1,
        "fixture_stream.py::stream::done,error": 1,
    }


def test_the_inventory_may_only_shrink():
    base = {"a": 2, "b": 1}
    assert check_turn_ends.grown(base, {"a": 1}) == []
    assert check_turn_ends.grown(base, {"a": 3, "b": 1}) == [("a", 2, 3)]
    assert check_turn_ends.grown(base, {"a": 2, "c": 1}) == [("c", 0, 1)]
    assert check_turn_ends.grown(None, {"c": 1}) == []


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
