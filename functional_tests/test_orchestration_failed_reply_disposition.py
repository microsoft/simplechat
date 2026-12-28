#!/usr/bin/env python3
# test_orchestration_failed_reply_disposition.py
"""
Functional test for the failed attempt reply written from who acts next.
Version: 1.0.190
Implemented in: 1.0.190

This test ensures that every failed attempt's reply ends with a closing written from one typed
fact, ``turn_disposition`` (the server continues, the person may act, or nothing to do): a reply
the server follows by itself says "The next attempt follows on its own." and names no next
step, a step taken through Retry is stated only while Retry is offered, and a step taken by
asking again is stated once the turn has ended. It ensures the fact is decided when the attempt
is closed, by the decision the server then acts on, that the saved reply, the run's copy and the
live frames agree, and that the request writes the reply again only when the fact changes.

Run 23 (build 1.0.187) saved "Retry delivers the answer as it stands." on 9 of 9 first attempts
that ended ``answer_states_gap`` and that the server then followed itself.
"""

import importlib
import json
import os
import sys

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "application", "single_app"))

from functions_orchestration_schema import (  # noqa: E402
    ANSWER_STATES_GAP_CODE,
    ANSWERED_PARTIAL_NOTE,
    FAILURE_MESSAGES,
    FAILURE_NEXT_STEPS,
    NEXT_STEP_THROUGH_NEW_REQUEST,
    NEXT_STEP_THROUGH_RETRY,
    SERVER_CONTINUES_CLOSING,
    TURN_DISPOSITIONS,
    TURN_NOTHING_TO_DO,
    TURN_PERSON_MAY_ACT,
    TURN_SERVER_CONTINUES,
    build_failure,
    failed_reply_closing,
    failure_causes,
    failure_explanation,
    turn_disposition,
)
from test_orchestration_harness_routes import modules, real_http_harness  # noqa: E402,F401 (fixtures)
from test_support.orchestration_revisions import AtomicMemoryContainer  # noqa: E402

GAP_MESSAGE = FAILURE_MESSAGES[ANSWER_STATES_GAP_CODE]
# Run 23: the reply eight of the nine followed gap attempts saved on build 1.0.187 (209 characters).
RUN23_SAVED_REPLY = (
    "I couldn't finish all of this request.\n\n" + GAP_MESSAGE + " Retry delivers the answer as it stands."
)
# Those attempts' recovery as the saved message holds it (ids left out).
RUN23_RECOVERY = {
    "can_use_available_information": True, "eligible": True, "message": None, "reason_code": None,
    "requires_confirmation": False, "retry_scope": "check", "revised_plan_ready": True,
}
RUN23_DECISION = {"kind": "revise_plan", "recovery": "revise_plan", "round": 1, "round_limit": 3}


def _gap():
    return {**build_failure(ANSWER_STATES_GAP_CODE), "capability_id": "compose", "step_id": "draft"}


def test_every_next_step_is_typed_by_how_the_person_takes_it():
    for code, step in FAILURE_NEXT_STEPS.items():
        assert set(step) == {"through", "text"}, code
        assert step["through"] in (NEXT_STEP_THROUGH_RETRY, NEXT_STEP_THROUGH_NEW_REQUEST), code
        assert step["text"] and step["text"] not in FAILURE_MESSAGES[code], code
    # The causes are facts only; what the person can do is the closing.
    for code, step in FAILURE_NEXT_STEPS.items():
        assert failure_causes([build_failure(code)]) == [FAILURE_MESSAGES[code]], code


