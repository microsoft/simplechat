#!/usr/bin/env python3
# test_person_wait_state.py
"""
Functional test for waiting on the person as one typed state.
Version: 1.0.194
Implemented in: 1.0.194

This test ensures that every wait only the person can end is one typed record built by
functions_person_wait.py; that the chat content check lets a frame carrying it through in
check-before-display mode while reply text stays held back; that a chat turn's attempt record
keeps the wait beside the stored `interrupted` state and drops it when the continuation ends;
that a workflow run blocked on a failed task's recovery gate reads as waiting on the person with
the gate's choices; and that the alert for a wait is created once and removed when it ends.
"""

import importlib
import os
import sys
from copy import deepcopy

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402
from test_support.orchestration_revisions import AtomicMemoryContainer  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

person_wait = importlib.import_module("functions_person_wait")
person_wait_alerts = importlib.import_module("functions_person_wait_alerts")
checks = importlib.import_module("functions_chat_content_checks")
retry = importlib.import_module("functions_chat_retry")

HELD = {
    "chat_content_output_mode": "check_before_display",
    "enable_content_safety": True,
    "enable_content_safety_chat_output": True,
}
CONVERSATION = "conversation-1"
USER = "user-1"


def _question_wait(request_id="input_1", subject_id="question-1"):
    return person_wait.build_person_wait(
        "user_input", subject_type="chat_turn", subject_id=subject_id, request_id=request_id,
    )


def test_the_vocabulary_builds_one_record_and_refuses_what_it_does_not_name():
    print("Testing the typed wait builder...")
    waiting = _question_wait()
    assert waiting == {
        "kind": "user_input", "subject": {"type": "chat_turn", "id": "question-1"},
        "request_id": "input_1", "choices": ["answer", "stop"], "since": None, "expires_at": None,
    }
    assert person_wait.is_person_wait(waiting)
    for kind, choices in person_wait.PERSON_WAIT_CHOICES.items():
        built = person_wait.build_person_wait(
            kind, subject_type="workflow_run", subject_id="run-1", choices=list(choices),
        )
        assert built["choices"] == list(choices), kind
    for rule, call in (
        ("kind_unknown", lambda: person_wait.build_person_wait(
            "something_else", subject_type="chat_turn", subject_id="q")),
        ("subject_type_unknown", lambda: person_wait.build_person_wait(
            "user_input", subject_type="document", subject_id="q")),
        ("subject_id_missing", lambda: person_wait.build_person_wait(
            "user_input", subject_type="chat_turn", subject_id="")),
        ("choice_unknown", lambda: person_wait.build_person_wait(
            "recovery_decision", subject_type="workflow_run", subject_id="r", choices=["retry", "skip"])),
    ):
        with pytest.raises(person_wait.PersonWaitError) as refused:
            call()
        assert refused.value.rule == rule
    # Only a record of exactly this shape is one; a lookalike is not.
    assert not person_wait.is_person_wait({**waiting, "kind": "question"})
    assert not person_wait.is_person_wait({**waiting, "note": "extra"})
    assert not person_wait.is_person_wait({**waiting, "choices": ["answer", "approve"]})
    print("Test passed!")


def test_each_server_interaction_frame_stands_for_its_wait():
    print("Testing interaction frames as waits...")
    question = {"type": "user_input_required", "input_request": {"id": "input_9", "question": {}}}
    credentials = {"type": "action_credentials_required", "credential_request": {"id": "cred_3"}}
    recovery = {"type": "action_recovery_required", "actions": [], "message": "Review"}
    kinds = []
    for event in (question, credentials, recovery):
        waiting = person_wait.interaction_person_wait(event, subject_type="chat_turn", subject_id="q1")
        assert person_wait.is_person_wait(waiting)
        kinds.append((waiting["kind"], waiting["request_id"]))
        frames = person_wait.waiting_frames(event, waiting)
        # The classic frame first, carrying the wait; then the one terminal frame.
        assert frames[0] == {**event, "waiting": waiting}
        assert frames[1] == {"type": "waiting_on_person", "waiting": waiting}
        assert person_wait.is_waiting_frame(frames[1]) and not person_wait.is_waiting_frame(frames[0])
    assert kinds == [("user_input", "input_9"), ("action_credentials", "cred_3"), ("action_recovery", None)]
    # From 1.0.268 a form the server wrote before a step says the person may go on without it. An
    # agent's question does not, and keeps its two choices.
    form = {"type": "user_input_required", "input_request": {
        "id": "input_10", "question": {}, "choices": ["answer", "continue_without", "stop"],
    }}
    written = person_wait.interaction_person_wait(form, subject_type="orchestration_run", subject_id="run-1")
    asked = person_wait.interaction_person_wait(question, subject_type="orchestration_run", subject_id="run-1")
    assert written["choices"] == ["answer", "continue_without", "stop"]
    assert asked["choices"] == ["answer", "stop"]
    assert person_wait.interaction_person_wait({"type": "thought"}, subject_type="chat_turn", subject_id="q") is None
    print("Test passed!")


