#!/usr/bin/env python3
# test_orchestration_final_attempt_delivery.py
"""
Functional test for delivering the turn's last attempt when only its answer check failed.
Version: 1.0.201
Implemented in: 1.0.85
An unfinished claim check as the withheld answer: 1.0.201

This test ensures that the attempt that reaches the round limit delivers an answer whose check
did not pass, through the delivered-with-gaps path and its note, once no recheck of it follows
in the attempt; that an earlier attempt, a broken format and a check still to be repeated keep
the step failing as before; that a stated gap on the last attempt is recorded and never held;
and that the reply's note says, in closed words, what the delivered-with-gaps note cannot.
"""

import importlib
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from test_orchestration_answer_redesign import DELIVERED, FEE  # noqa: E402
from test_orchestration_dependency_runtime import (  # noqa: E402,F401
    binding, compose, execute, runtime, source_input,
)

completeness = importlib.import_module("functions_task_completeness")
answer_delivery = importlib.import_module("functions_answer_delivery")
final_attempt = importlib.import_module("functions_orchestration_final_attempt")
progress = importlib.import_module("functions_orchestration_progress")

LAST_DELIVERED = "[ORCHESTRATION_EXECUTOR] Answer delivered on the turn's last attempt without passing its check."
CONFLICTING = {
    "id": "claims_hold", "status": "conflicting",
    "requirement": "Every claim of the answer holds against what it was written from.",
    "reason": "A source says otherwise than: \"MATCHING_SUPPORT_RETENTION\".",
}
MISSING = {"id": "i1", "status": "missing", "requirement": "Cite each row.", "reason": "Rows are not cited."}


def _state(deficiencies, *, status="incomplete", deterministic="passed", candidate="The answer.", final=False):
    state = {
        "status": status, "deterministic_status": deterministic, "candidate": candidate,
        "requirements": [item for item in deficiencies if isinstance(item, dict)],
        "attempts": [{"candidate_sha256": completeness._digest("The answer."), "deficiencies": list(deficiencies)}],
    }
    if final:
        state[completeness.FINAL_ATTEMPT_KEY] = True
    return state


def test_only_the_attempt_that_reaches_the_round_limit_is_the_last():
    print("Testing which attempt is the turn's last...")
    assert [final_attempt.attempt_is_final({}, attempt_index=index) for index in (1, 2, 3, 4)] == [
        False, False, True, True,
    ]
    limited = {progress.ROUND_LIMIT_SETTING: 0}
    assert final_attempt.attempt_is_final(limited, attempt_index=1) is True
    # An index the run does not hold is the first attempt, never the last by accident.
    assert final_attempt.attempt_is_final({}, attempt_index=None) is False
    assert final_attempt.attempt_is_final({}, attempt_index=True) is False
    print("Test passed!")


def test_the_last_attempt_delivers_any_answer_whose_format_passed():
    print("Testing what the last attempt may deliver...")
    deliverable = completeness.answer_deliverable_with_gaps
    # Without the mark a report with no claim check findings withholds the answer (a saved one
    # of the check made on the whole answer, removed in 1.0.201).
    assert deliverable(_state([CONFLICTING])) is False
    assert deliverable(_state([CONFLICTING], final=True)) is True
    assert deliverable(_state([CONFLICTING, MISSING], final=True)) is True
    # A check that could not finish is delivered too, even with no assessed attempt.
    unfinished = {**_state([], status="verification_unavailable", final=True), "attempts": []}
    assert deliverable(unfinished) is True
    # A broken format, an empty answer or a passed check is never delivered this way.
    assert deliverable(_state([CONFLICTING], deterministic="failed", final=True)) is False
    assert deliverable(_state([CONFLICTING], deterministic="pending", final=True)) is False
    assert deliverable(_state([CONFLICTING], candidate="  ", final=True)) is False
    assert deliverable(_state([], status="complete", final=True)) is False
    print("Test passed!")


class _Ledger:
    def __init__(self, follows):
        self.follows = follows
        self.asked = []

    def would_recover(self, step, result):
        self.asked.append(result)
        return self.follows


