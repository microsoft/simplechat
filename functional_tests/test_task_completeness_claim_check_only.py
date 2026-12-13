#!/usr/bin/env python3
# test_task_completeness_claim_check_only.py
"""
Functional test for the claim check as the only answer check.
Version: 1.0.191
Implemented in: 1.0.191

This test ensures that every answer check is made claim by claim, for chat and for saved
workflow tasks; that a workflow task's finding goes back to the task's own model with the
task's instruction, contract, evidence and the typed findings; that a check a run saved under
the check made on the whole answer is returned as saved when it finished and started again
claim by claim when it had not; that no check reads a requirement's wording against a list of
words; and that the setting that chose between the two checks is retired.
"""
import ast
import importlib
import json
import os
import sys

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

completeness = importlib.import_module("functions_task_completeness")
claims = importlib.import_module("functions_claim_check")
claim_tests = importlib.import_module("test_orchestration_claim_check")

ANSWER = claim_tests.ANSWER
CORRECTED = claim_tests.CORRECTED
SUPPLIER = claim_tests.SUPPLIER
EVIDENCE = claim_tests.EVIDENCE
REQUEST = claim_tests.REQUEST
CLAIM_STAGES = {stage for _name, stage in completeness.CHECK_CALL_STAGES if stage != "completeness_check"}


def _source(*parts):
    with open(os.path.join(str(APP_ROOT), *parts), encoding="utf-8") as handle:
        return handle.read()


def test_every_check_is_made_claim_by_claim():
    print("Testing that every policy is the claim check's...")
    for settings, scope in (
        ({}, "chat_orchestration"), ({"enable_chat_orchestration_claim_check": False}, "chat_orchestration"),
        ({}, "workflow"), ({"enable_workflow_completeness_check": True}, "workflow"),
    ):
        policy = completeness.completeness_policy(settings, scope)
        assert policy[completeness.CLAIM_CHECK_POLICY_KEY] is True
    # A disabled check is still disabled.
    assert completeness.completeness_policy(
        {"enable_workflow_completeness_check": False}, "workflow",
    )["enabled"] is False
    print("Test passed!")


def test_a_workflow_task_is_checked_claim_by_claim_and_written_again_from_its_findings():
    print("Testing a workflow task's check and its correction...")
    model = claim_tests.Model(
        labels=claim_tests._corrected_labels, verdicts={"u1": {"contract_file": "supports"}},
    )
    instruction = {"approved_request": REQUEST}
    contract = {"kind": "text"}
    written = []

    def task_model(messages, stage, *, response_format=None):
        if stage == "completeness_correct":
            written.append((messages, stage))
            return CORRECTED
        return model(messages, stage, response_format=response_format)

    def answer_again(current, findings):
        return task_model(completeness.answer_again_messages(
            instruction=instruction, contract=contract, evidence=EVIDENCE, answer=current, findings=findings,
        ), "completeness_correct")

    answer, state = completeness.check_and_correct(
        ANSWER, instruction=instruction, contract=contract, evidence=EVIDENCE,
        policy=completeness.completeness_policy({}, "workflow"), invoke=task_model,
        validate=lambda candidate: [], answer_again=answer_again,
    )
    assert answer == CORRECTED and state["status"] == "complete"
    assert state["correction_actors"] == [claims.ACTOR_ANSWER]
    # No call of the check made on the whole answer.
    assert {stage for stage, _pieces in model.calls} <= CLAIM_STAGES
    assert "completeness_check" not in (state.get("call_counts") or {})
    # The task's model is given the task's own inputs and the typed findings.
    (messages, _stage), = written
    assert messages[0] == {"role": "system", "content": completeness.ANSWER_AGAIN_POLICY}
    given = json.loads(messages[1]["content"])
    assert given == {
        "instruction": instruction, "contract": contract, "evidence": EVIDENCE, "answer": ANSWER,
        "findings": [{"kind": "unsupported", "sentence": SUPPLIER}],
    }
    print("Test passed!")


def test_answer_again_messages_refuse_what_one_call_cannot_hold():
    print("Testing the size bound of a workflow task's correction...")
    large = {"piece": "x" * (completeness.MAX_PAYLOAD_BYTES + 1)}
    with pytest.raises(completeness.CompletenessError) as refused:
        completeness.answer_again_messages(
            instruction={"approved_request": REQUEST}, contract={}, evidence=large, answer=ANSWER, findings=[],
        )
    assert str(refused.value) == "completeness_context_limit"
    print("Test passed!")


def test_the_workflow_runner_gives_the_check_its_request_and_its_answer_step():
    print("Testing the workflow runner's call of the check...")
    source = _source("functions_workflow_runner.py")
    tree = ast.parse(source)
    function = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "_check_workflow_completeness"
    )
    body = ast.get_source_segment(source, function)
    assert "answer_again=answer_again" in body
    assert "{'approved_request': task.get('instructions')" in body
    assert "answer_again_messages(" in body
    # A saved check goes on under its own policy only when it was made claim by claim.
    assert "saved_policy.get(CLAIM_CHECK_POLICY_KEY) is True" in body
    # Every call of the check, not only the first, may be unavailable for a moment.
    assert "stage != 'completeness_correct' and is_transient_model_error(error)" in body
    print("Test passed!")


