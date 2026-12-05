# test_orchestration_execution_user_time_zone.py
"""
Functional test for the user's time zone reaching every Orchestrate step with workflow features off.
Version: 0.261.562
Implemented in: 0.261.562

This test ensures that an Orchestrate turn runs with the time zone its request carried, so a
Microsoft 365 step shows times in it and reads a date in it, whatever workflow features are on.
Since 0.261.560 the planning route keeps the zone with every turn, but execution gave it to the
steps only while a workflow proposal or results feature was on, so with every workflow feature
off Microsoft 365 times reached the answer in UTC. A turn whose request carried no zone runs
without one, and its Microsoft 365 steps read and show UTC, named as such.

Covered: a turn planned and run through the real HTTP routes in a zone west of UTC, and one
whose request carried no zone, both with every workflow feature off; the run context each
step is given; and the retry check, which rebuilds the same context.
"""

import importlib
import json
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from flask import session

from test_orchestration_harness_routes import modules, real_http_harness  # noqa: F401
from test_support.orchestration_harness_execution import compose_step, input_binding
from test_support.versioning import assert_app_version_at_least

APP = Path(__file__).resolve().parents[1] / "application" / "single_app"
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

REQUEST = "Tell me what's on my calendar Monday."
LOS_ANGELES = "America/Los_Angeles"


def _workflow_features_off(harness):
    """Turn off every workflow feature an administrator can turn on for chat orchestration."""
    registry = importlib.import_module("functions_orchestration_registry")
    names = (
        registry.WORKFLOW_PROPOSALS_SETTING, registry.WORKFLOW_RUNS_SETTING,
        registry.WORKFLOW_RESULTS_SETTING, registry.WORKFLOW_HANDOFF_SETTING,
        registry.WORKFLOW_PLAN_REPLAY_SETTING,
    )
    harness.settings.update({name: False for name in names}, enable_user_workspace=False)


def _frames(response):
    return [
        json.loads(frame.partition("data:")[2].strip())
        for frame in response.get_data(as_text=True).split("\n\n")
        if frame.startswith("data:") and frame.partition("data:")[2].strip() != "[DONE]"
    ]


def _plan_and_run(runtime, monkeypatch, turn_id, **request_fields):
    """Plan one turn and run it through the real routes; return the saved run and each run's context."""
    harness = runtime.harness
    _workflow_features_off(harness)
    contexts = []
    execute_plan = harness.execution.execute_plan

    def observe(plan, context, **kwargs):
        contexts.append({"time_zone": context.time_zone, "workflow_planning": context.workflow_planning})
        return execute_plan(plan, context, **kwargs)

    monkeypatch.setattr(harness.execution, "execute_plan", observe)
    harness.replies = [
        json.dumps({
            "relationship": "new_topic", "resolved_message": REQUEST,
            "message_ids": [], "requires_retrieval": False, "clarification": "",
        }),
        json.dumps({"kind": "plan", "steps": [compose_step()], "final_response": input_binding("prepare")}),
        "Your Monday is clear.",
    ]
    planned = runtime.client.post("/api/v2/orchestration/plan", json={
        "conversation_id": "conversation-1", "turn_id": turn_id, "message": REQUEST,
        "approval_mode": "manual", "planner_contract_version": 1, **request_fields,
    }, buffered=True)
    planning = _frames(planned)
    assert planned.status_code == 200 and "plan" in planning[-1], planning
    run_id = planning[-1]["plan"]["run_id"]
    executed = runtime.client.post("/api/v2/orchestration/run", json={
        "conversation_id": "conversation-1", "run_id": run_id,
    }, buffered=True)
    frames = _frames(executed)
    saved = harness.runs.read_item(run_id, "conversation-1")
    assert executed.status_code == 200 and frames[-1]["status"] == saved["status"] == "completed", frames
    return saved, contexts


def test_version_includes_the_turns_zone_in_execution():
    assert_app_version_at_least("0.261.562")


def test_a_turn_runs_in_the_users_zone_with_every_workflow_feature_off(real_http_harness, monkeypatch):
    saved, contexts = _plan_and_run(real_http_harness, monkeypatch, "zone-turn", time_zone=LOS_ANGELES)

    assert saved["time_zone"] == LOS_ANGELES
    assert "workflow_planning" not in saved
    # The run has the turn's zone; nothing about workflows comes with it.
    assert contexts == [{"time_zone": LOS_ANGELES, "workflow_planning": None}]


def test_a_turn_whose_request_carried_no_zone_runs_without_one(real_http_harness, monkeypatch):
    saved, contexts = _plan_and_run(real_http_harness, monkeypatch, "no-zone-turn")

    assert "time_zone" not in saved
    # Without a zone, Microsoft 365 steps read and show UTC and name it (see the mail and calendar test).
    assert contexts == [{"time_zone": None, "workflow_planning": None}]


@pytest.mark.parametrize("time_zone", [LOS_ANGELES, None])
def test_the_retry_check_rebuilds_the_context_with_the_turns_zone(
    real_http_harness, modules, monkeypatch, time_zone,
):
    runtime = real_http_harness
    harness = runtime.harness
    _workflow_features_off(harness)
    turn = {"time_zone": time_zone} if time_zone else {}
    record = harness.create(final_response=input_binding("prepare"), **turn)
    validator = Mock(return_value={"verified": True})
    monkeypatch.setattr(modules.route, "validate_resume", validator)

    with runtime.app.test_request_context():
        session["user"] = {"oid": "owner", "roles": ["Admin"]}
        result = modules.route._validate_retry_context(record, "owner", harness.settings)

    context = validator.call_args.args[1]
    assert result == {"verified": True}
    assert record.get("time_zone") == time_zone
    assert (context.time_zone, context.workflow_planning) == (time_zone, None)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