def test_the_mark_is_set_only_when_it_changes_the_outcome(monkeypatch):
    print("Testing when the last attempt's mark is set...")
    logs = []
    monkeypatch.setattr(final_attempt, "log_event", lambda message, **kwargs: logs.append((message, kwargs)))
    step = {"step_id": "answer"}
    context = SimpleNamespace(final_attempt=True, attempt_index=3, run_id="run-1", progress_ledger=_Ledger(False))

    state, report = _state([CONFLICTING]), {"preparation_status": "prepared"}
    assert final_attempt.deliver_on_final_attempt(state, report, context, step) is True
    assert state[completeness.FINAL_ATTEMPT_KEY] is True and report[completeness.FINAL_ATTEMPT_KEY] is True
    assert context.progress_ledger.asked == [{
        "failure": {"code": "completeness_incomplete"}, "observation": {"preparation_status": "prepared"},
    }]
    [(message, kwargs)] = logs
    assert message == LAST_DELIVERED
    extra = kwargs["extra"]
    assert extra["attempt_index"] == 3 and extra["requirement_conflicting_count"] == 1
    assert extra["check_status"] == "incomplete" and extra["retained_final_answer"] is False
    # Codes and counts only: no requirement's words reach the record.
    assert "MATCHING_SUPPORT_RETENTION" not in repr(extra)

    # Not the last attempt, a passed check, an answer delivered anyway and a broken format.
    for changed, case in (
        (SimpleNamespace(final_attempt=False), _state([CONFLICTING])),
        (context, _state([], status="complete")),
        (context, _state([MISSING])),
        (context, _state([CONFLICTING], deterministic="failed")),
    ):
        report = {}
        assert final_attempt.deliver_on_final_attempt(case, report, changed, step) is False
        assert completeness.FINAL_ATTEMPT_KEY not in case and report == {}

    # One more check of the answer follows in this attempt: the step fails as before.
    waiting = SimpleNamespace(final_attempt=True, progress_ledger=_Ledger(True))
    held = _state([CONFLICTING], status="verification_unavailable")
    assert final_attempt.deliver_on_final_attempt(held, {}, waiting, step) is False
    assert waiting.progress_ledger.asked[0]["failure"]["code"] == "completeness_unavailable"
    # The ledger is asked with the observation the failed step would carry, as it is.
    legacy = SimpleNamespace(
        final_attempt=True, run_id="run-1", progress_ledger=progress.ProgressLedger(
            {progress.REACTIVE_LOOP_SETTING: True}, SimpleNamespace(run_id="run-1"),
        ),
    )
    assert final_attempt.deliver_on_final_attempt(_state([CONFLICTING]), {}, legacy, step) is True
    prepared = SimpleNamespace(
        final_attempt=True, run_id="run-1", progress_ledger=progress.ProgressLedger(
            {progress.REACTIVE_LOOP_SETTING: True}, SimpleNamespace(run_id="run-1"),
        ),
    )
    assert final_attempt.deliver_on_final_attempt(
        _state([CONFLICTING]), {"preparation_status": "prepared"}, prepared, step,
    ) is False
    # A retained final answer is never checked again, so the ledger is not asked.
    retained = SimpleNamespace(final_attempt=True, progress_ledger=_Ledger(True))
    assert final_attempt.deliver_on_final_attempt(_state([CONFLICTING]), {}, retained, step, retained=True) is True
    assert retained.progress_ledger.asked == []
    print("Test passed!")


def test_a_stated_gap_on_the_last_attempt_is_recorded_and_never_held():
    print("Testing a stated gap on the turn's last attempt...")
    # The answer the last attempt delivers has its stated gaps, as any delivered answer does
    # (from 1.0.83), so the step records them with the reason it does not gather again.
    gap = {
        "id": "i2", "status": "satisfied", "met_by": completeness.MET_BY_STATED_GAP,
        "requirement": "The renewal date.", "reason": "The answer says the record does not hold it.",
    }
    state = _state([CONFLICTING])
    state["requirements"].append(gap)
    assert completeness.stated_gap_requirements(state) == []
    state[completeness.FINAL_ATTEMPT_KEY] = True
    assert [item["id"] for item in completeness.stated_gap_requirements(state)] == ["i2"]
    # The last attempt is never one admitted to hold its answer, whatever the round limit.
    steps = [{"step_id": "find", "capability_id": "document_search", "role": "gather", "enabled": True}]
    for limit in range(progress.MAX_ROUND_LIMIT + 1):
        settings = {
            progress.REACTIVE_LOOP_SETTING: True, progress.PLAN_REVISION_SETTING: True,
            progress.GATHER_AGAIN_SETTING: True, progress.ROUND_LIMIT_SETTING: limit,
        }
        for index in range(1, progress.MAX_ROUND_LIMIT + 3):
            if final_attempt.attempt_is_final(settings, attempt_index=index):
                # Its reason is typed (from 1.0.96): a later attempt, or no rounds left for the first.
                assert progress.gather_again_decision(settings, steps, attempt_index=index, followed=True) == (
                    progress.GATHER_AGAIN_NOT_FIRST_ATTEMPT if index != 1 else progress.GATHER_AGAIN_NO_ROUNDS
                )
    # The setting is real: the first attempt of a turn with rounds left may hold.
    admitted = {
        progress.REACTIVE_LOOP_SETTING: True, progress.PLAN_REVISION_SETTING: True,
        progress.GATHER_AGAIN_SETTING: True,
    }
    assert progress.gather_again_decision(admitted, steps, attempt_index=1, followed=True) is None
    print("Test passed!")


