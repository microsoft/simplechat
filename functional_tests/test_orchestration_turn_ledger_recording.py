#!/usr/bin/env python3
# test_orchestration_turn_ledger_recording.py
"""
Functional test for what a turn writes to its ledger.
Version: 1.0.167
Implemented in: 0.261.501
Correction replies as {"candidate": text}: 1.0.51
An attempt's end recorded before its lease is released: 1.0.167

This test ensures that the planner, request resolution, a run, a step recovery and the next
attempt each record in the turn's ledger through the real routes, that the record holds no
content, that the person whose turn it is can read it joined with their own runs, that nobody
else can, that nothing is saved while the setting is off, and that whoever sees an attempt
released already reads its end in the ledger.
"""

import importlib
import json
import os
import sys
import time
from types import SimpleNamespace

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_document_planning_recovery import planning, proposal, run_plan  # noqa: E402
from test_orchestration_harness_routes import login, modules, real_http_harness  # noqa: E402
from test_orchestration_server_continuation import _answer_report, _wait_for_attempts  # noqa: E402
from test_orchestration_source_kind_planning import LEFT, source_runtime  # noqa: E402
from test_support.orchestration_harness_execution import compose_step, input_binding  # noqa: E402

__all__ = ["planning", "modules", "real_http_harness", "source_runtime"]
PRIVATE = "PRIVATE_PROMPT_OR_DOCUMENT_CONTENT"
SETTING = "enable_chat_orchestration_turn_ledger"
REQUEST = "Write an original short note about PRIVATE_SUBJECT."
ANSWER = "PRIVATE_ANSWER one complete draft."


def ledger_module():
    return importlib.import_module("functions_orchestration_turn_ledger")


def frames_of(response):
    return [
        json.loads(frame.partition("data:")[2].strip())
        for frame in response.get_data(as_text=True).split("\n\n") if frame.startswith("data:")
    ]


def shape(entries):
    return [(entry["phase"], entry["author"], entry["kind"], entry.get("outcome")) for entry in entries]


def saved_ledger(harness, turn_id):
    return ledger_module().read_turn_ledger(harness.runs, "conversation-1", "owner", turn_id)


def plan_and_run(runtime, turn_id):
    """One message planned and run through the real routes. Returns the plan and both streams."""
    harness = runtime.harness
    harness.settings.update(enable_user_workspace=False)
    harness.replies = [
        json.dumps({
            "relationship": "new_topic", "resolved_message": REQUEST,
            "message_ids": [], "requires_retrieval": False, "clarification": "",
        }),
        # The first plan has no steps, so the planner is told and asked again.
        json.dumps({"kind": "plan", "steps": []}),
        json.dumps({"kind": "plan", "steps": [compose_step()], "final_response": input_binding("prepare")}),
        ANSWER,
    ]
    planned = frames_of(runtime.client.post("/api/v2/orchestration/plan", json={
        "conversation_id": "conversation-1", "turn_id": turn_id, "message": REQUEST,
        "approval_mode": "manual",
    }, buffered=True))
    assert "plan" in planned[-1], planned
    plan = planned[-1]["plan"]
    executed = frames_of(runtime.client.post("/api/v2/orchestration/run", json={
        "conversation_id": "conversation-1", "run_id": plan["run_id"],
    }, buffered=True))
    assert executed[-1]["status"] == "completed", executed
    return plan


def test_the_planner_records_its_calls_its_findings_and_how_planning_ended(planning):
    ledger = ledger_module().TurnLedger()
    kind, _plan = run_plan(planning, [{"kind": "plan", "steps": []}, proposal([LEFT])], ledger=ledger)
    assert kind == "plan"
    entries = ledger.entries()
    assert shape(entries) == [
        ("plan", "planner", "call", None),
        ("plan", "planner", "finding", "asked_again"),
        ("plan", "planner", "call", None),
        ("plan", "planner", "ended", "plan"),
    ]
    first, finding, second, ended = entries
    assert (first["attempt"], second["attempt"], first["ceiling"]) == (1, 2, 6)
    assert first["reply_budget"] == planning.harness.planner.PLANNER_MAX_TOKENS
    assert finding["code"] == "invalid_plan_work" and finding["new"] is True and len(finding["identity"]) == 64
    # How planning ended: on its second call, after one correction.
    assert (ended["attempt"], ended["count"]) == (2, 1)
    assert PRIVATE not in json.dumps(entries)


