#!/usr/bin/env python3
# test_orchestration_held_answer_delivered.py
"""
Functional test for the end of a hold: a held answer is the turn's answer unless a later attempt completes.
Version: 1.0.223
Implemented in: 1.0.223

This test ensures that an answer held to gather again is delivered, with its note, when the
attempts that gathered again end without an answer; that this is one decision of the server,
taken for each way those attempts can end (failed with nothing to follow, the round limit, the
call budget, a confirmation or effect the server will not repeat) and never for the person's
cancel, a turn still running or waiting on the person, a plan waiting for approval, or a setting
turned off; that the attempt which delivers it runs the holder's plan from its saved steps and
saved check, makes no model call, holds nothing again and follows the failed attempt so a turn's
attempts stay one line; and that run 24's OWEB-08, whose second attempt failed after the first
had held its answer, now ends with that answer delivered.
"""

import importlib
import json
import os
import sys
from copy import copy, deepcopy
from pathlib import Path

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_contradictions_delivered import TURN_REQUEST, _ask, _format, _turn_models  # noqa: E402
from test_orchestration_deliverables import _claim_retry  # noqa: E402
from test_orchestration_gather_again import ON, _admit_as_if_the_plan_gathered  # noqa: E402
from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401 (fixtures)
from test_orchestration_stated_gaps_gather_again import GAP, HELD, _gaps_on, _observations  # noqa: E402
from test_support.app_stubs import APP_ROOT  # noqa: E402
from test_support.orchestration_harness_execution import compose_step, input_binding  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

progress = importlib.import_module("functions_orchestration_progress")
deliverables = importlib.import_module("functions_orchestration_deliverables")

FIXTURE = Path(__file__).parent / "fixtures" / "run24_oweb08_held_answer.json"
GAP_FAILURE = {"code": progress.ANSWER_STATES_GAP_CODE, "message": "held"}


# ------------------------------------------------------------------------------------------
# The decision: every way the attempts after a hold can end
# ------------------------------------------------------------------------------------------

def _holder(**updates):
    return {
        "id": "run-1", "turn_id": "turn-1", "status": "failed", "attempt_index": 1,
        "failure": GAP_FAILURE, "latest_attempt_run_id": "run-2",
        "plan": {"steps": [{"step_id": "look", "capability_id": "web_search", "role": "gather", "enabled": True}]},
        "execution_steps": [
            {"step_id": "look", "capability_id": "web_search", "status": "completed"},
            {"step_id": "write", "capability_id": "compose", "status": "failed", "failure": GAP_FAILURE},
        ],
        **updates,
    }


def _after(**updates):
    failure = {"code": "result_unavailable", "message": "gone"}
    return {
        "id": "run-2", "turn_id": "turn-1", "status": "failed", "attempt_index": 2, "retry_of_run_id": "run-1",
        "failure": failure,
        "execution_steps": [
            {"step_id": "look", "capability_id": "web_search", "status": "completed"},
            {"step_id": "write_v2", "capability_id": "compose", "status": "failed", "failure": failure},
        ],
        **updates,
    }


@pytest.mark.parametrize("reason", sorted(progress.HOLD_ENDING_REASONS))
def test_every_end_the_server_reaches_delivers_the_held_answer(reason):
    print(f"Testing that the held answer is delivered when the attempts end with {reason}...")
    decision = progress.held_answer_continuation(_after(), reason, _holder(), ON)
    assert decision == {
        "kind": progress.HELD_ANSWER_KIND, "recovery": progress.RECOVERY_DELIVER_HELD_ANSWER,
        "held_run_id": "run-1", "round": 2, "round_limit": progress.round_limit(ON),
    }
    print("Test passed!")