def test_the_ledger_says_whether_a_recheck_follows_without_changing_anything():
    print("Testing the progress ledger's question...")
    step = {"step_id": "answer", "capability_id": "compose"}
    failed = {
        "status": "failed", "failure": {"code": "completeness_incomplete"},
        "observation": {"preparation_status": "prepared"},
    }
    context = SimpleNamespace(run_id="run-1")
    ledger = progress.ProgressLedger({progress.REACTIVE_LOOP_SETTING: True}, context)
    assert ledger.would_recover(step, failed) is True
    assert ledger.would_recover(step, failed) is True and ledger.entries == []
    assert ledger.recover(step, failed, context) is not None
    # Once the recheck ran, the same failure would be a stall: nothing more follows.
    assert ledger.would_recover(step, failed) is False
    assert progress.ProgressLedger({}, context).would_recover(step, failed) is False
    assert ledger.would_recover(step, {**failed, "observation": {}}) is False
    assert ledger.would_recover(step, {"failure": {"code": "dependency_unavailable"}}) is False
    print("Test passed!")


def test_the_note_says_only_what_the_delivered_with_gaps_note_cannot():
    print("Testing the last attempt's note...")
    marked = {
        "delivered_with_gaps": True, completeness.FINAL_ATTEMPT_KEY: True, "status": "incomplete",
        "requirements": [
            {"id": "i1", "status": "satisfied", "requirement": "Summarize."},
            CONFLICTING, MISSING,
        ],
    }
    # Every verdict the check gave is the delivered-with-gaps note's (from 1.0.83 a
    # contradiction too), so a finished check adds nothing here.
    assert answer_delivery.final_attempt_note([None, marked]) == ""
    assert completeness.unmet_requirements_note([marked]).startswith(completeness.UNMET_NOTE_HEADING)
    # A check that never finished says so, in closed words, once.
    unfinished = {**marked, "status": "verification_unavailable"}
    assert answer_delivery.final_attempt_note([unfinished, unfinished]) == "\n- ".join((
        answer_delivery.FINAL_ATTEMPT_NOTE_HEADING, answer_delivery.CHECK_UNFINISHED_LINE,
    ))
    assert "MATCHING_SUPPORT_RETENTION" not in answer_delivery.final_attempt_note([unfinished])
    # A report the last attempt did not mark, or one not delivered, adds nothing.
    for report in (
        {**unfinished, completeness.FINAL_ATTEMPT_KEY: False}, {**unfinished, "delivered_with_gaps": False},
    ):
        assert answer_delivery.final_attempt_note([report]) == ""
    print("Test passed!")


ANSWER = "Evaluation."


class UnfinishedCheckModel:
    """The content-generation endpoint of a run whose answer check cannot finish.

    Every call of the check replies with something that is not its report, so the check ends
    unavailable, which withholds the answer before the last attempt. From 1.0.83 no finding of
    the claim check withholds an answer, and from 1.0.201 it is the only check, so an unfinished
    check is what the last attempt delivers.
    """

    def __init__(self, budget):
        self.model_metadata = budget
        self.output_tokens = 512
        self.provider = "openai"
        self.usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        self.stages = []

    def __call__(self, messages, **kwargs):
        stage = kwargs.get("stage")
        self.stages.append(stage)
        return "not a report" if str(stage).startswith("completeness_claim_") else ANSWER


