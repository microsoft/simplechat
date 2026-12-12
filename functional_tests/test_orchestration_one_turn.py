#!/usr/bin/env python3
# test_orchestration_one_turn.py
"""
Functional test for one turn across its attempts.
Version: 1.0.132
Implemented in: 0.261.503

This test ensures that, with the setting on, a failed attempt the server goes on from says so
on its last frame and on its saved run, that its saved message is marked as replaced when the
next attempt starts so every reader hides it at once, that an attempt whose turn ends with it
says nothing, that a later attempt which was prepared and never started does not count, that a
later attempt created in a later minute is checked with the time the turn began (1.0.132), and
that none of this happens while the setting is off.
"""

import importlib
import json
from datetime import timedelta
import os
import sys

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_harness_routes import modules, real_http_harness  # noqa: E402,F401 (fixtures)
from test_orchestration_server_continuation import _answer_report, _wait_for_attempts  # noqa: E402
from test_support.orchestration_harness_execution import compose_step, input_binding  # noqa: E402

ONE_TURN = "enable_chat_orchestration_one_turn"
LOOP = "enable_chat_orchestration_reactive_loop"
LEDGER = "enable_chat_orchestration_turn_ledger"


def answer(run_id, **orchestration):
    return {
        "id": f"assistant-{run_id}", "role": "assistant", "content": "saved text",
        "metadata": {"orchestration": {"run_id": run_id, **orchestration}},
    }


def failing_then_completing(harness, **settings):
    """A run whose first attempt fails its answer check and whose next attempt passes it."""
    harness.settings.update({
        "enable_chat_orchestration_completeness_check": True,
        "chat_orchestration_max_recovery_rounds": 1, **settings,
    })
    return harness.create(
        steps=[compose_step()],
        replies=[
            "Evaluation", _answer_report("unsupported"), "Evaluation first", _answer_report("unsupported"),
            "Evaluation final", _answer_report("unsupported"),
            _answer_report("unsupported"), "Evaluation third", _answer_report("unsupported"),
            "Evaluation fourth", _answer_report("unsupported"),
            _answer_report("satisfied"),
        ],
        final_response=input_binding("prepare"),
    )


def run(runtime, record):
    response = runtime.client.post("/api/v2/orchestration/run", json={
        "run_id": record["id"], "conversation_id": "conversation-1",
    }, buffered=True)
    return [
        json.loads(frame.partition("data:")[2].strip())
        for frame in response.get_data(as_text=True).split("\n\n") if frame.startswith("data:")
    ]


def saved_answer(harness, run_id):
    checkpoints = importlib.import_module("functions_orchestration_checkpoints")
    return harness.messages.read_item(checkpoints.orchestration_answer_message_id(run_id), "conversation-1")


def detail(runtime, run_id):
    response = runtime.client.get(
        f"/api/v2/orchestration/runs/{run_id}", query_string={"conversation_id": "conversation-1"},
    )
    assert response.status_code == 200, response.get_data(as_text=True)
    return response.get_json()["run"]


def test_an_attempt_marked_as_replaced_is_hidden_from_every_reader():
    from test_support.app_stubs import APP_ROOT

    sys.path.insert(0, str(APP_ROOT))
    attempts = importlib.import_module("functions_orchestration_attempts")
    question = {"id": "question", "role": "user", "content": "q"}
    # The next attempt has started and has no message yet: the mark alone hides the failed one.
    marked = [question, answer("run-1", superseded_by_run_id="run-2")]
    assert attempts.superseded_orchestration_run_ids(marked) == {"run-1"}
    assert attempts.exclude_superseded_orchestration_attempts(marked) == [question]
    # A retry still replaces what it retried, with the mark or without it.
    chain = [
        answer("run-1", superseded_by_run_id="run-2"),
        answer("run-2", retry_of_run_id="run-1", superseded_by_run_id="run-3"),
        answer("run-3", retry_of_run_id="run-2"), answer("run-9"),
    ]
    assert attempts.superseded_orchestration_run_ids(chain) == {"run-1", "run-2"}
    assert [item["id"] for item in attempts.exclude_superseded_orchestration_attempts(chain)] == [
        "assistant-run-3", "assistant-run-9",
    ]
    # A mark that names the attempt itself, or is not a run id, replaces nothing.
    for value in ("run-1", "", None, 5):
        assert attempts.superseded_orchestration_run_ids([answer("run-1", superseded_by_run_id=value)]) == set()
    unowned = {"id": "x", "role": "assistant", "metadata": {"orchestration": {"superseded_by_run_id": "run-2"}}}
    assert attempts.superseded_orchestration_run_ids([unowned, None, "text"]) == set()