def test_a_request_that_cannot_be_planned_ends_in_the_ledger_with_its_code(planning):
    ledger = ledger_module().TurnLedger()
    with pytest.raises(planning.harness.planner.PlannerError) as failure:
        run_plan(planning, [{"kind": "plan", "steps": []}] * 3, ledger=ledger)
    assert failure.value.reason == "invalid_plan_work"
    entries = ledger.entries()
    # The same refusal twice: the planner is not asked a third time.
    assert shape(entries) == [
        ("plan", "planner", "call", None),
        ("plan", "planner", "finding", "asked_again"),
        ("plan", "planner", "call", None),
        ("plan", "planner", "finding", "repeated"),
        ("plan", "planner", "ended", "failed"),
    ]
    assert entries[1]["identity"] == entries[3]["identity"] and entries[3]["new"] is False
    assert entries[-1]["code"] == "invalid_plan_work" and entries[-1]["attempt"] == 2
    assert len(planning.harness.model_calls) == 2


def test_a_turn_is_recorded_from_its_request_to_its_answer(real_http_harness, monkeypatch):
    runtime = real_http_harness
    harness = runtime.harness
    harness.settings[SETTING] = True
    summaries = []
    module = ledger_module()
    log_event = module.log_event

    def observe(message, **kwargs):
        if message.endswith("Turn recorded."):
            summaries.append(kwargs["extra"])
        return log_event(message, **kwargs)

    monkeypatch.setattr(module, "log_event", observe)
    plan = plan_and_run(runtime, "recorded-turn")
    run_id = plan["run_id"]

    ledger = saved_ledger(harness, "recorded-turn")
    entries = ledger["entries"]
    assert [entry["seq"] for entry in entries] == list(range(1, len(entries) + 1))
    assert shape(entries) == [
        ("resolve", "resolver", "call", None),
        ("resolve", "resolver", "ended", "new_topic"),
        ("plan", "planner", "call", None),
        ("plan", "planner", "finding", "asked_again"),
        ("plan", "planner", "call", None),
        ("plan", "planner", "ended", "plan"),
        ("attempt", "server", "started", None),
        ("step", "server", "ended", "completed"),
        ("attempt", "server", "ended", "completed"),
    ]
    started, step, ended = entries[6:]
    assert (started["run_id"], started["attempt"]) == (run_id, 1) and "follows_run_id" not in started
    assert (step["run_id"], step["step_id"], step["capability_id"]) == (run_id, "prepare", "compose")
    # One model request made the answer, and the step ran: its result was not reused.
    assert step["calls"] == 1 and step["reused"] is False
    assert ended["run_id"] == run_id and "code" not in ended
    # Codes, counts, identifiers and digests. No part of the request, the plan or the answer.
    record = json.dumps(harness.runs.read_item(
        module.turn_ledger_id("conversation-1", "owner", "recorded-turn"), "conversation-1",
    ))
    assert "PRIVATE" not in record and REQUEST not in record and ANSWER not in record

    # One summary when planning ended awaiting review, one when the run ended. The second is
    # logged on the run's worker after the response has ended.
    deadline = time.monotonic() + 30
    while len(summaries) < 2 and time.monotonic() < deadline:
        time.sleep(0.1)
    assert [summary["turn_outcome"] for summary in summaries] == ["awaiting_review", "completed"]
    final = summaries[-1]
    assert (final["call_count"], final["planner_call_count"], final["resolver_call_count"]) == (3, 2, 1)
    assert (final["finding_count"], final["asked_again_count"], final["repeated_finding_count"]) == (1, 1, 0)
    assert (final["attempt_count"], final["step_count"], final["failed_step_count"]) == (1, 1, 0)
    assert final["step_request_count"] == 1 and final["last_attempt_outcome"] == "completed"
    assert final["ledger_saved"] is True and "PRIVATE" not in json.dumps(summaries)

    # The person whose turn it is reads the record joined with their own runs of the turn.
    exported = runtime.client.get(
        "/api/v2/orchestration/turns/recorded-turn/ledger", query_string={"conversation_id": "conversation-1"},
    )
    body = exported.get_json()
    assert exported.status_code == 200 and exported.headers["Cache-Control"] == "no-store"
    assert body["turn_ledger"]["entries"] == entries and body["turn_ledger"]["turn_id"] == "recorded-turn"
    attempt, = body["attempts"]
    assert (attempt["run_id"], attempt["attempt_index"], attempt["status"]) == (run_id, 1, "completed")
    assert attempt["plan"]["steps"][0]["step_id"] == "prepare" and attempt["failure"] is None
    assert [(row["step_id"], row["status"], row["reused"]) for row in attempt["steps"]] == [
        ("prepare", "completed", False),
    ]
    assert set(attempt) == {
        "run_id", "attempt_index", "retry_of_run_id", "superseded_by_run_id", "revision", "status",
        "outcome", "created_at", "started_at", "completed_at", "failure", "assistant_message_id", "plan",
        "steps", "progress_ledger", "approval",
    }
    # Each attempt says how it was approved (from 1.0.50): the person approved this one themself.
    approval = attempt["approval"]
    assert (approval["mode"], approval["state"], approval["approver"]) == ("manual", "approved", "person")
    assert approval["approved_at"] and approval["inherited_approval"] is None
    # A turn with no record, and a request with no conversation, are refused.
    missing = runtime.client.get(
        "/api/v2/orchestration/turns/another-turn/ledger", query_string={"conversation_id": "conversation-1"},
    )
    assert missing.status_code == 404 and missing.get_json()["code"] == "not_found"
    assert runtime.client.get("/api/v2/orchestration/turns/recorded-turn/ledger").status_code == 400

    # Nobody else reads it.
    login(runtime, user_id="someone-else")
    refused = runtime.client.get(
        "/api/v2/orchestration/turns/recorded-turn/ledger", query_string={"conversation_id": "conversation-1"},
    )
    assert refused.status_code == 404 and "turn_ledger" not in (refused.get_json() or {})