def _whole_answer_state(status):
    return {
        "version": completeness.REPORT_VERSION, "identity": "0" * 64, "original": ANSWER,
        "candidate": ANSWER, "policy": {"enabled": True, "max_corrections": 2}, "corrections": 0,
        "checks": 1, "requirements": [], "attempts": [], "status": status, "reason_code": "",
        "report_repairs": 0, "check_kind": "semantic", "deterministic_status": "passed",
        "semantic_status": "completed" if status == "complete" else "running",
    }


def test_a_check_saved_on_the_whole_answer_is_not_gone_on_from():
    print("Testing a check saved under the check made on the whole answer...")
    policy = completeness.completeness_policy({}, "workflow")

    def no_call(messages, stage, **options):
        raise AssertionError("A finished check makes no call.")

    finished = _whole_answer_state("complete")
    answer, state = completeness.check_and_correct(
        ANSWER, instruction={"approved_request": REQUEST}, contract={}, evidence=EVIDENCE, policy=policy,
        invoke=no_call, validate=lambda candidate: [], saved_state=finished,
    )
    assert answer == ANSWER and state == finished

    # One still under way starts again from its original answer, claim by claim.
    model = claim_tests.Model(verdicts={"u1": {"contract_file": "supports"}, "u2": {"contract_file": "supports"}})
    saved = []
    answer, state = completeness.check_and_correct(
        ANSWER, instruction={"approved_request": REQUEST}, contract={}, evidence=EVIDENCE, policy=policy,
        invoke=model, validate=lambda candidate: [], saved_state=_whole_answer_state("checking"),
        checkpoint=saved.append,
    )
    assert state["policy"][completeness.CLAIM_CHECK_POLICY_KEY] is True
    assert state["checks"] == 1 and state["identity"] != "0" * 64
    assert {stage for stage, _pieces in model.calls} <= CLAIM_STAGES and model.calls
    assert all(entry["policy"][completeness.CLAIM_CHECK_POLICY_KEY] is True for entry in saved)

    # A check saved claim by claim goes on as before: its own record is read.
    resumed = completeness.check_and_correct(
        ANSWER, instruction={"approved_request": REQUEST}, contract={}, evidence=EVIDENCE, policy=policy,
        invoke=no_call, validate=lambda candidate: [], saved_state=state,
    )
    assert resumed == (state["candidate"], state)
    print("Test passed!")


_LOWERED = ("lower", "casefold")


def _reads_wording_against_a_list(tree):
    """Places where a lowered text is tested for words, or a word list is tested in a text."""
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare) or not any(isinstance(op, (ast.In, ast.NotIn)) for op in node.ops):
            continue
        for side in (node.left, *node.comparators):
            if (
                isinstance(side, ast.Call) and isinstance(side.func, ast.Attribute)
                and side.func.attr in _LOWERED
            ):
                found.append(node.lineno)
    return found


@pytest.mark.parametrize("module", ["functions_task_completeness.py", "functions_claim_check.py"])
def test_no_check_reads_wording_against_a_list_of_words(module):
    print(f"Testing that {module} reads no wording against words...")
    source = _source(module)
    assert _reads_wording_against_a_list(ast.parse(source)) == []
    for name in (
        "_NEGATIVE_REQUIREMENT_MARKERS", "_GLOBAL_STYLE_REQUIREMENT_MARKERS", "_SELF_EVIDENCE_REFS",
        "_is_negative_or_global_requirement", "_resolve_answer_quote", "normalize_assessment",
    ):
        assert name not in source
    # The test finds the shape it is for.
    planted = ast.parse('MARKERS = ("no ",)\nhit = any(m in text.lower() for m in MARKERS)\n')
    assert _reads_wording_against_a_list(planted) == [2]
    print("Test passed!")


def test_the_setting_that_chose_the_check_is_retired():
    print("Testing the retired setting...")
    settings = importlib.import_module("functions_settings")
    assert "enable_chat_orchestration_claim_check" in settings.RETIRED_SETTING_KEYS
    saved = {"enable_chat_orchestration_claim_check": False, "enable_chat_orchestration": True}
    assert settings.normalize_retired_orchestration_settings(saved) is True
    assert saved == {"enable_chat_orchestration": True}
    for parts in (
        ("functions_settings.py",), ("admin_settings_fields.py",), ("route_frontend_admin_settings.py",),
        ("templates", "admin", "_panes", "chat-orchestration.html"), ("functions_orchestration_composition.py",),
        ("functions_task_completeness.py",),
    ):
        source = _source(*parts)
        uses = source.count("enable_chat_orchestration_claim_check")
        # Only the retired list names it.
        assert uses == (1 if parts == ("functions_settings.py",) else 0), parts
    print("Test passed!")


if __name__ == "__main__":
    tests = [
        test_every_check_is_made_claim_by_claim,
        test_a_workflow_task_is_checked_claim_by_claim_and_written_again_from_its_findings,
        test_answer_again_messages_refuse_what_one_call_cannot_hold,
        test_the_workflow_runner_gives_the_check_its_request_and_its_answer_step,
        test_a_check_saved_on_the_whole_answer_is_not_gone_on_from,
        lambda: test_no_check_reads_wording_against_a_list_of_words("functions_task_completeness.py"),
        lambda: test_no_check_reads_wording_against_a_list_of_words("functions_claim_check.py"),
        test_the_setting_that_chose_the_check_is_retired,
    ]
    results = []
    for test in tests:
        try:
            test()
            results.append(True)
        except Exception as error:  # noqa: BLE001
            print(f"Test failed: {error}")
            import traceback
            traceback.print_exc()
            results.append(False)
    sys.exit(0 if all(results) else 1)
