#!/usr/bin/env python3
# test_orchestration_run14_answer_check.py
"""
Functional test for a requirement of the answer check that the instruction rules out.
Version: 0.261.554
Implemented in: 0.261.554

This test ensures that the answer check's own requirement about how limits are described is
set aside when the checker reports that it conflicts with the person's instruction, and that
no other requirement and no other status is set aside.
"""
import json
import os
import sys

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "application", "single_app"))

from functions_task_completeness import (  # noqa: E402
    NARRATIVE_OBLIGATIONS, REQUIREMENTS_THAT_YIELD_TO_THE_INSTRUCTION, requirement_set_aside,
)
from test_task_completeness_engine import run  # noqa: E402


def _assessment(**statuses):
    return json.dumps({"requirements": [{
        "id": name, "requirement": f"The obligation named {name}.", "status": status,
        "reason": "" if status == "satisfied" else "The instruction excludes this.",
        "evidence_refs": ["record"], "answer_quote": "Evaluation" if status == "satisfied" else "",
        "aspect": "content",
    } for name, status in statuses.items()]})


def test_a_limits_requirement_the_instruction_rules_out_does_not_hold_the_content_back():
    print("Testing a conflicting limits requirement is set aside...")
    assert REQUIREMENTS_THAT_YIELD_TO_THE_INSTRUCTION == {"information_limits"}
    assert "information_limits" in {name for name, _ in NARRATIVE_OBLIGATIONS}
    # In run 14 this assessment held a document back after four checks and no progress.
    result, state, calls, _ = run([_assessment(requested_content="satisfied", information_limits="conflicting")])
    assert state["status"] == "complete" and state["reason_code"] == "", state
    assert calls == ["completeness_check"], calls
    assert result == '{"status":"Evaluation"}'
    assert state["requirements_set_aside"] == ["information_limits"]
    # The assessment itself is kept as the checker gave it.
    assert [item["status"] for item in state["requirements"]] == ["satisfied", "conflicting"]
    print("Test passed!")


def test_nothing_else_is_set_aside():
    print("Testing every other requirement and status still counts...")
    for item, expected in (
        ({"id": "information_limits", "status": "conflicting"}, True),
        ({"id": "information_limits", "status": "missing"}, False),
        ({"id": "information_limits", "status": "unsupported"}, False),
        ({"id": "supported_claims", "status": "conflicting"}, False),
        ({"id": "requested_content", "status": "conflicting"}, False),
        ({"id": "r1", "status": "conflicting"}, False),
        (None, False),
    ):
        assert requirement_set_aside(item) is expected, item
    # A claim without support still stops the content, with or without a limits conflict.
    _, state, calls, _ = run(
        [_assessment(supported_claims="conflicting", information_limits="conflicting")],
        policy={"enabled": True, "max_corrections": 0},
    )
    assert state["status"] == "incomplete" and state["reason_code"] == "completeness_requirements_unmet"
    assert state["requirements_set_aside"] == ["information_limits"]
    # A limits requirement that is simply missing is still asked for.
    _, state, calls, _ = run(
        [_assessment(requested_content="satisfied", information_limits="missing")],
        policy={"enabled": True, "max_corrections": 0},
    )
    assert state["status"] == "incomplete" and state["requirements_set_aside"] == []
    print("Test passed!")


if __name__ == "__main__":
    test_a_limits_requirement_the_instruction_rules_out_does_not_hold_the_content_back()
    test_nothing_else_is_set_aside()
    sys.exit(0)