def test_a_failed_attempt_the_server_goes_on_from_is_one_turn(real_http_harness):
    runtime = real_http_harness
    harness = runtime.harness
    record = failing_then_completing(harness, **{LOOP: True, ONE_TURN: True, LEDGER: True})
    frames = run(runtime, record)
    # The attempt failed, and its last frame says the turn goes on: one more attempt of the one allowed.
    assert frames[-1]["status"] == "failed" and frames[-1]["run_id"] == record["id"]
    assert frames[-1]["turn_continues"] == {"round": 1, "round_limit": 1}
    first, second = _wait_for_attempts(harness, 2)
    assert (first["status"], second["status"]) == ("failed", "completed")

    # When the next attempt started, the failed attempt's saved message was marked as replaced.
    message = saved_answer(harness, first["id"])
    assert message["metadata"]["orchestration"]["superseded_by_run_id"] == second["id"]
    assert message["metadata"]["orchestration"]["run_id"] == first["id"]
    # Only the mark was added: the message a reader fingerprints is unchanged.
    assert message["role"] == "assistant" and message["content"]
    # Every reader now shows one answer for the turn.
    attempts = importlib.import_module("functions_orchestration_attempts")
    shown = attempts.exclude_superseded_orchestration_attempts(harness.assistant_messages())
    assert [item["metadata"]["orchestration"]["run_id"] for item in shown] == [second["id"]]

    # A page that follows by reading the saved run is told the same, and which attempt follows.
    saved = detail(runtime, first["id"])
    assert saved["status"] == "failed" and saved["turn_continues"] == {"run_id": second["id"]}
    assert "turn_continues" not in detail(runtime, second["id"])

    # The turn's record says the mark was saved.
    ledger = importlib.import_module("functions_orchestration_turn_ledger").read_turn_ledger(
        harness.runs, "conversation-1", "owner", record["turn_id"],
    )
    marks = [entry for entry in ledger["entries"] if entry.get("code") == "attempt_replaced"]
    assert [(entry["run_id"], entry["kind"], entry["outcome"]) for entry in marks] == [
        (first["id"], "observation", "marked"),
    ]


def test_a_later_attempt_is_checked_with_the_time_the_turn_began(real_http_harness, monkeypatch):
    """A later attempt keeps the turn's start, so its answer check resumes the saved one.

    Before, the piece held each attempt's own creation time: a second attempt created in a later
    minute changed the check's evidence, the check the first attempt saved was asked again from
    the start, and the second attempt failed.
    """
    print("Testing that a later attempt keeps the turn's start...")
    recovery = importlib.import_module("functions_orchestration_recovery")
    clock = recovery._now
    # Every attempt the server prepares is created two minutes after the turn began.
    monkeypatch.setattr(recovery, "_now", lambda: clock() + timedelta(minutes=2))
    harness_ = real_http_harness.harness
    record = failing_then_completing(harness_, **{LOOP: True, ONE_TURN: True})
    run(real_http_harness, record)
    first, second = _wait_for_attempts(harness_, 2)
    assert (first["status"], second["status"]) == ("failed", "completed")
    assert second["created_at"] > first["created_at"]
    assert first["turn_started_at"] == second["turn_started_at"] == first["created_at"]
    print("Test passed!")


def test_with_the_setting_off_a_failed_attempt_is_presented_as_before(real_http_harness):
    runtime = real_http_harness
    harness = runtime.harness
    record = failing_then_completing(harness, **{LOOP: True})
    assert harness.settings.get(ONE_TURN) is not True
    frames = run(runtime, record)
    assert frames[-1]["status"] == "failed" and "turn_continues" not in frames[-1]
    first, second = _wait_for_attempts(harness, 2)
    assert (first["status"], second["status"]) == ("failed", "completed")
    assert "superseded_by_run_id" not in saved_answer(harness, first["id"])["metadata"]["orchestration"]
    assert "turn_continues" not in detail(runtime, first["id"])