@pytest.mark.parametrize("case", [
    # The person stopped the turn: an answer arriving after it would contradict them.
    "cancelled", "cancel_requested",
    # Not ends the server reached: the attempt still runs, or the turn waits on the person.
    "running", "waiting", "not_failed", "disabled", "needs_approval",
    # The setting that holds answers is off.
    "setting_off",
    # Not a delivery of this hold.
    "is_delivery", "holds_its_own", "other_turn", "nothing_held", "same_attempt", "holder_not_failed",
])
def test_nothing_is_delivered_where_the_turn_has_not_ended_on_the_servers_side(case):
    print(f"Testing that nothing is delivered ({case})...")
    record, held, reason, settings = _after(), _holder(), "not_eligible", ON
    if case == "cancelled":
        record["status"] = "cancelled"
    elif case == "cancel_requested":
        record["cancellation_requested_at"] = "2026-12-14T12:04:30+00:00"
    elif case == "running":
        record["status"] = "running"
    elif case == "waiting":
        record["status"] = "waiting"
    elif case in ("not_failed", "disabled", "needs_approval"):
        reason = {"needs_approval": progress.OUTCOME_NEEDS_APPROVAL}.get(case, case)
    elif case == "setting_off":
        settings = {**ON, "enable_chat_orchestration_gather_again": False}
    elif case == "is_delivery":
        record["hold_delivery"] = {"held_run_id": "run-1"}
    elif case == "holds_its_own":
        record["execution_steps"][1]["failure"] = GAP_FAILURE
    elif case == "other_turn":
        held["turn_id"] = "turn-0"
    elif case == "nothing_held":
        held["execution_steps"][1]["failure"] = {"code": "provider_timeout"}
    elif case == "same_attempt":
        held["id"] = record["id"]
    elif case == "holder_not_failed":
        held["status"] = "completed"
    assert progress.held_answer_continuation(record, reason, held, settings) is None
    print("Test passed!")


def test_the_server_decision_is_one_decision_with_the_held_answer_as_its_last_branch():
    """The pure decision gives its reason; the route adds the hold's end where nothing follows."""
    print("Testing where the hold's end sits in the server's decision...")
    recovery = {"eligible": False, "reason_code": "result_commit_unconfirmed", "requires_confirmation": False}
    # Run 24, OWEB-08: attempt 2 was not eligible, so nothing followed it.
    assert progress.automatic_continuation(_after(), recovery, ON, parent=_holder()) == (None, "not_eligible")
    route = (APP_ROOT / "route_backend_orchestration.py").read_text(encoding="utf-8")
    decide = route[route.index("def _automatic_continuation("):route.index("def _turn_calls_used(")]
    # The spent call budget is a reason the hold ends; the delivery makes no model call.
    assert "decision, reason = None, 'turn_call_budget'" in decide
    assert "if decision is None and reason in HOLD_ENDING_REASONS:" in decide
    assert "held_answer_continuation(" in decide and "_answer_holder(record, user_id, parent)" in decide
    # The server prepares the delivery where it follows a failed attempt.
    follow = route[route.index("def _continue_failed_run("):route.index("def _mark_turn_not_continued(")]
    assert "if held_answer:" in follow and "child = prepare_held_answer(" in follow
    assert "held_run_id=decision['held_run_id']" in follow and "confirm=confirm_held" in follow
    print("Test passed!")


def test_the_holder_is_read_from_the_attempts_own_line(initialized_application, monkeypatch):
    print("Testing how the attempt that held the answer is found...")
    route = importlib.import_module("route_backend_orchestration")
    later = {
        "id": "run-3", "turn_id": "turn-1", "status": "failed", "attempt_index": 3,
        "retry_of_run_id": "run-2", "execution_steps": [],
    }
    records = {"run-1": _holder(), "run-2": {**_after(), "latest_attempt_run_id": "run-3"}, "run-3": later}
    reads = []

    def read(run_id, user_id, **kwargs):
        reads.append(run_id)
        return deepcopy(records.get(run_id))

    monkeypatch.setattr(route, "get_orchestration_run", read)
    # The nearest earlier attempt of the same line that holds an answer, two attempts back.
    assert route._answer_holder(later, "owner")["id"] == "run-1"
    assert reads == ["run-2", "run-1"]
    # A link the parent does not name as its next attempt breaks the line.
    records["run-2"]["latest_attempt_run_id"] = "run-9"
    assert route._answer_holder(later, "owner") is None
    records["run-2"]["latest_attempt_run_id"] = "run-3"
    # Another turn, or an attempt that already delivered a held answer, ends the search.
    assert route._answer_holder({**later, "turn_id": "turn-2"}, "owner") is None
    records["run-2"]["hold_delivery"] = {"held_run_id": "run-1"}
    assert route._answer_holder(later, "owner") is None
    del records["run-2"]["hold_delivery"]
    assert route._answer_holder({**later, "hold_delivery": {"held_run_id": "run-1"}}, "owner") is None
    # The first attempt of a turn has no line behind it.
    assert route._answer_holder(_holder(), "owner") is None
    print("Test passed!")


# ------------------------------------------------------------------------------------------
# The whole turn: held, the next attempt fails, the held answer is delivered
# ------------------------------------------------------------------------------------------