def test_check_before_display_lets_a_wait_through_and_still_holds_reply_text():
    print("Testing the content check rule for waits...")
    waiting = _question_wait()
    question = {"type": "user_input_required", "input_request": {"id": "input_1"}}
    # Before 1.0.194 the question frame was held back here, and the turn ended with nothing.
    assert checks.should_withhold_chat_event(question, HELD) is True
    for frame in person_wait.waiting_frames(question, waiting):
        assert checks.should_withhold_chat_event(frame, HELD) is False, frame["type"]
    assert checks.should_withhold_chat_event({"content": "draft reply"}, HELD) is True
    assert checks.should_withhold_chat_event({"type": "thought", "content": "x"}, HELD) is True
    # A frame whose wait is not one the server builds is held back like any other.
    forged = {"type": "waiting_on_person", "waiting": {**waiting, "kind": "anything"}}
    assert checks.should_withhold_chat_event(forged, HELD) is True
    assert checks.should_withhold_chat_event({"content": "x", "waiting": "user_input"}, HELD) is True
    print("Test passed!")


def test_a_workflow_state_is_the_wait_its_gate_stands_for():
    print("Testing workflow runtime states as waits...")
    recovery = person_wait.workflow_person_wait(
        "waiting_recovery", run_id="run-1", gate={"id": "gate-1", "choices": ["retry", "cancel"]},
    )
    assert recovery["kind"] == "recovery_decision" and recovery["choices"] == ["retry", "cancel"]
    assert recovery["request_id"] == "gate-1" and recovery["subject"] == {"type": "workflow_run", "id": "run-1"}
    # A runtime-only choice the page does not offer is left out, not refused.
    paused = person_wait.workflow_person_wait(
        "paused", run_id="run-1", gate={"id": "g", "choices": ["resume", "cancel", "continue_repeat"]},
    )
    assert paused["choices"] == ["resume", "cancel"]
    for state, kind in (
        ("waiting_approval", "approval"), ("waiting_output", "output_review"),
        ("awaiting_sign_in", "sign_in"), ("awaiting_approval", "approval"),
    ):
        assert person_wait.workflow_person_wait(state, run_id="r")["kind"] == kind
    for state in ("running", "queued", "completed", "failed", "cancelling"):
        assert person_wait.workflow_person_wait(state, run_id="r") is None
    print("Test passed!")


class _Controls(AtomicMemoryContainer):
    """The destination-control container: atomic points, and the one query this fix adds."""

    def __init__(self):
        super().__init__("destination_conversation_id")

    def query_items(self, query, parameters=None, partition_key=None, **kwargs):
        values = {item["name"]: item["value"] for item in parameters or []}
        rows = []
        for (partition, _id), item in self.items.items():
            if partition != partition_key:
                continue
            if "c.waiting.request_id" in query and (item.get("waiting") or {}).get("request_id") != values.get("@request_id"):
                continue
            rows.append(deepcopy(item))
        return rows


class _Messages(AtomicMemoryContainer):
    def __init__(self):
        super().__init__("conversation_id")


def _attempt(controls, messages, submission="submission-1"):
    messages.create_item(body={
        "id": "question-1", "conversation_id": CONVERSATION, "role": "user", "content": "Make a CSV",
        "metadata": {"thread_info": {}},
    })
    store = retry.ChatAttemptStore(
        controls, messages, actor_id=USER, conversation_id=CONVERSATION, submission_id=submission,
        authorize=lambda: None,
    )
    question = messages.read_item("question-1", CONVERSATION)
    store.begin({"message": "Make a CSV"}, question)
    store.dispatch()
    return store


def _question_attempt(messages):
    return messages.read_item("question-1", CONVERSATION)["metadata"]["response_attempt"]


def test_a_turn_keeps_its_wait_until_the_continuation_ends():
    print("Testing the attempt record's wait...")
    assert retry.WAITING_ON == ("user_input", "action_credentials", "action_recovery")
    controls, messages = _Controls(), _Messages()
    store = _attempt(controls, messages)
    with pytest.raises(ValueError):
        store.finish_without_reply("interrupted", waiting={"kind": "user_input"})
    with pytest.raises(ValueError):
        store.finish_without_reply("completed", waiting=_question_wait())
    approval = person_wait.build_person_wait("approval", subject_type="chat_turn", subject_id="question-1")
    with pytest.raises(ValueError):
        # Not a wait a chat turn can stop for.
        store.finish_without_reply("interrupted", waiting=approval)

    waiting = _question_wait()
    record = store.finish_without_reply("interrupted", waiting=waiting)
    assert record["state"] == "interrupted" and record["waiting"] == waiting
    assert retry.ChatAttemptStore.waiting_of(record) == waiting
    saved = _question_attempt(messages)
    assert saved["state"] == "interrupted" and saved["waiting"] == waiting and saved["waiting_on"] == "user_input"

    record, found = retry.end_chat_turn_wait(
        controls, messages, actor_id=USER, conversation_id=CONVERSATION,
        destination_ids=(CONVERSATION,), request_id="input_1", state="completed", authorize=lambda: None,
    )
    assert found is None and record["state"] == "completed"
    assert "waiting" not in record and retry.ChatAttemptStore.waiting_of(record) is None
    saved = _question_attempt(messages)
    # A finished turn no longer says it is waiting (in run 23 it still did after the answer).
    assert saved["state"] == "completed" and "waiting" not in saved and "waiting_on" not in saved
    # Nothing waits on the request any more.
    assert retry.end_chat_turn_wait(
        controls, messages, actor_id=USER, conversation_id=CONVERSATION,
        destination_ids=(CONVERSATION,), request_id="input_1", state="failed", authorize=lambda: None,
    ) == (None, None)
    print("Test passed!")