def test_the_closing_of_each_disposition_for_every_code():
    for code, step in FAILURE_NEXT_STEPS.items():
        failures = [build_failure(code)]
        for offered in (True, False):
            recovery = {"eligible": offered}
            assert failed_reply_closing(failures, TURN_SERVER_CONTINUES, recovery) == SERVER_CONTINUES_CLOSING
            assert failed_reply_closing(failures, TURN_NOTHING_TO_DO, recovery) == ""
            assert failed_reply_closing(failures, None, recovery) == ""
            expected = step["text"] if step["through"] == NEXT_STEP_THROUGH_NEW_REQUEST or offered else ""
            assert failed_reply_closing(failures, TURN_PERSON_MAY_ACT, recovery) == expected, (code, offered)
            for partial in (True, False):
                for answered in (True, False):
                    for disposition in (*TURN_DISPOSITIONS, None):
                        reply = failure_explanation(
                            failures, partial=partial, answered=answered,
                            disposition=disposition, recovery=recovery,
                        )
                        closing = failed_reply_closing(failures, disposition, recovery)
                        if closing:
                            # The closing is the reply's own last paragraph.
                            assert reply.endswith("\n\n" + closing), (code, disposition)
                        else:
                            assert reply.endswith(ANSWERED_PARTIAL_NOTE if answered and partial else FAILURE_MESSAGES[code])
                        if disposition == TURN_SERVER_CONTINUES:
                            assert step["text"] not in reply
    # A stopped run has no closing whatever it is given.
    stopped = failure_explanation(
        [_gap()], partial=True, cancelled=True, disposition=TURN_SERVER_CONTINUES, recovery={"eligible": True},
    )
    assert stopped == "The run was stopped.\n\n" + GAP_MESSAGE


def test_who_acts_next_follows_the_decision_and_what_the_attempt_offers():
    gap, rule = [_gap()], [build_failure("calculation_rule_undefined")]
    plain = [build_failure("result_invalid")]
    assert turn_disposition(RUN23_DECISION, {"eligible": False}, plain) == TURN_SERVER_CONTINUES
    assert turn_disposition(None, {"eligible": True}, plain) == TURN_PERSON_MAY_ACT
    assert turn_disposition(None, {"eligible": False, "can_use_available_information": True}, plain) == TURN_PERSON_MAY_ACT
    assert turn_disposition(None, {"eligible": False, "revised_plan_needs_approval": True}, plain) == TURN_PERSON_MAY_ACT
    # A step taken by asking again is offered whatever Retry does.
    assert turn_disposition(None, {"eligible": False}, rule) == TURN_PERSON_MAY_ACT
    assert turn_disposition(None, {"eligible": False}, gap) == TURN_NOTHING_TO_DO
    assert turn_disposition(None, {}, plain) == TURN_NOTHING_TO_DO
    assert turn_disposition(None, None, None) == TURN_NOTHING_TO_DO
    # A skipped step is not a cause, so it offers nothing of its own.
    assert turn_disposition(None, {"eligible": False}, [*plain, build_failure("dependency_unavailable")]) == TURN_NOTHING_TO_DO


def test_run23_followed_gap_attempt_says_the_next_attempt_follows():
    failures = [_gap()]
    disposition = turn_disposition(RUN23_DECISION, RUN23_RECOVERY, failures)
    reply = failure_explanation(failures, partial=True, disposition=disposition, recovery=RUN23_RECOVERY)
    assert disposition == TURN_SERVER_CONTINUES
    assert reply == "I couldn't finish all of this request.\n\n" + GAP_MESSAGE + "\n\n" + SERVER_CONTINUES_CLOSING
    assert "Retry" not in reply and reply != RUN23_SAVED_REPLY
    # Had the server stopped there, the person would be told what Retry does, as its own paragraph.
    stopped = failure_explanation(
        failures, partial=True, recovery=RUN23_RECOVERY,
        disposition=turn_disposition(None, RUN23_RECOVERY, failures),
    )
    assert stopped == RUN23_SAVED_REPLY.replace(" Retry delivers", "\n\nRetry delivers")


class _Saved:
    """The reviewed in-memory container holding one saved reply, and what was written to it."""

    def __init__(self, document):
        self.container = AtomicMemoryContainer("conversation_id")
        self.container.upsert_item(document)
        self.key = (document["conversation_id"], document["id"])
        self.first = self.container.sequence

    @property
    def document(self):
        return self.container.items[self.key]

    @property
    def replaced(self):
        return list(range(self.container.sequence - self.first))


