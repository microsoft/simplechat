#!/usr/bin/env python3
# test_workflow_answers_delivered.py
"""
Functional test for delivering a saved workflow task's answer with its check's findings.
Version: 1.0.273
Implemented in: 1.0.273

This test ensures that a workflow task whose answer check leaves findings is completed and its
answer delivered with a note, as a chat answer is, also when its check could not finish; that a
broken format still withholds it; that a workflow and a chat turn do the same with one check; that a run an earlier version left incomplete delivers its saved answer
when it is resumed, with no further model call; that a statement about the run is checked against
the run's clock and record; and that an item the request asks for only in some case is not missing
when the answer truly shows the case does not apply.

The cases have the shape of two scheduled workflows that ended incomplete on every run from
1.0.201, with invented text: a briefing whose finding was the line saying when it was prepared, and
a summary that listed new files and was asked to say so if there were none.
"""

import importlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "application" / "single_app"))
from test_orchestration_harness_execution import initialized_application  # noqa: F401
from test_support.claim_check_stand_in import call_stage, claim_check_reply

REPO = Path(__file__).resolve().parents[1]
PREPARED = "Prepared: 1 Dec 2026, 09:00 ET"
READY = "The north site opened later than planned."
BRIEFING = f"{PREPARED}\n\n{READY}"
CLOCK = {"started_at": "2026-12-01T14:00:02+00:00", "time_zone": "America/New_York"}
FOUND = "Four files arrived this week."
WEEKLY = f"{FOUND}\n\nThe first file is a price list."
NONE_FOUND = "A statement that nothing arrived"
CONDITION = "if nothing arrived"


class CheckModel:
    """The check's calls, answered from each call's own payload. A statement about the run is
    supported only by the run's clock, and any other claim by the task's evidence."""

    def __init__(self, *, work=(), unsupported=(), items=None, not_called_for=(), addresses=None, fail=False):
        self.work, self.unsupported, self.items = work, unsupported, items
        self.not_called_for, self.addresses, self.fail = list(not_called_for), addresses, fail
        self.calls = []

    def __call__(self, **kwargs):
        stage = call_stage(kwargs)
        payload = json.loads(kwargs["messages"][-1]["content"])
        self.calls.append((stage, payload, kwargs))
        content = "Not a report" if self.fail else self.reply(stage, payload, kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))], usage=None)

    def reply(self, stage, payload, kwargs):
        reply = json.loads(claim_check_reply(stage, kwargs["messages"], kwargs.get("response_format")))
        if stage == "completeness_claim_items" and self.items is not None:
            reply = {"items": self.items}
        if stage == "completeness_claim_labels":
            texts = dict(part.split("⟧", 1) for part in payload["answer"].split("⟦")[1:])
            for unit_id, label in reply["labels"].items():
                if texts[unit_id].strip() in self.work:
                    label["role"] = "work"
                if self.addresses is not None:
                    label["addresses"] = list(self.addresses)
            if "not_called_for" in reply:
                reply["not_called_for"] = self.not_called_for
        if stage == "completeness_claim_evidence":
            for claim in payload["claims"]:
                verdict = reply["verdicts"][claim["id"]]
                turn = payload["evidence"].get("turn_context") or {}
                if claim["kind"] == "work":
                    known = turn.get("local_date") == "2026-12-01" and turn.get("local_time") == "09:00"
                    verdict.update(verdict="supports" if known else "silent", piece="turn_context" if known else "")
                elif claim["text"] in self.unsupported:
                    verdict.update(verdict="silent", piece="")
        return json.dumps(reply)


class Durable:
    """The saved units of one run."""

    def __init__(self, **units):
        self.units = units

    def snapshot(self, key):
        return self.units.get(key)

    def prepared(self, key, build):
        self.units[key] = json.loads(json.dumps(build()))

    def replace_unit_result(self, key, value):
        self.units[key] = json.loads(json.dumps(value))


