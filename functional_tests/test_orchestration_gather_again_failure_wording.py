#!/usr/bin/env python3
# test_orchestration_gather_again_failure_wording.py
"""
Functional test for the gather-again failure wording fix.
Version: 1.0.175
Implemented in: 1.0.175

This test ensures that a step failure states what happened and that what the person can do is
said only in the reply of the attempt that failed (``FAILURE_NEXT_STEPS``, the 1.0.88 rule).
In test run 22 the step failure of ``answer_states_gap`` ended "Retry delivers the answer as it
stands" on ten first attempts the server then followed with a second attempt by itself.
"""

import os
import sys

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'application', 'single_app'))

from functions_orchestration_schema import (  # noqa: E402
    ANSWER_STATES_GAP_CODE, FAILURE_MESSAGES, FAILURE_NEXT_STEPS, build_failure, failure_explanation,
)

MOVED = {
    ANSWER_STATES_GAP_CODE: 'Retry delivers the answer as it stands.',
    'visual_not_delivered': 'Retry runs the steps that make it again.',
}

# Run 22's first attempt of the council discussion turn, as its saved run holds the failure
# (ids replaced), and the reply that attempt saved on build 1.0.170.
RUN22_SAVED_FAILURE = {'capability_id': 'compose', 'code': ANSWER_STATES_GAP_CODE, 'step_id': 'draft_step'}
RUN22_SAVED_REPLY = (
    "I couldn't finish all of this request.\n\nThe answer was prepared, and it says that part of what "
    'was asked is not in what was gathered. Another search or read may find it. Retry delivers the '
    'answer as it stands.'
)


def test_the_step_failure_states_what_happened_only():
    for code, next_steps in MOVED.items():
        message = build_failure(code)['message']
        assert next_steps not in message, code
        assert FAILURE_NEXT_STEPS[code] == next_steps


def test_the_reply_of_the_failed_attempt_says_what_the_person_can_do():
    for code, next_steps in MOVED.items():
        reply = failure_explanation([build_failure(code)], partial=True)
        assert reply.endswith(f"{build_failure(code)['message']} {next_steps}"), code


def test_run22_first_attempt_reply_is_the_text_it_saved():
    failure = {**RUN22_SAVED_FAILURE, 'message': build_failure(ANSWER_STATES_GAP_CODE)['message']}
    assert failure_explanation([failure], partial=True) == RUN22_SAVED_REPLY
    assert 'Retry' not in failure['message']


def test_every_next_step_belongs_to_a_failure_whose_message_does_not_hold_it():
    for code, next_steps in FAILURE_NEXT_STEPS.items():
        assert code in FAILURE_MESSAGES, code
        assert next_steps not in FAILURE_MESSAGES[code], code


def test_primary_functionality():
    """Run every check for the __main__ runner."""
    print("Testing gather-again failure wording...")
    try:
        test_the_step_failure_states_what_happened_only()
        test_the_reply_of_the_failed_attempt_says_what_the_person_can_do()
        test_run22_first_attempt_reply_is_the_text_it_saved()
        test_every_next_step_belongs_to_a_failure_whose_message_does_not_hold_it()
        print("Test passed!")
        return True
    except Exception as e:
        print(f"Test failed: {e}")
        import traceback
        traceback.print_exc()
        return False


if __name__ == "__main__":
    success = test_primary_functionality()
    sys.exit(0 if success else 1)
