#!/usr/bin/env python3
# test_chat_stream_waiting_terminal.py
"""
Functional test for a classic chat stream that ends waiting on the person.
Version: 1.0.194
Implemented in: 1.0.194

This test ensures that a chat turn that stops for the person ends its stream on the typed
`waiting_on_person` frame: the stream session's status is `waiting_on_person` with the wait
beside it, the turn's outcome record is `waiting` (not `completed`), and the session is not
closed "without explicit terminal event". It replays the stream of run 23's NASA-02 turn 3
(check-before-display on, an agent question after two early frames) before and after the fix,
and checks that the status route and the background stream wrapper read the same typed wait.
"""

import ast
import logging
import os
import sys
from pathlib import Path
from unittest.mock import Mock

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_chat_content_streaming import Cache, frame, stream_classes  # noqa: E402 (adds the app to sys.path)
from functions_chat_content_checks import should_withhold_chat_event  # noqa: E402
from functions_person_wait import interaction_person_wait, waiting_frames  # noqa: E402

APP = Path(__file__).resolve().parents[1] / "application" / "single_app"
HELD = {
    "chat_content_output_mode": "check_before_display",
    "enable_content_safety": True,
    "enable_content_safety_chat_output": True,
}
# The two early frames the run-23 stream published, and the question the agent raised.
EARLY = (
    {"type": "user_message_persisted", "user_message_id": "question-3", "submission_id": "turn"},
    {"type": "conversation_metadata", "conversation_id": "conversation", "submission_id": "turn"},
)
QUESTION = {"type": "user_input_required", "input_request": {"id": "input_1", "question": {"title": "Which rows?"}}}


def _session():
    module = stream_classes(Cache(), Mock(return_value=None))
    session = module.ActiveConversationStreamSession("owner", "conversation", submission_id="turn")
    session.initialize()
    return module, session


def _publish_through_filter(session, payloads):
    """What the background wrapper publishes: every frame the content check does not hold back."""
    for payload in payloads:
        if not should_withhold_chat_event(payload, HELD):
            session.publish(frame(payload))


def _logged(module, message):
    return [call for call in module.log_event.call_args_list if call.args and call.args[0] == message]


def test_before_the_fix_the_question_was_withheld_and_the_turn_read_completed():
    print("Testing the run 23 stream without the typed wait...")
    module, session = _session()
    _publish_through_filter(session, [*EARLY, QUESTION])
    session.close()
    snapshot = session.get_status_snapshot()
    # As saved in run 23: 2 events, closed without a terminal frame, outcome completed.
    assert snapshot["event_count"] == 2 and snapshot["status"] == "completed"
    assert _logged(module, "[STREAMING] Stream session closed without explicit terminal event")
    assert module.log_chat_execution_outcome.call_args.kwargs["status"] == "completed"
    print("Test passed!")


def test_the_turn_ends_on_the_waiting_frame():
    print("Testing the run 23 stream with the typed wait...")
    module, session = _session()
    waiting = interaction_person_wait(QUESTION, subject_type="chat_turn", subject_id="question-3")
    _publish_through_filter(session, [*EARLY, *waiting_frames(QUESTION, waiting)])
    snapshot = session.get_status_snapshot()
    assert snapshot["event_count"] == 4
    assert snapshot["status"] == "waiting_on_person" and snapshot["active"] is False
    assert snapshot["waiting"] == waiting
    outcome = module.log_chat_execution_outcome.call_args.kwargs
    assert outcome["status"] == "waiting" and outcome["outcome"] == "waiting"
    ended = _logged(module, "[STREAMING] Stream session ended waiting on the person")
    assert ended and ended[0].kwargs["level"] == logging.INFO
    session.close()
    assert not _logged(module, "[STREAMING] Stream session closed without explicit terminal event")
    assert session.get_status_snapshot()["status"] == "waiting_on_person"
    # Once ended, nothing reopens it: the outcome is recorded once.
    assert module.log_chat_execution_outcome.call_count == 1
    print("Test passed!")


def test_a_waiting_session_is_terminal_for_readers():
    print("Testing that a waiting session is terminal...")
    module, _session_unused = _session()
    assert "waiting_on_person" in module.TERMINAL_STREAM_STATUSES
    assert module.STREAM_STATUS_WAITING_ON_PERSON == "waiting_on_person"
    print("Test passed!")


def _function_source(name):
    tree = ast.parse((APP / "route_backend_chats.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return ast.get_source_segment((APP / "route_backend_chats.py").read_text(encoding="utf-8"), node)
    raise AssertionError(name)


def test_the_status_route_and_the_wrapper_read_the_same_wait():
    print("Testing the status route and the background wrapper...")
    status = _function_source("chat_stream_status_api")
    # The attempt's typed wait answers the read, before the terminal mapping that said `error`.
    assert status.index("ChatAttemptStore.waiting_of(record)") < status.index("record['state'] in ChatAttemptStore.TERMINAL")
    assert "'status': STREAM_STATUS_WAITING_ON_PERSON, 'waiting': waiting" in status
    wrapper = _function_source("build_background_stream_response")
    assert "durable_attempt.finish_without_reply('interrupted', waiting=waiting_record)" in wrapper
    assert "waiting_on='user_input'" not in wrapper
    frames = _function_source("_person_wait_frames")
    assert "waiting_frames(event, waiting)" in frames and "is_personal_chat_conversation(conversation_item)" in frames
    source = (APP / "route_backend_chats.py").read_text(encoding="utf-8")
    # Every place the classic stream stopped for the person now ends on the typed frames.
    assert source.count("_person_wait_frames(") == 4
    assert 'yield f"data: {json.dumps(error.event)}\\n\\n"' not in source
    print("Test passed!")


if __name__ == "__main__":
    import pytest

    sys.exit(pytest.main([__file__, "-q"]))