def _saved(route, disposition, *, content=None, recovery=None, role="assistant", **orchestration):
    failures = [_gap()]
    recovery = RUN23_RECOVERY if recovery is None else recovery
    if content is None:
        content = failure_explanation(failures, partial=True, disposition=disposition, recovery=recovery)
    return {
        "id": route.orchestration_answer_message_id("run-1"), "conversation_id": "c", "role": role,
        "content": content, "metadata": {"orchestration": {
            "run_id": "run-1", "failures": failures, "recovery": recovery,
            **({"turn_disposition": disposition} if disposition else {}), **orchestration,
        }},
    }


@pytest.fixture
def settle(modules, monkeypatch):
    route = modules.route
    runs = []
    monkeypatch.setattr(route, "update_orchestration_run", lambda run_id, user_id, updates, **kwargs: runs.append(updates))
    conversations = AtomicMemoryContainer("id")
    conversations.upsert_item({"id": "c"})
    monkeypatch.setattr(route, "cosmos_conversations_container", conversations)

    def install(document):
        saved = _Saved(document)
        monkeypatch.setattr(route, "cosmos_messages_container", saved.container)
        return saved

    return route, install, runs


def test_a_reply_saved_as_followed_is_written_again_when_the_server_stops(settle):
    route, install, runs = settle
    messages = install(_saved(route, TURN_SERVER_CONTINUES))
    stopped = turn_disposition(None, RUN23_RECOVERY, [_gap()])
    assert route._settle_attempt_reply("c", "run-1", "owner", stopped, RUN23_RECOVERY) is True
    saved = messages.document
    assert saved["metadata"]["orchestration"]["turn_disposition"] == TURN_PERSON_MAY_ACT
    assert saved["content"].endswith(GAP_MESSAGE + "\n\nRetry delivers the answer as it stands.")
    assert SERVER_CONTINUES_CLOSING not in saved["content"]
    # The run's copy follows, with the same text.
    assert runs == [{"turn_disposition": TURN_PERSON_MAY_ACT, "message": saved["content"]}]
    # The same fact again writes nothing.
    assert route._settle_attempt_reply("c", "run-1", "owner", stopped, RUN23_RECOVERY) is True
    assert len(messages.replaced) == 1 and len(runs) == 1


def test_a_reply_saved_for_the_person_is_written_again_when_an_attempt_follows(settle):
    route, install, runs = settle
    messages = install(_saved(route, TURN_PERSON_MAY_ACT))
    assert messages.document["content"].endswith("\n\nRetry delivers the answer as it stands.")
    assert route._settle_attempt_reply("c", "run-1", "owner", TURN_SERVER_CONTINUES, successor_run_id="run-2")
    saved = messages.document
    assert saved["metadata"]["orchestration"]["superseded_by_run_id"] == "run-2"
    assert saved["metadata"]["orchestration"]["turn_disposition"] == TURN_SERVER_CONTINUES
    assert saved["content"] == (
        "I couldn't finish all of this request.\n\n" + GAP_MESSAGE + "\n\n" + SERVER_CONTINUES_CLOSING
    )
    assert runs == [{"turn_disposition": TURN_SERVER_CONTINUES, "message": saved["content"]}]


def test_a_reply_saved_as_followed_gets_the_mark_only_when_its_attempt_is_followed(settle):
    route, install, runs = settle
    messages = install(_saved(route, TURN_SERVER_CONTINUES))
    before = messages.document["content"]
    assert route._settle_attempt_reply("c", "run-1", "owner", TURN_SERVER_CONTINUES, successor_run_id="run-2")
    assert messages.document["content"] == before and runs == []
    assert messages.document["metadata"]["orchestration"]["superseded_by_run_id"] == "run-2"
    # Marked once.
    assert route._settle_attempt_reply("c", "run-1", "owner", TURN_SERVER_CONTINUES, successor_run_id="run-2")
    assert len(messages.replaced) == 1