def _hold(harness, monkeypatch, *, rounds=1):
    """Attempt 1 holds its answer to gather again; the round limit is ``rounds``."""
    _gaps_on(harness)
    harness.settings["chat_orchestration_max_recovery_rounds"] = rounds
    _admit_as_if_the_plan_gathered(monkeypatch)
    _ask(harness, TURN_REQUEST)
    models = _turn_models(harness, [HELD, HELD], gaps={GAP})
    harness.create([compose_step()], replies=[models] * 12, final_response=input_binding("prepare", "answer"))
    execution = harness.prepare()
    execution.context.failure_followed = True
    execution.context.gap_decider = lambda facts: {"outcome": "gather", "gather_step_ids": ["look"]}
    execution.execute()
    held = harness.read()
    assert held["status"] == "failed" and progress.answer_held(held)
    return held, execution


def _authorize(harness):
    return lambda: harness.bootstrap.read_owned_conversation("owner", "conversation-1")


def _validate(harness, execution):
    probe = copy(execution.context)
    probe.result_service = harness.services().results
    return lambda record: harness.recovery.validate_resume(
        record, probe, harness.settings, _authorize(harness), source_run_id=record["id"],
    )


def _source_check_fails_for(monkeypatch, run_id):
    """Every source check of ``run_id``'s steps meets a service that does not answer."""
    executor = importlib.import_module("functions_orchestration_executor")
    configuration = importlib.import_module("functions_orchestration_external_configuration")
    conditions = importlib.import_module("functions_provider_conditions")
    monkeypatch.setattr(conditions, "TRANSIENT_RETRY_WAIT_SECONDS", 0)
    real = executor.resolve_step_inputs
    asked = []

    def resolve(step, context):
        if context.run_id == run_id:
            asked.append(step["step_id"])
            raise configuration.ExternalConfigurationServiceError()
        return real(step, context)

    monkeypatch.setattr(executor, "resolve_step_inputs", resolve)
    return asked


def _failed_second_attempt(harness, monkeypatch, held, execution):
    """Attempt 2 follows the hold and fails: its source check never answers."""
    child = harness.recovery.prepare_retry(
        held["id"], "owner", {
            "conversation_id": "conversation-1", "submission_id": "after-hold",
            "expected_version": held["recovery_version"],
        },
        authorize=_authorize(harness), message_container=harness.messages, validate=_validate(harness, execution),
    )
    asked = _source_check_fails_for(monkeypatch, child["id"])
    second = _claim_retry(harness, child)
    second.context.failure_followed = True
    second.execute()
    failed = harness.recovery._owned(child["id"], "owner", "conversation-1", _authorize(harness))
    return failed, asked


