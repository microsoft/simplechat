#!/usr/bin/env python3
# test_orchestration_run25_failed_reply_lines.py
"""
Functional test for a reply with no answer that lists finished steps and an unchanged output.
Version: 1.0.262
Implemented in: 1.0.262

This test ensures that a turn which ends with no answer, whose plan could not change an earlier
output, states each fact once and in order: the outcome, the steps that finished and did not
(from 1.0.255), the delivery notes with what was not changed (from 1.0.262), then the cause.
"""

import sys
from copy import deepcopy
from pathlib import Path

import pytest

FUNCTIONAL_TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(FUNCTIONAL_TESTS))
sys.path.insert(0, str(FUNCTIONAL_TESTS.parent / "application" / "single_app"))

from test_orchestration_harness_routes import login, modules, real_http_harness  # noqa: E402,F401 (fixtures)
from test_orchestration_run25_completed_results import CAUSE, Turn  # noqa: E402

NOTES = [
    {"kind": "map", "name": "Site plan", "capability_id": "action_invoke"},
    {"kind": "file", "name": "Register", "not_remade": True},
]


@pytest.fixture
def turn(real_http_harness, monkeypatch):
    return Turn(real_http_harness, monkeypatch)


def test_the_finished_steps_and_the_unchanged_outputs_are_each_stated_once(turn, monkeypatch):
    execution = turn.harness.execution
    prepare = execution.prepare_harness_execution

    def with_notes(record, **options):
        # The notes are the plan's, saved with it, so both copies of the plan hold them.
        stored = turn.harness.runs.read_item(record["id"], "conversation-1")
        for plan in (stored["plan"], record["plan"]):
            plan["earlier_output_notes"] = deepcopy(NOTES)
        turn.harness.runs.upsert_item(stored)
        return prepare(record, **options)

    monkeypatch.setattr(execution, "prepare_harness_execution", with_notes)
    run, reply = turn.end()
    assert len(run["completed_results"]) == 4
    content = reply["content"]
    parts = [
        "I couldn't finish all of this request.",
        "These steps finished. Open each one below to read its result:",
        "This step did not finish:",
        "Delivery notes:",
        "- Not changed: Site plan. The action that made it is not available for this request.",
        "- Not changed: Register. The plan for this reply did not make it again.",
        CAUSE,
    ]
    assert [content.count(part) for part in parts] == [1] * len(parts), content
    places = [content.index(part) for part in parts]
    assert places == sorted(places), content
    print(content)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
