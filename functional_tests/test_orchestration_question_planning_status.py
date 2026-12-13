#!/usr/bin/env python3
# test_orchestration_question_planning_status.py
"""
Functional test for the planning status saved on a person's question.
Version: 1.0.189
Implemented in: 0.261.552

This test ensures that a question's saved planning status follows the latest attempt of
its turn wherever that attempt ended: read by the planning worker or not, on the first
attempt or a later one; that saying the same thing twice writes nothing; that a question
the server did not start, or one still being planned, is left alone; and that a question
which cannot be read never fails the run that ended.
"""

import importlib
import json
import os
import sys
from copy import copy

import pytest
from azure.core import MatchConditions

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from test_orchestration_compose_output_retry import TIMELINE, _store_visual  # noqa: E402
from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401
from test_orchestration_deliverables import _claim_retry  # noqa: E402

planning = importlib.import_module("functions_orchestration_planning")
charts = importlib.import_module("functions_chart_operations")


def _chart(values, *, title="U.S. Federal Budget Deficit, FY 2022-FY 2026", label="Annual deficit ($)"):
    return charts.build_inline_chart_markdown({
        "version": 1, "kind": "chart", "chartType": "bar", "title": title,
        "data": {
            "labels": [f"FY {2022 + index}" for index in range(len(values))],
            "datasets": [{"label": label, "data": values}],
        },
        "summary": "No annual deficit values are available in the supplied research.",
    })


EMPTY = _chart([None, None, None, None, None])
DRAWN = _chart([1.38, 1.70, 1.83, 1.78, None])
PROSE = "The supplied research gives no annual deficit figures for these fiscal years."




def _question_state(harness, status="running", **updates):
    """Give the harness's question the planning state a server-started run leaves on it."""
    question = harness.messages.read_item("user-turn-1", "conversation-1")
    question.setdefault("metadata", {})["orchestration_turn_id"] = "turn-1"
    question["metadata"][planning.PLANNING_METADATA] = {
        "version": 1, "conversation_id": "conversation-1", "turn_id": "turn-1",
        "submission_id": "submission-1", "claim_id": "claim-1", "status": status,
        "question_hash": planning._hash(question["content"]), "input_fingerprint": "fingerprint",
        "request": {}, "revision": 0, "run_id": "run-1", "run_started": True,
        "updated_at": "2026-12-03T00:00:00+00:00", "lease_until": "2026-12-03T00:01:30+00:00",
        **updates,
    }
    harness.messages.replace_item(
        item=question["id"], body=question, etag=question["_etag"],
        match_condition=MatchConditions.IfNotModified,
    )


def _saved_state(harness):
    question = harness.messages.read_item("user-turn-1", "conversation-1")
    return question["metadata"][planning.PLANNING_METADATA]


def _settle(harness, status, **options):
    return planning.settle_planning_attempt(
        harness.messages, "conversation-1", "user-turn-1", "turn-1", status, **options,
    )


def test_a_question_is_told_how_its_run_ended_and_only_then(harness):
    _question_state(harness)
    # A run that is still going, or only waiting, says nothing.
    for status in ("running", "waiting", "awaiting_approval"):
        assert _settle(harness, status) is None
    assert _saved_state(harness)["status"] == "running"
    assert _settle(harness, "failed", error="The file was not created.")["status"] == "failed"
    assert _saved_state(harness)["error"] == "The file was not created."
    # A later attempt that completes replaces the earlier failure, and its error text goes.
    version = harness.messages.read_item("user-turn-1", "conversation-1")["_etag"]
    settled = _settle(harness, "completed")
    assert settled["status"] == "completed" and "error" not in settled
    assert harness.messages.read_item("user-turn-1", "conversation-1")["_etag"] != version
    # Saying the same thing again writes nothing.
    version = harness.messages.read_item("user-turn-1", "conversation-1")["_etag"]
    assert _settle(harness, "completed")["status"] == "completed"
    assert harness.messages.read_item("user-turn-1", "conversation-1")["_etag"] == version
    public = planning.public_planning_message(harness.messages.read_item("user-turn-1", "conversation-1"))
    assert public["metadata"]["orchestration"]["planning_status"] == "completed"