def test_nothing_is_saved_while_the_setting_is_off(real_http_harness):
    runtime = real_http_harness
    harness = runtime.harness
    assert harness.settings.get(SETTING) is not True
    plan_and_run(runtime, "unrecorded-turn")
    assert saved_ledger(harness, "unrecorded-turn") is None
    assert all(item.get("record_type") != "turn_ledger" for item in harness.runs.items.values())
    exported = runtime.client.get(
        "/api/v2/orchestration/turns/unrecorded-turn/ledger", query_string={"conversation_id": "conversation-1"},
    )
    assert exported.status_code == 404


def test_a_failed_attempt_and_the_one_that_follows_it_are_one_turn_in_the_ledger(real_http_harness):
    runtime = real_http_harness
    harness = runtime.harness
    harness.settings.update({
        SETTING: True,
        "enable_chat_orchestration_completeness_check": True,
        "enable_chat_orchestration_reactive_loop": True,
        "chat_orchestration_max_recovery_rounds": 1,
    })
    record = harness.create(
        steps=[compose_step()],
        replies=[
            # A correction replies with the corrected answer as its one key, candidate (from 1.0.51).
            "Evaluation", _answer_report("unsupported"), json.dumps({"candidate": "Evaluation first"}),
            _answer_report("unsupported"), json.dumps({"candidate": "Evaluation final"}), _answer_report("unsupported"),
            _answer_report("unsupported"), json.dumps({"candidate": "Evaluation third"}), _answer_report("unsupported"),
            json.dumps({"candidate": "Evaluation fourth"}), _answer_report("unsupported"),
            _answer_report("satisfied"),
        ],
        final_response=input_binding("prepare"),
    )
    runtime.client.post("/api/v2/orchestration/run", json={
        "run_id": record["id"], "conversation_id": "conversation-1",
    }, buffered=True)
    first, second = _wait_for_attempts(harness, 2)
    assert (first["status"], second["status"]) == ("failed", "completed")

    entries = saved_ledger(harness, record["turn_id"])["entries"]
    by_run = {
        run_id: shape([entry for entry in entries if entry.get("run_id") == run_id and entry["phase"] != "attempt"])
        for run_id in (first["id"], second["id"])
    }
    # The first attempt: the step's recovery was applied and did not recover it. The same
    # failure came back, which is a stall, so no second recovery was applied and the step failed.
    assert by_run[first["id"]] == [
        ("step", "server", "recovery", "applied"),
        ("step", "server", "recovery", "not_recovered"),
        ("step", "server", "recovery", "stalled"),
        ("step", "server", "ended", "failed"),
        ("answer", "checker", "ended", "incomplete"),
    ]
    attempts = [entry for entry in entries if entry["phase"] == "attempt"]
    assert shape(attempts) == [
        ("attempt", "server", "started", None),
        ("attempt", "server", "ended", "failed"),
        # The server's decision to follow the failed attempt, then the attempt itself.
        ("attempt", "server", "recovery", "applied"),
        ("attempt", "server", "started", None),
        ("attempt", "server", "ended", "completed"),
        # Why the turn's attempts stop here is not recorded for one that completed.
    ]
    decision, restarted = attempts[2], attempts[3]
    assert decision["recovery"] == "continue_attempt" and decision["run_id"] == second["id"]
    assert decision["follows_run_id"] == first["id"] and (decision["round"], decision["round_limit"]) == (1, 1)
    assert (restarted["run_id"], restarted["attempt"], restarted["follows_run_id"]) == (second["id"], 2, first["id"])
    assert attempts[1]["code"] == first["failure"]["code"]
    recovery = [entry for entry in entries if entry["kind"] == "recovery" and entry["phase"] == "step"][0]
    assert recovery["recovery"] == "recheck_answer" and recovery["step_id"] == "prepare"

    exported = runtime.client.get(
        f"/api/v2/orchestration/turns/{record['turn_id']}/ledger", query_string={"conversation_id": "conversation-1"},
    ).get_json()
    # The export includes the attempt a later one replaced.
    assert [(row["run_id"], row["attempt_index"], row["status"]) for row in exported["attempts"]] == [
        (first["id"], 1, "failed"), (second["id"], 2, "completed"),
    ]
    assert exported["attempts"][1]["retry_of_run_id"] == first["id"]
    assert exported["attempts"][0]["progress_ledger"][0]["recovery"] == "recheck_answer"