def test_a_reply_saved_before_the_fact_existed_gets_the_mark_only(settle):
    route, install, runs = settle
    messages = install(_saved(route, None, content=RUN23_SAVED_REPLY))
    assert route._settle_attempt_reply("c", "run-1", "owner", TURN_SERVER_CONTINUES, successor_run_id="run-2")
    orchestration = messages.document["metadata"]["orchestration"]
    assert messages.document["content"] == RUN23_SAVED_REPLY and runs == []
    assert orchestration["superseded_by_run_id"] == "run-2" and "turn_disposition" not in orchestration


def test_a_reply_that_does_not_end_with_its_closing_keeps_its_text(settle):
    route, install, runs = settle
    messages = install(_saved(route, TURN_SERVER_CONTINUES, content="A reply an output check replaced."))
    assert route._settle_attempt_reply("c", "run-1", "owner", TURN_PERSON_MAY_ACT, RUN23_RECOVERY)
    assert messages.document["content"] == "A reply an output check replaced."
    assert messages.document["metadata"]["orchestration"]["turn_disposition"] == TURN_PERSON_MAY_ACT
    assert runs == [{"turn_disposition": TURN_PERSON_MAY_ACT}]
    # A retracted reply is not an assistant reply: nothing is written.
    messages = install(_saved(route, TURN_SERVER_CONTINUES, role="safety"))
    assert route._settle_attempt_reply("c", "run-1", "owner", TURN_PERSON_MAY_ACT, RUN23_RECOVERY) is False
    assert messages.replaced == []


def test_the_end_of_a_turn_settles_the_reply_before_it_is_recorded(settle, monkeypatch):
    route, install, runs = settle
    messages = install(_saved(route, TURN_SERVER_CONTINUES))
    record = {
        "id": "run-1", "status": "failed", "conversation_id": "c", "failures": [_gap()],
        "turn_disposition": TURN_SERVER_CONTINUES,
    }
    monkeypatch.setattr(route, "get_orchestration_run", lambda *args, **kwargs: dict(record))
    monkeypatch.setattr(route, "recovery_projection", lambda current: dict(RUN23_RECOVERY))
    route._mark_turn_not_continued("run-1", "owner", "c")
    assert messages.document["metadata"]["orchestration"]["turn_disposition"] == TURN_PERSON_MAY_ACT
    assert [set(update) for update in runs] == [{"turn_disposition", "message"}, {"server_continuation_ended_at"}]
    # An attempt with nothing the person can do closes with its causes.
    runs.clear()
    messages = install(_saved(route, TURN_SERVER_CONTINUES))
    monkeypatch.setattr(route, "recovery_projection", lambda current: {"eligible": False})
    route._mark_turn_not_continued("run-1", "owner", "c")
    assert messages.document["content"] == "I couldn't finish all of this request.\n\n" + GAP_MESSAGE
    assert messages.document["metadata"]["orchestration"]["turn_disposition"] == TURN_NOTHING_TO_DO


def test_the_attempt_the_server_follows_is_given_its_decision(modules, monkeypatch):
    route = modules.route

    class Execution:
        def __init__(self):
            self.context = type("Context", (), {})()
            self.continuation_decider = None

    seen = []
    monkeypatch.setattr(
        route, "_automatic_continuation",
        lambda record, recovery, user_id, settings: (seen.append((record, recovery, user_id)) or RUN23_DECISION, None),
    )
    followed = Execution()
    route._follow_attempt(followed, run_id="run-1", conversation_id="c", user_id="owner", settings={}, followed=True, driver=route.request_driver())
    assert followed.continuation_decider({"id": "run-1"}, {"eligible": True}) == RUN23_DECISION
    assert seen == [({"id": "run-1"}, {"eligible": True}, "owner")]
    alone = Execution()
    alone.continuation_decider = object()
    route._follow_attempt(alone, run_id="run-1", conversation_id="c", user_id="owner", settings={}, followed=False, driver=route.request_driver())
    assert alone.continuation_decider is None