@pytest.fixture
def check(initialized_application, monkeypatch):
    runner = importlib.import_module("functions_workflow_runner")
    results = importlib.import_module("functions_workflow_results")
    monkeypatch.setattr(runner, "_raise_if_workflow_run_cancelled", lambda *args: None)
    monkeypatch.setattr(
        runner, "_execute_workflow_dispatch", lambda *args, **kwargs: pytest.fail("Do not replay the producer"),
    )

    def run(answer, model, *, clock=CLOCK, durable=None, instructions="Prepare the briefing.", settings=None, **task):
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=model)))
        monkeypatch.setattr(runner, "_resolve_model_workflow_client", lambda *args: (client, "model", "aoai"))
        workflow = {
            "id": "wf", "user_id": "owner", "definition_version": 2, **({"_run_clock": clock} if clock else {}),
            "workflow_reference_sources": [{"title": "Site log", "text": "north site, opened after its planned time"}],
        }
        task = {"id": "task", "name": "Briefing", "type": "instructions", "instructions": instructions, **task}
        result = {"reply": answer}
        envelope = results.build_workflow_task_result(result, workflow=workflow, run_id="run", task=task)
        return runner._check_workflow_completeness(
            result, envelope, workflow=workflow, task=task, run_id="run", durable=durable, unit_key="task",
            settings=settings if settings is not None else {"workflow_completeness_max_corrections": 0},
        )

    run.runner = runner
    run.answer_check = importlib.import_module("functions_workflow_answer_check")
    return run


def merged(runner, result, report):
    return runner._merge_workflow_task_execution_results([{
        "task": {"id": "task", "name": "Briefing", "order": 1}, "status": "succeeded",
        "result": {**result, "workflow_result": {"task_completeness": report}},
    }])["reply"]


def test_an_answer_with_findings_is_delivered_and_the_reply_states_them(check):
    result, envelope = check(BRIEFING, CheckModel(unsupported=(READY,)))
    report = envelope["task_completeness"]
    assert report["status"] == "incomplete" and report["delivered_with_gaps"] is True
    assert check.answer_check.check_withholds(report) is False
    reply = merged(check.runner, result, report)
    assert reply.startswith(f"## Briefing\n\n{BRIEFING}")
    assert "A final check of this answer could not confirm all of it:" in reply
    assert reply.count(READY) == 2 and "Task failed" not in reply
    # A later task and a file made from the output are given the answer alone.
    assert envelope["outputs"]["text"]["value"] == BRIEFING


# What the checks of six saved runs left: the reason code, each finding's status and the corrections made.
SAVED_RUNS = [
    ("completeness_requirements_unmet", "unsupported", 0),
    ("completeness_requirements_unmet", "missing", 0),
    ("completeness_requirements_unmet", "unsupported", 0),
    ("completeness_requirements_unmet", "unsupported", 0),
    ("completeness_requirements_unmet", "unsupported", 0),
    ("completeness_correction_repeated", "missing", 1),
]


@pytest.mark.parametrize("reason, status, corrections", SAVED_RUNS)
def test_the_six_saved_runs_are_delivered_by_the_rule(check, reason, status, corrections):
    completeness = importlib.import_module("functions_task_completeness")
    state = {
        "version": 2, "status": "incomplete", "reason_code": reason, "deterministic_status": "passed",
        "policy": {"enabled": True, "claim_check": True, "max_corrections": 2 if corrections else 0},
        "corrections": corrections, "candidate": BRIEFING,
        "attempts": [{"candidate_sha256": completeness._digest(BRIEFING), "deficiencies": [{"id": "x", "status": status}]}],
    }
    report = {"status": "incomplete"}
    assert check.answer_check.check_withholds(report)
    delivered = check.answer_check.mark_delivered(state, report)
    assert delivered and not check.answer_check.check_withholds(report)


def test_an_answer_whose_check_cannot_finish_is_delivered_and_says_so(check):
    delivery = importlib.import_module("functions_answer_delivery")
    result, envelope = check(BRIEFING, CheckModel(fail=True))
    report = envelope["task_completeness"]
    assert report["status"] == "verification_unavailable" and report["delivered_with_gaps"] is True
    assert not check.answer_check.check_withholds(report)
    reply = merged(check.runner, result, report)
    assert reply.startswith(f"## Briefing\n\n{BRIEFING}")
    assert delivery.FINAL_ATTEMPT_NOTE_HEADING in reply and delivery.CHECK_UNFINISHED_LINE in reply
    assert envelope["outputs"]["text"]["value"] == BRIEFING