def test_a_held_answer_is_delivered_when_the_attempt_after_it_fails(harness, monkeypatch):
    """OWEB-08's shape: held, then the next attempt fails on a source check, then the turn ends."""
    print("Testing the delivery of a held answer after the next attempt fails...")
    held, execution = _hold(harness, monkeypatch)
    calls = len(harness.model_calls)
    failed, asked = _failed_second_attempt(harness, monkeypatch, held, execution)
    # The source check was asked twice (once more after the short wait), then the step failed
    # with its own code and the attempt ended as a failed attempt with a saved reply: it is not
    # left running, as OWEB-08's was (functions_orchestration_executor; from 1.0.223).
    assert asked == ["prepare", "prepare"]
    assert failed["status"] == "failed" and failed["message_saved"] is True
    [row] = harness.run_store.list_run_steps(failed["id"], "owner", "conversation-1")
    assert (row["status"], row["failure"]["code"]) == ("failed", "source_verification_unavailable")
    assert row["failure"]["execution_code"] == "external_configuration_service_unavailable"

    # The same plan again would be the next round, and the round limit is one: nothing follows
    # by the rules before 1.0.223, and the held answer was lost.
    recovery = harness.recovery.recovery_projection(failed)
    decision, reason = progress.automatic_continuation(failed, recovery, harness.settings, parent=held)
    assert (decision, reason) == (None, progress.OUTCOME_ROUND_LIMIT)
    # Now the hold ends with its answer.
    route = importlib.import_module("route_backend_orchestration")
    decision, reason = route._automatic_continuation(failed, recovery, "owner", harness.settings)
    assert reason is None and decision["kind"] == progress.HELD_ANSWER_KIND
    assert decision["held_run_id"] == held["id"]

    delivery = harness.recovery.prepare_held_answer(
        failed["id"], "owner", {
            "conversation_id": "conversation-1", "submission_id": "deliver-held",
            "expected_version": failed["recovery_version"],
        },
        held_run_id=held["id"], authorize=_authorize(harness), validate=_validate(harness, execution),
        message_container=harness.messages,
    )
    # It follows the failed attempt, and runs the holder's plan from the holder's saved steps.
    assert delivery["retry_of_run_id"] == failed["id"] and delivery["attempt_index"] == 3
    assert delivery["hold_delivery"] == {"held_run_id": held["id"]} and delivery["retry_scope"] == "check"
    assert [step["step_id"] for step in delivery["plan"]["steps"]] == [step["step_id"] for step in held["plan"]["steps"]]
    assert delivery["execution_binding"] == held["execution_binding"]
    assert "gap_round" not in delivery
    assert harness.recovery._owned(failed["id"], "owner", "conversation-1", _authorize(harness))[
        "latest_attempt_run_id"
    ] == delivery["id"]
    # The same submission returns the same attempt.
    again = harness.recovery.prepare_held_answer(
        failed["id"], "owner", {
            "conversation_id": "conversation-1", "submission_id": "deliver-held",
            "expected_version": failed["recovery_version"],
        },
        held_run_id=held["id"], authorize=_authorize(harness), validate=_validate(harness, execution),
        message_container=harness.messages,
    )
    assert again["id"] == delivery["id"]

    third = _claim_retry(harness, delivery)
    third.context.failure_followed = True
    third.execute()
    saved = harness.recovery._owned(delivery["id"], "owner", "conversation-1", _authorize(harness))
    assert saved["status"] == "completed", saved.get("failure")
    # The held answer, from its saved check: no model was called.
    assert len(harness.model_calls) == calls
    [delivered] = harness.run_store.list_run_steps(delivery["id"], "owner", "conversation-1")
    report = delivered["task_completeness"]
    assert (report["gather_again"], report["gather_again_skipped"]) == ("delivered", progress.GATHER_AGAIN_HOLD_ENDED)
    assert _observations(third.context, delivery["id"]) == [("delivered", progress.GATHER_AGAIN_HOLD_ENDED, 1)]
    # The reply is the held answer with its own statement of what it could not find, and the note.
    content = harness.assistant_messages()[-1]["content"]
    assert content.startswith(HELD) and GAP in content
    assert deliverables.HELD_ANSWER_NOTE in content
    # A delivery is never followed by another delivery.
    assert progress.held_answer_continuation({**saved, "status": "failed"}, "not_eligible", held, harness.settings) is None
    print("Test passed!")


def test_a_completed_later_attempt_is_the_turns_answer(harness, monkeypatch):
    print("Testing that a later attempt that completes delivers its own answer only...")
    held, execution = _hold(harness, monkeypatch, rounds=2)
    child = harness.recovery.prepare_retry(
        held["id"], "owner", {
            "conversation_id": "conversation-1", "submission_id": "after-hold",
            "expected_version": held["recovery_version"],
        },
        authorize=_authorize(harness), message_container=harness.messages, validate=_validate(harness, execution),
    )
    second = _claim_retry(harness, child)
    second.context.failure_followed = True
    second.execute()
    completed = harness.recovery._owned(child["id"], "owner", "conversation-1", _authorize(harness))
    assert completed["status"] == "completed"
    route = importlib.import_module("route_backend_orchestration")
    recovery = harness.recovery.recovery_projection(completed)
    assert route._automatic_continuation(completed, recovery, "owner", harness.settings) == (None, "disabled")
    assert deliverables.HELD_ANSWER_NOTE not in harness.assistant_messages()[-1]["content"]
    print("Test passed!")


@pytest.mark.parametrize("case", ["not_an_ancestor", "not_held", "already_followed", "extra_field", "stale_version"])
def test_the_delivery_is_prepared_only_for_the_hold_of_this_line(harness, monkeypatch, case):
    print(f"Testing a refused delivery ({case})...")
    held, execution = _hold(harness, monkeypatch)
    failed, _asked = _failed_second_attempt(harness, monkeypatch, held, execution)
    data = {
        "conversation_id": "conversation-1", "submission_id": f"refused-{case}",
        "expected_version": failed["recovery_version"],
    }
    held_run_id = held["id"]
    update = lambda run_id, values: harness.run_store.update_orchestration_run(
        run_id, "owner", values, conversation_id="conversation-1",
    )
    if case == "not_an_ancestor":
        # No attempt of this line: a run the conversation does not hold is not found.
        held_run_id = "run-elsewhere"
    elif case == "not_held":
        update(held["id"], {"execution_steps": [
            {**step, "failure": {"code": "provider_timeout", "message": "x"}} if step.get("failure") else step
            for step in held["execution_steps"]
        ]})
    elif case == "already_followed":
        update(failed["id"], {"latest_attempt_run_id": "run-later"})
    elif case == "extra_field":
        data["use_available_information"] = True
    elif case == "stale_version":
        data["expected_version"] = "0" * 32
    with pytest.raises(harness.recovery.RecoveryError) as refused:
        harness.recovery.prepare_held_answer(
            failed["id"], "owner", data, held_run_id=held_run_id, authorize=_authorize(harness),
            validate=_validate(harness, execution), message_container=harness.messages,
        )
    assert refused.value.code in ("recovery_changed", "invalid_request", "not_found")
    print("Test passed!")


