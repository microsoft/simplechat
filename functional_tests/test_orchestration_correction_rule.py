#!/usr/bin/env python3
# test_orchestration_correction_rule.py
"""
Functional test for the rule every correction loop follows.
Version: 0.261.514
Implemented in: 0.261.500

This test ensures that an author is asked again only while it is given a finding it has not
been given before, that the ceiling on calls still bounds the loop, that a reply cut at its
output budget is answered with a larger budget within the model's limit, that the saved
state of the calculation program loop holds the ledger, and that the composer says why a
send is refused instead of returning without a word.
"""

import importlib
import os
import re
import sys

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from functions_orchestration_correction import (  # noqa: E402
    finding_identity, larger_reply_budget, may_ask_again, record_finding,
)


def test_a_finding_is_what_the_author_is_told():
    told = {"category": "relational_column_missing", "step_index": 2, "feedback": {"missing_columns": ["a.b"]}}
    same = {"feedback": {"missing_columns": ["a.b"]}, "step_index": 2, "category": "relational_column_missing"}
    assert finding_identity(told) == finding_identity(same)
    assert re.fullmatch(r"[a-f0-9]{64}", finding_identity(told))
    # Another place, another name or another count is another finding.
    for changed in (
        {**told, "step_index": 3},
        {**told, "feedback": {"missing_columns": ["a.c"]}},
        {**told, "category": "relational_spec_invalid"},
    ):
        assert finding_identity(changed) != finding_identity(told)
    assert finding_identity("text told to a planner") != finding_identity("other text")


def test_the_author_is_asked_again_only_for_a_new_finding_and_never_past_the_ceiling():
    seen = []
    first, second = finding_identity({"rule": "a"}), finding_identity({"rule": "b"})
    assert record_finding(seen, first) is True
    assert record_finding(seen, second) is True
    # Not only the one before: a finding given at any earlier point is not new.
    assert record_finding(seen, first) is False
    assert seen == [first, second, first]
    assert may_ask_again(1, 6, True) is True
    assert may_ask_again(5, 6, True) is True
    assert may_ask_again(6, 6, True) is False
    assert may_ask_again(1, 6, False) is False


def test_a_cut_reply_is_answered_with_a_larger_budget_within_the_models_limit():
    assert larger_reply_budget(4000, 128000) == 8000
    assert larger_reply_budget(8192, 10000) == 10000
    # The budget cannot grow: the limit is reached, or it is not known.
    assert larger_reply_budget(10000, 10000) == 10000
    assert larger_reply_budget(4000, None) == 4000
    assert larger_reply_budget(None, 128000) is None
    assert larger_reply_budget(True, 128000) is True


def _state(**changes):
    state = {
        "version": "tabular-program-lowering-v1", "phase": "call_reserved", "calls_used": 1,
        "completion_contract_version": "harness-stop-v1", "completion_confirmed": False,
    }
    state.update(changes)
    return state


def test_the_saved_program_loop_state_holds_the_ledger_and_the_next_budget():
    checkpoints = importlib.import_module("functions_orchestration_checkpoints")
    native = importlib.import_module("functions_orchestration_native_results")
    assert native.LOWERING_MAX_CALLS == checkpoints.LOWERING_STATE_MAX_CALLS == 24
    validate = lambda state: checkpoints.CheckpointStore._validate_lowering_state(None, state)
    digest = finding_identity({"rule": "a"})
    # A state saved before the ledger existed still reads.
    validate(_state())
    validate(_state(findings=[digest] * 7, finding_repeated=True, reply_tokens=16384, calls_used=6))
    for refused in (
        _state(findings=[digest] * 51),
        _state(findings=["not a digest"]),
        _state(findings=digest),
        _state(finding_repeated="yes"),
        _state(reply_tokens=0),
        _state(reply_tokens=True),
        _state(calls_used=25),
        _state(another_key=1),
    ):
        with pytest.raises(checkpoints.CheckpointError):
            validate(refused)


def test_a_program_finding_is_keyed_by_what_its_author_reads_not_by_the_program():
    native = importlib.import_module("functions_orchestration_native_results")
    finding = {
        "category": "relational_column_missing", "check": "column_missing", "step_index": 1,
        "location": {"role": "join_right_key", "missing_count": 1},
        "feedback": {"missing_columns": ["catalog.missing"]},
    }
    key = native._finding_identity(finding)
    assert key == native._finding_identity({**finding, "program": {"steps": []}, "prior_attempt": True})
    assert key != native._finding_identity({**finding, "location": {"role": "join_left_key", "missing_count": 1}})
    # A cut reply is a new finding only while the budget it is answered with is a new one.
    cut = {"category": "generation_incomplete", "check": "complete_generation", "step_index": 0}
    assert native._finding_identity({**cut, "reply_tokens": 8192}) != native._finding_identity(
        {**cut, "reply_tokens": 16384},
    )
    assert native._finding_identity({**cut, "reply_tokens": 8192}) == native._finding_identity(
        {**cut, "reply_tokens": 8192},
    )


def test_the_composer_says_why_a_send_is_refused():
    source = (APP_ROOT.parent / "v2_ui" / "src" / "components" / "chat" / "Composer.tsx").read_text(encoding="utf-8")
    start = source.index("const submit = (allowUnfilled = false) => {")
    body = source[start:source.index("// An attached prompt is a complete message on its own", start)]
    # Each condition that stops a send before it is read has its own message.
    assert "if (streaming || !canPost || uploadsBlocked || workflowResultOpening) {" not in body
    for condition, message in (
        ("if (streaming) {", "A response is still in progress."),
        ("if (!canPost) {", "You cannot post messages in this conversation."),
        ("if (uploadsBlocked) {", "Wait for the upload to finish, then send again."),
        ("if (workflowResultOpening) {", "The workflow result is still opening."),
    ):
        guard = body[body.index(condition):]
        refusal = guard[:guard.index("return;")]
        assert "toast." in refusal and message in refusal, condition


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