@pytest.mark.parametrize("status, deterministic, findings", [
    ("complete", "passed", []),
    ("incomplete", "passed", ["missing"]),
    ("incomplete", "passed", ["unsupported", "conflicting"]),
    ("incomplete", "passed", ["uncertain"]),
    ("incomplete", "failed", ["missing"]),
    ("verification_unavailable", "passed", []),
    ("verification_unavailable", "failed", []),
    ("verification_unavailable", "pending", []),
])
def test_a_workflow_and_a_chat_turns_last_attempt_do_the_same_with_one_check(check, status, deterministic, findings):
    completeness = importlib.import_module("functions_task_completeness")
    delivery = importlib.import_module("functions_answer_delivery")
    final_attempt = importlib.import_module("functions_orchestration_final_attempt")
    requirements = [{"id": f"i{n}", "requirement": f"Item {n}", "status": value} for n, value in enumerate(findings)]
    requirements.append({
        "id": "gap", "requirement": "The place", "status": "satisfied",
        "met_by": completeness.MET_BY_STATED_GAP, "gap_kinds": [completeness.GAP_PERSON],
    })

    def state():
        return {
            "version": 2, "status": status, "deterministic_status": deterministic, "candidate": BRIEFING,
            "policy": {"enabled": True, "claim_check": True, "max_corrections": 0}, "requirements": requirements,
            "attempts": [{"candidate_sha256": completeness._digest(BRIEFING), "deficiencies": requirements[:-1]}]
            if status != "verification_unavailable" else [],
        }

    chat, chat_report = state(), {"status": status, "requirements": requirements}
    final_attempt.deliver_on_final_attempt(
        chat, chat_report, SimpleNamespace(final_attempt=True, progress_ledger=None), {"step_id": "answer"},
    )
    chat_delivered = completeness.answer_deliverable_with_gaps(chat)
    if chat_delivered:
        chat_report["delivered_with_gaps"] = True
    workflow_report = {"status": status, "requirements": requirements}
    workflow_delivered = check.answer_check.mark_delivered(state(), workflow_report)
    assert workflow_delivered is chat_delivered
    assert workflow_report == chat_report
    assert check.answer_check.check_withholds(workflow_report) is (status != "complete" and not chat_delivered)
    # The notes are the same too, except where the person is told to give what is missing.
    note = check.answer_check.task_answer_note({"workflow_result": {"task_completeness": workflow_report}})
    chat_note = "\n\n".join(delivery.answer_check_notes([chat_report]))
    assert note.replace(check.answer_check.PERSON_ONLY_HEADING, completeness.PERSON_ONLY_NOTE_HEADING) == chat_note
    assert check.answer_check.PERSON_ONLY_HEADING in note


@pytest.mark.parametrize("guard", ["_raise_if_workflow_run_cancelled", "assert_workflow_execution_owned"])
def test_a_run_stopped_during_the_check_is_never_delivered_as_unfinished(check, monkeypatch, guard):
    """A cancelled run, or one this worker no longer holds, stops the task; its answer is not delivered."""
    class Stopped(Exception):
        pass

    model, durable = CheckModel(), Durable()
    reply = model.reply

    def stop_the_run(*_args):
        raise Stopped()

    def reply_then_stop(stage, payload, kwargs):
        monkeypatch.setattr(check.runner, guard, stop_the_run)
        return reply(stage, payload, kwargs)

    model.reply = reply_then_stop
    with pytest.raises(Stopped):
        check(BRIEFING, model, durable=durable)
    assert len(model.calls) == 1
    assert durable.units["task:completeness"]["status"] not in ("complete", "incomplete", "verification_unavailable")


def test_a_broken_format_still_withholds(check):
    _result, envelope = check(
        '{"delay": "late"}', CheckModel(),
        output_contract={"kind": "json", "schema": {
            "type": "object", "properties": {"delay": {"type": "number"}}, "required": ["delay"],
        }},
    )
    report = envelope["task_completeness"]
    assert report["deterministic_status"] == "failed"
    assert "delivered_with_gaps" not in report and check.answer_check.check_withholds(report)


def test_the_runs_own_statements_are_checked_against_its_clock_and_record(check):
    model = CheckModel(work=(PREPARED,))
    _result, envelope = check(BRIEFING, model)
    assert envelope["task_completeness"]["status"] == "complete"
    asked = [payload for stage, payload, _kwargs in model.calls if stage == "completeness_claim_evidence"]
    work = next(payload for payload in asked if payload["claims"][0]["kind"] == "work")
    assert work["evidence"]["turn_context"] == {
        "local_date": "2026-12-01", "weekday": "Tuesday", "local_time": "09:00", "time_zone": "America/New_York",
    }
    assert work["evidence"]["run_record"]["steps"] == [
        {"step_id": "task", "title": "Briefing", "state": "this_step", "reads": ["reference:0"]},
    ]
    assert "reference:0" in work["evidence"]
    # Without the clock, as before 1.0.273, the line was the finding that failed every run.
    _result, envelope = check(BRIEFING, CheckModel(work=(PREPARED,)), clock=None)
    assert envelope["task_completeness"]["status"] == "incomplete"