def test_a_continuation_that_stops_again_moves_the_turn_to_its_new_wait():
    print("Testing a continuation that asks again...")
    controls, messages = _Controls(), _Messages()
    store = _attempt(controls, messages)
    store.finish_without_reply("interrupted", waiting=_question_wait())
    record, waiting = retry.end_chat_turn_wait(
        controls, messages, actor_id=USER, conversation_id=CONVERSATION,
        destination_ids=(CONVERSATION,), request_id="input_1", state="completed", authorize=lambda: None,
        next_event={"type": "action_credentials_required", "credential_request": {"id": "cred_2"}},
    )
    assert waiting["kind"] == "action_credentials" and waiting["request_id"] == "cred_2"
    assert waiting["subject"] == {"type": "chat_turn", "id": "question-1"}
    assert record["state"] == "interrupted" and record["waiting"] == waiting
    assert _question_attempt(messages)["waiting"] == waiting
    print("Test passed!")


def test_a_cancelled_turn_is_not_waiting():
    print("Testing that a stop is not a wait...")
    record = {"state": "interrupted", "cancel_reason": "user_requested", "waiting": _question_wait()}
    assert retry.ChatAttemptStore.waiting_of(record) is None
    assert retry.ChatAttemptStore.waiting_of({"state": "completed", "waiting": _question_wait()}) is None
    print("Test passed!")


def test_the_alert_is_keyed_by_the_wait_and_removed_by_its_request():
    print("Testing the waiting alert...")
    created, deleted = [], []

    def create(**kwargs):
        created.append(kwargs)
        return {"id": "n1"}

    def delete(**kwargs):
        deleted.append(kwargs)
        return 1

    waiting = _question_wait()
    assert person_wait_alerts.alert_person_wait(USER, waiting, subject_name="Budget review",
                                         link_url="/chats?conversationId=c", create=create) == {"id": "n1"}
    sent = created[0]
    assert sent["notification_type"] == "waiting_on_you"
    assert sent["idempotency_key"] == person_wait.person_wait_key(waiting)
    assert sent["metadata"]["request_id"] == "input_1" and sent["metadata"]["subject_type"] == "chat_turn"
    # The same wait has the same key, so a second projection returns the first notice.
    assert person_wait.person_wait_key(dict(waiting)) == sent["idempotency_key"]
    assert person_wait.person_wait_key(_question_wait(request_id="input_2")) != sent["idempotency_key"]
    assert person_wait_alerts.alert_person_wait(USER, {"kind": "user_input"}, create=create) is None
    assert person_wait_alerts.alert_person_wait("", waiting, create=create) is None
    assert len(created) == 1

    assert person_wait_alerts.close_person_wait_alerts(request_id="input_1", delete=delete) == 1
    assert deleted[-1]["metadata_filters"] == {"request_id": "input_1"}
    assert deleted[-1]["notification_types"] == ["waiting_on_you"]
    person_wait_alerts.close_person_wait_alerts(subject_type="workflow_run", subject_id="run-1", delete=delete)
    assert deleted[-1]["metadata_filters"] == {"subject_type": "workflow_run", "subject_id": "run-1"}
    assert person_wait_alerts.close_person_wait_alerts(delete=delete) == 0

    def broken(**kwargs):
        raise RuntimeError("storage down")

    # An alert never stops the work that raised it.
    assert person_wait_alerts.alert_person_wait(USER, waiting, create=broken) is None
    assert person_wait_alerts.close_person_wait_alerts(request_id="input_1", delete=broken) == 0
    print("Test passed!")


def test_the_notification_type_is_registered_with_the_same_name():
    print("Testing the notification type parity...")
    source = (APP_ROOT / "functions_notifications.py").read_text(encoding="utf-8")
    assert "WAITING_ON_YOU_NOTIFICATION_TYPE = 'waiting_on_you'" in source
    assert "WAITING_ON_YOU_NOTIFICATION_TYPE: {" in source
    assert person_wait.WAITING_NOTIFICATION_TYPE == "waiting_on_you"
    print("Test passed!")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
