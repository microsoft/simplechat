#!/usr/bin/env python3
# test_orchestration_run14_answer_check.py
"""
Functional test for a requirement of the answer check that the instruction rules out.
Version: 1.0.201
Implemented in: 0.261.554
Moved onto the claim check in: 1.0.201

In run 14 a person asked for a document without working notes, the check made on the whole
answer reported its own requirement to explain information limits as conflicting with that,
and the document was held back. 0.261.554 set that one requirement aside when it conflicted.
From 1.0.201 the claim check is the only check. It never reports that requirement conflicting:
limits are judged from the answer's own stated gaps, never from a rule the person did not ask
for. This test ensures that the information-limits requirement cannot hold an answer back, and
that unsupported claims still can be reported.
"""
import os
import sys

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "application", "single_app"))

import functions_task_completeness as completeness  # noqa: E402
from test_task_completeness_engine import ORIGINAL, TEXT_CONTRACT, Model, run  # noqa: E402

NO_NOTES = {"approved_request": "Write the status summary without any working notes."}


def test_a_limits_requirement_never_holds_the_content_back():
    print("Testing the information-limits requirement under the claim check...")
    assert not hasattr(completeness, "REQUIREMENTS_THAT_YIELD_TO_THE_INSTRUCTION")
    result, state, _ = run(Model({ORIGINAL}), instruction=NO_NOTES, contract=TEXT_CONTRACT)
    assert state["status"] == "complete" and result == ORIGINAL
    limits = next(item for item in state["requirements"] if item["id"] == "information_limits")
    assert limits["status"] == "satisfied"
    assert "requirements_set_aside" not in state
    print("Test passed!")


def test_an_unsupported_claim_is_still_reported():
    print("Testing that claims still need support...")
    zero = {**completeness.completeness_policy({}, "workflow"), "max_corrections": 0}
    _, state, _ = run(Model(), instruction=NO_NOTES, contract=TEXT_CONTRACT, policy=zero)
    assert state["status"] == "incomplete" and state["reason_code"] == "completeness_requirements_unmet"
    statuses = {item["id"]: item["status"] for item in state["requirements"]}
    assert statuses["supported_claims"] == "unsupported" and statuses["information_limits"] == "satisfied"
    print("Test passed!")


if __name__ == "__main__":
    test_a_limits_requirement_never_holds_the_content_back()
    test_an_unsupported_claim_is_still_reported()
    sys.exit(0)