def test_the_record_lists_earlier_tasks_and_never_calls_a_later_one_not_run(check):
    record = check.answer_check.task_run_record(
        {"id": "b", "name": "Write"}, [{"task": {"id": "a", "name": "Read"}, "completed": True}], ["reference:0"],
    )
    assert [(step["step_id"], step["state"]) for step in record["steps"]] == [("a", "completed"), ("b", "this_step")]
    for clock in (None, {}, {"started_at": "soon", "time_zone": "UTC"}, {**CLOCK, "time_zone": "Nowhere/None"}):
        assert check.answer_check.run_clock_piece(clock) == {}


def test_a_run_left_incomplete_before_delivers_its_saved_answer_when_resumed(check):
    durable = Durable()
    first = CheckModel(work=(PREPARED,))
    # Saved as an earlier version did: no clock in its evidence or its policy.
    check(BRIEFING, first, clock=None, durable=durable)
    saved = durable.units["task:completeness"]
    assert saved["status"] == "incomplete" and "run_clock" not in saved["policy"]
    again = CheckModel()
    result, envelope = check(BRIEFING, again, durable=durable)
    assert again.calls == []
    assert envelope["task_completeness"]["delivered_with_gaps"] is True
    assert result["reply"] == BRIEFING


def test_a_corrected_answer_is_the_one_delivered(check):
    model = CheckModel(unsupported=(READY, "The north site opened late."))
    corrected = f"{PREPARED}\n\nThe north site opened late."
    base = model.reply

    def reply(stage, payload, kwargs):
        return json.dumps({"candidate": corrected}) if stage is None else base(stage, payload, kwargs)

    model.reply = reply
    # An answer with no source documents of its own may be written again.
    runner = check.runner
    result, envelope = check(BRIEFING, model, settings={"workflow_completeness_max_corrections": 1})
    report = envelope["task_completeness"]
    assert report["corrections"] == 1 and report["delivered_with_gaps"] is True
    assert result["reply"] == corrected == envelope["outputs"]["text"]["value"]
    assert corrected in merged(runner, result, report)


def weekly_items():
    return [
        {"what": "A summary of each new document", "request_parts": ["r1"], "only_when": ""},
        {"what": NONE_FOUND, "request_parts": ["r2"], "only_when": CONDITION},
    ]


WEEKLY_REQUEST = "Summarize each new file.\n\nSay so if nothing arrived."


def test_an_item_for_a_case_that_does_not_apply_is_not_missing(check):
    model = CheckModel(
        items=weekly_items(), addresses=["i1"], not_called_for=[{"item": "i2", "shown_by": "u1"}],
    )
    _result, envelope = check(WEEKLY, model, instructions=WEEKLY_REQUEST)
    report = envelope["task_completeness"]
    assert report["status"] == "complete"
    item = next(entry for entry in report["requirements"] if entry["id"] == "i2")
    assert item["status"] == "satisfied" and FOUND in item["reason"]
    labels = next(payload for stage, payload, _kwargs in model.calls if stage == "completeness_claim_labels")
    assert [entry.get("only_when") for entry in labels["items"]] == [None, CONDITION]


@pytest.mark.parametrize("named, unsupported", [
    ([], ()),
    ([{"item": "i2", "shown_by": "u99"}], ()),
    ([{"item": "i2", "shown_by": "u1"}], (FOUND,)),
])
def test_a_condition_left_open_or_shown_by_a_claim_that_does_not_hold_leaves_the_item_asked_for(
    check, named, unsupported,
):
    model = CheckModel(
        items=weekly_items(), addresses=["i1"], not_called_for=named, unsupported=unsupported,
    )
    _result, envelope = check(WEEKLY, model, instructions=WEEKLY_REQUEST)
    item = next(entry for entry in envelope["task_completeness"]["requirements"] if entry["id"] == "i2")
    assert item["status"] == "missing"


def test_the_condition_fields_are_asked_for_only_where_an_item_has_a_condition(check):
    model = CheckModel()
    check(BRIEFING, model)
    kwargs = next(call for stage, _payload, call in model.calls if stage == "completeness_claim_labels")
    assert "not_called_for" not in json.dumps(kwargs["response_format"])
    assert "not_called_for" not in kwargs["messages"][0]["content"]


def test_the_task_loop_gates_on_the_delivery_rule_and_carries_the_clock():
    source = (REPO / "application" / "single_app" / "functions_workflow_runner.py").read_text(encoding="utf-8")
    assert "if check_withholds(completeness):" in source
    assert "completeness.get('status') != 'complete'" not in source
    assert "RUN_CLOCK_FIELD: {'started_at': started_at, 'time_zone': run_record['time_zone']}" in source


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
