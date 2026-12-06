#!/usr/bin/env python3
# test_orchestration_server_continuation_approval.py
"""
Functional test for the approval record of an attempt the server continues by itself.
Version: 1.0.56
Implemented in: 1.0.50

This test ensures that a next attempt the server starts after a failed one is created already
approved, by the server, under the approval the person gave the first attempt, and never waits
for approval; that the turn's ledger, its export and the run listing say so; that an attempt the
server could not start goes back to the person as a retry waiting for them; and that a retry the
person asks for still records the person as its approver.

Updated in 1.0.56: the scripted corrections reply with the object {"candidate": text}, as every
correction has since 1.0.51. Written against an earlier base, the plain-text rewrites ended the
first attempt early and left its other replies to the next attempt, so the retry failed.
"""

import importlib
import json
import os
import sys
import time
import uuid
from copy import deepcopy

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_harness_routes import modules, real_http_harness  # noqa: E402,F401 (fixtures)
from test_support.orchestration_harness_execution import compose_step, input_binding  # noqa: E402

CONVERSATION = "conversation-1"
LEDGER_SETTING = "enable_chat_orchestration_turn_ledger"
# The first attempt fails its answer check every time; a later attempt finds it satisfied. A
# correction replies with the object {"candidate": text} (from 1.0.51): a plain-text rewrite ended
# the first attempt early and left its other replies to the retry.
FAILING_REPLIES = [
    "Evaluation", None, json.dumps({"candidate": "Evaluation first"}), None,
    json.dumps({"candidate": "Evaluation final"}), None,
]


def _answer_report(status):
    return json.dumps({"requirements": [{
        "id": "details", "requirement": "Include status, proposal deadline and response days.",
        "status": status, "reason": "Requested facts omitted." if status != "satisfied" else "",
        "evidence_refs": [], "answer_quote": "Evaluation" if status == "satisfied" else "",
        "aspect": "content",
    }]})


def _failing_replies():
    return [reply if reply is not None else _answer_report("unsupported") for reply in FAILING_REPLIES]