def test_an_attempt_whose_turn_ends_with_it_says_nothing(real_http_harness):
    runtime = real_http_harness
    harness = runtime.harness
    # The loop is on and may follow nothing: no automatic attempt is allowed.
    harness.settings.update({
        LOOP: True, ONE_TURN: True, "enable_chat_orchestration_completeness_check": True,
        "chat_orchestration_max_recovery_rounds": 0,
    })
    # With no round left this attempt is the turn's last, and from 1.0.85 an answer whose
    # check alone fails is delivered there. The attempt fails on its answer's call instead.
    record = harness.create(
        steps=[compose_step()],
        replies=[ValueError("The content provider refused the request.")],
        final_response=input_binding("prepare"),
    )
    frames = run(runtime, record)
    assert frames[-1]["status"] == "failed" and "turn_continues" not in frames[-1]
    attempts = _wait_for_attempts(harness, 1)
    assert len(attempts) == 1 and "turn_continues" not in detail(runtime, record["id"])
    assert "superseded_by_run_id" not in saved_answer(harness, record["id"])["metadata"]["orchestration"]

    # A completed run's frames are passed through untouched.
    completed = harness.create(
        replies=["Exact prepared answer."], final_response=input_binding("prepare"),
        run_id="run-2", plan_id="plan-2", turn_id="turn-2",
    )
    harness.settings["enable_chat_orchestration_completeness_check"] = False
    done = run(runtime, completed)[-1]
    assert done["status"] == "completed" and "turn_continues" not in done


def test_the_turn_goes_on_only_past_an_attempt_that_another_one_followed(modules, monkeypatch):
    route = modules.route
    on = {LOOP: True, ONE_TURN: True}
    failed = {"id": "run-1", "status": "failed", "conversation_id": "conversation-1"}
    decision = {"kind": "retry", "recovery": "continue_attempt", "round": 2, "round_limit": 3}
    reads = []

    def read(run_id, user_id, conversation_id=None, strict=False):
        reads.append((run_id, user_id, conversation_id, strict))
        return successors.get(run_id)

    monkeypatch.setattr(route, "get_orchestration_run", read)
    successors = {}
    # The server has decided to go on: the round it will start is stated.
    assert route._turn_continuation(failed, decision, "owner", on) == {"round": 2, "round_limit": 3}
    assert route._turn_continuation(failed, None, "owner", on) is None and reads == []
    # Off, not failed, or the loop itself off: nothing is said.
    for settings in ({}, {LOOP: True}, {ONE_TURN: True}, {LOOP: True, ONE_TURN: "true"}):
        assert route._turn_continuation(failed, decision, "owner", settings) is None
    assert route._turn_continuation({**failed, "status": "completed"}, decision, "owner", on) is None
    assert route._turn_continuation(None, decision, "owner", on) is None

    # A later attempt that started is named. One that was only prepared is waiting for the person.
    followed = {**failed, "latest_attempt_run_id": "run-2"}
    successors["run-2"] = {"id": "run-2", "retry_of_run_id": "run-1", "started_at": "2026-11-30T00:00:00+00:00"}
    assert route._turn_continuation(followed, None, "owner", on) == {"run_id": "run-2"}
    assert reads == [("run-2", "owner", "conversation-1", True)]
    successors["run-2"] = {"id": "run-2", "retry_of_run_id": "run-1"}
    assert route._turn_continuation(followed, decision, "owner", on) is None
    successors["run-2"] = {"id": "run-2", "retry_of_run_id": "another", "started_at": "2026-11-30T00:00:00+00:00"}
    assert route._turn_continuation(followed, None, "owner", on) is None
    successors.clear()
    assert route._turn_continuation(followed, None, "owner", on) is None
    assert route._turn_continuation({**failed, "latest_attempt_run_id": "run-1"}, decision, "owner", on) == {
        "round": 2, "round_limit": 3,
    }