def test_the_closed_attempt_asks_the_decision_on_the_record_it_saves(modules):
    execution_module = importlib.import_module("functions_orchestration_execution")
    execution = execution_module.HarnessExecution({"id": "run-1", "user_id": "owner", "conversation_id": "c"}, None)
    closed_fields = {"status": "failed", "failures": [_gap()]}
    asked = []

    def decider(record, recovery):
        asked.append(record)
        return RUN23_DECISION

    assert execution._turn_disposition({"id": "run-1", "execution_lease": {"token": "t"}}, closed_fields)[0] == TURN_NOTHING_TO_DO
    execution.continuation_decider = decider
    disposition, recovery = execution._turn_disposition({"id": "run-1", "execution_lease": {"token": "t"}}, closed_fields)
    assert disposition == TURN_SERVER_CONTINUES and isinstance(recovery, dict)
    # The decision reads the record as the close leaves it: released and saved.
    assert asked[0]["execution_lease"] is None and asked[0]["status"] == "failed"

    def broken(record, recovery):
        raise RuntimeError("history could not be read")

    execution.continuation_decider = broken
    assert execution._turn_disposition({"id": "run-1"}, closed_fields)[0] == TURN_NOTHING_TO_DO


def _frames(runtime, record):
    response = runtime.client.post("/api/v2/orchestration/run", json={
        "run_id": record["id"], "conversation_id": "conversation-1",
    }, buffered=True)
    return [
        json.loads(frame.partition("data:")[2].strip())
        for frame in response.get_data(as_text=True).split("\n\n") if frame.startswith("data:")
    ]


def test_a_followed_attempt_saves_and_streams_one_reply_that_says_so(real_http_harness):
    from test_orchestration_one_turn import LOOP, ONE_TURN, failing_then_completing, saved_answer
    from test_orchestration_server_continuation import _wait_for_attempts

    runtime = real_http_harness
    harness = runtime.harness
    record = failing_then_completing(harness, **{LOOP: True, ONE_TURN: True})
    frames = _frames(runtime, record)
    done = frames[-1]
    assert done["status"] == "failed" and done["turn_continues"]
    first, second = _wait_for_attempts(harness, 2)
    message = saved_answer(harness, first["id"])
    orchestration = message["metadata"]["orchestration"]
    # Decided at the close, and the server did follow: the fact was never changed afterwards.
    assert orchestration["turn_disposition"] == TURN_SERVER_CONTINUES == first["turn_disposition"]
    assert orchestration["superseded_by_run_id"] == second["id"]
    assert message["content"].endswith("\n\n" + SERVER_CONTINUES_CLOSING)
    # The live reply, the done frame, the saved message and the run's copy are one text.
    assert frames[-2] == {"content": message["content"]}
    assert done["full_content"] == message["content"] == first["message"]


def test_an_attempt_whose_turn_ends_with_it_says_what_the_person_can_do(real_http_harness):
    from test_orchestration_one_turn import LOOP, ONE_TURN, saved_answer
    from test_orchestration_server_continuation import _wait_for_attempts
    from test_support.orchestration_harness_execution import compose_step, input_binding

    runtime = real_http_harness
    harness = runtime.harness
    harness.settings.update({
        LOOP: True, ONE_TURN: True, "enable_chat_orchestration_completeness_check": True,
        "chat_orchestration_max_recovery_rounds": 0,
    })
    record = harness.create(
        steps=[compose_step()],
        replies=[ValueError("The content provider refused the request.")],
        final_response=input_binding("prepare"),
    )
    done = _frames(runtime, record)[-1]
    assert done["status"] == "failed" and "turn_continues" not in done
    (attempt,) = _wait_for_attempts(harness, 1)
    message = saved_answer(harness, record["id"])
    disposition = message["metadata"]["orchestration"]["turn_disposition"]
    assert disposition in (TURN_PERSON_MAY_ACT, TURN_NOTHING_TO_DO) and attempt["turn_disposition"] == disposition
    assert SERVER_CONTINUES_CLOSING not in message["content"] and done["full_content"] == message["content"]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