def _run(runtime, monkeypatch, *, last, settings=None):
    """One attempt of a run whose answer step reads ``FEE``; ``last`` says whether it is the turn's last.

    The fixture's results belong to the first attempt, so the executor's question is answered
    here rather than by the attempt's index, which ``attempt_is_final`` is tested on alone.
    """
    steps = [compose("upstream"), compose("answer", inputs={"facts": source_input("upstream", "answer")})]
    case = runtime.make(steps, final_response=binding("answer"), settings={
        "enable_chat_orchestration_completeness_check": True,
        **(settings or {}),
    })
    monkeypatch.setattr(runtime.executor, "attempt_is_final", lambda settings, *, attempt_index: last)
    model = UnfinishedCheckModel(case.model.model_metadata)
    case.context.invoke_prompt = model
    case.context.prompt_token_usage = model.usage
    logs = []
    record = lambda message, **kwargs: logs.append((message, kwargs.get("extra") or {}))  # noqa: E731
    monkeypatch.setattr(runtime.composition, "log_event", record)
    monkeypatch.setattr(final_attempt, "log_event", record)

    def run(step, context, **options):
        if step["step_id"] != "upstream":
            return runtime.composition.adapter_compose(step, context, **options)
        task = context.result_service.persist_task_result(
            producer=context.result_producer(step), role="reason", status="complete",
            outputs=[runtime.NamedOutput("answer", "markdown-v1", FEE, runtime.complete(1))],
            sources=[], origin="generated", guard_token=context.result_guard_token_for_step(step["step_id"]),
        )
        return runtime.schema.build_step_result(status="completed", task_result=task)

    return execute(runtime, case, get_adapter=lambda capability: run), logs


def _messages(logs):
    return [message for message, _extra in logs]


def test_a_withheld_answer_stays_withheld_before_the_last_attempt(runtime, monkeypatch):
    print("Testing an earlier attempt's withheld answer...")
    result, logs = _run(runtime, monkeypatch, last=False)
    assert result["status"] == "failed"
    assert LAST_DELIVERED not in _messages(logs) and DELIVERED not in _messages(logs)
    print("Test passed!")


def test_the_last_attempt_delivers_a_withheld_answer(runtime, monkeypatch):
    print("Testing the last attempt's withheld answer...")
    result, logs = _run(runtime, monkeypatch, last=True)
    assert result["status"] == "completed", result
    assert result["message"].startswith(ANSWER)
    assert _messages(logs).count(LAST_DELIVERED) == 1 and DELIVERED in _messages(logs)
    assert not [message for message in _messages(logs) if message.endswith("Answer check did not pass.")]
    print("Test passed!")


def test_with_the_loop_on_the_last_attempt_checks_once_more_before_it_delivers(runtime, monkeypatch):
    print("Testing the last attempt's recheck before delivery...")
    result, logs = _run(runtime, monkeypatch, last=True, settings={progress.REACTIVE_LOOP_SETTING: True})
    assert result["status"] == "completed", result
    messages = _messages(logs)
    # The first check failed the step and its recheck ran; the answer was delivered after it.
    failed = [index for index, message in enumerate(messages) if message.endswith("Answer check did not pass.")]
    [delivered] = [index for index, message in enumerate(messages) if message == LAST_DELIVERED]
    assert len(failed) == 1 and failed[0] < delivered
    print("Test passed!")


def test_the_last_attempt_is_wired_into_the_run_and_the_reply():
    print("Testing the wiring of the last attempt's delivery...")

    def read(name):
        with open(os.path.join(str(APP_ROOT), name), encoding="utf-8") as handle:
            return handle.read()

    executor = read("functions_orchestration_executor.py")
    assert "context.final_attempt = attempt_is_final(settings, attempt_index=" in executor
    assert "context.progress_ledger = ledger" in executor
    composition = read("functions_orchestration_composition.py")
    assert composition.count("deliver_on_final_attempt(") == 2
    # The mark is set before the delivered-with-gaps rule reads it.
    assert composition.index(
        "deliver_on_final_attempt(completeness_state, completeness_report, context, step)"
    ) < composition.index("delivered_with_gaps = answer_deliverable_with_gaps(completeness_state)")
    assert "content.extend(answer_check_notes(reports))" in read("functions_orchestration_execution.py")
    print("Test passed!")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