def test_a_questions_saved_row_follows_to_the_last_attempt_that_started(modules, monkeypatch):
    route = modules.route
    started = "2026-11-30T00:00:00+00:00"
    runs = {
        "run-1": {"id": "run-1", "run_id": "run-1", "status": "failed", "started_at": started,
                  "latest_attempt_run_id": "run-2"},
        "run-2": {"id": "run-2", "run_id": "run-2", "status": "failed", "started_at": started,
                  "retry_of_run_id": "run-1", "latest_attempt_run_id": "run-3"},
        "run-3": {"id": "run-3", "run_id": "run-3", "status": "running", "started_at": started,
                  "retry_of_run_id": "run-2"},
    }
    monkeypatch.setattr(
        route, "get_orchestration_run",
        lambda run_id, user_id, conversation_id=None, strict=False: runs.get(run_id),
    )
    assert route._last_started_attempt(runs["run-1"], "owner", "conversation-1")["id"] == "run-3"
    assert route._last_started_attempt(runs["run-3"], "owner", "conversation-1")["id"] == "run-3"
    # An attempt that was prepared and never started is waiting for the person: not followed.
    runs["run-3"] = {**runs["run-3"], "started_at": None, "status": "awaiting_approval"}
    assert route._last_started_attempt(runs["run-1"], "owner", "conversation-1")["id"] == "run-2"
    # Neither is a run that does not say it retried this one, nor one that cannot be read.
    runs["run-2"] = {**runs["run-2"], "retry_of_run_id": "another"}
    assert route._last_started_attempt(runs["run-1"], "owner", "conversation-1")["id"] == "run-1"
    del runs["run-2"]
    assert route._last_started_attempt(runs["run-1"], "owner", "conversation-1")["id"] == "run-1"
    # A loop in saved state ends at the limit instead of reading forever.
    runs.update({
        "a": {"id": "a", "run_id": "a", "started_at": started, "retry_of_run_id": "b", "latest_attempt_run_id": "b"},
        "b": {"id": "b", "run_id": "b", "started_at": started, "retry_of_run_id": "a", "latest_attempt_run_id": "a"},
    })
    assert route._last_started_attempt(runs["a"], "owner", "conversation-1")["id"] in ("a", "b")
    # The row follows only while the setting is on.
    with open(route.__file__, encoding="utf-8") as handle:
        source = handle.read()
    row = source[source.index("def _planning_turn_row("):source.index("def _stream_planning(")]
    assert "if record.get('latest_attempt_run_id') and one_turn_enabled(get_settings()):" in row
    assert row.index("_last_started_attempt(record, user_id, conversation_id)") < row.index("row['run_started']")


def test_the_page_holds_a_failed_attempt_only_when_the_server_says_the_turn_goes_on():
    from test_support.app_stubs import APP_ROOT

    source = (APP_ROOT.parent / "v2_ui" / "src" / "lib" / "orchestrationController.ts").read_text(encoding="utf-8")
    hold = source[source.index("function holdFailedAttempt("):]
    hold = hold[:hold.index("\n}\n")]
    # The failure is shown after all when no next attempt appears. From 1.0.82 the attempt
    # first stops counting as continuing, so its reply shows the failure and Retry again.
    assert "continueFailedRunAutomatically(conversationId, runId).then((followed) => {" in hold
    assert "if (followed) return;" in hold
    ended = hold[hold.index("if (followed) return;"):]
    assert ended.index("updateRunRecovery(runId, { turn_continues: undefined });") < ended.index("settleFailed();")
    # One hold for one attempt: a second reader of the same run does not show its failure.
    assert "if (heldAttempts.has(key)) return;" in hold and "heldAttempts.delete(key);" in hold
    assert "if (heldAttempts.has(scopeKey(conversationId, runId))) return;" in source
    # Both places a run ends read the server's statement, and nothing else, before holding.
    assert source.count("normalizeOrchestrationAttempt(terminal).turn_continues") == 1
    assert source.count("normalizeOrchestrationAttempt(record).turn_continues") == 2
    assert source.count("holdFailedAttempt(") == 3
    library = (APP_ROOT.parent / "v2_ui" / "src" / "lib" / "orchestration.ts").read_text(encoding="utf-8")
    assert "if (!runId && !round) return undefined;" in library
    assert "if (runId && supersededBy && supersededBy !== runId) superseded.add(runId);" in library


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
