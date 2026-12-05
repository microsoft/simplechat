#!/usr/bin/env python3
# test_orchestration_run_endings_after_close.py
"""
Functional test for a closed run's reported outcome and the record of an unconfirmed answer.
Version: 1.0.9
Implemented in: 1.0.9

This test ensures that a run is reported to its client with the outcome its saved record
holds (item 34 of the loop proposal): what the client is told is built from the record as
the close saves it, before the close, and an error raised after the close is logged with its
type and stage and changes nothing the client is told. It also ensures that a read of the
message store that does not confirm a published answer is logged with which read it was,
how it ended, its status code, the time since the publish, how the publish ended and which
attempt it was (item 29), and that each of those fields reaches the log as its value.
"""

import importlib
import json
import os
import sys

from azure.cosmos.exceptions import CosmosResourceNotFoundError

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401
from test_support.orchestration_harness_execution import decoded_frames, input_binding  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402

ANSWER = "Prepared answer for the closed run."
NOT_CONFIRMED = "A read of the message store did not confirm the run's answer."


def _capture(monkeypatch):
    execution = importlib.import_module("functions_orchestration_execution")
    events = []
    monkeypatch.setattr(
        execution, "log_event", lambda message, **kwargs: events.append((message, kwargs.get("extra") or {})),
    )
    return execution, events


def _records(events, text):
    return [extra for message, extra in events if text in message]


def _logged(extra):
    return importlib.import_module("functions_appinsights")._build_logger_extra("message", extra)


def _prepare(harness):
    harness.create(replies=[ANSWER], final_response=input_binding("prepare"))
    return harness.prepare()


def _assert_completed(frames, harness):
    done = decoded_frames(frames)[-1]
    saved = harness.read()
    assert saved["status"] == "completed" and saved["message_saved"] is True
    assert saved["execution_lease"] is None
    assert done["status"] == "completed" and done["message_saved"] is True
    assert done["full_content"] == ANSWER
    assert done["finalization_status"] == saved["finalization_status"]
    assert done["attempt_index"] == saved.get("attempt_index", 1)
    return done


def test_version_includes_the_run_ending_fix():
    assert_app_version_at_least("1.0.9")


def test_an_error_logging_the_outcome_after_the_close_does_not_change_what_the_client_is_told(
    harness, monkeypatch,
):
    print("Testing an error after the close...")
    execution_module, events = _capture(monkeypatch)

    def broken(**kwargs):
        raise RuntimeError("PRIVATE outcome log failure")

    monkeypatch.setattr(execution_module, "log_chat_execution_outcome", broken)
    frames = _prepare(harness).execute()

    _assert_completed(frames, harness)
    logged = _records(events, "A closed run's outcome could not be logged.")
    assert len(logged) == 1
    assert logged[0]["stage"] == "outcome_log" and logged[0]["error_type"] == "RuntimeError"
    assert not _records(events, "Headless message publication was not confirmed.")
    assert "PRIVATE" not in json.dumps(frames) and "PRIVATE" not in repr(events)
    assert _logged(logged[0])["sc_stage"] == "outcome_log"
    print("Test passed!")


def test_an_error_settling_the_question_after_the_close_is_logged_with_its_stage(harness, monkeypatch):
    print("Testing a question that cannot be settled after the close...")
    execution_module, events = _capture(monkeypatch)

    def broken(*args, **kwargs):
        raise RuntimeError("PRIVATE settle failure")

    monkeypatch.setattr(execution_module, "settle_planning_attempt", broken)
    frames = _prepare(harness).execute()

    _assert_completed(frames, harness)
    logged = _records(events, "A question's planning status could not be settled.")
    assert len(logged) == 1 and logged[0]["stage"] == "question_settle"
    print("Test passed!")


def test_an_error_saving_a_retried_questions_state_is_logged_and_the_outcome_stands(harness, monkeypatch):
    print("Testing a retried question's state that cannot be saved...")
    execution_module, events = _capture(monkeypatch)
    retry = importlib.import_module("functions_chat_retry")
    calls = []

    def broken(*args, **kwargs):
        calls.append(args[3])
        raise RuntimeError("PRIVATE retry state failure")

    monkeypatch.setattr(retry, "set_retry_attempt_state", broken)
    execution = _prepare(harness)
    # The run answers a question asked again; its state is saved once the run is closed.
    execution.record["requires_fresh_review"] = True
    frames = execution.execute()

    _assert_completed(frames, harness)
    assert calls == ["completed"]
    logged = _records(events, "A retried question's attempt state could not be saved.")
    assert len(logged) == 1 and logged[0]["stage"] == "retry_attempt_state"
    assert logged[0]["error_type"] == "RuntimeError"
    print("Test passed!")