def _wait_for(read, *, seconds=60, what="the expected runs"):
    """The server's next attempt runs on its own worker, after the response has ended."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = read()
        if value:
            return value
        time.sleep(0.2)
    raise AssertionError(f"The server did not reach {what} in time.")


def _attempts(harness):
    return sorted(
        (
            item for item in harness.runs.items.values()
            if isinstance(item, dict) and isinstance(item.get("plan"), dict) and item.get("turn_id")
        ),
        key=lambda item: item.get("attempt_index") or 1,
    )


def _settled_attempts(harness, count):
    def read():
        attempts = _attempts(harness)
        if len(attempts) >= count and all(
            item.get("status") in ("completed", "failed", "cancelled") and not item.get("execution_lease")
            for item in attempts
        ):
            return attempts
        return None

    return _wait_for(read, what=f"{count} settled attempts")


def _created_attempts(harness, parent_id):
    """Every attempt prepared after ``parent_id``, exactly as the store was asked to create it."""
    return [
        operation["resourceBody"]
        for call in harness.runs.batch_calls for operation in call
        if operation.get("operationType") == "Create"
        and (operation.get("resourceBody") or {}).get("retry_of_run_id") == parent_id
    ]


def _observe_saved_attempts(harness, monkeypatch):
    """Every later state of a next attempt, as each write saved it."""
    states = []
    save = harness.runs._save

    def observe(body):
        if isinstance(body, dict) and body.get("retry_of_run_id"):
            states.append(deepcopy({
                "status": body.get("status"), "approval": body.get("approval"),
                "plan_status": (body.get("plan") or {}).get("status"),
                "plan_approval": (body.get("plan") or {}).get("approval"),
            }))
        return save(body)

    monkeypatch.setattr(harness.runs, "_save", observe)
    return states


def _run(runtime, run_id, **extra):
    response = runtime.client.post("/api/v2/orchestration/run", json={
        "run_id": run_id, "conversation_id": CONVERSATION, **extra,
    }, buffered=True)
    frames = [
        json.loads(frame.partition("data:")[2].strip())
        for frame in response.get_data(as_text=True).split("\n\n") if frame.startswith("data:")
    ]
    return response, frames


def _started_entries(harness, turn_id):
    ledger = importlib.import_module("functions_orchestration_turn_ledger")
    saved = harness.runs.read_item(ledger.turn_ledger_id(CONVERSATION, "owner", turn_id), CONVERSATION)
    return [
        entry for entry in saved["entries"] if entry["phase"] == "attempt" and entry["kind"] == "started"
    ]


def test_the_server_continues_an_attempt_it_approved_under_the_persons_approval(real_http_harness, monkeypatch):
    print("Testing a next attempt the server starts is approved by the server under the person's approval...")
    runtime = real_http_harness
    harness = runtime.harness
    harness.settings.update({
        LEDGER_SETTING: True,
        "enable_chat_orchestration_completeness_check": True,
        "enable_chat_orchestration_reactive_loop": True,
        # No recovery inside the run, so the failed attempt itself is what gets followed.
        "chat_orchestration_max_recovery_rounds": 1,
    })
    record = harness.create(
        steps=[compose_step()],
        replies=[
            *_failing_replies(),
            # One round inside the run: checked again, corrected twice, still incomplete.
            _answer_report("unsupported"), json.dumps({"candidate": "Evaluation third"}), _answer_report("unsupported"),
            json.dumps({"candidate": "Evaluation fourth"}), _answer_report("unsupported"),
            # The attempt the server starts by itself checks the retained answer again.
            _answer_report("satisfied"),
        ],
        final_response=input_binding("prepare"),
    )
    states = _observe_saved_attempts(harness, monkeypatch)
    response, frames = _run(runtime, record["id"])
    assert response.status_code == 200 and frames[-1]["status"] == "failed"
    first, second = _settled_attempts(harness, 2)
    assert second["retry_of_run_id"] == first["id"] and second["status"] == "completed", second.get("failure")

    # The person approved the first attempt by running it.
    assert first["approval"]["mode"] == "manual" and first["approval"]["state"] == "approved"
    assert first["approval"]["approved_by"] == "owner"
    inherited = {"run_id": first["id"], "mode": "manual", "approved_at": first["approval"]["approved_at"]}

    # The server created the next attempt approved, by itself, under that approval.
    created = _created_attempts(harness, first["id"])
    assert len(created) == 1
    child = created[0]
    assert child["id"] == second["id"] and child["server_continuation"] is True
    assert child["status"] == child["plan"]["status"] == "approved"
    approval = child["approval"]
    assert approval["mode"] == "automatic_continuation" and approval["state"] == "approved"
    assert approval["approved_by"] == "system" and approval["approved_by"] != first["approval"]["approved_by"]
    assert approval["inherited_approval"] == inherited
    assert approval["approved_at"] == child["created_at"]
    assert child["plan"]["approval"] == approval

    # It never waited for anyone: no write of it was pending or awaiting approval.
    assert states, "The next attempt was never written after it was created."
    for state in [{"status": child["status"], "approval": approval, "plan_status": child["plan"]["status"],
                   "plan_approval": child["plan"]["approval"]}, *states]:
        assert state["status"] != "awaiting_approval" and state["plan_status"] != "awaiting_approval", state
        assert state["approval"] == state["plan_approval"] == approval, state

    # Starting it kept the server's approval; it was given before the attempt started.
    assert second["approval"] == second["plan"]["approval"] == approval
    assert second["approval"]["approved_at"] <= second["started_at"]

    # The turn's ledger names the approval each attempt ran under.
    started = _started_entries(harness, record["turn_id"])
    assert [(entry["run_id"], entry["approval_mode"], entry["approval_run_id"]) for entry in started] == [
        (first["id"], "manual", first["id"]),
        (second["id"], "automatic_continuation", first["id"]),
    ]

    # The turn's export says who approved each attempt, with no ids but the runs'.
    exported = runtime.client.get(
        f"/api/v2/orchestration/turns/{record['turn_id']}/ledger", query_string={"conversation_id": CONVERSATION},
    ).get_json()
    assert [row["approval"] for row in exported["attempts"]] == [
        {"mode": "manual", "state": "approved", "approved_at": first["approval"]["approved_at"],
         "approver": "person", "inherited_approval": None},
        {"mode": "automatic_continuation", "state": "approved", "approved_at": approval["approved_at"],
         "approver": "system", "inherited_approval": inherited},
    ]
    assert "owner" not in json.dumps([row["approval"] for row in exported["attempts"]])

    # The run listing reads the same mode.
    listed = runtime.client.get(
        "/api/v2/orchestration/runs", query_string={"conversation_id": CONVERSATION},
    ).get_json()
    rows = {row["run_id"]: row for row in listed["runs"]}
    assert rows[first["id"]]["approval"] == {"mode": "manual", "state": "approved"}
    assert rows[second["id"]]["approval"] == {"mode": "automatic_continuation", "state": "approved"}
    print("Test passed!")


def test_a_retry_the_person_asks_for_still_records_the_person(real_http_harness):
    print("Testing a retry the person asks for waits for them and records them as its approver...")
    runtime = real_http_harness
    harness = runtime.harness
    harness.settings.update({
        LEDGER_SETTING: True,
        "enable_chat_orchestration_completeness_check": True,
    })
    record = harness.create(
        steps=[compose_step()],
        replies=[*_failing_replies(), _answer_report("satisfied")],
        final_response=input_binding("prepare"),
    )
    _run(runtime, record["id"])
    (first,) = _settled_attempts(harness, 1)
    assert first["status"] == "failed"

    retried = runtime.client.post(f"/api/v2/orchestration/runs/{first['id']}/retry", json={
        "conversation_id": CONVERSATION, "submission_id": uuid.uuid4().hex,
        "expected_version": first["recovery_version"],
    })
    assert retried.status_code == 200, retried.get_json()
    prepared = harness.runs.read_item(retried.get_json()["run"]["run_id"], CONVERSATION)
    # The retry waits for the person, as it always did, and nobody has approved it yet.
    assert prepared["status"] == prepared["plan"]["status"] == "awaiting_approval"
    assert "server_continuation" not in prepared
    for approval in (prepared["approval"], prepared["plan"]["approval"]):
        assert (approval["mode"], approval["state"], approval["approved_at"], approval["approved_by"]) == (
            "manual", "pending", None, None,
        )
        assert "inherited_approval" not in approval

    response, frames = _run(runtime, prepared["id"], expected_version=prepared["edit_version"])
    assert response.status_code == 200 and frames[-1]["status"] == "completed", frames[-1]
    ran = harness.runs.read_item(prepared["id"], CONVERSATION)
    assert ran["approval"] == ran["plan"]["approval"]
    assert (ran["approval"]["mode"], ran["approval"]["state"], ran["approval"]["approved_by"]) == (
        "manual", "approved", "owner",
    )
    assert ran["approval"]["approved_at"] == ran["started_at"] and "inherited_approval" not in ran["approval"]
    started = _started_entries(harness, record["turn_id"])
    assert [(entry["run_id"], entry["approval_mode"], entry["approval_run_id"]) for entry in started] == [
        (first["id"], "manual", first["id"]), (ran["id"], "manual", ran["id"]),
    ]
    print("Test passed!")


def test_an_attempt_the_server_could_not_start_goes_back_to_the_person(real_http_harness, modules, monkeypatch):
    print("Testing an attempt the server could not start waits for the person and records them...")
    runtime = real_http_harness
    harness = runtime.harness
    harness.settings.update({
        "enable_chat_orchestration_completeness_check": True,
        "enable_chat_orchestration_reactive_loop": True,
        "chat_orchestration_max_recovery_rounds": 1,
    })
    record = harness.create(
        steps=[compose_step()],
        replies=[
            *_failing_replies(),
            _answer_report("unsupported"), json.dumps({"candidate": "Evaluation third"}), _answer_report("unsupported"),
            json.dumps({"candidate": "Evaluation fourth"}), _answer_report("unsupported"),
            _answer_report("satisfied"),
        ],
        final_response=input_binding("prepare"),
    )
    claim = modules.route.claim_plan_run
    refused = []

    def refuse_the_servers_start(*args, **kwargs):
        if kwargs.get("server_continuation") is True:
            refused.append(args[0])
            raise modules.route.PlanRevisionError("A planned operation is no longer available.", code="plan_changed")
        return claim(*args, **kwargs)

    monkeypatch.setattr(modules.route, "claim_plan_run", refuse_the_servers_start)
    _run(runtime, record["id"])

    def handed_back():
        attempts = _attempts(harness)
        if len(attempts) == 2 and attempts[0].get("status") == "failed" and attempts[1].get(
            "server_continuation"
        ) is False:
            return attempts
        return None

    first, child = _wait_for(handed_back, what="the hand-back of the attempt it could not start")
    assert refused == [child["id"]] and child["started_at"] is None
    created = _created_attempts(harness, first["id"])
    assert created[0]["approval"]["mode"] == "automatic_continuation"
    # Back with the person: waiting for their approval, and the server's approval is gone.
    assert child["status"] == child["plan"]["status"] == child["plan_summary"]["status"] == "awaiting_approval"
    for approval in (child["approval"], child["plan"]["approval"]):
        assert (approval["mode"], approval["state"], approval["approved_at"], approval["approved_by"]) == (
            "manual", "pending", None, None,
        )
        assert "inherited_approval" not in approval

    # The person runs it: they are its approver.
    response, frames = _run(runtime, child["id"], expected_version=child["edit_version"])
    assert response.status_code == 200 and frames[-1]["status"] == "completed", frames[-1]
    ran = harness.runs.read_item(child["id"], CONVERSATION)
    assert (ran["approval"]["mode"], ran["approval"]["approved_by"]) == ("manual", "owner")
    print("Test passed!")


def _approval_module():
    return importlib.import_module("functions_orchestration_approval")


def _continuation(run_id="run-2", inherited=None, **record):
    approval = _approval_module().automatic_continuation_approval(
        {"mode": "manual", "state": "approved", "edited": False, "timeout_seconds": 10},
        inherited or {"run_id": "run-1", "mode": "manual", "approved_at": "2026-12-01T10:00:00+00:00"},
        "2026-12-01T10:05:00+00:00",
    )
    return {
        "id": run_id, "retry_of_run_id": "run-1", "server_continuation": True, "status": "approved",
        "approval": approval, "plan": {"status": "approved", "approval": deepcopy(approval)}, **record,
    }


def test_the_approval_an_attempt_continues_under_is_the_one_a_person_gave():
    print("Testing which approval an automatic attempt continues under...")
    approval = _approval_module()
    person = {
        "id": "run-1",
        "approval": {"mode": "manual", "state": "approved", "approved_at": "2026-12-01T10:00:00+00:00",
                     "approved_by": "owner"},
    }
    grant = approval.inherited_approval(person)
    assert grant == {"run_id": "run-1", "mode": "manual", "approved_at": "2026-12-01T10:00:00+00:00"}
    # An attempt the server continued passes on the approval it continued under, not its own.
    second = _continuation()
    assert approval.inherited_approval({**second, "status": "failed"}) == grant
    # Nothing approved, nobody named, or a server approval without a person's behind it: none.
    for refused in (
        {**person, "approval": {**person["approval"], "state": "pending"}},
        {**person, "approval": {**person["approval"], "approved_by": None}},
        {**person, "approval": {**person["approval"], "approved_by": "system"}},
        {**person, "approval": {**person["approval"], "mode": "automatic_continuation"}},
        {**second, "approval": {**second["approval"], "inherited_approval": {**grant, "run_id": ""}}},
        {**second, "approval": {**second["approval"], "approved_by": "owner"}},
    ):
        assert approval.inherited_approval(refused) is None, refused
    with pytest.raises(ValueError):
        approval.automatic_continuation_approval({}, None, "2026-12-01T10:05:00+00:00")
    # It is a recorded mode, never one a person or a setting can ask for.
    schema = importlib.import_module("functions_orchestration_schema")
    assert approval.APPROVAL_MODE_AUTOMATIC_CONTINUATION not in schema.APPROVAL_MODES
    assert "timeout_seconds" not in second["approval"] and second["approval"]["edited"] is False
    print("Test passed!")


def test_only_an_attempt_recorded_as_the_servers_is_started_by_the_server():
    print("Testing the server starts only an attempt recorded as its own...")
    approval = _approval_module()
    second = _continuation()
    assert approval.automatic_continuation_recorded(second)
    for changed in (
        {**second, "server_continuation": False},
        {**second, "retry_of_run_id": None},
        {**second, "plan": {**second["plan"], "approval": {**second["approval"], "approved_by": "owner"}}},
        {**second, "approval": {**second["approval"], "approved_by": "owner"},
         "plan": {**second["plan"], "approval": {**second["approval"], "approved_by": "owner"}}},
        {**second, "approval": {**second["approval"], "inherited_approval": {"run_id": "run-1"}},
         "plan": {**second["plan"], "approval": {**second["approval"], "inherited_approval": {"run_id": "run-1"}}}},
    ):
        assert not approval.automatic_continuation_recorded(changed), changed
    # The person who runs it instead approves it by hand.
    ran = approval.person_approval(second["approval"], "owner", "2026-12-01T10:06:00+00:00")
    assert ran == {
        "edited": False, "mode": "manual", "state": "approved",
        "approved_at": "2026-12-01T10:06:00+00:00", "approved_by": "owner",
    }
    # A retry of it waits for the person, with nothing inherited.
    assert approval.retry_approval(second["approval"]) == {
        "edited": False, "mode": "manual", "state": "pending", "approved_at": None, "approved_by": None,
    }
    print("Test passed!")


def test_the_approval_floor_holds_through_the_approval_continued_under(modules):
    print("Testing a plan that sets an approval floor runs only under a person's approval in its mode...")
    approval = _approval_module()
    revisions = importlib.import_module("functions_orchestration_plan_revisions")
    floor = {"mode": "manual", "reason": "workflow_handoff"}
    second = _continuation()
    assert approval.approval_meets_floor(second["approval"], floor)
    automatic = _continuation(inherited={"run_id": "run-1", "mode": "auto", "approved_at": "2026-12-01T10:00:00+00:00"})
    assert not approval.approval_meets_floor(automatic["approval"], floor)
    assert approval.approval_meets_floor({"mode": "manual"}, floor)
    assert not approval.approval_meets_floor({"mode": "timed"}, floor)

    plan = {"steps": [{"step_id": "handoff", "capability_id": "workflow_handoff", "enabled": True}]}
    revisions._require_approval_floor(second, {**plan, "approval": second["approval"]})
    with pytest.raises(revisions.PlanRevisionError) as refused:
        revisions._require_approval_floor(automatic, {**plan, "approval": automatic["approval"]})
    assert refused.value.code == "approval_floor_required"
    print("Test passed!")


def test_a_server_approval_never_sends_to_another_conversation(modules, monkeypatch):
    print("Testing a conversation send needs the person's own approval, never the server's...")
    capabilities = importlib.import_module("functions_orchestration_conversation_capabilities")
    runs = importlib.import_module("functions_orchestration_runs")
    arguments = {"destination_conversation_id": "conversation-2", "instruction": "Summarize the thread."}
    person = {"mode": "manual", "state": "approved", "approved_at": "2026-12-01T10:00:00+00:00", "approved_by": "owner"}
    saved = {}

    def read_run(run_id, user_id, conversation_id, strict=False):
        return deepcopy(saved) if run_id == saved.get("id") and user_id == "owner" else None

    monkeypatch.setattr(runs, "get_orchestration_run", read_run)

    def allowed(approval):
        saved.clear()
        saved.update({
            "id": "run-2", "status": "running",
            "plan": {"revision": 0, "approval": approval, "steps": [
                {"step_id": "send", "capability_id": "conversation_send", "enabled": True, "arguments": arguments},
            ]},
        })
        return capabilities.validate_conversation_send_approval(
            "owner", CONVERSATION, "conversation-2", "Summarize the thread.", None,
            {"kind": "orchestration", "run_id": "run-2", "revision": 0, "step_id": "send"},
        )

    assert allowed(person) is True
    assert allowed(_continuation()["approval"]) is False
    print("Test passed!")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