@pytest.mark.parametrize("state", [
    {"status": "planning"}, {"status": "awaiting_clarification"}, {"status": "awaiting_review"},
    {"status": "interrupted"}, {"status": "running", "run_started": False},
    {"status": "awaiting_review", "run_started": False},
])
def test_a_question_the_server_did_not_start_or_is_still_planning_is_left_alone(harness, state):
    _question_state(harness, **state)
    before = _saved_state(harness)
    assert _settle(harness, "completed") is None
    assert _saved_state(harness) == before


def test_a_question_that_cannot_be_read_never_fails_the_run_that_ended(harness):
    _question_state(harness)
    assert planning.settle_planning_attempt(
        harness.messages, "conversation-1", "user-turn-1", "another-turn", "completed",
    ) is None
    assert planning.settle_planning_attempt(
        harness.messages, "conversation-1", "missing-message", "turn-1", "completed",
    ) is None
    assert planning.settle_planning_attempt(harness.messages, "conversation-1", None, "turn-1", "completed") is None
    assert _saved_state(harness)["status"] == "running"


def test_every_attempt_settles_its_question_when_it_ends(harness):
    """A failed attempt, then a retry no planning worker reads: the question follows both."""
    # An answer that is not the declared JSON, twice, fails the attempt. Until 1.0.189 this test
    # used a chart with no values, which no longer fails one (the answer is delivered with a note).
    _store_visual(harness, ["Not JSON.", "Not JSON."], multiple_outputs=True)
    _question_state(harness)

    execution = harness.prepare()
    execution.execute()

    parent = harness.read()
    assert parent["status"] == "failed" and parent["failure"]["code"] == "result_invalid"
    assert _saved_state(harness)["status"] == "failed"

    authorize = lambda: harness.bootstrap.read_owned_conversation("owner", "conversation-1")
    probe = copy(execution.context)
    probe.result_service = harness.services().results
    child = harness.recovery.prepare_retry(
        "run-1", "owner", {
            "conversation_id": "conversation-1", "submission_id": "retry-1",
            "expected_version": parent["recovery_version"],
        },
        authorize=authorize, message_container=harness.messages,
        validate=lambda record: harness.recovery.validate_resume(
            record, probe, harness.settings, authorize, source_run_id=record["id"],
        ),
    )
    # The step that failed runs again, this time with the declared outputs.
    assert child["retry_reused_step_ids"] == []
    harness.replies = [json.dumps({"answer": TIMELINE, "notes": "Keep existing quantities."})]
    _claim_retry(harness, child).execute()

    saved = harness.recovery._owned(child["id"], "owner", "conversation-1", authorize)
    assert saved["status"] == "completed", saved.get("failure")
    assert saved["deliverable_states"] == [{"id": "visual", "state": "delivered"}]
    settled = _saved_state(harness)
    assert settled["status"] == "completed" and "error" not in settled
    # The question itself is unchanged apart from its planning state.
    question = harness.messages.read_item("user-turn-1", "conversation-1")
    assert question["content"] == harness.turn["content"] and question["role"] == "user"


def test_the_planning_worker_and_every_run_end_use_the_one_settle():
    route = (APP_ROOT / "route_backend_orchestration.py").read_text(encoding="utf-8")
    worker = route[route.index("_update_planning_owner(holder, status='running', run_started=True)\n"
                               "                            for frame in response.response:"):]
    worker = worker[:worker.index("finally:")]
    assert "settle_planning_attempt(" in worker and "_update_planning_owner(" not in worker.split("\n", 1)[1]
    execution = (APP_ROOT / "functions_orchestration_execution.py").read_text(encoding="utf-8")
    assert execution.count("self._settle_question(") == 2
    assert "self._settle_question(status)" in execution and 'self._settle_question("failed")' in execution


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