def test_the_client_is_told_what_the_close_saves_before_the_close(harness, monkeypatch):
    print("Testing the final event is built before the close...")
    execution_module, _ = _capture(monkeypatch)
    order = []
    real_event = execution_module.build_run_done_event

    def done_event(*args, **kwargs):
        order.append("done_event")
        return real_event(*args, **kwargs)

    monkeypatch.setattr(execution_module, "build_run_done_event", done_event)
    execution = _prepare(harness)
    real_close = execution.lease.close

    def close(*args, **kwargs):
        order.append("close")
        return real_close(*args, **kwargs)

    monkeypatch.setattr(execution.lease, "close", close)
    frames = execution.execute()

    done = _assert_completed(frames, harness)
    # The final event is built once, before the first close. Ending the execution closes
    # its lease again, which changes nothing.
    assert order.count("done_event") == 1 and order[:2] == ["done_event", "close"]
    saved = harness.read()
    recovery = importlib.import_module("functions_orchestration_recovery")
    public = recovery.public_execution_fields(saved)
    assert done["recovery"] == json.loads(json.dumps(public["recovery"]))
    assert done["retry_of_run_id"] == public["retry_of_run_id"]
    print("Test passed!")


def _not_confirmed(harness, monkeypatch, reply):
    """Run until the answer is published, then answer the read that confirms it with ``reply``."""
    execution_module, events = _capture(monkeypatch)
    execution = _prepare(harness)
    published = {}
    real_publish = execution.lease.publish_message

    def publish(document):
        published["id"] = document["id"]
        return real_publish(document)

    monkeypatch.setattr(execution.lease, "publish_message", publish)
    real_read = harness.messages.read_item

    def read_item(item, partition_key, **kwargs):
        if item == published.get("id"):
            return reply(real_read(item, partition_key, **kwargs))
        return real_read(item, partition_key, **kwargs)

    monkeypatch.setattr(harness.messages, "read_item", read_item)
    frames = execution.execute()
    done = decoded_frames(frames)[-1]
    assert done["status"] == "failed" and done["message_saved"] is False
    assert done["failure"]["code"] == "message_not_saved"
    records = _records(events, NOT_CONFIRMED)
    assert len(records) == 1
    return records[0]


def test_an_answer_not_found_after_its_publish_says_which_read_and_how_the_publish_ended(harness, monkeypatch):
    print("Testing an answer not found when it is read back...")

    def not_found(document):
        raise CosmosResourceNotFoundError(status_code=404, message="PRIVATE missing message")

    record = _not_confirmed(harness, monkeypatch, not_found)

    assert record["stage"] == "answer_confirmation"
    assert record["read_kind"] == "answer_after_publish" and record["read_outcome"] == "not_found"
    assert record["status_code"] == 404
    assert record["publish_attempt"] == 1 and record["publish_operation"] == "create"
    assert record["publish_acknowledged"] is True and record["publish_returned_record"] is True
    assert record["publish_status_code"] == 201
    assert record["finalize_attempt"] == 1 and record["attempt_index"] == 1
    assert type(record["ms_since_publish"]) is int and record["ms_since_publish"] >= 0
    assert record["error_type"] == "CosmosResourceNotFoundError"
    assert "run_id" not in record and "PRIVATE" not in repr(record)
    # Each field reaches the log as its value, not only as a length (item 73).
    logged = _logged(record)
    for name in (
        "read_kind", "read_outcome", "status_code", "publish_attempt", "publish_operation",
        "publish_acknowledged", "publish_returned_record", "publish_status_code",
        "finalize_attempt", "ms_since_publish",
    ):
        assert logged[f"sc_{name}"] == record[name], name
    print("Test passed!")


def test_an_answer_read_back_different_says_so(harness, monkeypatch):
    print("Testing an answer that reads back different...")

    def different(document):
        return {**document, "content": "PRIVATE other content"}

    record = _not_confirmed(harness, monkeypatch, different)
    assert record["read_kind"] == "answer_after_publish" and record["read_outcome"] == "different"
    assert record["status_code"] is None and record["publish_attempt"] == 1
    assert "PRIVATE" not in repr(record)
    print("Test passed!")


def test_publication_facts_say_how_the_publish_ended():
    recovery = importlib.import_module("functions_orchestration_recovery")
    reply = [
        {"statusCode": 200, "resourceBody": {"id": "guard"}},
        {"statusCode": 201, "resourceBody": {"id": "message-1", "content": "PRIVATE"}},
    ]
    assert recovery._publication_facts(reply, "message-1", attempt=1, operation="create", acknowledged=True) == {
        "attempt": 1, "operation": "create", "acknowledged": True, "returned_record": True, "status_code": 201,
    }
    # The store's reply may give a status as text; a body for another item is not the message.
    other = [reply[0], {"statusCode": "200", "resourceBody": {"id": "another"}}]
    assert recovery._publication_facts(other, "message-1", attempt=2, operation="replace", acknowledged=True) == {
        "attempt": 2, "operation": "replace", "acknowledged": True, "returned_record": False, "status_code": 200,
    }
    # Found saved after the reply was lost: no reply to read.
    assert recovery._publication_facts(None, "message-1", attempt=1, operation="create", acknowledged=False) == {
        "attempt": 1, "operation": "create", "acknowledged": False, "returned_record": False, "status_code": None,
    }
    odd = [reply[0], {"statusCode": "two hundred", "resourceBody": "PRIVATE"}]
    facts = recovery._publication_facts(odd, "message-1", attempt=1, operation="create", acknowledged=True)
    assert facts["status_code"] is None and facts["returned_record"] is False