def test_an_attempt_is_ended_in_the_ledger_before_its_lease_is_released(real_http_harness, monkeypatch):
    """Whoever sees an attempt's lease released reads its end in the turn's ledger (from 1.0.167).

    Each release is followed at once, in the attempt's own thread, by a read of the saved
    ledger: what a reader polling the run reads the moment the lease is gone. Until 1.0.167 the
    close released the lease and recorded the attempt's end only after it, so such a reader
    could see the run finished and the attempt still started.
    """
    runtime = real_http_harness
    harness = runtime.harness
    harness.settings.update({
        SETTING: True,
        "enable_chat_orchestration_completeness_check": True,
        "enable_chat_orchestration_reactive_loop": True,
        "chat_orchestration_max_recovery_rounds": 1,
    })
    record = harness.create(
        steps=[compose_step()],
        replies=[
            "Evaluation", _answer_report("unsupported"), json.dumps({"candidate": "Evaluation first"}),
            _answer_report("unsupported"), json.dumps({"candidate": "Evaluation final"}), _answer_report("unsupported"),
            _answer_report("unsupported"), json.dumps({"candidate": "Evaluation third"}), _answer_report("unsupported"),
            json.dumps({"candidate": "Evaluation fourth"}), _answer_report("unsupported"),
            _answer_report("satisfied"),
        ],
        final_response=input_binding("prepare"),
    )
    lease_class = importlib.import_module("functions_orchestration_recovery").ExecutionLease
    close = lease_class.close
    seen_at_release = []

    def close_then_read_the_ledger(lease, *, release=False):
        closed = close(lease, release=release)
        if release:
            ledger = saved_ledger(harness, record["turn_id"]) or {}
            seen_at_release.append((lease.run_id, [
                entry.get("outcome") for entry in ledger.get("entries") or []
                if (entry["phase"], entry["kind"], entry.get("run_id")) == ("attempt", "ended", lease.run_id)
            ]))
        return closed

    monkeypatch.setattr(lease_class, "close", close_then_read_the_ledger)
    runtime.client.post("/api/v2/orchestration/run", json={
        "run_id": record["id"], "conversation_id": "conversation-1",
    }, buffered=True)
    first, second = _wait_for_attempts(harness, 2)
    assert (first["status"], second["status"]) == ("failed", "completed")
    # Each attempt released its lease once, and its end was in the ledger when it did.
    assert seen_at_release == [(first["id"], ["failed"]), (second["id"], ["completed"])]


def test_a_step_recovery_is_entered_as_it_is_applied_and_again_as_it_settles():
    progress = importlib.import_module("functions_orchestration_progress")
    context = SimpleNamespace(run_id="run-1", conversation_id="conversation-1", task_results={})
    ledger = progress.ProgressLedger({"enable_chat_orchestration_reactive_loop": True}, context)
    step = {"step_id": "answer", "capability_id": "compose"}
    failed = {
        "status": "failed", "failure": {"code": "completeness_incomplete"},
        "observation": {"preparation_status": "prepared"},
    }
    applied = ledger.recover(step, failed, context)
    ledger.settle(applied, {"status": "completed"})
    entries = context.turn_ledger.entries()
    assert shape(entries) == [
        ("step", "server", "recovery", "applied"), ("step", "server", "recovery", "recovered"),
    ]
    assert all(
        (entry["run_id"], entry["step_id"], entry["capability_id"], entry["recovery"], entry["code"])
        == ("run-1", "answer", "compose", "recheck_answer", "completeness_incomplete")
        and (entry["round"], entry["round_limit"]) == (1, 2)
        for entry in entries
    )
    # The run's own record of its recoveries is unchanged.
    assert ledger.to_list() == [{
        "round": 1, "step_id": "answer", "capability_id": "compose",
        "failure_code": "completeness_incomplete", "recovery": "recheck_answer", "outcome": "recovered",
    }]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