# ------------------------------------------------------------------------------------------
# Run 24, OWEB-08: the saved turn, replayed
# ------------------------------------------------------------------------------------------

def _saved_runs():
    saved = json.loads(FIXTURE.read_text(encoding="utf-8"))
    runs = {}
    for run in saved["runs"]:
        failures = [{"code": code, "message": code} for code in run["failures"]]
        runs[run["id"]] = {
            "id": run["id"], "turn_id": saved["turn_id"], "conversation_id": "conversation-1",
            "status": run["status"], "outcome": run["outcome"], "attempt_index": run["attempt_index"],
            "retry_of_run_id": run["retry_of_run_id"], "latest_attempt_run_id": run["latest_attempt_run_id"],
            "failure": failures[0], "failures": failures,
            "plan": {"steps": deepcopy(run["plan_steps"])},
            "execution_steps": [
                {
                    "step_id": step["step_id"], "capability_id": step["capability_id"], "status": step["status"],
                    **({"failure": {"code": step["failure_code"], "message": step["failure_code"]}}
                       if step["failure_code"] else {}),
                    **({"task_completeness": deepcopy(step["task_completeness"])} if step["task_completeness"] else {}),
                }
                for step in run["steps"]
            ],
        }
    return saved, runs


def test_oweb08_turn_end_delivers_the_answer_attempt_1_held(initialized_application, monkeypatch):
    """Real: the two attempts as saved (lineage, plans, step states, codes, replies, recovery).
    Rebuilt: the held answer's text, which no read route returns, and its delivery, which the
    harness test above runs end to end in the same shape."""
    print("Testing OWEB-08's turn end, replayed from its saved runs...")
    saved, runs = _saved_runs()
    first, second = runs["run_oweb08_attempt1"], runs["run_oweb08_attempt2"]
    # What was saved: attempt 1 held its prepared answer, whose check passed, for a second search.
    assert progress.answer_held(first)
    [held_step] = [step for step in first["execution_steps"] if step["capability_id"] == "compose"]
    assert held_step["task_completeness"]["gather_again"] == "held"
    assert held_step["task_completeness"]["preparation_status"] == "prepared"
    # Attempt 2's searches completed and its answer step was left running: the source check
    # raised past the step (before 1.0.223), and a later claim failed it.
    assert [step["status"] for step in second["execution_steps"]] == ["completed", "completed", "running"]
    recovery = {
        "eligible": False, "reason_code": saved["runs"][1]["recovery_reason"], "requires_confirmation": False,
    }
    # The server's decision on attempt 2, as telemetry recorded it: not eligible, nothing follows.
    assert progress.automatic_continuation(second, recovery, ON, parent=first) == (None, "not_eligible")
    # The turn's last reply, as saved: the failure, and no answer.
    assert saved["messages"][-1]["content"].startswith("I couldn't complete this request.")
    assert saved["messages"][-1]["turn_disposition"] == "nothing_to_do"

    # From 1.0.223: the route finds attempt 1 from attempt 2's line and delivers its answer.
    route = importlib.import_module("route_backend_orchestration")
    monkeypatch.setattr(
        route, "get_orchestration_run", lambda run_id, user_id, **kwargs: deepcopy(runs.get(run_id)),
    )
    settings = {**ON, "enable_chat_orchestration_turn_ledger": False}
    decision, reason = route._automatic_continuation(second, recovery, "owner", settings)
    assert reason is None
    assert (decision["kind"], decision["recovery"], decision["held_run_id"]) == (
        progress.HELD_ANSWER_KIND, progress.RECOVERY_DELIVER_HELD_ANSWER, "run_oweb08_attempt1",
    )
    # Its failed reply is then written as one the server goes on from, not the turn's end.
    schema = importlib.import_module("functions_orchestration_schema")
    assert schema.turn_disposition(decision, recovery, second["failures"]) == "server_continues"
    print("Test passed!")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
