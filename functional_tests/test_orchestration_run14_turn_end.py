#!/usr/bin/env python3
# test_orchestration_run14_turn_end.py
"""
Functional test for the end of a turn the server stopped following.
Version: 1.0.223
Implemented in: 0.261.554

This test ensures that a failed attempt the server decided to follow and then could not
is recorded as the end of its turn, so a new request is not refused and the page stops
waiting, and that a preparation which lost a concurrent write is tried again.
"""
import os
import sys

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_harness_routes import modules  # noqa: E402,F401 (fixture)


def test_a_turn_the_server_stopped_following_is_over_for_every_reader(modules, monkeypatch):
    print("Testing a failed attempt the server gave up on no longer holds the turn open...")
    from datetime import datetime, timezone

    route = modules.route
    on = {"enable_chat_orchestration_reactive_loop": True, "enable_chat_orchestration_one_turn": True}
    decision = {"kind": "retry", "recovery": "continue_attempt", "round": 1, "round_limit": 2}
    failed = {
        "id": "run-1", "status": "failed", "conversation_id": "c", "turn_id": "turn-1",
        "completed_at": datetime.now(timezone.utc).isoformat(),
    }
    assert route._turn_continuation(failed, decision, "owner", on) == {"round": 1, "round_limit": 2}
    ended = {**failed, "server_continuation_ended_at": datetime.now(timezone.utc).isoformat()}
    assert route._turn_continuation(ended, decision, "owner", on) is None

    monkeypatch.setattr(route, "_automatic_continuation", lambda *args, **kwargs: (decision, None))
    monkeypatch.setattr(route, "recovery_projection", lambda record: {})
    for record, held in ((failed, "attempt_decided"), (ended, None)):
        monkeypatch.setattr(route, "list_conversation_runs", lambda *args, _record=record, **kwargs: [_record])
        assert route._turn_in_progress("c", "owner", on, "turn-2") == held, record


def test_the_end_of_a_turn_is_recorded_on_its_failed_attempt_once(modules, monkeypatch):
    print("Testing the server records that it stopped following a failed attempt...")
    route = modules.route
    saved = []
    record = {"id": "run-1", "status": "failed"}
    monkeypatch.setattr(route, "get_orchestration_run", lambda *args, **kwargs: dict(record))
    monkeypatch.setattr(
        route, "update_orchestration_run", lambda run_id, user_id, updates, **kwargs: saved.append(updates),
    )
    route._mark_turn_not_continued("run-1", "owner", "c")
    assert len(saved) == 1 and set(saved[0]) == {"server_continuation_ended_at"}
    for other in (
        {"status": "completed"}, {"latest_attempt_run_id": "run-2"},
        {"server_continuation_ended_at": "2026-12-04T00:00:00+00:00"},
    ):
        record.update({"status": "failed", "latest_attempt_run_id": None, "server_continuation_ended_at": None})
        record.update(other)
        route._mark_turn_not_continued("run-1", "owner", "c")
    assert len(saved) == 1


def test_a_preparation_that_lost_a_write_is_tried_again():
    print("Testing the server prepares the next attempt again after a concurrent write...")
    with open(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "application", "single_app",
        "route_backend_orchestration.py",
    ), encoding="utf-8") as source_file:
        source = source_file.read()
    body = source[source.index("def _continue_failed_run("):source.index("def _mark_turn_not_continued(")]
    assert "for prepare_try in range(1, _PREPARE_NEXT_TRIES + 1):" in body
    assert "exc.code != 'recovery_changed' or prepare_try == _PREPARE_NEXT_TRIES" in body
    assert "_mark_turn_not_continued(run_id, user_id, conversation_id)" in body


def test_a_next_attempt_does_not_inherit_the_first_attempts_message_time():
    print("Testing a next attempt starts without the earlier attempt's message time...")
    with open(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "application", "single_app",
        "functions_orchestration_recovery.py",
    ), encoding="utf-8") as source_file:
        source = source_file.read()
    # The new attempt is built in one place for a retry and for a held answer's delivery (1.0.223).
    body = source[source.index("    child = run_store._strip_cosmos_metadata(deepcopy(source))"):]
    dropped = body[:body.index("):")]
    for key in ("assistant_message_id", "assistant_message_created_at", "server_continuation_ended_at"):
        assert f"'{key}'" in dropped, key
